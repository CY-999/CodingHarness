"""Resolve one public issue and digest from the frozen research manifests."""
import argparse
import json
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
REVISION = "b0dde1093fe417d83b7184254edf8199c1f0dff5"
HISTORICAL_BUILD_LOCKS = {
    "pytest-dev__pytest-5103":"requirements/pytest-build.txt",
    "pytest-dev__pytest-8906":"requirements/pytest-build.txt",
    "pallets__flask-5063":"requirements/pytest-build.txt",
    "django__django-16379":"requirements/pytest-build.txt",
    "pylint-dev__pylint-7993":"requirements/pylint-build.txt",
}
FORMAL_BUILD_LOCKS = frozenset(HISTORICAL_BUILD_LOCKS.values()) | {
    "requirements/flit-build.txt", "requirements/scientific-build.txt",
}


def lookup(instance, *, study=False, formal=False, evaluation_metadata=False):
    if formal and study:
        raise ValueError("Select one task registration")
    paths = [ROOT / ("experiments/formal-tasks.json" if formal else "experiments/tasks.json")]
    if study:
        for name in ("context-tasks.json", "adaptive-tasks.json", "decision-tasks.json"):
            additional = ROOT / "experiments" / name
            if additional.is_file():
                paths.append(additional)
    matches = []
    for path in paths:
        manifest = json.loads(path.read_bytes())
        if manifest["revision"] != REVISION or manifest["split"] != "test":
            raise ValueError("Unexpected benchmark revision or split")
        matches.extend((t,path.name,manifest) for t in manifest["tasks"] if t["instance_id"] == instance)
    if len(matches) != 1 or instance == "sympy__sympy-20590":
        raise ValueError("Unknown or duplicated task")
    t,name,manifest = matches[0]
    if formal and (t.get("role") != "holdout" or t.get("status") != "ready"):
        raise ValueError("Formal instance unavailable for execution")
    if (not re.fullmatch(r"swebench/sweb\.eval\.x86_64\.[a-z0-9_.-]+", t["image"])
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", t["image_digest"])
            or not re.fullmatch(r"[0-9a-f]{40}", t["base_commit"])
            or study and t.get("role") == "smoke"):
        raise ValueError("Invalid study task or image")
    result = {key:t[key] for key in ("instance_id","repo","base_commit","problem_statement","image","image_digest","role")}
    if evaluation_metadata:
        lock = HISTORICAL_BUILD_LOCKS.get(instance)
        if formal:
            lock = t["wheel_lock"]
            if lock is not None and lock not in FORMAL_BUILD_LOCKS:
                raise ValueError("Unsupported formal evaluation build lock")
        if name=="decision-tasks.json":
            build = manifest["selection"]["public_build_metadata"][instance]
            lock = build["wheel_lock"]
            if not ((lock is None and build["pyproject"] is False and build.get("setup_py") is True)
                    or (build["pyproject"] is True and lock in HISTORICAL_BUILD_LOCKS.values())):
                raise ValueError("Unregistered or unsupported scoring build lock")
        result["wheel_lock"] = lock
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("instance")
    parser.add_argument("--study", action="store_true")
    parser.add_argument("--formal", action="store_true")
    parser.add_argument("--image", action="store_true")
    parser.add_argument("--evaluation-metadata", action="store_true")
    args = parser.parse_args()
    task = lookup(args.instance, study=args.study, formal=args.formal, evaluation_metadata=args.evaluation_metadata)
    print(task["image"] + "@" + task["image_digest"] if args.image else json.dumps(task))
