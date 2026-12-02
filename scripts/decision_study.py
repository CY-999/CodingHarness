"""Drive and reconcile owner-only, sealed-artifact decision experiments on public main."""
import argparse
from contextlib import contextmanager, ExitStack
from decimal import Decimal
import errno
import hashlib
import json
from pathlib import Path
import re
import subprocess
import time
from zipfile import ZipFile

from harness.checkpoint import _locked
from scripts import adaptive_study as adaptive, context_study as base
from scripts.runtime_check import REPO, ROOT, api, collect
from scripts.repository import OWNER, REPO_ID, original_repository

STORE = ROOT/"artifacts/decision-study"
LEDGER = STORE/"ledger.json"
PROTOCOL = ROOT/"experiments/decision-protocol.json"
API_CAP, RUNNER_CAP = Decimal("5"), 150
AGENT = ".github/workflows/decision-study.yml"
TERMINAL = ".github/workflows/terminal-candidates.yml"
POLICIES = {"full","execution-recovery","decision-recovery"}


def is_grade(row):
    return row["policy"] == "preserved-candidate"


def workflow(row):
    return TERMINAL if is_grade(row) else AGENT


def limits(row):
    return {"evaluation":8} if is_grade(row) else {"study":19}


def ticket(wave, cell):
    text = f"{wave}/{cell['instance']}/{cell['policy']}/{cell.get('source_run','')}"
    return "dcs-" + hashlib.sha256(text.encode()).hexdigest()[:16]


def cells(protocol, wave):
    """Validate the exact public registration before accepting CLI inputs or reserving funds."""
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,31}",wave):
        raise ValueError("Invalid wave")
    spec = protocol["waves"][wave]
    if not spec.get("enabled",wave!="validation"):
        raise ValueError(f"{wave} is not enabled")
    result = []
    for cell in spec["cells"]:
        if not re.fullmatch(r"[a-zA-Z0-9_.-]+__[a-zA-Z0-9_.-]+-\d+",cell["instance"]):
            raise ValueError("Invalid instance")
        if is_grade(cell):
            if (wave != "candidate" or type(cell.get("source_run")) is not int or cell["source_run"]<=0
                    or not re.fullmatch(r"[a-f0-9]{64}", cell.get("candidate_sha256",""))):
                raise ValueError("Invalid original candidate registration")
        elif wave=="candidate" or cell["policy"] not in POLICIES or "source_run" in cell:
            raise ValueError("Invalid registered policy")
        amount = str(cell.get("budget", "0" if is_grade(cell) else base.TASK_BUDGET))
        if not (Decimal(amount)==0 if is_grade(cell) else Decimal(".05")<=Decimal(amount)<=base.TASK_BUDGET):
            raise ValueError("Invalid registered allocation")
        result.append(dict(cell, wave=wave, ticket=ticket(wave,cell), budget=amount))
    if not result or len({r["ticket"] for r in result}) != len(result):
        raise ValueError("Empty or duplicated registration")
    return result


def plan(protocol, wave, rows):
    spec=protocol["waves"][wave]
    for needed in spec.get("requires", []):
        wanted={c["ticket"] for c in cells(protocol,needed)}
        done={r["ticket"] for r in rows if r["wave"]==needed and r["state"]=="finished"}
        if not wanted<=done:
            raise RuntimeError(f"Complete {needed} before {wave}")
    return cells(protocol,wave)


def available(rows):
    return API_CAP-sum((Decimal(r["held_cny"]) for r in rows),Decimal(0)), RUNNER_CAP-sum(r["held_minutes"] for r in rows)


def reservation(cell):
    jobs = limits(cell)
    # A temporary rounding allowance applies to each active standard runner. Release it when GitHub supplies timings.
    return Decimal(cell["budget"]), sum(jobs.values())+len(jobs)


def reserve(rows, cell, sha, parallel, fingerprint=None):
    if not 1<=parallel<=4 or sum(r["state"]!="finished" for r in rows)>=parallel:
        raise RuntimeError("Concurrent runner limit reached")
    if any(r["ticket"]==cell["ticket"] for r in rows):
        raise ValueError("Duplicate decision cell")
    if any(r["wave"]==cell["wave"] and r["sha"]!=sha and
           (not fingerprint or r.get("fingerprint")!=fingerprint) for r in rows):
        raise ValueError("Reviewed revision changed within wave")
    if not is_grade(cell) and any(r.get("uncertain") or r.get("uncertain_tariff") for r in rows):
        raise RuntimeError("Uncertain model charge; new paid inference blocked")
    cost,minutes=reservation(cell)
    cash,clock=available(rows)
    if cash<cost or clock<minutes:
        raise RuntimeError(f"Insufficient reservation: {cash} CNY, {clock} minutes")
    row=dict(cell,sha=sha,state="dispatch_intent",created_at=time.time(),held_cny=str(cost),held_minutes=minutes)
    if fingerprint:
        row["fingerprint"]=fingerprint
    rows.append(row)
    return row


def registered_input(wave, instance, policy, expected_ticket, amount, source_run=None, candidate_sha256=None):
    found=[c for c in cells(base.read(PROTOCOL),wave) if c["ticket"]==expected_ticket]
    if (len(found)!=1 or (found[0]["instance"],found[0]["policy"],Decimal(found[0]["budget"]),
            found[0].get("source_run"),found[0].get("candidate_sha256")) !=
            (instance, policy, Decimal(amount), source_run, candidate_sha256)):
        raise ValueError("Inputs differ from registered cell")


def handoff(instance, source, destination):
    """Transfer only the original single prediction to a fresh private directory."""
    from harness.git_capture import MAX_PATCH_BYTES
    if source.is_symlink() or not source.is_file() or source.stat().st_size > 8*MAX_PATCH_BYTES:
        raise ValueError("Invalid prediction file")
    raw=source.read_bytes()
    def unique(pairs):
        if len(dict(pairs))!=len(pairs):
            raise ValueError("Duplicate prediction field")
        return dict(pairs)
    lines=raw.splitlines()
    if len(lines)!=1:
        raise ValueError("Expected a single JSONL record")
    item=json.loads(lines[0].decode("utf8"),object_pairs_hook=unique)
    if (set(item)!={"instance_id","model_name_or_path","model_patch"} or item["instance_id"]!=instance
            or item["model_name_or_path"]!="deepseek-flash" or not isinstance(item["model_patch"],str)
            or len(item["model_patch"].encode())>MAX_PATCH_BYTES):
        raise ValueError("Invalid prediction identity or size")
    destination.mkdir(mode=0o700)
    (destination/"prediction.jsonl").write_bytes(raw)
    (destination/"prediction.sha256").write_text(hashlib.sha256(raw).hexdigest()+"  prediction.jsonl\n",encoding="ascii")


def trusted_run(run, row):
    if (str(run["id"])!=str(row["run"]) or run["event"]!="workflow_dispatch" or run["head_branch"]!="main"
            or run["run_attempt"]!=1 or run["path"]!=workflow(row) or run["display_title"]!=run_name(row)
            or any(run[k]["login"]!=OWNER for k in ("actor","triggering_actor"))
            or any(not original_repository(run[k]) or run[k]["private"]
                   for k in ("repository","head_repository"))):
        raise ValueError("Unexpected workflow, actor, repository or cell")


def run_name(row):
    return f"decision/{row['ticket']}/{row['policy']}/{row['instance']}"


def lookup_ticket(row):
    name=Path(workflow(row)).name
    listing=adaptive.github(f"actions/workflows/{name}/runs?event=workflow_dispatch&branch=main&per_page=100")
    matches=[r["id"] for r in listing["workflow_runs"] if r["display_title"]==run_name(row)]
    if len(matches)>1:
        raise RuntimeError("Multiple runs for a single budget ticket")
    return matches[0] if matches else None


def check_workflow(spec, cell):
    triggers=spec.get("on",spec.get(True,{}))
    allowed={"contents":"read","actions":"read"} if is_grade(cell) else {"contents":"read"}
    expected={"workflow_dispatch"} if is_grade(cell) else {"workflow_dispatch","workflow_call"}
    if set(triggers)!=expected or spec["permissions"]!=allowed or set(spec["jobs"])!=set(limits(cell)):
        raise ValueError("Unexpected trigger, permissions or jobs")
    if not is_grade(cell):
        fields={"wave","instance","policy","ticket","expected_sha","budget"}
        call=triggers["workflow_call"]
        dispatch=triggers["workflow_dispatch"]
        guard=spec["jobs"]["study"]["if"]
        if (set(call)!={"inputs","secrets"} or set(dispatch["inputs"])!=fields
                or call["inputs"]!={field:{"type":"string","required":True} for field in fields}
                or call["secrets"]!={"DEEPSEEK_API_KEY":{"required":True}}
                or "github.event_name == 'workflow_dispatch'" not in guard or "github.sha == inputs.expected_sha" not in guard
                or any(f"github.workflow_ref == '{REPO}/{path}@refs/heads/main'" not in guard
                       for path in (AGENT,adaptive.WORKFLOW))):
            raise ValueError("Unexpected reusable workflow interface or caller")
    for name,j in spec["jobs"].items():
        if (j["runs-on"]!="ubuntu-24.04" or j.get("strategy") or type(j["timeout-minutes"]) is not int
                or not 0<j["timeout-minutes"]<=limits(cell)[name]):
            raise ValueError("Workflow requires resources outside the reservation")


def reviewed_head(cell, protocol):
    import yaml
    owner=json.loads(subprocess.run(["gh","api","user"],capture_output=True,check=True,timeout=60).stdout)["login"]
    repo=json.loads(subprocess.run(["gh","api","repos/"+REPO],capture_output=True,check=True,timeout=60).stdout)
    if (owner!=OWNER or repo["owner"]["login"]!=OWNER or repo["id"]!=REPO_ID or repo["full_name"]!=REPO
            or repo["private"] or repo["fork"] or repo["default_branch"]!="main"):
        raise ValueError("The authenticated owner of the registered public repository is required")
    if not is_grade(cell):
        known={s["name"] for s in adaptive.github("actions/secrets?per_page=100")["secrets"]}
        if "DEEPSEEK_API_KEY" not in known:
            raise ValueError("Model secret is unavailable")
    keys=STORE/"keys"
    git=["git","-C",str(ROOT)]
    if not (keys/"archive.key").is_file():
        raise ValueError("Local archive decryption material unavailable")
    subprocess.run([*git,"cat-file","-e","HEAD:experiments/archive-recipients/archive.pem"],check=True)
    sha=subprocess.check_output([*git,"rev-parse","HEAD"],text=True).strip()
    if sha!=adaptive.github("git/ref/heads/main")["object"]["sha"]:
        raise ValueError("Reviewed local revision differs from public main")
    if json.loads(subprocess.check_output([*git,"show","HEAD:experiments/decision-protocol.json"]))!=protocol:
        raise ValueError("Decision registration is not committed")
    shared=[workflow(cell),"scripts/evaluate.sh","scripts/official_evaluation.py","scripts/study_tasks.py",
            "scripts/study_archive.py","requirements","experiments/archive-recipients/archive.pem",
            "experiments/tasks.json","experiments/context-tasks.json","experiments/adaptive-tasks.json"]
    if cell["wave"]=="validation":
        manifest="experiments/decision-tasks.json"
        selection_path="experiments/decision-selection.json"
        frozen=json.loads(subprocess.check_output([*git,"show","HEAD:"+selection_path]))
        if frozen["frozen_policy"] not in POLICIES-{"full"} or cell["policy"] not in {"full",frozen["frozen_policy"]}:
            raise ValueError("Independent arm differs from the frozen decision")
        for name,digest in frozen["implementation_sha256"].items():
            content=subprocess.check_output([*git,"cat-file","blob","HEAD:"+name])
            if hashlib.sha256(content).hexdigest()!=digest:
                raise ValueError("Frozen algorithm differs at "+name)
        shared.extend((manifest,selection_path))
    guarded=shared+(["scripts/terminal_candidates.py","experiments/terminal-candidates.json","harness/checkpoint.py"]
                    if is_grade(cell) else ["harness","scripts/infer.py","scripts/deepseek_model.py","scripts/decision_study.py",
                                            "scripts/adaptive_study.py","scripts/sample_runner.py","scripts/requests_fixture.py",
                                            "tests/test_recovery.py","tests/test_execution.py","tests/test_runtime.py"])
    subprocess.run([*git,"diff","--quiet","HEAD","--",*guarded,"scripts/decision_study.py"],check=True)
    spec=yaml.safe_load(subprocess.check_output([*git,"show","HEAD:"+workflow(cell)]))
    check_workflow(spec,cell)
    trees=subprocess.check_output([*git,"ls-tree","-r",sha,"--",*guarded])
    spec_bytes=json.dumps(protocol["waves"][cell["wave"]],sort_keys=True,separators=(",",":")).encode()
    return sha,hashlib.sha256(trees+spec_bytes).hexdigest()


def submit(row):
    fields={k:row[k] for k in ("wave","instance","policy","ticket")}
    fields["expected_sha"]=row["sha"]
    if is_grade(row):
        fields.update(source_run=row["source_run"],candidate_sha256=row["candidate_sha256"])
    else:
        fields["budget"]=row["budget"]
    args=[item for k,v in fields.items() for item in ("-f",f"{k}={v}")]
    try:
        p=subprocess.run(["gh","workflow","run",Path(workflow(row)).name,"-R",REPO,"--ref","main",*args],
                         capture_output=True,text=True,timeout=60)
    except subprocess.TimeoutExpired:
        row["dispatch_result"]="timeout; GET lookup only"
        return
    row["dispatch_result"]=f"gh exit {p.returncode}"
    m=re.search(r"/actions/runs/(\d+)\b",p.stdout)
    if m and p.returncode==0:
        row["run"]=int(m[1])


def candidate_stats(folder,row):
    if any((folder/k).is_file() for k in ("prediction.zip","inference-evidence.zip")):
        raise ValueError("Scoring-only run contains unexpected inference evidence")
    status="unscored"
    evidence=base.zip_text(folder/"evaluation.zip","evidence/candidate-audit.json")
    audit=json.loads(evidence) if evidence else {}
    if audit:
        if (audit["source_run"]!=row["source_run"] or audit["candidate_sha256"]!=row["candidate_sha256"]
                or audit["instance_id"]!=row["instance"] or audit["original_status"]!="empty_patch"):
            raise ValueError("Terminal candidate source mismatch")
        if audit.get("applied_prediction_verified") is True:
            status=audit["candidate_official_status"]
            if status not in ("resolved","unresolved") or audit["official_applied_sha256"]!=row["candidate_sha256"]:
                raise ValueError("Unsupported or inconsistent terminal score")
            target=f"logs/run_evaluation/prediction-{row['run']}-1/runtime-candidate/{row['instance']}/patch.diff"
            with ZipFile(folder/"evaluation.zip") as z:
                applied=z.read(target)
            if len(applied)!=audit["candidate_bytes"] or hashlib.sha256(applied).hexdigest()!=row["candidate_sha256"]:
                raise ValueError("Officially applied candidate bytes differ from preregistration")
    return dict(status=status,candidate_audit=audit,model_calls=0,estimated_cny="0",held_cny="0",uncertain=False)


def refresh(row):
    if not row.get("run"):
        row["run"]=lookup_ticket(row)
        if not row["run"]:
            if time.time()-row["created_at"]>300:
                raise RuntimeError("Unmatched persistent intent; inspect the first dispatch, do not resend")
            return
    run=adaptive.github("actions/runs/"+str(row["run"]))
    trusted_run(run,row)
    if run["status"]!="completed":
        return
    folder=STORE/str(row["run"])
    if not (folder/"collection.json").is_file() or not base.read(folder/"collection.json")["complete"]:
        collect(run,root=STORE,study="terminal" if is_grade(row) else "decision")
    jobs=base.read(folder/"github-jobs.json")["jobs"]
    sec,minutes,_=base.budget_minutes(jobs,limits(row))
    if is_grade(row):
        result=candidate_stats(folder,row)
    else:
        result=base.analyze(folder,row,job_limits=limits(row),model_job="study")
        inf=folder/"inference-evidence.zip"
        status=json.loads(base.zip_text(inf,"status.json") or "{}")
        if "study_policy" in status and status["study_policy"]!=row["policy"]:
            raise ValueError("Archived agent policy differs from reservation")
        if not minutes and all(j["conclusion"]=="skipped" for j in jobs) and not status:
            result.update(uncertain=False,estimated_cny="0",held_cny="0",model_calls=0)
        events=[json.loads(l) for l in (base.zip_text(inf,"model_calls.jsonl") or "").splitlines()]
        adaptive.reconcile_cost(result,events)
    if run["head_sha"]!=row["sha"] and (minutes or result["model_calls"]):
        raise ValueError("Unreviewed revision executed")
    result.update(head_sha=run["head_sha"],conclusion=run["conclusion"],runner_seconds=sec,
                  rounded_job_minutes=minutes,held_minutes=minutes,state="finished")
    row.update(result)
    print(f"Archived {row['run']} {row['wave']} {row['status']}",flush=True)


@contextmanager
def ledger_lock(path, *, timeout=120):
    """Wait only for another local controller's nonblocking sidecar lock."""
    deadline=time.monotonic()+timeout
    with ExitStack() as stack:
        while True:
            try:
                stack.enter_context(_locked(path))
                break
            except OSError as exc:
                # msvcrt.locking reports EACCES. An open() permission failure has a filename.
                if exc.filename is not None or exc.errno not in (errno.EACCES,errno.EAGAIN,errno.EWOULDBLOCK):
                    raise
                remaining=deadline-time.monotonic()
                if remaining<=0:
                    raise TimeoutError(f"Decision ledger busy for {timeout:g} seconds") from exc
                time.sleep(min(.5,remaining))
        yield


def drive(wave,parallel=2,limit=None,once=False):
    STORE.mkdir(parents=True,exist_ok=True)
    initial={r["ticket"] for r in base.read(LEDGER)} if LEDGER.exists() else set()
    failures=0
    while True:
        try:
            with ledger_lock(LEDGER):
                rows=base.read(LEDGER) if LEDGER.exists() else []
                for r in rows:
                    if r["state"]!="finished":
                        refresh(r)
                        base.save(LEDGER,rows)
                active=[r for r in rows if r["state"]!="finished"]
                if wave:
                    protocol=base.read(PROTOCOL)
                    done={r["ticket"] for r in rows}
                    pending=[c for c in plan(protocol,wave,rows) if c["ticket"] not in done]
                    if limit is not None:
                        used=sum(r["wave"]==wave and r["ticket"] not in initial for r in rows)
                        pending=pending[:max(0,limit-used)]
                    if not pending and not active:
                        return
                    if pending and len(active)<parallel and all(r.get("run") for r in active):
                        sha,fingerprint=reviewed_head(pending[0],protocol)
                        for cell in pending[:parallel-len(active)]:
                            cash,clock=available(rows)
                            cost,minutes=reservation(cell)
                            if active and (cash<cost or clock<minutes):
                                break
                            row=reserve(rows,cell,sha,parallel,fingerprint)
                            if lookup_ticket(row):
                                raise RuntimeError("Remote run exists without its local reservation")
                            base.save(LEDGER,rows)
                            submit(row)  # Persist before and after the only POST.
                            base.save(LEDGER,rows)
                            active.append(row)
                            print(f"Reserved {row['wave']} {row['instance']} {row.get('run',row['ticket'])}",flush=True)
                            if not row.get("run"):
                                break
                if once or not active:
                    return
            failures=0
            time.sleep(20)
        except (subprocess.CalledProcessError,subprocess.TimeoutExpired) as e:
            failures+=1
            if failures>=6 or not adaptive.temporary_read_failure(e):
                raise
            time.sleep(min(45,5*failures))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    subs=p.add_subparsers(dest="command",required=True)
    d=subs.add_parser("drive")
    d.add_argument("wave")
    d.add_argument("--parallel",type=int,choices=(1,2,3,4),default=2)
    d.add_argument("--limit",type=int)
    d.add_argument("--once",action="store_true")
    subs.add_parser("watch").add_argument("--once",action="store_true")
    subs.add_parser("status")
    ck=subs.add_parser("check-input")
    for name in ("wave","instance","policy","ticket","budget"):
        ck.add_argument(name)
    ck.add_argument("--source-run",type=int)
    ck.add_argument("--candidate-sha256")
    h=subs.add_parser("handoff")
    h.add_argument("instance")
    h.add_argument("source",type=Path)
    h.add_argument("destination",type=Path)
    a=p.parse_args()
    if a.command=="status":
        rows=base.read(LEDGER) if LEDGER.exists() else []
        print(f"{sum(r['state']=='finished' for r in rows)}/{len(rows)} archived, remaining {available(rows)}")
    elif a.command=="check-input":
        registered_input(a.wave,a.instance,a.policy,a.ticket,a.budget,a.source_run,a.candidate_sha256)
    elif a.command=="handoff":
        handoff(a.instance,a.source,a.destination)
    else:
        if getattr(a,"limit",None) is not None and a.limit<1:
            p.error("Positive limit required")
        drive(getattr(a,"wave",None),getattr(a,"parallel",2),getattr(a,"limit",None),a.once)


if __name__=="__main__":
    main()
