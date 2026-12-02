"""Budget, dispatch and archive the registered adaptive-evidence study."""
import argparse
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time

from harness.checkpoint import _locked
from scripts import context_study as base
from scripts.deepseek_model import peak_cost, read_usage, tariff
from scripts.runtime_check import REPO, ROOT, api, collect, lookup

STORE = ROOT / "artifacts/adaptive-study"
LEDGER = STORE / "ledger.json"
WORKFLOW = ".github/workflows/adaptive-study.yml"
PROTOCOL = ROOT / "experiments/adaptive-protocol.json"
SELECTION = ROOT / "experiments/adaptive-selection.json"
HISTORY = ROOT / "artifacts/context-study/results.json"
CANDIDATES = ("stable-evidence", "verified-evidence")
CHALLENGER = "readiness-evidence"
DISCOVERY_REVISION = "12d3de2cae89be7a07e1b18a824f8fac30482ea1"
DISCOVERY_DIGEST = "c2680d173b3c929fcbbb4a17cd94365f09333bda6fe57b71139f68e98a983fb0"
WAVES = ("train", "ablation", "confirm", "iteration", "validation")
SCORED = ("resolved", "unresolved", "empty_patch")
API_CAP, RUNNER_CAP = Decimal("6"), 300
TASK, MINUTES = base.TASK_BUDGET, base.MAX_MINUTES
FROZEN_PATHS = [WORKFLOW, "harness", "requirements", "experiments/adaptive-protocol.json",
                "experiments/adaptive-tasks.json", "experiments/context-tasks.json", "experiments/tasks.json",
                "scripts/infer.py", "scripts/deepseek_model.py", "scripts/study_tasks.py",
                "scripts/official_evaluation.py", "scripts/evaluate.sh", "scripts/requests_fixture.py", "scripts/sample_runner.py"]
IMPLEMENTATION = ("harness/adaptive.py", "harness/context.py", "harness/runtime.py", "harness/replay.py", "scripts/infer.py")


def verify_implementation(selection, root):
    hashes = selection.get("implementation_sha256", {})
    if set(hashes) != set(IMPLEMENTATION):
        raise ValueError("Incomplete registered implementation fingerprint")
    for name, expected in hashes.items():
        normalized = (root/name).read_bytes().replace(b"\r\n",b"\n")
        if hashlib.sha256(normalized).hexdigest() != expected:
            raise ValueError(f"Reviewed implementation differs: {name}")


def validate_generation(protocol, selection, rows=()):
    if "iteration" not in protocol and "discovery_revision" not in selection:
        return
    iteration = protocol.get("iteration",{})
    original = selection.get("discovery_implementation_sha256",{})
    digest = hashlib.sha256(json.dumps(original,sort_keys=True,separators=(",",":")).encode()).hexdigest()
    if (iteration.get("policy") != CHALLENGER or iteration.get("instances") != protocol["ablation"]
            or selection.get("discovery_revision") != DISCOVERY_REVISION or digest != DISCOVERY_DIGEST):
        raise ValueError("Unregistered iteration or altered discovery provenance")
    current = selection.get("implementation_sha256",{})
    if (selection.get("discovery_policy") != "verified-evidence" or set(current) != set(original)
            or {k for k in current if current[k] != original[k]} != {"harness/adaptive.py"}):
        raise ValueError("Iteration must preserve the original discovery choice and the shared runtime")
    for r in rows:
        if r["wave"] in ("train","ablation","confirm") and r["sha"] != DISCOVERY_REVISION:
            raise ValueError("Original discovery evidence belongs to a different revision")
        if r["wave"] in ("iteration","validation") and r.get("implementation_sha256") != current:
            raise ValueError("Later evidence belongs to a different registered implementation")


def ticket(wave, instance, policy):
    return "adp-" + hashlib.sha256(f"{wave}/{instance}/{policy}".encode()).hexdigest()[:16]


def registered(protocol, selection, wave):
    validate_generation(protocol,selection)
    train, ablation = protocol["train"], protocol["ablation"]
    if (len(train) != len(set(train)) or len(train) != 6 or len(set(ablation)) != 2
            or len(ablation) != 2 or not set(ablation) <= set(train)
            or Decimal(protocol["api_budget_cny"]) != API_CAP or protocol["runner_minutes"] != RUNNER_CAP
            or Decimal(protocol["max_task_cny"]) != TASK):
        raise ValueError("Invalid adaptive protocol")
    policy = selection["discovery_policy"]
    if policy not in CANDIDATES:
        raise ValueError("Invalid discovery policy")
    if wave == "train":
        return [(i,policy) for i in train]
    if wave == "ablation":
        other, = set(CANDIDATES) - {policy}
        return [(i,other) for i in ablation]
    if wave == "iteration":
        if "iteration" not in protocol or selection.get("frozen_policy"):
            raise ValueError("Iteration requires an active two-task registration before freeze")
        return [(i,CHALLENGER) for i in ablation]
    if wave == "confirm":
        # Full list of allowed inputs for the credential-free runner gate.
        # The scheduler narrows this to a single triggered pair from completed training outcomes.
        return [(i,p) for i in train for p in ("full","mask",policy)]
    frozen = selection.get("frozen_policy")
    eligible = (*CANDIDATES, CHALLENGER) if "iteration" in protocol else CANDIDATES
    if wave != "validation" or frozen not in eligible:
        raise ValueError("Validation requires a committed frozen policy")
    manifest = base.read(ROOT / "experiments/adaptive-tasks.json")
    validation = [r["instance_id"] for r in manifest["tasks"]]
    if len(validation) != len(set(validation)) or len(validation) != 6 or set(validation) & set(train):
        raise ValueError("Invalid independent validation manifest")
    arms = ["full","mask",frozen]
    return [(i,p) for n,i in enumerate(validation) for p in arms[n%3:]+arms[:n%3]]


def confirmation(train, policy, rows, historical):
    current = {r["instance"]:r for r in rows if r["wave"]=="train" and r["policy"] == policy and r["state"]=="finished"}
    if set(current) != set(train):
        raise ValueError("Confirmation requires all discovery outcomes")
    old = {a["instance"]:a for a in historical}
    for i in train:
        if i not in old or current[i]["status"] not in SCORED:
            continue
        for arm in ("full","mask"):
            original = old[i][arm]
            if original in SCORED and (original == "resolved") != (current[i]["status"] == "resolved"):
                return [(i,arm),(i,policy)]
    return []


def available(rows):
    return (API_CAP - sum((Decimal(r["held_cny"]) for r in rows), Decimal(0)),
            RUNNER_CAP - sum(r["held_minutes"] for r in rows))


def reserve(rows, wave, instance, policy, sha, fingerprint, parallel):
    identity = ticket(wave,instance,policy)
    if any(r["ticket"] == identity for r in rows):
        raise ValueError("Duplicate adaptive study cell")
    if any(r.get("uncertain") or r.get("uncertain_tariff") for r in rows):
        raise RuntimeError("Uncertain model charge; new dispatches are blocked")
    if not 1 <= parallel <= 3 or sum(r["state"] != "finished" for r in rows) >= parallel:
        raise RuntimeError("Concurrent run limit reached")
    if any(r["wave"] == wave and r["fingerprint"] != fingerprint for r in rows):
        raise RuntimeError("Reviewed experimental inputs changed within wave")
    cash, minutes = available(rows)
    if cash < TASK or minutes < MINUTES:
        raise RuntimeError(f"Reservation blocked: {cash} CNY and {minutes} runner minutes left")
    row = dict(ticket=identity, wave=wave, instance=instance, policy=policy, sha=sha, fingerprint=fingerprint,
               state="dispatch_intent", held_cny=str(TASK), held_minutes=MINUTES, created_at=time.time())
    rows.append(row)
    return row


def reconcile_cost(result, events):
    """Release the peak-to-off-peak difference only after timestamps and token counts agree."""
    result["held_peak_cny"] = result["held_cny"]
    if result["uncertain"]:
        return
    starts = {e["call"]:e for e in events if e["event"]=="reserved"}
    amount = Decimal(0)
    for e in (e for e in events if e["event"]=="settled"):
        usage = read_usage(e)
        peak = peak_cost(usage["prompt_cache_hit_tokens"],usage["prompt_cache_miss_tokens"],usage["completion_tokens"])
        if Decimal(e["cost_upper_cny"]) != peak or peak < 0:
            raise ValueError("Provider usage and conservative charge disagree")
        tiers = {tariff(t) for t in (starts[e["call"]]["timestamp"], e["created"], e["timestamp"])}
        known = e["tariff"] in ("peak","off_peak") and tiers == {e["tariff"]}
        charge = peak/2 if known and e["tariff"] == "off_peak" else peak
        if known and Decimal(e["cost_estimate_cny"]) != charge:
            raise ValueError("Tariff evidence and recorded charge disagree")
        if not known:
            result["estimated_cny"] = None
            result["uncertain_tariff"] = True
        amount += charge
    if amount > Decimal(result["held_peak_cny"]):
        raise ValueError("Reconciled charge exceeds conservative hold")
    result["held_cny"] = str(amount)


def github(path):
    return json.loads(api(path,stdout=subprocess.PIPE).stdout)


def reviewed_revision(wave, selection):
    import yaml
    verify_implementation(selection,ROOT)
    repo = json.loads(subprocess.run(["gh","repo","view",REPO,"--json","nameWithOwner,defaultBranchRef,isFork"],
                                     check=True, capture_output=True,timeout=90).stdout)
    if repo["nameWithOwner"] != REPO or repo["isFork"] or repo["defaultBranchRef"]["name"] != "main":
        raise ValueError("Adaptive study requires the original repository main")
    if not any(s["name"] == "DEEPSEEK_API_KEY" for s in github("actions/secrets?per_page=100")["secrets"]):
        raise ValueError("Required model secret is unavailable")
    git = ["git","-C",str(ROOT)]
    sha = subprocess.check_output([*git,"rev-parse","HEAD"],text=True).strip()
    if github("git/ref/heads/main")["object"]["sha"] != sha:
        raise ValueError("Local revision does not match registered main")
    if wave in ("train","ablation","confirm") and selection.get("discovery_revision",sha) != sha:
        raise ValueError("Cannot dispatch original research cells from a later implementation")
    spec = yaml.safe_load(subprocess.check_output([*git,"show",f"HEAD:{WORKFLOW}"]))
    jobs = spec["jobs"]
    shared_path = ".github/workflows/decision-study.yml"
    runner = yaml.safe_load(subprocess.check_output([*git,"show",f"HEAD:{shared_path}"]))["jobs"]["study"]
    if (set(jobs) != {"study"} or jobs["study"].get("uses") != "./"+shared_path
            or jobs["study"].get("secrets") != {"DEEPSEEK_API_KEY":"${{ secrets.DEEPSEEK_API_KEY }}"}
            or runner["runs-on"]!="ubuntu-24.04" or runner.get("strategy") or runner["timeout-minutes"]!=19
            or spec["permissions"] != {"contents":"read"}):
        raise ValueError("Unexpected runner, permissions or isolation in workflow")
    selpath = "experiments/adaptive-selection.json"
    tracked = subprocess.check_output([*git,"show",f"HEAD:{selpath}"])
    if json.loads(tracked) != selection:
        raise ValueError("Local choice is not the committed selection")
    subprocess.run([*git,"diff","--quiet","HEAD","--",*FROZEN_PATHS,"scripts/adaptive_study.py"],check=True)
    entries = subprocess.check_output([*git,"ls-tree","-r",sha,"--",*FROZEN_PATHS,shared_path,"scripts/study_archive.py"])
    return sha, hashlib.sha256(entries + (selection.get("frozen_policy") if wave=="validation"
                                           else selection["discovery_policy"]).encode()).hexdigest()


def run_name(row):
    return f"adaptive/{row['ticket']}/{row['policy']}/{row['instance']}"


def identify(row):
    listing = github("actions/workflows/adaptive-study.yml/runs?branch=main&event=workflow_dispatch&per_page=100")
    matches = [r for r in listing["workflow_runs"] if r["display_title"] == run_name(row)]
    if len(matches) > 1:
        raise ValueError("Multiple remote runs for one reservation")
    return matches[0]["id"] if matches else None


def dispatch(row):
    fields = dict(instance=row["instance"], wave=row["wave"], policy=row["policy"], ticket=row["ticket"],
                  budget=str(TASK), expected_sha=row["sha"])
    args = [arg for k,v in fields.items() for arg in ("-f",f"{k}={v}")]
    # Never retry the mutation, even if the first response was lost.
    try:
        p = subprocess.run(["gh","workflow","run",Path(WORKFLOW).name,"-R",REPO,"--ref","main",*args],
                           capture_output=True,text=True,timeout=45)
    except subprocess.TimeoutExpired:
        row["dispatch_result"] = "timeout; lookup required"
        return
    row["dispatch_result"] = f"gh exit {p.returncode}"
    m = re.search(r"/actions/runs/(\d+)\b",p.stdout)
    if p.returncode==0 and m:
        row["run"] = int(m[1])


def refresh(row):
    if not row.get("run"):
        run_id = identify(row)
        if not run_id:
            if time.time()-row["created_at"] > 300:
                raise RuntimeError("Unmatched dispatch intent: inspect the existing reservation; automatic resubmission disabled")
            return
        row["run"] = run_id
    run = lookup(str(row["run"]),WORKFLOW)
    if run["display_title"] != run_name(row):
        raise ValueError("Remote run identity differs from reservation")
    if run["status"] != "completed":
        return
    folder = STORE / str(run["id"])
    if not (folder/"collection.json").is_file() or not base.read(folder/"collection.json")["complete"]:
        collect(run, root=STORE, study="adaptive")
    names = {job["name"] for job in base.read(folder/"github-jobs.json")["jobs"]}
    if len(names)==1 and next(iter(names)) in {"study","study / study"}:
        name = next(iter(names))
        result = base.analyze(folder,row,job_limits={name:19},model_job=name)
    else:
        result = base.analyze(folder,row)
    if run["head_sha"] != row["sha"]:
        if result["model_calls"] or result["rounded_job_minutes"]:
            raise ValueError("Unexpected work at an unreviewed revision")
        # Both jobs have an expected-SHA gate. The rejected dispatch is retained in the denominator.
        result.update(uncertain=False, held_cny="0", estimated_cny="0", failure_reason="reviewed_sha_changed")
    evidence = folder/"inference-evidence.zip"
    status = json.loads(base.zip_text(evidence,"status.json") or "{}")
    if "study_policy" in status and status["study_policy"] != row["policy"]:
        raise ValueError("Recorded inference policy disagrees with reservation")
    if status and "study_policy" not in status:
        result["policy_identity_unavailable"] = True  # The controller can fail before initializing the agent.
    events = [json.loads(s) for s in (base.zip_text(evidence,"model_calls.jsonl") or "").splitlines()]
    reconcile_cost(result,events)
    row.update(**result,state="finished")
    print(f"Archived {row['wave']}/{row['instance']}/{row['policy']} {row['run']} {row['status']}",flush=True)


def plan(wave, rows, protocol, selection):
    validate_generation(protocol,selection,rows)
    previous = lambda group: {(r["instance"],r["policy"]) for r in rows if r["wave"]==group and r["state"]=="finished"}
    if wave in ("ablation","confirm","iteration","validation") and not set(registered(protocol,selection,"train")) <= previous("train"):
        raise RuntimeError("Complete discovery before follow-up experiments")
    if wave in ("iteration","validation") and not set(registered(protocol,selection,"ablation")) <= previous("ablation"):
        raise RuntimeError("Complete ablations before additional experiments")
    if wave == "iteration" and any(r["wave"] == "validation" for r in rows):
        raise RuntimeError("Independent validation already started")
    if wave=="validation" and "iteration" in protocol and selection.get("iteration_outcome") != "budget_deferred":
        if previous("iteration") != {(i,CHALLENGER) for i in protocol["ablation"]}:
            raise RuntimeError("Complete the registered iteration before independent validation")
    if wave == "validation" and "iteration" in protocol:
        from scripts.freeze_adaptive import freeze_choice
        development = [r for r in rows if r["wave"]!="validation"]
        expected = freeze_choice(dict(selection,frozen_policy=None),protocol,development)
        if any(selection.get(k) != expected[k] for k in ("ablation_outcome","original_incumbent","iteration_outcome",
                                                         "frozen_policy","freeze_source_runs")):
            raise ValueError("Frozen policy or registered source runs disagree with completed development")
    if wave == "confirm":
        return confirmation(protocol["train"],selection["discovery_policy"],rows,base.read(HISTORY)["paired"])
    return registered(protocol,selection,wave)


def confirm_fits(rows, cells, wave="confirm"):
    """Protect the initial validation trio plus rolling capacity to reserve the final arm."""
    validation = [r for r in rows if r["wave"]=="validation"]
    missing = 18-len(validation)
    training = [r for r in rows if r["wave"]=="train" and r["state"]=="finished"]
    left = len(cells) - sum(r["wave"]==wave for r in rows)
    future = min(3,missing)
    prior_to_last = max(0, missing-1)
    cash, minutes = available(rows)
    avg_cost = sum((Decimal(r["held_cny"]) for r in training), Decimal(0)) / len(training)
    avg_time = sum(r["held_minutes"] for r in training) / len(training)
    next_cost, next_time = (TASK, MINUTES) if missing else (0, 0)
    return (cash >= left*TASK + max(future*TASK, prior_to_last*avg_cost + next_cost)
            and minutes >= left*MINUTES + max(future*MINUTES, prior_to_last*avg_time + next_time))


def drive(wave, parallel=2, limit=None, once=False):
    STORE.mkdir(parents=True,exist_ok=True)
    count = 0
    while True:
        # Single-writer transaction includes the POST. In-flight reservations are never inferred from process liveness.
        with _locked(LEDGER):
            rows = base.read(LEDGER) if LEDGER.is_file() else []
            for row in rows:
                if row["state"] != "finished":
                    refresh(row)
                    base.save(LEDGER,rows)
            active = [r for r in rows if r["state"]!="finished"]
            if not wave:
                if not active or once:
                    return
            else:
                protocol, selection = base.read(PROTOCOL), base.read(SELECTION)
                cells = plan(wave,rows,protocol,selection)
                already = {r["ticket"] for r in rows}
                remaining = [(i,p) for i,p in cells if ticket(wave,i,p) not in already]
                if not active and (not remaining or limit is not None and count>=limit):
                    return
                slots = parallel-len(active)
                if limit is not None:
                    slots=min(slots,limit-count)
                if wave in ("confirm","iteration") and remaining and not any(r["wave"]==wave for r in rows) and not confirm_fits(rows,cells,wave):
                    print(f"{wave} deferred to protect independent validation capacity",flush=True)
                    return
                if remaining and slots>0 and not any(not r.get("run") for r in active):
                    sha, fingerprint = reviewed_revision(wave,selection)
                    for i,p in remaining[:slots]:
                        cash,minutes = available(rows)
                        if cash<TASK or minutes<MINUTES:
                            if not active:
                                raise RuntimeError(f"Cannot reserve next cell: {cash} CNY, {minutes} minutes")
                            break
                        row = reserve(rows,wave,i,p,sha,fingerprint,parallel)
                        if wave in ("iteration","validation") and "iteration" in protocol:
                            row["implementation_sha256"] = selection["implementation_sha256"]
                        if identify(row):
                            raise RuntimeError("Remote run exists without its local budget reservation")
                        base.save(LEDGER,rows)
                        dispatch(row)
                        base.save(LEDGER,rows)
                        print(f"Reserved {i} {p} {row.get('run',row['ticket'])}",flush=True)
                        count += 1
                        active.append(row)
                        if not row.get("run"):
                            break
                if once:
                    return
        time.sleep(20)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command",required=True)
    d = commands.add_parser("drive")
    d.add_argument("wave",choices=WAVES)
    d.add_argument("--parallel",type=int,choices=(1,2,3),default=2)
    d.add_argument("--limit",type=int)
    d.add_argument("--once",action="store_true",help="Start available cells and return")
    w = commands.add_parser("watch")
    w.add_argument("--once",action="store_true")
    commands.add_parser("status")
    c = commands.add_parser("check-input")
    for field in ("wave","instance","policy","ticket","budget"):
        c.add_argument(field)
    args = parser.parse_args()
    if args.command=="check-input":
        selection = base.read(SELECTION)
        verify_implementation(selection,ROOT)
        if args.wave in ("train","ablation","confirm") and "discovery_revision" in selection:
            if os.getenv("GITHUB_SHA") != selection["discovery_revision"]:
                parser.error("Original cells require the registered discovery revision")
        if (args.wave not in WAVES or args.budget!=str(TASK) or args.ticket!=ticket(args.wave,args.instance,args.policy)
                or (args.instance,args.policy) not in registered(base.read(PROTOCOL),selection,args.wave)):
            parser.error("Input outside registered experiment")
    elif args.command=="status":
        rows = base.read(LEDGER) if LEDGER.is_file() else []
        print(f"{sum(r['state']=='finished' for r in rows)}/{len(rows)} archived; available {available(rows)}")
    else:
        if getattr(args,"limit",None) is not None and args.limit<1:
            parser.error("Positive limit required")
        wave = getattr(args,"wave",None)
        initial = {r["ticket"] for r in base.read(LEDGER)} if LEDGER.is_file() else set()
        for attempt in range(6):
            try:
                limit = getattr(args,"limit",None)
                if limit is not None and LEDGER.is_file():
                    new = sum(r["wave"]==wave and r["ticket"] not in initial for r in base.read(LEDGER))
                    limit = max(0,limit-new)
                drive(wave,getattr(args,"parallel",2),limit,args.once)
                return
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
                # All subprocess exceptions escaping dispatch are reads. Do not repeat a POST on recovery.
                if not temporary_read_failure(exc) or attempt==5:
                    raise
                print("Temporary GitHub read failure; recovering from persistent ledger",flush=True)
                time.sleep(min(45,5*(attempt+1)))


def temporary_read_failure(exc):
    if isinstance(exc,subprocess.TimeoutExpired):
        return True
    error = exc.stderr or b""
    if isinstance(error,str):
        error = error.encode()
    return any(term in error.lower() for term in (b"403",b"429",b"502",b"503",b"504",b"connection",b"timeout",b"eof"))


if __name__=="__main__":
    main()
