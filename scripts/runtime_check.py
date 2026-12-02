"""Dispatch, watch, or archive the private no-secret runtime fault-injection workflow."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from harness.checkpoint import _atomic, _locked
from scripts.repository import ARCHIVE_NAMES, REPO, archive_identity_matches, original_repository

WORKFLOW = ".github/workflows/runtime-check.yml"
GRADE_WORKFLOW = ".github/workflows/baseline.yml"
NAMES = {"runtime-evidence", "official-evidence", "candidate-prediction"}


def api(path, **kwargs):
    # GETs are idempotent. A broken transfer must start with an empty output file.
    sink = kwargs.get("stdout")
    for attempt in range(3):
        try:
            return subprocess.run(["gh", "api", f"repos/{REPO}/{path}"], check=True,
                                  timeout=90, stdin=subprocess.DEVNULL, stderr=subprocess.PIPE, **kwargs)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            error = (exc.stderr or b"").lower()
            temporary = isinstance(exc, subprocess.TimeoutExpired) or any(
                term in error for term in (b"timeout", b"connection", b"eof", b"tls handshake",
                                           b"http 502", b"http 503", b"http 504"))
            if attempt >= 2 or not temporary:
                raise
            if hasattr(sink, "seek"):
                sink.seek(0)
                sink.truncate()
            time.sleep(2 ** (attempt + 1))


def lookup(run_id, workflow=WORKFLOW):
    run = json.loads(api(f"actions/runs/{run_id}", stdout=subprocess.PIPE).stdout)
    if (str(run["id"]) != run_id or not all(original_repository(run[k]) for k in ("repository","head_repository"))
            or run["path"] != workflow
            or run["actor"]["login"].lower() != REPO.split("/")[0].lower()
            or run["event"] != "workflow_dispatch" or run["head_branch"] != "main" or run["run_attempt"] != 1):
        raise ValueError("Expected an owner-dispatched first attempt on the original repository main")
    return run


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def grade_comparison(folder, source_id, conclusion):
    source = folder.parent / str(source_id)
    ledger = json.loads((source / "collection.json").read_bytes())
    identity = ledger["identity"]
    if (not ledger["complete"] or identity["repo"] not in ARCHIVE_NAMES or identity["workflow"] != WORKFLOW
            or identity["run_id"] != source_id or identity["attempt"] != 1):
        raise ValueError("Source must be the archived private candidate-producing runtime check")
    filename = "candidate-prediction.zip"
    if digest(source / filename) != ledger["sha256"][filename]:
        raise ValueError("Candidate archive digest changed")
    with zipfile.ZipFile(source / filename) as z:
        prediction = json.loads(z.read("prediction.jsonl"))
    if prediction["model_name_or_path"] != "runtime-candidate" or not prediction["model_patch"]:
        raise ValueError("Expected an explicit nonempty runtime candidate")
    candidate = prediction["model_patch"].encode("utf-8")
    out = {"source_run": source_id, "instance_id": prediction["instance_id"], "bytes": len(candidate),
           "candidate_sha256": hashlib.sha256(candidate).hexdigest(), "source_selection": "unavailable",
           "applied_patch_comparison": "unavailable"}
    with zipfile.ZipFile(folder / "job-logs.zip") as logs:
        steps = [n for n in logs.namelist() if re.fullmatch(r"evaluation/\d+_Run actions_download-artifact@[0-9a-f]{40}\.txt", n)]
        if len(steps) > 1:
            raise ValueError("Ambiguous grading download step")
        if steps:
            trace = logs.read(steps[0]).decode("utf-8-sig", errors="replace")
            args = dict(re.findall(r"(?m)^\S+Z\s+(name|run-id): ([^\r\n]+)\r?$", trace))
            if args.get("name") != "candidate-prediction" or args.get("run-id") != str(source_id):
                raise ValueError("Grading job selected a different input")
            out["source_selection"] = "verified from download-action inputs"
    archive = folder / "evaluation.zip"
    if archive.is_file():
        with zipfile.ZipFile(archive) as z:
            matches = [n for n in z.namelist() if n.endswith("/patch.diff")]
            target = f"logs/run_evaluation/prediction-{folder.name}-1/runtime-candidate/{prediction['instance_id']}/patch.diff"
            if matches and matches != [target]:
                raise ValueError("Unexpected candidate or instance in grading archive")
            if matches:
                applied = z.read(target)
                out["applied_sha256"] = hashlib.sha256(applied).hexdigest()
                if applied != candidate:
                    raise ValueError("Applied patch differs from archived candidate")
                out["applied_patch_comparison"] = "identical"
    if conclusion == "success" and ("unavailable" in (out["source_selection"], out["applied_patch_comparison"])):
        raise ValueError("Successful candidate scoring lacks provenance or applied diff")
    return out


def collect(run, root=ROOT / "artifacts", *, source_id=None, study=False):
    rid = run["id"]
    if run["status"] != "completed":
        raise ValueError("Wait for the run to complete, including failed jobs")
    base = f"actions/runs/{rid}"
    folder = root / str(rid)
    folder.mkdir(parents=True, exist_ok=True)
    manifest = folder / "collection.json"
    workflow = GRADE_WORKFLOW if source_id is not None else WORKFLOW
    if study:
        workflow = {"candidate":".github/workflows/context-candidate.yml","requests-regrade":".github/workflows/context-rescore.yml",
                    "adaptive":".github/workflows/adaptive-study.yml","decision":".github/workflows/decision-study.yml",
                    "benchmark":".github/workflows/benchmark.yml",
                    "terminal":".github/workflows/terminal-candidates.yml"}.get(study, ".github/workflows/context-study.yml")
        if source_id is not None or run["path"] != workflow:
            raise ValueError("Unexpected study archive source")
    identity = {"repo": REPO, "run_id": rid, "workflow": workflow, "head_sha": run["head_sha"], "attempt": 1}
    if source_id is not None:
        identity["source_run"] = source_id
    def save():
        _atomic(manifest, (json.dumps(state, indent=2) + "\n").encode())

    with _locked(manifest):
        if manifest.exists():
            state = json.loads(manifest.read_bytes())
            if not archive_identity_matches(state["identity"], identity) or state["complete"]:
                raise FileExistsError("Archive belongs to a different run or is already complete")
        else:
            if any(p.name != "collection.json.lock" for p in folder.iterdir()):
                raise FileExistsError("Refusing an existing unowned archive directory")
            state = {"identity": identity, "complete": False, "sha256": {}}
            save()
        checksums = state["sha256"]
        unknown = {p.name for p in folder.iterdir()} - set(checksums) - {"collection.json", "collection.json.lock"}
        if unknown:
            raise ValueError("Unrecognized files in the partial run archive")

        def download(name, path, *, data=None, expected=None):
            target = folder / name
            if target.exists():
                actual = digest(target)
                if actual != checksums.get(name) or expected and actual != expected:
                    raise ValueError(f"Existing evidence mismatch: {name}")
                return
            # Put transient downloads outside the evidence directory; never publish partial bytes.
            with tempfile.TemporaryDirectory(dir=root, prefix=".runtime-download-") as temporary:
                tmp = Path(temporary) / name
                if data is None:
                    with tmp.open("xb") as stream:
                        api(path, stdout=stream)
                else:
                    tmp.write_bytes(data)
                if name.endswith(".zip"):
                    with zipfile.ZipFile(tmp) as source:
                        if source.testzip() is not None:
                            raise ValueError(f"Invalid artifact ZIP: {name}")
                else:
                    json.loads(tmp.read_bytes())
                actual = digest(tmp)
                if expected and actual != expected:
                    raise ValueError(f"GitHub artifact digest mismatch: {name}")
                checksums[name] = actual
                save()
                os.link(tmp, target)  # Create-only; interrupted downloads can be retried.

        download("github-run.json", None, data=json.dumps(run, indent=2).encode())
        download("github-jobs.json", base + "/attempts/1/jobs?per_page=100")
        if source_id is not None:
            jobs = json.loads((folder / "github-jobs.json").read_bytes())
            states = {j["name"]: j["conclusion"] for j in jobs["jobs"]}
            if (jobs["total_count"] != 2 or set(states) != {"inference", "evaluation"}
                    or states["inference"] != "skipped" or states["evaluation"] in (None, "skipped")):
                raise ValueError("Expected skipped inference and one independent grading job")
        download("github-artifacts.json", base + "/artifacts?per_page=100")
        listing = json.loads((folder / "github-artifacts.json").read_bytes())
        artifacts = listing["artifacts"]
        names = {a["name"] for a in artifacts}
        allowed = {"evaluation"} if source_id is not None else NAMES
        if study:
            allowed = {"candidate":{"candidate-prediction", "evaluation"}, "requests-regrade":{"evaluation"},
                       "terminal":{"evaluation"}}.get(
                study, {"inference-evidence", "prediction", "evaluation"})
        skipped_by_gate = False
        if study in ("adaptive","decision","benchmark") and not names:
            jobs = json.loads((folder / "github-jobs.json").read_bytes())["jobs"]
            expected = ({"study"},) if study in ("decision","benchmark") else ({"inference","evaluation"},{"study"},{"study / study"})
            skipped_by_gate = ({j["name"] for j in jobs} in expected
                               and all(j["conclusion"] == "skipped" and not j["runner_id"] for j in jobs))
        if (len(artifacts) != listing["total_count"] or len(names) != len(artifacts) or not names <= allowed
                or run["conclusion"] == "success" and names != allowed and not skipped_by_gate):
            raise ValueError("Unexpected or incomplete artifact inventory")
        if not skipped_by_gate:
            download("job-logs.zip", base + "/attempts/1/logs")
        for entry in artifacts:
            provenance = entry.get("workflow_run")
            if provenance and (provenance["id"] != rid or provenance["head_sha"] != run["head_sha"]):
                raise ValueError("Artifact provenance mismatch")
            expected = entry.get("digest")
            if expected and not re.fullmatch("sha256:[0-9a-f]{64}", expected):
                raise ValueError("Unexpected artifact digest format")
            sealed = study in ("decision","terminal","benchmark") or (study=="adaptive" and run["head_sha"] not in {
                "12d3de2cae89be7a07e1b18a824f8fac30482ea1","53448de6044a74978b1b69f548131125de588d0a",
                "53aa8e6947e39ff2ac06fd87d2691929b747074c"})
            wire = ("sealed-" if sealed else "") + entry["name"] + ".zip"
            if sealed and not expected:
                raise ValueError("Sealed evidence missing remote artifact digest")
            download(wire, f"actions/artifacts/{int(entry['id'])}/zip",
                     expected=expected.split(":")[1] if expected else None)
            if sealed:
                from scripts.study_archive import local_archive
                clear = local_archive(folder/wire,entry["name"])
                download(entry["name"]+".zip",None,data=clear,expected=hashlib.sha256(clear).hexdigest())
        if source_id is not None:
            result = grade_comparison(folder, source_id, run["conclusion"])
            download("grade-comparison.json", None, data=json.dumps(result, indent=2).encode())
        state["complete"] = True
        save()
    print(folder)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    commands = p.add_subparsers(dest="command", required=True)
    commands.add_parser("dispatch", help="Start one new no-secret integration run on private main")
    for command in ("watch", "collect"):
        commands.add_parser(command).add_argument("run_id", type=int)
    grade = commands.add_parser("collect-grade", help="Archive independent grading of an existing fixture candidate")
    grade.add_argument("run_id", type=int)
    grade.add_argument("source_run_id", type=int)
    args = p.parse_args()
    if args.command == "dispatch":
        metadata = json.loads(subprocess.check_output(["gh", "repo", "view", REPO, "--json", "isPrivate,defaultBranchRef"]))
        if not metadata["isPrivate"] or metadata["defaultBranchRef"]["name"] != "main":
            raise ValueError("Private main unavailable")
        ref = json.loads(api("git/ref/heads/main", stdout=subprocess.PIPE).stdout)
        local_sha = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
        spec = subprocess.check_output(["git", "-C", str(ROOT), "show", f"HEAD:{WORKFLOW}"]).lower()
        if (ref["object"]["sha"] != local_sha or b"secrets" in spec or b"--runtime --fixture" not in spec):
            raise ValueError("Dispatch requires synchronized, reviewed main and the no-secret fixture workflow")
        subprocess.run(["gh", "workflow", "run", Path(WORKFLOW).name, "--repo", REPO, "--ref", "main"], check=True)
        return
    if args.command == "collect-grade":
        collect(lookup(str(args.run_id), GRADE_WORKFLOW), source_id=args.source_run_id)
        return
    run = lookup(str(args.run_id))
    if args.command == "watch":
        subprocess.run(["gh", "run", "watch", str(args.run_id), "--repo", REPO, "--interval", "30", "--exit-status"],
                       check=True)
    else:
        collect(run)


if __name__ == "__main__":
    main()
