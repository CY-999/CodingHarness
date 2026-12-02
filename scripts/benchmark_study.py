"""Reserve complete frozen pairs, dispatch once, and reconcile sealed official results."""
import argparse
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from zipfile import ZipFile

from scripts import adaptive_study as adaptive, context_study as base
from scripts.decision_study import OWNER, REPO_ID, handoff, ledger_lock
from scripts.deepseek_model import tariff
from scripts.runtime_check import ROOT, REPO, collect

STORE = ROOT / "artifacts/benchmark-study"
LEDGER = STORE / "ledger.json"
PREFLIGHT = STORE / "preflight.json"
MANIFEST = ROOT / "experiments/formal-tasks.json"
WORKFLOW = ".github/workflows/benchmark.yml"
HOLDOUT = "7ab1d1f8ba01089cbdab8a393a425bf7af5034034d81614ab06d4b78f5443c8b"
LIMIT = 26
BUDGET = Decimal("0.99")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def ticket(instance, arm):
    return "formal-" + sha(f"{HOLDOUT}/{instance}/{arm}".encode())[:20]


def pairs():
    tasks = base.read(MANIFEST)["tasks"]
    ids = [t["instance_id"] for t in tasks]
    if len(set(ids)) != 60 or len(ids) != 60 or sha("\n".join(sorted(ids)).encode()) != HOLDOUT:
        raise ValueError("Frozen 60-case roster does not match its original commitment")
    return [[(i, arm) for arm in (("A", "B") if n % 2 == 0 else ("B", "A"))]
            for n, (i, task) in enumerate(zip(ids, tasks)) if task["status"] == "ready"]


def safe_window(now, end):
    return end >= now and end-now <= 3600 and tariff(now) != "unknown" and tariff(now) == tariff(end+3)


def stage_predictions(instance, arm, destination, *, root=Path("."), run_id=None):
    active = root / "prediction/prediction.jsonl"
    extra = root / "fallback-prediction/prediction.jsonl"
    receipt = base.read(root / "inference-evidence/delivery.json")
    expected_run = run_id or f"{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}"
    if (receipt["arm"], receipt["instance_id"], receipt["run_id"]) != (arm, instance, expected_run):
        raise ValueError("Delivery receipt belongs to another run")
    destination.mkdir(mode=0o700)
    handoff(instance, active, destination / "active")
    original = base.read(active)["model_patch"].encode()
    if (receipt["active_bytes"], receipt["active_patch_sha256"]) != (len(original), sha(original)):
        raise ValueError("Original prediction differs from delivery receipt")
    source = receipt["source"]
    if source not in {"active", "fallback", "none"} or (source != "active" and original):
        raise ValueError("An active submission cannot be superseded")
    if extra.exists() != (source == "fallback"):
        raise ValueError("Fallback payload differs from the sealed disposition")
    if source == "fallback":
        handoff(instance, extra, destination / "fallback")
        patch = base.read(extra)["model_patch"].encode()
        if not patch or (len(patch), sha(patch)) != (receipt["delivered_bytes"], receipt["delivered_patch_sha256"]):
            raise ValueError("Additional official prediction is not the recorded fallback")
        (active.parent / "fallback").mkdir()
        shutil.copyfile(extra, active.parent / "fallback/prediction.jsonl")
    elif source == "active" and (len(original), sha(original)) != (receipt["delivered_bytes"], receipt["delivered_patch_sha256"]):
        raise ValueError("Proactive delivery changed")


def available(rows, preflight):
    if preflight["provider_available"] is not True or preflight["github_public_standard_free"] is not True:
        raise ValueError("Provider or free standard runner receipt missing")
    cash = Decimal(str(preflight["available_cny"]))
    minutes = preflight["runner_minutes"]
    if not cash.is_finite() or cash < 0 or type(minutes) is not int or minutes < 0:
        raise ValueError("Invalid verified preflight budget")
    return (min(Decimal(15),cash) - sum(Decimal(r["held_cny"]) for r in rows),
            800 - minutes - sum(r["held_minutes"] for r in rows))


def reserve_pair(rows, pair, commit, preflight, fingerprint=None):
    if len(pair)!=2 or pair[0][0]!=pair[1][0] or {a for _,a in pair}!={"A","B"}:
        raise ValueError("Reservation requires one complete pair")
    if any(r["instance"] == pair[0][0] for r in rows):
        raise ValueError("The pair already has a reservation")
    cash, minutes = available(rows, preflight)
    if cash < 2*BUDGET or minutes < 2*(LIMIT+1):
        return False
    if any(r.get("uncertain") or r.get("uncertain_tariff") for r in rows):
        raise RuntimeError("Unknown provider charge; remaining paid inference is suspended")
    if any(r["sha"] != commit and (not fingerprint or r.get("fingerprint") != fingerprint) for r in rows):
        raise RuntimeError("Frozen inference or task registration changed")
    rows.extend(dict(arm=arm, instance=i, ticket=ticket(i,arm), sha=commit, fingerprint=fingerprint, state="reserved",
                     held_minutes=LIMIT+1, held_cny=str(BUDGET)) for i,arm in pair)
    return True


def reviewed_head():
    import yaml
    repo=json.loads(subprocess.check_output(["gh","api","repos/"+REPO]))
    owner=json.loads(subprocess.check_output(["gh","api","user"]))["login"]
    if (owner!=OWNER or repo["full_name"]!=REPO or repo["id"]!=REPO_ID or repo["private"] or repo["fork"]
            or repo["default_branch"]!="main"):
        raise ValueError("Only the verified owner of the original public repository may dispatch")
    git=["git","-c",f"safe.directory={ROOT.as_posix()}","-C",str(ROOT)]
    commit=subprocess.check_output([*git,"rev-parse","HEAD"],text=True).strip()
    if adaptive.github("git/ref/heads/main")["object"]["sha"] != commit:
        raise ValueError("Local checkout and remote main differ")
    subprocess.run([*git,"diff","--quiet","HEAD","--",".github/workflows","scripts","harness","requirements","experiments"],check=True)
    wf=yaml.safe_load(subprocess.check_output([*git,"show",f"HEAD:{WORKFLOW}"]))
    job=wf["jobs"]["study"]
    if (set(wf.get("on",wf.get(True,{})))!={"workflow_dispatch"} or set(wf["jobs"])!={"study"}
            or wf["permissions"]!={"contents":"read"} or job.get("strategy")
            or job["runs-on"]!="ubuntu-24.04" or job["timeout-minutes"]!=LIMIT):
        raise ValueError("Unexpected runner or permissions")
    from scripts.study_archive import KEYS
    if not (KEYS/"archive.key").is_file():
        raise ValueError("Local archive decryption key unavailable")
    if "DEEPSEEK_API_KEY" not in {s["name"] for s in adaptive.github("actions/secrets?per_page=100")["secrets"]}:
        raise ValueError("Inference credential unavailable")
    # The entire executable inference closure and graded population stay fixed.
    # A uniform official scoring preparation fix may use a different revision.
    protected=["harness","scripts/infer.py","scripts/deepseek_model.py","scripts/study_tasks.py",
               "requirements/inference.txt","experiments/formal-tasks.json","upstream"]
    inventory=subprocess.check_output([*git,"ls-tree","-r",commit,"--",*protected])
    model_step=next(i for i,s in enumerate(job["steps"]) if s.get("name")=="Run context agent")
    recipe={"env":wf["env"],"steps":job["steps"][:model_step+1],"guard":job["if"],"runner":job["runs-on"]}
    return commit, sha(inventory + json.dumps(recipe,sort_keys=True,separators=(",",":")).encode())


def title(r):
    return f"benchmark/{r['ticket']}/{r['arm']}/{r['instance']}"


def locate(row):
    endpoint="actions/workflows/benchmark.yml/runs?event=workflow_dispatch&branch=main&per_page=100"
    listing=adaptive.github(endpoint)
    runs=listing["workflow_runs"]
    for page in range(2, (listing["total_count"]+99)//100+1):
        runs.extend(adaptive.github(f"{endpoint}&page={page}")["workflow_runs"])
    matches=[r["id"] for r in runs if r["display_title"]==title(row)]
    if len(matches)>1:
        raise RuntimeError("Multiple remote runs for one sealed ticket")
    return matches[0] if matches else None


def post(row):
    if row["state"]!="reserved" or locate(row):
        raise RuntimeError("Duplicate or uncertain dispatch")
    row.update(state="dispatch_intent", created_at=time.time())
    # The intent is durable before the non-idempotent POST. Recovery uses GET only.
    fields = [item for name,value in (("arm",row["arm"]),("instance",row["instance"]),("ticket",row["ticket"]),
                                      ("expected_sha",row["sha"])) for item in ("-f",name+"="+value)]
    return fields


def send(row, rows):
    fields = post(row)
    base.save(LEDGER,rows)
    try:
        p=subprocess.run(["gh","workflow","run","benchmark.yml","-R",REPO,"--ref","main",*fields],
                         capture_output=True,text=True,timeout=60)
    except subprocess.TimeoutExpired:
        row["dispatch_result"]="timeout; look up by ticket"
    else:
        row["dispatch_result"]=f"gh exit {p.returncode}"
        m=re.search(r"/actions/runs/(\d+)\b",p.stdout)
        if m and p.returncode==0:
            row["run"]=int(m[1])
    base.save(LEDGER,rows)
    print("Submitted",row["instance"],row["arm"],row.get("run",row["ticket"]),flush=True)


def grade_status(folder, row, fallback=False):
    prefix="fallback/" if fallback else ""
    out=base.zip_text(folder/"evaluation.zip",prefix+"evidence/outcome.json")
    if not out:
        return "unscored"
    out=json.loads(out)
    if out["instance_id"]!=row["instance"]:
        raise ValueError("Official grading case mismatch")
    pred=json.loads(base.zip_text(folder/"prediction.zip",prefix+"prediction.jsonl"))
    patch=pred["model_patch"].encode()
    run=f"prediction-{row['run']}-1"
    summary=prefix+f"evidence/deepseek-flash.{run}.json"
    case=row["instance"]
    status=out["official_status"]
    with ZipFile(folder/"evaluation.zip") as z:
        report=json.loads(z.read(summary))
        if report["submitted_ids"]!=[case] or report["total_instances"]!=1:
            raise ValueError("Unexpected official grading population")
        if status in {"resolved","unresolved"}:
            root=prefix+f"logs/run_evaluation/{run}/deepseek-flash/{case}/"
            detail=json.loads(z.read(root+"report.json"))[case]
            if (z.read(root+"patch.diff")!=patch or not patch or report[status+"_ids"]!=[case]
                    or detail["resolved"] is not (status=="resolved")):
                raise ValueError("Official applied patch or verdict differs from prediction")
            if detail["patch_successfully_applied"] or status=="resolved":
                if not detail["patch_successfully_applied"] or not z.getinfo(root+"test_output.txt").file_size:
                    raise ValueError("Missing proof of tests on the applied patch")
        elif status=="empty_patch" and (patch or report["empty_patch_ids"]!=[case]):
            raise ValueError("Unexpected official empty prediction")
    return status


def recorded_grade(folder,row,*,fallback=False):
    try:
        return grade_status(folder,row,fallback), None
    except (KeyError,ValueError,TypeError):
        # Preserve the signed evidence, abstain from awarding an unverifiable
        # result, and keep this run in the original denominator.
        return "unscored", "incomplete_or_inconsistent_official_evidence"


def refresh(row):
    if not row.get("run"):
        row["run"]=locate(row)
        if not row["run"]:
            if time.time()-row["created_at"]>300:
                raise RuntimeError("Unmatched persisted intent; inspect repository before any further POST")
            return
    run=adaptive.github(f"actions/runs/{row['run']}")
    if (run["id"]!=row["run"] or run["path"]!=WORKFLOW or run["event"]!="workflow_dispatch" or run["run_attempt"]!=1
            or run["display_title"]!=title(row) or run["head_branch"]!="main" or run["head_sha"]!=row["sha"]
            or any(run[k]["login"]!=OWNER for k in ("actor","triggering_actor"))
            or any(run[k]["id"]!=REPO_ID or run[k]["private"] for k in ("repository","head_repository"))):
        raise ValueError("Unexpected remote run identity or revision")
    if run["status"]!="completed":
        return
    folder=STORE/str(row["run"])
    if not (folder/"collection.json").exists() or not base.read(folder/"collection.json")["complete"]:
        collect(run,root=STORE,study="benchmark")
    jobs=base.read(folder/"github-jobs.json")["jobs"]
    if len(jobs)!=1 or jobs[0]["name"]!="study":
        raise ValueError("Unregistered formal job")
    result=base.analyze(folder,row,job_limits={"study":LIMIT},model_job="study")
    inf=folder/"inference-evidence.zip"
    events=[json.loads(l) for l in (base.zip_text(inf,"model_calls.jsonl") or "").splitlines()]
    if jobs[0]["conclusion"]=="skipped" and not jobs[0]["runner_id"] and not events:
        result.update(uncertain=False,held_cny="0",estimated_cny="0",model_calls=0)
    adaptive.reconcile_cost(result,events)
    rec=json.loads(base.zip_text(inf,"delivery.json") or "{}")
    if rec and (rec["instance_id"]!=row["instance"] or rec["arm"]!=row["arm"] or rec["run_id"]!=f"{row['run']}-1"):
        raise ValueError("Archived delivery receipt mismatch")
    primary,primary_error=recorded_grade(folder,row)
    extra,extra_error=recorded_grade(folder,row,fallback=True) if rec.get("source")=="fallback" else (None,None)
    result.update(status=primary, grade_evidence_error=primary_error, source=rec.get("source"), delivery_reason=rec.get("reason"),
                  fallback_status=extra, fallback_evidence_error=extra_error,
                  uniform_peak_cny=None if result["uncertain"] else result["held_peak_cny"],
                  held_minutes=result["rounded_job_minutes"],state="finished")
    row.update(result)
    print("Archived",row["instance"],row["arm"],row["run"],row["status"],row["fallback_status"],flush=True)


def drive(pair_count, parallel):
    STORE.mkdir(parents=True,exist_ok=True)
    target=pairs()[:pair_count]
    preflight=base.read(PREFLIGHT)
    commit,fingerprint=reviewed_head()
    failures=0
    while True:
        try:
            with ledger_lock(LEDGER):
                rows=base.read(LEDGER) if LEDGER.exists() else []
                for row in rows:
                    if row["state"]=="dispatch_intent":
                        refresh(row)
                        base.save(LEDGER,rows)
                running=[r for r in rows if r["state"]=="dispatch_intent"]
                planned=[r for r in rows if r["state"]=="reserved"]
                known={r["instance"] for r in rows}
                pending=[p for p in target if p[0][0] not in known]
                uncertain=any(r.get("uncertain") or r.get("uncertain_tariff") for r in rows)
                now=time.time()
                open_window=safe_window(now,now+15*60)
                if open_window and not uncertain:
                    for pair in pending:
                        if len(running)+len(planned)+2>parallel or not reserve_pair(rows,pair,commit,preflight,fingerprint):
                            break
                        base.save(LEDGER,rows)
                        planned.extend(rows[-2:])
                    for row in planned:
                        send(row,rows)
                        running.append(row)
                        if not row.get("run"):
                            break
                if not running:
                    if uncertain:
                        raise RuntimeError("Uncertain model charge requires reconciliation")
                    if open_window or (not planned and not pending):
                        print("Finished or insufficient complete-pair reserve:",available(rows,preflight),flush=True)
                        return
            failures=0
            time.sleep(25)
        except (subprocess.CalledProcessError,subprocess.TimeoutExpired) as exc:
            failures+=1
            if failures>=6 or not adaptive.temporary_read_failure(exc):
                raise
            time.sleep(min(45,5*failures))


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    sub=cli.add_subparsers(dest="op",required=True)
    d=sub.add_parser("drive")
    d.add_argument("--pairs",type=int,choices=range(1,61),default=60)
    d.add_argument("--parallel",type=int,choices=(2,4,6,8),default=4)
    ck=sub.add_parser("check-input")
    for field in ("instance","arm","ticket"):
        ck.add_argument(field)
    sub.add_parser("check-time").add_argument("deadline",type=float)
    h=sub.add_parser("handoff")
    h.add_argument("instance")
    h.add_argument("arm")
    h.add_argument("destination",type=Path)
    sub.add_parser("status")
    a=cli.parse_args()
    if a.op=="check-time":
        if not safe_window(time.time(),a.deadline):
            raise ValueError("Unsafe tariff boundary before inference")
    elif a.op=="handoff":
        stage_predictions(a.instance,a.arm,a.destination)
    elif a.op=="check-input":
        if (a.instance,a.arm) not in [cell for pair in pairs() for cell in pair] or ticket(a.instance,a.arm)!=a.ticket:
            raise ValueError("Not a registered formal experiment")
    elif a.op=="status":
        rows=base.read(LEDGER) if LEDGER.exists() else []
        print(sum(r["state"]=="finished" for r in rows),"/",len(rows),"settled;",available(rows,base.read(PREFLIGHT)))
    else:
        drive(a.pairs,a.parallel)


if __name__=="__main__":
    main()
