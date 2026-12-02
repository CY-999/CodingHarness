"""Drive a private, single-concurrency context study and reconcile each run before dispatching another."""
import argparse
from collections import Counter
from datetime import datetime
from decimal import Decimal
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import time
from zipfile import ZipFile

from harness.checkpoint import _atomic, _locked
from scripts.repository import archive_identity_matches
from scripts.runtime_check import ROOT, REPO, api, collect, lookup

WORKFLOW = ".github/workflows/context-study.yml"
CANDIDATE_WORKFLOW = ".github/workflows/context-candidate.yml"
STORE = ROOT / "artifacts/context-study"
LEDGER = STORE / "ledger.json"
TASK_BUDGET = Decimal("0.99")
API_CAP = Decimal("8")
RUNNER_CAP = 300
# Two standard jobs capped at 11 and 8 minutes, plus one rounding/setup minute per job.
JOB_LIMITS = {"inference": 11, "evaluation": 8}
CANDIDATE_JOBS = {"export": 2, "evaluation": 8}
RESCORE_WORKFLOW = ".github/workflows/context-rescore.yml"
REQUESTS_CASE = "psf__requests-3362"
SCORE_ONLY = {"candidate": (CANDIDATE_WORKFLOW, CANDIDATE_JOBS),
              "requests-regrade": (RESCORE_WORKFLOW, {"evaluation": 8})}
MAX_MINUTES = sum(JOB_LIMITS.values()) + len(JOB_LIMITS)


def read(path):
    return json.loads(path.read_bytes())


def save(path, value):
    _atomic(path, (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode())


def ticket(instance, policy):
    return "ctx-" + hashlib.sha256(f"{instance}/{policy}".encode()).hexdigest()[:12]


def title(instance, policy):
    return f"context/{ticket(instance, policy)}/{policy}/{instance}"


def tasks(wave):
    previous = [t["instance_id"] for t in read(ROOT / "experiments/tasks.json")["tasks"]
                if t["role"] == "development"]
    if wave == "runtime":
        return [(i, "full") for i in previous]
    if wave == "candidate":
        return [(previous[0], "runtime-candidate")]
    dev = [t["instance_id"] for t in read(ROOT / "experiments/context-tasks.json")["tasks"]]
    if not 10 <= len(dev) <= 15 or len(set(dev)) != len(dev) or set(dev).intersection(previous):
        raise ValueError("Invalid preregistered development manifest")
    if wave == "paired":
        return [(i, policy) for n, i in enumerate(dev)
                for policy in (("full", "mask") if n % 2 == 0 else ("mask", "full"))]
    if wave == "requests-regrade":
        if REQUESTS_CASE not in dev:
            raise ValueError("Rescore instance is outside the paired manifest")
        return [(REQUESTS_CASE, arm+"-regrade") for arm in ("full", "mask")]
    if wave in ("summary", "summary-length"):
        policy = "summary" if wave == "summary" else "summary-2048"
        return [(i, policy) for i in dev[:2]]
    if wave == "summary-check":
        return [(previous[0], "summary")]
    raise ValueError("Unknown wave")


def available(rows):
    spent = sum((Decimal(r["held_cny"]) for r in rows), Decimal(0))
    minutes = sum(r["held_minutes"] for r in rows)
    return API_CAP - spent, RUNNER_CAP - minutes


def require_truncated_summaries(rows, root):
    """Gate the post-hoc output-length check on the original two settled, rejected handoffs."""
    sources = [r for r in rows if r["wave"] == "summary"]
    expected = set(tasks("summary"))
    if len(sources) != len(expected) or {(r["instance"],r["policy"]) for r in sources} != expected:
        raise RuntimeError("Both original summary runs are required")
    for r in sources:
        if r["state"] != "finished" or r.get("uncertain") is not False or r.get("summary_calls") != 1:
            raise RuntimeError("Original summary runs must be finished and reconciled")
        folder = root / str(r["run"])
        archive = folder / "inference-evidence.zip"
        meta = read(folder / "collection.json")
        with archive.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if (not meta["complete"] or not archive_identity_matches(meta["identity"], dict(repo=REPO, run_id=r["run"],
                workflow=WORKFLOW, head_sha=r["sha"], attempt=1)) or meta["sha256"].get(archive.name) != digest):
            raise ValueError("Original summary archive provenance mismatch")
        with ZipFile(archive) as z:
            status = json.loads(z.read("status.json"))
            aux = [e for line in z.read("model_calls.jsonl").splitlines() if (e := json.loads(line)).get("purpose") == "summary"]
            accepted = ("context.jsonl" in z.namelist() and any(json.loads(line)["event"] == "summary"
                        for line in z.read("context.jsonl").splitlines()))
        if [e["event"] for e in aux] != ["reserved","settled"]:
            raise RuntimeError("Expected one settled original summary call")
        request, response = aux
        if (accepted or status["instance_id"] != r["instance"] or status["study_policy"] != "summary"
                or status.get("exit_status") != "ValueError" or status.get("error") != "Invalid or incomplete summary response"
                or request["call"] != response["call"] or response["call"] != status["model_calls"]
                or request["max_tokens"] != 768 or response["usage"]["completion_tokens"] != 768
                or response.get("finish_reason") != "length"):
            raise RuntimeError("Original summary lacks a verified length cutoff with no accepted handoff")


def reserve(rows, instance, policy, wave, sha):
    if any(r["state"] != "finished" or r.get("uncertain") for r in rows):
        raise RuntimeError("Pending dispatch or uncertain model charge")
    if any(r["ticket"] == ticket(instance, policy) for r in rows):
        raise ValueError("Duplicate task and policy")
    cash, minutes = available(rows)
    # Do not start a new pair if the second arm cannot be guaranteed even
    # when the first consumes its full allocation.
    required = 2 if wave in ("paired","requests-regrade") and not any(
        r["wave"] == wave and r["instance"] == instance for r in rows) else 1
    if wave == "summary-length":
        cells = set(tasks(wave))
        if (instance, policy) not in cells:
            raise ValueError("Unregistered summary length check")
        completed = {(r["instance"],r["policy"]) for r in rows if r["wave"] == wave}
        required = len(cells - completed)
    per_task = Decimal(0) if wave in SCORE_ONLY else TASK_BUDGET
    limits = SCORE_ONLY.get(wave, (WORKFLOW, JOB_LIMITS))[1]
    maximum = sum(limits.values()) + len(limits)
    if cash < required * per_task or minutes < required * maximum:
        raise RuntimeError(f"Insufficient remaining reservation: {cash} CNY and {minutes} minutes")
    row = dict(ticket=ticket(instance, policy), instance=instance, policy=policy, wave=wave, sha=sha,
               state="dispatch_intent", held_cny=str(per_task), held_minutes=maximum)
    rows.append(row)
    return row


def git_api(path):
    return json.loads(api(path, stdout=subprocess.PIPE).stdout)


def review(wave):
    meta = json.loads(subprocess.check_output(["gh", "api", "repos/" + REPO]))
    if not meta["private"] or meta["default_branch"] != "main":
        raise RuntimeError("Study requires private main")
    if wave not in SCORE_ONLY:
        names = git_api("actions/secrets?per_page=100")["secrets"]
        if "DEEPSEEK_API_KEY" not in {s["name"] for s in names}:
            raise RuntimeError("Model secret is unavailable")
    sha = git_api("git/ref/heads/main")["object"]["sha"]
    local = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
    if local != sha:
        raise RuntimeError("Synchronize reviewed main before dispatch")
    # Enforce the resource assumptions behind the stage-level reservations.
    import yaml
    workflow, limits = SCORE_ONLY.get(wave, (WORKFLOW, JOB_LIMITS))
    spec = subprocess.check_output(["git", "-C", str(ROOT), "show", "HEAD:"+workflow])
    if wave in SCORE_ONLY and (b"secrets." in spec.lower() or b"scripts/infer.py" in spec):
        raise ValueError("Independent scoring must not access the model")
    work = yaml.safe_load(spec)
    if (set(work["jobs"]) != set(limits)
            or any(job["runs-on"] != "ubuntu-24.04" or type(job["timeout-minutes"]) is not int
                   or not 0 < job["timeout-minutes"] <= limits[k]
                   or job.get("strategy") for k,job in work["jobs"].items())):
        raise ValueError("Runner reservation does not cover this workflow")
    return sha


def find_run(row):
    workflow, label = run_identity(row)
    listing = git_api(f"actions/workflows/{Path(workflow).name}/runs?branch=main&event=workflow_dispatch&per_page=100")
    found = [r for r in listing["workflow_runs"] if r["display_title"] == label]
    if len(found) > 1:
        raise RuntimeError("The same study cell has multiple dispatches")
    return found[0]["id"] if found else None


def run_identity(row):
    if row["wave"] == "requests-regrade":
        return RESCORE_WORKFLOW, f"rescore/{row['source_run']}"
    if row["wave"] == "candidate":
        return CANDIDATE_WORKFLOW, f"candidate/{row['source_run']}"
    return WORKFLOW, title(row["instance"],row["policy"])


def rescore_source(row, source, root):
    if (row["instance"] != REQUESTS_CASE or source["instance"] != REQUESTS_CASE
            or source["wave"] != "paired" or source["state"] != "finished"
            or source["policy"] not in ("full","mask") or source["policy"]+"-regrade" != row["policy"]):
        raise ValueError("Expected the original preregistered Requests prediction for this arm")
    folder = root / str(source["run"])
    path = folder / "prediction.zip"
    meta = read(folder/"collection.json")
    if (not meta["complete"] or not archive_identity_matches(meta["identity"],dict(repo=REPO,run_id=source["run"],
            workflow=WORKFLOW,head_sha=source["sha"],attempt=1)) or hashlib.sha256(path.read_bytes()).hexdigest() != meta["sha256"][path.name]):
        raise ValueError("Source archive provenance mismatch")
    pred = json.loads(zip_text(path,"prediction.jsonl"))
    if (set(pred) != {"instance_id","model_name_or_path","model_patch"} or pred["instance_id"] != REQUESTS_CASE
            or pred["model_name_or_path"] != "deepseek-flash" or not pred["model_patch"]):
        raise ValueError("Invalid original model prediction")
    return dict(source_run=source["run"],source_policy=source["policy"],
                source_prediction_sha256=hashlib.sha256(pred["model_patch"].encode()).hexdigest())


def verify_rescore(folder, row, result):
    """Validate cross-run artifact selection and grader-side bytes separately."""
    step_inputs = None
    with ZipFile(folder/"job-logs.zip") as z:
        steps = [n for n in z.namelist() if re.fullmatch(r"evaluation/\d+_Run actions_download-artifact@[0-9a-f]{40}\.txt", n)]
        if len(steps)>1:
            raise ValueError("Ambiguous prediction download")
        if steps:
            trace = z.read(steps[0]).decode("utf-8-sig",errors="replace")
            step_inputs = dict(re.findall(r"(?m)^\S+Z\s+(name|run-id): ([^\r\n]+)\r?$", trace))
            if step_inputs != {"name":"prediction","run-id":str(row["source_run"])}:
                raise ValueError("Unexpected cross-run prediction selection")
    name = f"logs/run_evaluation/prediction-{result['run']}-1/deepseek-flash/{row['instance']}/patch.diff"
    graded = zip_text(folder/"evaluation.zip",name)
    if graded is not None and hashlib.sha256(graded.encode()).hexdigest() != row["source_prediction_sha256"]:
        raise ValueError("Official scoring did not apply the registered original prediction")
    result["applied_prediction_verified"] = graded is not None and step_inputs is not None
    if result["status"] in ("resolved","unresolved") and not result["applied_prediction_verified"]:
        raise ValueError("Graded prediction lacks original-byte or cross-run provenance")


def duration(a, b):
    return max(0, int((datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds()))


def budget_minutes(jobs, limits=JOB_LIMITS):
    if len({j["name"] for j in jobs}) != len(jobs) or any(j["name"] not in limits for j in jobs):
        raise ValueError("Unexpected jobs in study run")
    seconds = [duration(j["started_at"], j["completed_at"]) for j in jobs
               if j["conclusion"] != "skipped" and j["runner_id"]]
    billed = sum(max(1, math.ceil(s / 60)) for s in seconds)
    return sum(seconds), billed, billed + len(seconds)


def zip_text(path, name):
    if not path.exists():
        return None
    with ZipFile(path) as z:
        if name not in z.namelist():
            return None
        return z.read(name).decode("utf-8")


def diagnostics(folder, instance):
    inference = folder / "inference-evidence.zip"
    tools = [json.loads(line) for line in (zip_text(inference, "tools.jsonl") or "").splitlines()]
    state = json.loads(zip_text(inference, "checkpoint.json") or "{}").get("state", {})
    exit_record = state.get("termination") or {}
    candidate = state.get("candidate") or {}
    tests = Counter()
    masked = 0
    for action in tools:
        tests[(action.get("test") or {}).get("state", "unknown")] += 1
        codes = (action.get("pipeline") or {}).get("returncodes") or []
        if action.get("returncode") == 0 and any(code != 0 for code in codes):
            masked += 1
    flags, test_counts = [], {}
    evaluation = folder / "evaluation.zip"
    if evaluation.is_file():
        with ZipFile(evaluation) as archive:
            reports = [n for n in archive.namelist() if n.endswith(f"/{instance}/report.json")]
            if len(reports) > 1:
                raise ValueError("More than one official instance report")
            if reports:
                record = json.loads(archive.read(reports[0]))[instance]
                for name, statuses in record.get("tests_status", {}).items():
                    test_counts[name] = {key:len(values) for key,values in statuses.items()}
            outcome = json.loads(zip_text(evaluation, "evidence/outcome.json") or "{}")
            summary_path = outcome.get("official_report")
            if summary_path and summary_path in archive.namelist():
                official = json.loads(archive.read(summary_path))
                flags = [key for key in ("infra_failure_ids", "ambiguous_failure_ids") if instance in official.get(key,[])]
    return {"candidate_bytes":len(candidate["patch"].encode()) if "patch" in candidate else None,
            "candidate_capture":exit_record.get("capture"), "candidate_pending_action":state.get("pending_action"),
            "action_status_counts":dict(Counter(t.get("status","unknown") for t in tools)),
            "local_test_states":dict(tests), "masked_pipeline_failures":masked,
            "visible_feedback_actions":sum(bool(t.get("visible_feedback")) for t in tools),
            "official_test_counts":test_counts, "official_flags":flags}


def analyze(folder, row, *, job_limits=None, model_job="inference"):
    jobs = read(folder/"github-jobs.json")["jobs"]
    run = read(folder/"github-run.json")
    audit = row.get("wave") == "candidate"
    elapsed, minutes, held_min = budget_minutes(jobs, job_limits or SCORE_ONLY.get(row.get("wave"),(WORKFLOW,JOB_LIMITS))[1])
    inf = folder/"inference-evidence.zip"
    status = json.loads(zip_text(inf, "status.json") or "{}")
    pred = json.loads(zip_text(folder/("candidate-prediction.zip" if audit else "prediction.zip"), "prediction.jsonl") or "{}")
    outcome = json.loads(zip_text(folder/"evaluation.zip", "evidence/outcome.json") or "{}")
    if any(data and data.get("instance_id") != row["instance"] for data in (status,pred,outcome)):
        raise ValueError("Task identity differs in run evidence")
    logs = [json.loads(line) for line in (zip_text(inf, "model_calls.jsonl") or "").splitlines()]
    reservations = {e["call"]:e for e in logs if e["event"] == "reserved"}
    settled = [e for e in logs if e["event"] == "settled"]
    unpaired = set(reservations) - {e["call"] for e in settled}
    step = next((s for j in jobs if j["name"] == model_job for s in j.get("steps", [])
                 if s["name"] == "Run context agent"), {})
    no_model_step = step.get("conclusion") == "skipped" or row.get("wave") in SCORE_ONLY
    if row.get("wave") in SCORE_ONLY and (logs or status):
        raise ValueError("Unexpected model evidence in scoring-only audit")
    if len(reservations) != len([e for e in logs if e["event"] == "reserved"]):
        raise ValueError("Duplicate reservation")
    if len({e["call"] for e in settled}) != len(settled) or any(e["call"] not in reservations for e in settled):
        raise ValueError("Ambiguous settlement")
    cap = sum((Decimal(e["cost_upper_cny"]) for e in settled), Decimal(0))
    reconciled = (not unpaired and status.get("model_calls") == len(reservations)
                  and cap == Decimal(status.get("cost_upper_cny", "-1")))
    uncertain = not (reconciled or (no_model_step and not logs))
    retained = max(TASK_BUDGET, Decimal(status.get("cost_upper_cny", "0")), cap) if uncertain else cap
    if any(e["event"] == "reserve_breach" for e in logs):
        retained = max(retained, *(Decimal(e["retained_cny"]) for e in logs if e["event"] == "reserve_breach"))
    tariff_known = all(e["cost_estimate_cny"] is not None for e in settled)
    cost = sum((Decimal(e["cost_estimate_cny"]) for e in settled if e["cost_estimate_cny"] is not None), Decimal(0))
    def usages(events):
        keys = ("prompt_tokens","completion_tokens","prompt_cache_hit_tokens","prompt_cache_miss_tokens")
        return {k:sum(e["usage"][k] for e in events) for k in keys}
    auxiliary = [e for e in settled if reservations[e["call"]].get("purpose") == "summary"]
    stats = usages(settled)
    sampled = status.get("exit_status")
    result = dict(run=run["id"], head_sha=run["head_sha"], conclusion=run["conclusion"],
                status=outcome.get("official_status","unscored"), failure_reason=outcome.get("failure_reason"),
                termination=sampled, empty_patch=(not pred["model_patch"]) if pred else None,
                model_calls=len(reservations) if logs or reconciled or no_model_step else None,
                settled_calls=len(settled), summary_calls=len(auxiliary), summary_usage=usages(auxiliary),
                summary_peak_cny=str(sum((Decimal(e["cost_upper_cny"]) for e in auxiliary),Decimal(0))),
                summary_latency_s=round(sum(e["latency_seconds"] for e in auxiliary),3),
                tool_calls=status.get("tool_calls"), usage=stats, peak_prompt=max(
                    (e["usage"]["prompt_tokens"] for e in settled), default=None),
                cache_hit_rate=(stats["prompt_cache_hit_tokens"]/stats["prompt_tokens"] if stats["prompt_tokens"] else None),
                estimated_cny=str(cost) if not uncertain and tariff_known else None,
                held_cny=str(retained), uncertain=uncertain, runner_seconds=elapsed, rounded_job_minutes=minutes,
                held_minutes=held_min, workflow_seconds=duration(run["created_at"],run["updated_at"]))
    if audit and pred:
        patch = pred["model_patch"].encode()
        if pred["model_name_or_path"] != "runtime-candidate" or hashlib.sha256(patch).hexdigest() != row["source_candidate_sha256"]:
            raise ValueError("Exported candidate differs from the source checkpoint")
        target = f"logs/run_evaluation/prediction-{run['id']}-1/runtime-candidate/{row['instance']}/patch.diff"
        graded = zip_text(folder/"evaluation.zip",target)
        if graded is None and result["status"] in {"resolved","unresolved"}:
            raise ValueError("Successful official candidate grading has no applied patch")
        if graded is not None and graded.encode() != patch:
            raise ValueError("Official grading used different patch bytes")
        result["applied_candidate_verified"] = graded is not None
    if row.get("wave") == "requests-regrade":
        verify_rescore(folder,row,result)
    return result


def finish(row):
    workflow, label = run_identity(row)
    run = lookup(str(row["run"]), workflow)
    if run["head_sha"] != row["sha"]:
        raise RuntimeError("Run identity changed")
    if run["status"] != "completed":
        return False
    if run["display_title"] != label:
        raise RuntimeError("Completed run title differs from reservation")
    folder = STORE / str(row["run"])
    if not (folder/"collection.json").is_file() or not read(folder/"collection.json")["complete"]:
        collect(run, root=STORE, study=row["wave"] if row["wave"] in SCORE_ONLY else True)
    stats = analyze(folder,row)
    row.update(**stats,state="finished")
    return True


def drive(wave, limit=None):
    STORE.mkdir(parents=True,exist_ok=True)
    with _locked(LEDGER):
        rows = read(LEDGER) if LEDGER.exists() else []
        sha = review(wave)
        group = tasks(wave)
        completed = {(r["instance"],r["policy"]) for r in rows if r["state"] == "finished"}
        if wave == "paired" and not set(tasks("runtime")) <= completed:
            raise RuntimeError("Complete the four runtime checks first")
        if wave in ("requests-regrade","summary","summary-check","summary-length") and not set(tasks("paired")) <= completed:
            raise RuntimeError("Complete paired study first")
        if wave == "summary-length":
            require_truncated_summaries(rows, STORE)
        if wave == "requests-regrade" and any(r["wave"]=="summary" for r in rows):
            raise RuntimeError("Run the environment-only matched regrade before the summary wave")
        if wave == "summary-check" and (not set(tasks("summary")) <= completed or
                                       any(r.get("summary_calls",0) for r in rows if r["wave"] == "summary")):
            raise RuntimeError("Supplement is only for two completed summary arms without a summary call")
        if wave == "candidate" and not (set(tasks("paired")) | set(tasks("summary"))) <= completed:
            raise RuntimeError("Run the separate candidate audit after paired and summary arms")
        count = 0
        for instance, policy in group:
            row = next((r for r in rows if (r["instance"],r["policy"]) == (instance,policy)),None)
            if row and row["state"] == "finished":
                continue
            if limit is not None and count >= limit:
                break
            if not row:
                if any(r["wave"] == wave and r["sha"] != sha for r in rows):
                    raise RuntimeError("Study wave revision changed")
                row = reserve(rows,instance,policy,wave,sha)
                if wave == "requests-regrade":
                    source = next(r for r in rows if r["instance"]==instance and r["wave"]=="paired"
                                  and r["policy"]==policy.removesuffix("-regrade"))
                    row.update(rescore_source(row,source,STORE))
                if wave == "candidate":
                    source = next(r for r in rows if r["instance"]==instance and r["wave"]=="runtime" and r["state"]=="finished")
                    folder = STORE / str(source["run"])
                    archive = folder/"inference-evidence.zip"
                    meta = read(folder/"collection.json")
                    with archive.open("rb") as stream:
                        digest = hashlib.file_digest(stream,"sha256").hexdigest()
                    if (not source["empty_patch"] or not meta["complete"] or meta["identity"]["workflow"]!=WORKFLOW
                            or meta["identity"]["run_id"]!=source["run"] or digest!=meta["sha256"][archive.name]):
                        raise ValueError("Invalid source inference archive for candidate audit")
                    state = json.loads(zip_text(archive,"checkpoint.json"))["state"]
                    entry = state.get("candidate") or {}
                    if (state.get("pending_action") or state.get("termination",{}).get("capture")!="current" or
                            not entry.get("patch") or hashlib.sha256(entry["patch"].encode()).hexdigest()!=entry.get("sha256")):
                        raise ValueError("Source has no exportable terminal candidate")
                    row.update(source_run=source["run"],source_candidate_sha256=entry["sha256"])
                if find_run(row):
                    raise RuntimeError("A run exists without its local reservation")
                save(LEDGER,rows)  # Uncertain dispatch outcomes may only be discovered, never resent.
                workflow, _ = run_identity(row)
                args = (["-f",f"source_run={row['source_run']}"] if wave=="candidate" else
                        ["-f",f"instance={instance}","-f",f"policy={policy}",
                         "-f",f"budget={TASK_BUDGET}","-f",f"ticket={row['ticket']}"])
                if wave=="requests-regrade":
                    args = ["-f",f"source_run={row['source_run']}","-f",f"instance={instance}"]
                proc = subprocess.run(["gh","workflow","run",Path(workflow).name,"-R",REPO,"--ref","main",*args],
                                      capture_output=True,text=True,timeout=90)
                match = re.search(r"/actions/runs/(\d+)\b",proc.stdout)
                if match and proc.returncode == 0:
                    row["run"] = int(match[1])
                    save(LEDGER,rows)
            if not row.get("run"):
                for _ in range(6):
                    rid = find_run(row)
                    if rid:
                        row["run"] = rid
                        save(LEDGER,rows)
                        break
                    time.sleep(5)
                else:
                    raise RuntimeError("Dispatch intent is unresolved; retained full reservation without reissuing")
            print(f"Tracking {instance} {policy} {row['run']}",flush=True)
            while not finish(row):
                time.sleep(25)
            save(LEDGER,rows)
            print(f"Archived {instance} {policy}: {row['status']}, cost={row['estimated_cny']}, "
                  f"remaining={available(rows)}",flush=True)
            if row["uncertain"]:
                raise RuntimeError("Uncertain model charge; inspect evidence before more dispatches")
            count += 1


def report():
    rows = read(LEDGER)
    for row in rows:
        if row["state"] == "finished":
            row.update(diagnostics(STORE / str(row["run"]), row["instance"]))
    pairs = {}
    rescored = {}
    for row in rows:
        if row["wave"] == "paired":
            pairs.setdefault(row["instance"],{})[row["policy"]] = row
        if row["wave"] == "requests-regrade" and row["state"] == "finished":
            rescored[row["source_run"]] = row
    compared = []
    for instance, arms in pairs.items():
        a,b = arms.get("full",{}),arms.get("mask",{})
        scored = {"resolved","unresolved","empty_patch"}
        valid = a.get("status") in scored and b.get("status") in scored
        comparison = {"instance":instance,"full":a.get("status"),"mask":b.get("status"),
                         "mask_minus_full_resolved":int(b["status"]=="resolved")-int(a["status"]=="resolved") if valid else None,
                         "mask_minus_full_cny":str(Decimal(b["estimated_cny"])-Decimal(a["estimated_cny"]))
                         if a.get("estimated_cny") is not None and b.get("estimated_cny") is not None else None}
        if instance == REQUESTS_CASE:
            from scripts.study_report import clean_requests_probe
            ra, rb = rescored.get(a.get("run"),{}), rescored.get(b.get("run"),{})
            matched = (ra.get("applied_prediction_verified") and rb.get("applied_prediction_verified")
                       and ra["head_sha"] == rb["head_sha"] and ra["status"] in scored and rb["status"] in scored
                       and all(clean_requests_probe(STORE/str(r["run"]),instance) for r in (ra,rb)))
            comparison.update(corrected_full=ra.get("status"),corrected_mask=rb.get("status"),
                              corrected_full_run=ra.get("run"),corrected_mask_run=rb.get("run"),
                              corrected_pair_verified=bool(matched), corrected_mask_minus_full_resolved=(
                                  int(rb["status"]=="resolved")-int(ra["status"]=="resolved") if matched else None))
        if a.get("state") == b.get("state") == "finished":
            for key in ("cache_hit_rate","peak_prompt","model_calls","tool_calls","runner_seconds"):
                comparison["mask_minus_full_"+key] = b[key]-a[key] if a[key] is not None and b[key] is not None else None
            if not (a["uncertain"] or b["uncertain"]):
                comparison["mask_minus_full_usage"] = {k:b["usage"][k]-a["usage"][k] for k in a["usage"]}
        compared.append(comparison)
    cash, minutes = available(rows)
    grouped = {}
    for row in rows:
        grouped.setdefault(row["wave"]+"/"+row["policy"], []).append(row)
    groups = {}
    for name, group in grouped.items():
        finished = [r for r in group if r["state"] == "finished"]
        outcomes = Counter(r["status"] for r in finished)
        known = [Decimal(r["estimated_cny"]) for r in finished if r["estimated_cny"] is not None]
        counts = Counter()
        for r in finished:
            counts.update(r["usage"])
        groups[name] = {
            "dispatched":len(group), "finished":len(finished), "outcomes":dict(outcomes),
            "resolved_per_dispatched":outcomes["resolved"] / len(group),
            "model_empty_submissions":sum(r["empty_patch"] is True for r in finished),
            "termination_counts":dict(Counter(r["termination"] or "unknown" for r in finished)),
            "usage":dict(counts), "cache_hit_rate":counts["prompt_cache_hit_tokens"]/counts["prompt_tokens"] if counts["prompt_tokens"] else None,
            "known_estimated_cny":str(sum(known, Decimal(0))), "complete_cost_runs":len(known),
            "model_calls":sum(r["model_calls"] or 0 for r in finished), "summary_calls":sum(r["summary_calls"] for r in finished),
            "tool_calls":sum(r["tool_calls"] or 0 for r in finished), "peak_prompt":max((r["peak_prompt"] or 0 for r in finished),default=None),
            "workflow_seconds":sum(r["workflow_seconds"] for r in finished),
            "runner_seconds":sum(r["runner_seconds"] for r in finished),
            "rounded_job_minutes":sum(r["rounded_job_minutes"] for r in finished),
        }
    result = dict(rows=rows,paired=compared,groups=groups,remaining_reservation_cny=str(cash),remaining_reservation_minutes=minutes)
    save(STORE/"results.json",result)
    print(STORE/"results.json")


def main():
    p=argparse.ArgumentParser(description=__doc__)
    cmds=p.add_subparsers(dest="command",required=True)
    cmds.add_parser("report")
    d=cmds.add_parser("drive")
    d.add_argument("wave",choices=("runtime","paired","requests-regrade","summary","summary-check","summary-length","candidate"))
    d.add_argument("--limit",type=int)
    args=p.parse_args()
    if args.command=="drive":
        if args.limit is not None and args.limit < 1:
            p.error("Positive limit required")
        drive(args.wave,args.limit)
    else:
        report()


if __name__=="__main__":
    main()
