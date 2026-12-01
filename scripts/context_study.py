"""Drive a private, single-concurrency context study and reconcile each run before dispatching another."""
import argparse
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
from scripts.runtime_check import ROOT, REPO, api, collect, lookup

WORKFLOW = ".github/workflows/context-study.yml"
STORE = ROOT / "artifacts/context-study"
LEDGER = STORE / "ledger.json"
TASK_BUDGET = Decimal("0.99")
API_CAP = Decimal("8")
RUNNER_CAP = 300
# Two standard jobs capped at 11 and 8 minutes, plus one rounding/setup minute per job.
JOB_LIMITS = {"inference": 11, "evaluation": 8}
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
    dev = [t["instance_id"] for t in read(ROOT / "experiments/context-tasks.json")["tasks"]]
    if not 10 <= len(dev) <= 15 or len(set(dev)) != len(dev) or set(dev).intersection(previous):
        raise ValueError("Invalid preregistered development manifest")
    if wave == "paired":
        return [(i, policy) for n, i in enumerate(dev)
                for policy in (("full", "mask") if n % 2 == 0 else ("mask", "full"))]
    if wave == "summary":
        return [(i, "summary") for i in dev[:2]]
    if wave == "summary-check":
        return [(previous[0], "summary")]
    raise ValueError("Unknown wave")


def available(rows):
    spent = sum((Decimal(r["held_cny"]) for r in rows), Decimal(0))
    minutes = sum(r["held_minutes"] for r in rows)
    return API_CAP - spent, RUNNER_CAP - minutes


def reserve(rows, instance, policy, wave, sha):
    if any(r["state"] != "finished" or r.get("uncertain") for r in rows):
        raise RuntimeError("Pending dispatch or uncertain model charge")
    if any(r["ticket"] == ticket(instance, policy) for r in rows):
        raise ValueError("Duplicate task and policy")
    cash, minutes = available(rows)
    if cash < TASK_BUDGET or minutes < MAX_MINUTES:
        raise RuntimeError(f"Insufficient remaining reservation: {cash} CNY and {minutes} minutes")
    row = dict(ticket=ticket(instance, policy), instance=instance, policy=policy, wave=wave, sha=sha,
               state="dispatch_intent", held_cny=str(TASK_BUDGET), held_minutes=MAX_MINUTES)
    rows.append(row)
    return row


def git_api(path):
    return json.loads(api(path, stdout=subprocess.PIPE).stdout)


def review():
    meta = json.loads(subprocess.check_output(["gh", "api", "repos/" + REPO]))
    if not meta["private"] or meta["default_branch"] != "main":
        raise RuntimeError("Study requires private main")
    names = git_api("actions/secrets?per_page=100")["secrets"]
    if "DEEPSEEK_API_KEY" not in {s["name"] for s in names}:
        raise RuntimeError("Model secret is unavailable")
    sha = git_api("git/ref/heads/main")["object"]["sha"]
    local = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
    if local != sha:
        raise RuntimeError("Synchronize reviewed main before dispatch")
    # Enforce the resource assumptions behind the stage-level reservations.
    import yaml
    work = yaml.safe_load(subprocess.check_output(["git", "-C", str(ROOT), "show", "HEAD:"+WORKFLOW]))
    if (set(work["jobs"]) != set(JOB_LIMITS)
            or any(job["runs-on"] != "ubuntu-24.04" or type(job["timeout-minutes"]) is not int
                   or not 0 < job["timeout-minutes"] <= JOB_LIMITS[k]
                   or job.get("strategy") for k,job in work["jobs"].items())):
        raise ValueError("Runner reservation does not cover this workflow")
    return sha


def find_run(row):
    listing = git_api("actions/workflows/context-study.yml/runs?branch=main&event=workflow_dispatch&per_page=100")
    found = [r for r in listing["workflow_runs"] if r["display_title"] == title(row["instance"], row["policy"])]
    if len(found) > 1:
        raise RuntimeError("The same study cell has multiple dispatches")
    return found[0]["id"] if found else None


def duration(a, b):
    return max(0, int((datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds()))


def budget_minutes(jobs):
    if len({j["name"] for j in jobs}) != len(jobs) or any(j["name"] not in JOB_LIMITS for j in jobs):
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


def analyze(folder, row):
    jobs = read(folder/"github-jobs.json")["jobs"]
    run = read(folder/"github-run.json")
    elapsed, minutes, held_min = budget_minutes(jobs)
    inf = folder/"inference-evidence.zip"
    status = json.loads(zip_text(inf, "status.json") or "{}")
    pred = json.loads(zip_text(folder/"prediction.zip", "prediction.jsonl") or "{}")
    outcome = json.loads(zip_text(folder/"evaluation.zip", "evidence/outcome.json") or "{}")
    if any(data and data.get("instance_id") != row["instance"] for data in (status,pred,outcome)):
        raise ValueError("Task identity differs in run evidence")
    logs = [json.loads(line) for line in (zip_text(inf, "model_calls.jsonl") or "").splitlines()]
    reservations = {e["call"]:e for e in logs if e["event"] == "reserved"}
    settled = [e for e in logs if e["event"] == "settled"]
    unpaired = set(reservations) - {e["call"] for e in settled}
    step = next((s for j in jobs if j["name"] == "inference" for s in j.get("steps", [])
                 if s["name"] == "Run context agent"), {})
    no_model_step = step.get("conclusion") == "skipped"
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
    return dict(run=run["id"], head_sha=run["head_sha"], conclusion=run["conclusion"],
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


def finish(row):
    run = lookup(str(row["run"]), WORKFLOW)
    if run["display_title"] != title(row["instance"],row["policy"]) or run["head_sha"] != row["sha"]:
        raise RuntimeError("Run identity changed")
    if run["status"] != "completed":
        return False
    folder = STORE / str(row["run"])
    if not (folder/"collection.json").is_file() or not read(folder/"collection.json")["complete"]:
        collect(run, root=STORE, study=True)
    stats = analyze(folder,row)
    row.update(**stats,state="finished")
    return True


def drive(wave, limit=None):
    STORE.mkdir(parents=True,exist_ok=True)
    with _locked(LEDGER):
        rows = read(LEDGER) if LEDGER.exists() else []
        sha = review()
        group = tasks(wave)
        completed = {(r["instance"],r["policy"]) for r in rows if r["state"] == "finished"}
        if wave == "paired" and not set(tasks("runtime")) <= completed:
            raise RuntimeError("Complete the four runtime checks first")
        if wave in ("summary","summary-check") and not set(tasks("paired")) <= completed:
            raise RuntimeError("Complete paired study first")
        if wave == "summary-check" and (not set(tasks("summary")) <= completed or
                                       any(r.get("summary_calls",0) for r in rows if r["wave"] == "summary")):
            raise RuntimeError("Supplement is only for two completed summary arms without a summary call")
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
                if find_run(row):
                    raise RuntimeError("A run exists without its local reservation")
                save(LEDGER,rows)  # Uncertain dispatch outcomes may only be discovered, never resent.
                proc = subprocess.run(["gh","workflow","run","context-study.yml","-R",REPO,"--ref","main",
                                       "-f",f"instance={instance}","-f",f"policy={policy}",
                                       "-f",f"budget={TASK_BUDGET}","-f",f"ticket={row['ticket']}"],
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
    pairs = {}
    for row in rows:
        if row["wave"] == "paired":
            pairs.setdefault(row["instance"],{})[row["policy"]] = row
    compared = []
    for instance, arms in pairs.items():
        a,b = arms.get("full",{}),arms.get("mask",{})
        scored = {"resolved","unresolved","empty_patch"}
        valid = a.get("status") in scored and b.get("status") in scored
        compared.append({"instance":instance,"full":a.get("status"),"mask":b.get("status"),
                         "mask_minus_full_resolved":int(b["status"]=="resolved")-int(a["status"]=="resolved") if valid else None,
                         "mask_minus_full_cny":str(Decimal(b["estimated_cny"])-Decimal(a["estimated_cny"]))
                         if a.get("estimated_cny") is not None and b.get("estimated_cny") is not None else None})
    cash, minutes = available(rows)
    result = dict(rows=rows,paired=compared,remaining_reservation_cny=str(cash),remaining_reservation_minutes=minutes)
    save(STORE/"results.json",result)
    print(STORE/"results.json")


def main():
    p=argparse.ArgumentParser(description=__doc__)
    cmds=p.add_subparsers(dest="command",required=True)
    cmds.add_parser("report")
    d=cmds.add_parser("drive")
    d.add_argument("wave",choices=("runtime","paired","summary","summary-check"))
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
