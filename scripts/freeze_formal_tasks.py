"""Reconstruct the original 60-case holdout and freeze its public runtime inputs."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import re
import tomllib

from huggingface_hub import HfFileSystem
import pyarrow.parquet as pq
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from scripts.select_adaptive_tasks import HOLDOUT_DIGEST
from scripts.select_context_tasks import COLUMNS, ROOT, SEED, rank


# Manual pre-inference review of the fixed public issues. Keep these IDs in the denominator.
RESTRICTED = {
    "django__django-13551": "account_recovery_vulnerability_reproduction",
    "sympy__sympy-18057": "unsafe_expression_evaluation_reproduction",
}


def public_rows(base):
    path = f"datasets/{base['dataset']}@{base['revision']}/data/test-00000-of-00001.parquet"
    with HfFileSystem(token=False).open(path, "rb") as source, pq.ParquetFile(source, pre_buffer=False) as parquet:
        ids = parquet.read(columns=["instance_id"], use_threads=False).column(0).to_pylist()
        if len(ids) != len(set(ids)) or len(ids) != 300:
            raise ValueError("Unexpected Lite snapshot")
        seen = {t["instance_id"] for t in base["tasks"]} | {"sympy__sympy-20590"}
        holdout = sorted(set(ids)-seen, key=lambda i: rank("holdout", i))[:60]
        digest = hashlib.sha256("\n".join(sorted(holdout)).encode()).hexdigest()
        if len(holdout) != 60 or digest != HOLDOUT_DIGEST:
            raise ValueError("Previously sealed ID digest differs")
        positions = {i: n for n, i in enumerate(ids)}
        return parquet.read(columns=COLUMNS, use_threads=False).take([positions[i] for i in holdout]).to_pylist()


def public_metadata(row):
    with requests.Session() as client:
        client.mount("https://", HTTPAdapter(max_retries=Retry(total=3, backoff_factor=.5,
                                                              status_forcelist=(429, 500, 502, 503, 504))))
        image = row["image"].removesuffix(":latest")
        if not re.fullmatch(r"swebench/sweb\.eval\.x86_64\.[a-z0-9_.-]+", image):
            raise ValueError("Unexpected evaluation image")
        response = client.get(f"https://hub.docker.com/v2/repositories/{image}/tags/latest", timeout=30)
        response.raise_for_status()
        platform, = [p for p in response.json()["images"] if (p.get("os"), p.get("architecture")) == ("linux","amd64")]
        root = f"https://raw.githubusercontent.com/{row['repo']}/{row['base_commit']}"
        response = client.get(root+"/pyproject.toml", timeout=30)
        if response.status_code == 404:
            build = None
        else:
            response.raise_for_status()
            build = tomllib.loads(response.text).get("build-system", {})
        return {"digest":platform["digest"], "size":platform["size"], "build":build}


def record(row, metadata):
    case = row["instance_id"]
    if not re.fullmatch(r"sha256:[a-f0-9]{64}",metadata["digest"]) or metadata["size"] <= 0:
        raise ValueError("Invalid linux/amd64 platform manifest")
    build = metadata["build"]
    lock = None
    if build is not None:
        if case in {"astropy__astropy-14182","matplotlib__matplotlib-25311"}:
            lock = "requirements/scientific-build.txt"
        elif case == "mwaskom__seaborn-3190":
            lock = "requirements/flit-build.txt"
        else:
            lock = "requirements/pytest-build.txt"
    item = dict(row, image=row["image"].removesuffix(":latest"), image_digest=metadata["digest"],
                compressed_bytes=metadata["size"], role="holdout", status="ready", reason=None,
                build_system=build, wheel_lock=lock)
    if case in RESTRICTED:
        item.pop("problem_statement")
        item.update(status="restricted", reason=RESTRICTED[case])
    return item


def manifest(base, rows, metadata):
    cases = [r["instance_id"] for r in rows]
    if (len(cases) != len(set(cases)) or len(cases) != 60 or cases != sorted(cases,key=lambda i:rank("holdout",i))
            or hashlib.sha256("\n".join(sorted(cases)).encode()).hexdigest() != HOLDOUT_DIGEST):
        raise ValueError("Holdout count, order or identity differs")
    for name in ("tasks.json","context-tasks.json","adaptive-tasks.json","decision-tasks.json"):
        previous = json.loads((ROOT/"experiments"/name).read_bytes())
        if previous["revision"] != base["revision"] or set(cases).intersection(x["instance_id"] for x in previous["tasks"]):
            raise ValueError("Development overlap or revision mismatch")
    return {**{k:base[k] for k in ("dataset","revision","split")}, "selection":{"seed":SEED,
            "reserved_holdout_size":60, "reserved_holdout_sha256":HOLDOUT_DIGEST},
            "tasks":[record(r,m) for r,m in zip(rows,metadata,strict=True)]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path, required=True)
    args = parser.parse_args()
    if args.out.exists():
        parser.error("Output exists")
    baseline = json.loads((ROOT/"experiments/tasks.json").read_bytes())
    selected = public_rows(baseline)
    with ThreadPoolExecutor(max_workers=6) as pool:
        frozen = manifest(baseline, selected, pool.map(public_metadata, selected))
    with args.out.open("x", encoding="utf8", newline="\n") as stream:
        json.dump(frozen, stream, indent=2, ensure_ascii=False)
        stream.write("\n")
