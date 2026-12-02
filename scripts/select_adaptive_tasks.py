"""Freeze six independent development cases using public issue and packaging metadata."""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re
import tomllib

from packaging.requirements import Requirement
import requests

try:
    from . import select_context_tasks as original
except ImportError:
    import select_context_tasks as original

SEED = 20261202
HOLDOUT_DIGEST = "7ab1d1f8ba01089cbdab8a393a425bf7af5034034d81614ab06d4b78f5443c8b"
EXTRA_RISK = re.compile(r"\b(?:auth(?:entication|orization)?|credentials?|secrets?|tokens?|permissions?|"
                        r"api[ _-]?keys?|passwords?|tls|ssl|certificates?|cryptograph\w*|"
                        r"malware|rce|command.injection|cross.site|sandbox.escape)\b", re.I)
LOCKS = ("requirements/pytest-build.txt", "requirements/pylint-build.txt")


def order(label, value, seed=SEED):
    return hashlib.sha256(f"{seed}/{label}/{value}".encode()).hexdigest()


def build_metadata(row, locks):
    # Check only root packaging metadata at the frozen public base. Never resolve PRs.
    root = f"https://raw.githubusercontent.com/{row['repo']}/{row['base_commit']}"
    pyproject = requests.get(root + "/pyproject.toml", timeout=30)
    if pyproject.status_code == 404:
        setup = requests.head(root + "/setup.py", timeout=30)
        if setup.status_code == 404:
            return None
        setup.raise_for_status()
        return {"pyproject": False, "setup_py": True, "wheel_lock": None}
    pyproject.raise_for_status()
    build = tomllib.loads(pyproject.text).get("build-system", {})
    backend = build.get("build-backend", "setuptools.build_meta:__legacy__")
    if backend not in {"setuptools.build_meta", "setuptools.build_meta:__legacy__"}:
        return None
    requires = build.get("requires", ["setuptools>=40.8.0"])
    for path, versions in locks.items():
        requirements = [Requirement(s) for s in requires]
        if all(not r.url and not r.marker and r.extras <= ({"toml"} if r.name.lower()=="setuptools-scm" else set())
               and r.name.lower().replace("_","-") in versions
               and r.specifier.contains(versions[r.name.lower().replace("_","-")]) for r in requirements):
            return {"pyproject": True, "backend": backend, "requires": requires, "wheel_lock": path}
    return None


def select(base, previous, *, seed=SEED, exclude_manifests=()):
    snapshot = ("dataset","revision","split")
    exclude_manifests = tuple(exclude_manifests)
    if any(any(m[key] != base[key] for key in snapshot) for m in (previous,*exclude_manifests)):
        raise ValueError("Different original data snapshots")
    if previous["selection"]["reserved_holdout_sha256"] != HOLDOUT_DIGEST:
        raise ValueError("The original registered holdout differs")
    extra_ids = set()
    for manifest in exclude_manifests:
        ids = [t["instance_id"] for t in manifest["tasks"]]
        if not ids or not all(isinstance(i,str) and i for i in ids) or len(ids) != len(set(ids)):
            raise ValueError("Expected a nonempty exclusion manifest with unique task IDs")
        extra_ids.update(ids)
    excluded = extra_ids | {"sympy__sympy-20590"} | {t["instance_id"] for m in (base,previous) for t in m["tasks"]}
    holdout, rows = original.read_inputs(base, expected_holdout_sha256=HOLDOUT_DIGEST, excluded_ids=excluded)
    checksum = hashlib.sha256("\n".join(sorted(holdout)).encode()).hexdigest()
    if not (len(holdout)==len(set(holdout))==60 and
            checksum==previous["selection"]["reserved_holdout_sha256"]==HOLDOUT_DIGEST):
        raise ValueError("The original registered holdout differs")
    excluded.update(holdout)
    repos = {t["repo"] for t in previous["tasks"]} - {"psf/requests"}
    pools = defaultdict(list)
    for row in rows:
        if (row["instance_id"] not in excluded and row["repo"] in repos
                and not original.SECURITY.search(row["problem_statement"]) and not EXTRA_RISK.search(row["problem_statement"])):
            pools[row["repo"]].append(row)
    locks = {}
    for path in LOCKS:
        pairs = [line.split()[0].split("==") for line in (original.ROOT/path).read_text().splitlines()
                 if line and not line.startswith("#")]
        locks[path] = {name:version for name,version in pairs}
    chosen, builds = [], {}
    for repo in sorted(pools, key=lambda s:order("repo",s,seed)):
        for row in sorted(pools[repo], key=lambda r:order("case",r["instance_id"],seed)):
            image = original.image_for(row)
            if image is None:
                continue
            build = build_metadata(row, locks)
            if build is None:
                continue
            chosen.append(image)
            builds[row["instance_id"]] = build
            break
        if len(chosen)==6:
            break
    if len(chosen)!=6 or len({r["repo"] for r in chosen})!=6:
        raise ValueError("Six eligible repositories are required")
    selection = {"seed":seed, "reserved_holdout_size":len(holdout),"reserved_holdout_sha256":checksum,
                 "max_compressed_bytes":original.MAX_BYTES, "public_build_metadata":builds}
    if extra_ids:
        selection["additional_excluded_count"] = len(extra_ids)
        selection["additional_excluded_sha256"] = hashlib.sha256("\n".join(sorted(extra_ids)).encode()).hexdigest()
    return {**{k:base[k] for k in snapshot}, "selection":selection, "tasks":chosen}


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--seed", type=int, default=SEED, help="Development ranking seed; sealed holdout is fixed")
    parser.add_argument("--exclude-manifest", action="append", default=[], type=Path,
                        help="Exclude every instance in an additional frozen development task manifest (repeatable)")
    args = parser.parse_args()
    if args.out.exists():
        parser.error("Output exists")
    manifests = [json.loads((original.ROOT/"experiments"/name).read_bytes()) for name in ("tasks.json","context-tasks.json")]
    result = select(*manifests, seed=args.seed,
                    exclude_manifests=[json.loads(p.read_bytes()) for p in args.exclude_manifest])
    with args.out.open("x",encoding="utf8") as f:
        json.dump(result,f,ensure_ascii=False,indent=2)
        f.write("\n")
    for t in result["tasks"]:
        print(t["instance_id"], t["compressed_bytes"],result["selection"]["public_build_metadata"][t["instance_id"]])
