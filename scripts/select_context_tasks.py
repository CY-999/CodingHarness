"""Select issue-only paired development inputs from the frozen Lite snapshot."""
import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import re

import pyarrow.parquet as pq
import requests
from huggingface_hub import HfFileSystem

ROOT = Path(__file__).resolve().parents[1]
SEED = 20261201
TARGET = 10
MAX_BYTES = 16 * 1024**3 // 10
COLUMNS = ["repo", "instance_id", "base_commit", "problem_statement", "image"]
SECURITY = re.compile(r"\b(?:cve[- ]?\d+[\d-]*|vulnerabil\w*|exploit\w*|security|privilege escalation|"
                      r"bypass|attack(?:er|s|ing)?|malicious|denial.of.service|injection|"
                      r"cross.site|xss|csrf|ssrf|arbitrary code execution|authentication|"
                      r"credential|password|path traversal|remote code execution)\b", re.I)


def rank(label, key):
    return hashlib.sha256(f"{SEED}/{label}/{key}".encode()).hexdigest()


def read_inputs(base, *, expected_holdout_sha256=None, excluded_ids=()):
    path = f"datasets/{base['dataset']}@{base['revision']}/data/test-00000-of-00001.parquet"
    with HfFileSystem(token=False).open(path, "rb") as stream:
        ids = pq.read_table(stream, columns=["instance_id"]).column(0).to_pylist()
        if len(ids) != len(set(ids)) or len(ids) != 300:
            raise ValueError("Unexpected frozen Lite IDs")
        seen = {t["instance_id"] for t in base["tasks"]} | {"sympy__sympy-20590"}
        available = sorted(set(ids) - seen, key=lambda i: rank("holdout", i))
        holdout = available[:60]
        # Validate the sealed IDs before asking Parquet for any issue text.
        if expected_holdout_sha256 is not None:
            digest = hashlib.sha256("\n".join(sorted(holdout)).encode()).hexdigest()
            if len(holdout) != 60 or digest != expected_holdout_sha256:
                raise ValueError("The original registered holdout differs")
        excluded = set(excluded_ids)
        development_ids = [i for i in available[60:] if i not in excluded]
        stream.seek(0)
        rows = pq.read_table(stream, columns=COLUMNS,
                             filters=[("instance_id", "in", development_ids)]).to_pylist()
    return holdout, rows


def image_for(row):
    name = row["image"].removesuffix(":latest")
    if not re.fullmatch(r"swebench/sweb\.eval\.x86_64\.[a-z0-9_.-]+", name):
        raise ValueError("Unexpected image name")
    response = requests.get(f"https://hub.docker.com/v2/repositories/{name}/tags/latest", timeout=30)
    if response.status_code == 404:
        return None
    response.raise_for_status()
    candidates = [i for i in response.json()["images"]
                  if i.get("architecture") == "amd64" and i.get("os") == "linux"]
    if not candidates:
        return None
    item, = candidates
    if not 0 < item["size"] <= MAX_BYTES:
        return None
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", item["digest"]):
        raise ValueError("Missing platform digest")
    return {**row, "image": name, "image_digest": item["digest"],
            "compressed_bytes": item["size"], "role": "development"}


def select(base):
    holdout, rows = read_inputs(base)
    pools = defaultdict(list)
    for row in rows:
        if not SECURITY.search(row["problem_statement"]):
            pools[row["repo"]].append(row)
    repos = sorted(pools, key=lambda repo: rank("repo", repo))
    # Issue length is an observable problem-description proxy, not code difficulty.
    short = {repo: {r["instance_id"] for r in sorted(pool, key=lambda r:
                  (len(r["problem_statement"]), r["instance_id"]))[:(len(pool)+1)//2]}
             for repo, pool in pools.items()}
    selected, checked = [], {}
    with ThreadPoolExecutor(max_workers=5) as executor:
        for wave in range(3):
            candidates = []
            for i, repo in enumerate(repos):
                prefer_short = (i + wave) % 2 == 0
                pending = [r for r in pools[repo] if r["instance_id"] not in checked]
                pending.sort(key=lambda r: ((r["instance_id"] in short[repo]) != prefer_short,
                                            rank("candidate", r["instance_id"])))
                candidates.append(pending[:3])
            for k in range(3):
                batch = [lst[k] for lst in candidates if len(lst) > k]
                for row, record in zip(batch, executor.map(image_for, batch)):
                    checked[row["instance_id"]] = record
                for lst in candidates:
                    if len(lst) > k and checked[lst[k]["instance_id"]]:
                        selected.append(checked[lst[k]["instance_id"]])
                        del lst[k+1:]
                if len(selected) >= TARGET:
                    chosen = selected[:TARGET]
                    assert len({x["instance_id"] for x in chosen}) == TARGET
                    assert not ({x["instance_id"] for x in chosen} & set(holdout))
                    return {
                        **{key: base[key] for key in ("dataset","revision","split")},
                        "selection": {"seed": SEED, "reserved_holdout_size": len(holdout),
                                      "reserved_holdout_sha256": hashlib.sha256(
                                          "\n".join(sorted(holdout)).encode()).hexdigest(),
                                      "max_compressed_bytes": MAX_BYTES},
                        "tasks": chosen,
                    }
    raise ValueError("Insufficient eligible images")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    base = json.loads((ROOT / "experiments/tasks.json").read_bytes())
    result = select(base)
    with args.out.open("x", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
        f.write("\n")
    for t in result["tasks"]:
        print(t["instance_id"], t["compressed_bytes"])


if __name__ == "__main__":
    main()
