"""Resolve one public issue and digest from the frozen research manifests."""
import argparse
import json
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
REVISION = "b0dde1093fe417d83b7184254edf8199c1f0dff5"


def lookup(instance, *, study=False):
    paths = [ROOT / "experiments/tasks.json"]
    if study:
        for name in ("context-tasks.json", "adaptive-tasks.json"):
            additional = ROOT / "experiments" / name
            if additional.is_file():
                paths.append(additional)
    matches = []
    for path in paths:
        manifest = json.loads(path.read_bytes())
        if manifest["revision"] != REVISION or manifest["split"] != "test":
            raise ValueError("Unexpected benchmark revision or split")
        matches.extend(t for t in manifest["tasks"] if t["instance_id"] == instance)
    if len(matches) != 1 or instance == "sympy__sympy-20590":
        raise ValueError("Unknown or duplicated task")
    t = matches[0]
    if (not re.fullmatch(r"swebench/sweb\.eval\.x86_64\.[a-z0-9_.-]+", t["image"])
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", t["image_digest"])
            or not re.fullmatch(r"[0-9a-f]{40}", t["base_commit"])
            or study and t.get("role") == "smoke"):
        raise ValueError("Invalid study task or image")
    return {key: t[key] for key in ("instance_id", "repo", "base_commit", "problem_statement",
                                     "image", "image_digest", "role")}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("instance")
    parser.add_argument("--study", action="store_true")
    parser.add_argument("--image", action="store_true")
    args = parser.parse_args()
    task = lookup(args.instance, study=args.study)
    print(task["image"] + "@" + task["image_digest"] if args.image else json.dumps(task))
