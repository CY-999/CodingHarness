"""Reconcile the decision experiment from local archives and apply its registered selection rule."""
import argparse
from collections import Counter
from decimal import Decimal
import gzip
import hashlib
import json
from pathlib import Path
import re
from statistics import median
import subprocess
from zipfile import ZipFile

from harness.context import make_policy
from harness.replay import wire_messages
from scripts.adaptive_report import prediction_audit, sampled_resources
from scripts.context_study import ROOT, diagnostics, duration, read, save
from scripts.decision_study import LEDGER, PROTOCOL, STORE, candidate_stats, ticket
from scripts.deepseek_model import compact, peak_cost, read_usage
from scripts.repository import run_url
from scripts.study_report import table


SCORED = {"resolved", "unresolved", "empty_patch"}
METRICS = ("model_calls", "tool_calls", "cny")
OLD_STORES = tuple(ROOT/"artifacts"/s for s in ("context-study", "adaptive-study"))
ALGORITHM_FILES = ("harness/budget.py","harness/checkpoint.py","harness/context.py","harness/decision.py",
                   "harness/execution.py","harness/git_capture.py","harness/runtime.py","scripts/infer.py",
                   "scripts/deepseek_model.py")
SPHINX_SOURCE_RUN, SPHINX_DONOR_RUN = 46823398036, 46823527341


def check(condition, message):
    if not condition:
        raise ValueError(message)


def verify_files(folder, row):
    manifest = read(folder/"collection.json")
    meta = manifest["identity"]
    check(manifest["complete"] and meta["run_id"] == row["run"] and meta["head_sha"] == row["sha"],
          "Archive belongs to a different run")
    for name, digest in manifest["sha256"].items():
        with (folder/name).open("rb") as stream:
            check(hashlib.file_digest(stream, "sha256").hexdigest() == digest, f"Invalid {name}")


def lines(z, name):
    return [json.loads(line) for line in z.read(name).splitlines()] if name in z.namelist() else []


def official_candidate(folder,row):
    result=candidate_stats(folder,row)
    check(result["status"]==row["status"] and row["model_calls"]==0,"Candidate grade differs")
    if result["status"] not in ("resolved","unresolved"):
        outcome={}
        diagnostic={}
        path=folder/"evaluation.zip"
        if path.is_file():
            with ZipFile(path) as z:
                if "evidence/outcome.json" in z.namelist():
                    outcome=json.loads(z.read("evidence/outcome.json"))
                    check(outcome["instance_id"]==row["instance"],"Unscored outcome refers to another instance")
                prefix=f"logs/run_evaluation/prediction-{row['run']}-1/runtime-candidate/{row['instance']}/"
                if prefix+"run_instance.log" in z.namelist():
                    log=z.read(prefix+"run_instance.log").decode("utf8","replace")
                    duration=re.search(r"timed out after (\d+)\s*s",log,re.I)
                    diagnostic["test_timeout_seconds"]=int(duration[1]) if duration else None
                if prefix+"test_output.txt" in z.namelist():
                    diagnostic["test_output_bytes"]=z.getinfo(prefix+"test_output.txt").file_size
                diagnostic["instance_report_present"]=prefix+"report.json" in z.namelist()
        return dict(result["candidate_audit"],failure_reason=outcome.get("failure_reason"),official_status=outcome.get("official_status"),
                    diagnostic=diagnostic,resources=sampled_resources(folder)["evaluation"])
    case=row["instance"]
    run=f"prediction-{row['run']}-1"
    prefix=f"logs/run_evaluation/{run}/runtime-candidate/{case}/"
    with ZipFile(folder/"evaluation.zip") as z:
        summary=json.loads(z.read(f"evidence/runtime-candidate.{run}.json"))
        detail=json.loads(z.read(prefix+"report.json"))[case]
        outcome=json.loads(z.read("evidence/outcome.json"))
    check(summary["total_instances"]==1 and summary["submitted_ids"]==summary["completed_ids"]==[case]
          and summary[row["status"]+"_ids"]==[case] and detail["patch_successfully_applied"] is True
          and detail["resolved"]==(row["status"]=="resolved") and outcome["instance_id"]==case
          and outcome["official_status"]==row["status"] and outcome["has_test_output"],
          "Candidate score and official raw reports differ")
    return dict(result["candidate_audit"],official_flags=[n for n in ("infra_failure_ids","ambiguous_failure_ids")
                                                         if case in summary.get(n,[])],
                official_tests={kind:{k:len(v) for k,v in values.items()} for kind,values in detail["tests_status"].items()})


def audit_agent(folder, row):
    """Match every billed call to the original provider input and replay all selected views."""
    verify_files(folder, row)
    with ZipFile(folder/"inference-evidence.zip") as z:
        trajectory = json.loads(z.read("trajectory.json"))
        status = json.loads(z.read("status.json"))
        cp = json.loads(z.read("checkpoint.json"))["state"]
        tools = lines(z, "tools.jsonl")
        events = lines(z, "model_calls.jsonl")
        with gzip.open(z.open("request_views.jsonl.gz"),"rt",encoding="utf8") as f:
            views = [json.loads(line) for line in f]
    check(status["instance_id"] == row["instance"] and status["study_policy"] == row["policy"]
          and status["exit_status"] == row["termination"] and len(tools) == row["tool_calls"], "Agent identity or counts differ")
    cfg = trajectory["info"]["config"]
    contract = {k:status[k] for k in ("base_commit","image","runtime_options")}
    contract.update(model={k:cfg["model"][k] for k in ("model_name","model_kwargs","max_tokens","max_calls",
                                                        "context_upper_limit","per_task_budget_cny")},
                    agent={k:cfg["agent"][k] for k in ("step_limit","wall_time_limit_seconds","cost_limit")},
                    tool_timeout=cfg["environment"]["timeout"])
    model = make_policy(row["policy"])
    messages = trajectory["messages"]
    answers = [(i,m) for i,m in enumerate(messages) if "response" in m.get("extra",{})]
    reserves = [r for r in events if r["event"]=="reserved"]
    settled = [r for r in events if r["event"]=="settled"]
    check(len(answers)==len(reserves)==len(settled)==len(views)==row["model_calls"], "Incomplete billed request evidence")
    timeouts, notes, restored = [], {}, cp.get("workspace_recovery")
    proved = 0
    for t in tools:
        if not t.get("timed_out"):
            continue
        recovery = t.get("recovery")
        if t["status"] == "timeout_recovered":
            check(recovery and recovery == restored and recovery["container"] != recovery["previous_container"]
                  and recovery["container"] == cp["identity"]["workspace_id"], "Unverified container replacement")
            check(recovery["workspace_stamp"]["head"] == status["base_commit"]
                  and cp["actions"][recovery["action_id"]]["action"]["command"] == t["command"],
                  "Unverified restored action or source revision")
            proved += 1
        timeouts.append(dict(tool_index=t["index"], command_sha256=hashlib.sha256(t["command"].encode()).hexdigest(),
                        source=t.get("timeout_source"), seconds=t.get("elapsed_seconds"), status=t["status"],
                        refusal=t.get("recovery_refused",t.get("recovery_failure_type")),
                        restored_patch=(recovery or {}).get("workspace_stamp",{}).get("patch_sha256")))
    check(proved == int(bool(restored)), "Checkpoint and recovery count differ")
    usage = Counter()
    costs = Decimal(0)
    fingerprints,models = set(),set()
    wires,actions = [],[]
    previous = []
    first_recovery_feedback = None
    for n,((i,answer),view,res,receipt) in enumerate(zip(answers,views,reserves,settled),1):
        payload = view["payload"]
        sent = payload["messages"]
        digest = hashlib.sha256(compact(payload)).hexdigest()
        check(n==view["call"]==res["call"]==receipt["call"] and res["purpose"]==view["purpose"]=="agent"
              and digest==res["wire_sha256"] and receipt["response_id"]==answer["extra"]["response"]["id"],
              "Wire reservation or settlement mismatch")
        canonical = wire_messages(messages[:i])
        selected = wire_messages(model.select(messages[:i]))
        check(sent==selected and len(sent)==len(canonical) and sent[:len(previous)]==previous,
              "Request projection or prefix differs from replay")
        previous = sent
        for orig,shown in zip(canonical,sent):
            if orig==shown:
                continue
            check(orig.get("role")=="tool" and dict(shown,content=orig["content"])==orig
                  and shown["content"].startswith(orig["content"]), "Evidence removed or protocol changed")
            added=shown["content"][len(orig["content"]):]
            marker=re.fullmatch(r"\n\[Decision state (blocked_test|stalled|delivery_window)\] [^\n]+",added)
            check(marker is not None,"Unregistered decision intervention")
            notes.setdefault(shown["tool_call_id"],dict(call=n,kind=marker[1],tool_call_id=shown["tool_call_id"]))
        if proved and first_recovery_feedback is None:
            event=next(t for t in tools if t.get("status")=="timeout_recovered")
            action=cp["actions"][restored["action_id"]]["action"]
            if any(m["role"]=="tool" and m["tool_call_id"]==action["tool_call_id"]
                   and event["visible_feedback"].strip() in m["content"] for m in sent):
                first_recovery_feedback=n
        wires.append(digest)
        actions.append(hashlib.sha256(compact([a["command"] for a in answer["extra"].get("actions",[])])).hexdigest())
        u=read_usage(receipt)
        check(answer["extra"]["response"]["usage"]==receipt["usage"],"Trajectory usage mismatch")
        usage.update({k:u[k] for k in ("prompt_tokens","completion_tokens","prompt_cache_hit_tokens",
                                      "prompt_cache_miss_tokens","total_tokens")})
        check(receipt["cost_estimate_cny"] is not None,"Unsettled model charge")
        costs+=Decimal(receipt["cost_estimate_cny"])
        models.add(receipt["response_model"])
        fingerprints.add(receipt.get("system_fingerprint"))
    check(all(usage[k]==val for k,val in row["usage"].items()) and costs==Decimal(row["estimated_cny"]),
          "Receipt totals and reconciled ledger differ")
    audit=prediction_audit(folder,row)
    check(audit["verified"] is True or (row["status"]=="unscored" and audit["state"]=="unscored"),
          "Official prediction bytes or status could not be verified")
    details=diagnostics(folder,row["instance"])
    low=peak_cost(usage["prompt_cache_hit_tokens"],usage["prompt_cache_miss_tokens"],usage["completion_tokens"])/2
    return dict(instance=row["instance"],policy=row["policy"],run=row["run"],sha=row["sha"],
                status=row["status"],
                termination=row["termination"],model_calls=len(views),tool_calls=len(tools),usage=dict(usage),
                cny=str(costs),fixed_offpeak_cny=str(low),peak_prompt=row["peak_prompt"],seconds=row["workflow_seconds"],
                low_yield_repeats=low_yield(tools),rounded_minutes=row["rounded_job_minutes"],empty=row["empty_patch"],
                candidate_bytes=details["candidate_bytes"],prediction=audit,official_tests=details["official_test_counts"],
                official_flags=details["official_flags"],resources=sampled_resources(folder),
                contract=contract,models=sorted(models),fingerprints=sorted(fingerprints,key=str),wires=wires,actions=actions,
                timeouts=timeouts,recovered=proved,recovery_feedback_call=first_recovery_feedback,
                notes=list(notes.values()),triggers=proved+len(notes),prefix_kept=max(0,len(views)-1),
                pytest_receipts=dict(Counter(t["pytest_result"] for t in tools if t.get("pytest_result") not in (None,"unattributed"))))


def low_yield(tools):
    # This deliberately narrow proxy only compares consecutive ordinary completed commands.
    return sum(a["status"]==b["status"]=="completed" and
               (a["command"],a["stdout"],a["stderr"],a["returncode"])==(b["command"],b["stdout"],b["stderr"],b["returncode"])
               for a,b in zip(tools,tools[1:]))


def match_grade_inputs(a,b,raw_a,raw_b,grade_a,grade_b):
    check(a["instance"]==b["instance"] and a["sha"]==b["sha"] and a["contract"]==b["contract"]
          and grade_a==grade_b,"Scoring case, source revision or environment differs")
    check(raw_a==raw_b,"Original prediction JSONL bytes differ")
    records=[json.loads(line) for line in raw_a.splitlines() if line.strip()]
    check(len(records)==1 and set(records[0])=={"instance_id","model_name_or_path","model_patch"}
          and records[0]["instance_id"]==a["instance"] and records[0]["model_name_or_path"]=="deepseek-flash"
          and isinstance(records[0]["model_patch"],str) and records[0]["model_patch"],"Unexpected scoring input")
    return records[0]["model_patch"].encode()


def original_abort(folder):
    with ZipFile(folder/"evaluation.zip") as z:
        check(not any(n.endswith("/report.json") or (n.startswith("evidence/") and ".prediction-" in n)
                      for n in z.namelist()),"The source run contains an official case report")
        raw=z.read("evidence/run.log").decode("utf8","replace")
    check("terminate called without an active exception" in raw and "exit_code=134" in raw
          and re.search(r"(?m)^\S+ dataset\s*$",raw),"Original scoring abort diagnosis differs")
    job,=read(folder/"github-jobs.json")["jobs"]
    spans={s["name"]:duration(s["started_at"],s["completed_at"]) for s in job["steps"]
           if s["name"] in ("Run context agent","Score isolated submitted patch")}
    return dict(reason="dataset_native_abort_exit_134",inference_step_seconds=spans["Run context agent"],
                failed_grade_step_seconds=spans["Score isolated submitted patch"])


def equivalent_score(source,donor):
    """Check both real grading inputs against the one independently completed official grading."""
    check((source["run"],donor["run"])==(SPHINX_SOURCE_RUN,SPHINX_DONOR_RUN)
          and source["instance"]=="sphinx-doc__sphinx-8713" and source["status"]=="unscored"
          and source["termination"]==donor["termination"]=="Submitted"
          and source["policy"]=="execution-recovery" and donor["policy"]=="full"
          and donor["status"] in ("resolved","unresolved") and donor["prediction"]["verified"],"Unexpected score donor or target")
    def inputs(r):
        folder=STORE/str(r["run"])
        gh=read(folder/"github-run.json")
        check(gh["path"]==".github/workflows/decision-study.yml" and gh["head_sha"]==r["sha"],"Different workflow")
        with ZipFile(folder/"prediction.zip") as z:
            prediction=z.read("prediction.jsonl")
        with ZipFile(folder/"evaluation.zip") as z:
            log=z.read("evidence/run.log").decode("utf8","replace")
        headers=re.findall(r"(?m)^commit=(\S+) run=(\S+) instance=(\S+) dataset_revision=(\S+) image=(\S+)$",log)
        check(len(headers)==1 and headers[0][:3]==(r["sha"],f"prediction-{r['run']}-1",r["instance"]),
              "Invalid grading manifest")
        dataset,image=headers[0][3:]
        check(re.fullmatch(r"[a-f0-9]{40}",dataset) and re.search(r"@sha256:[a-f0-9]{64}$",image),"Unpinned dataset or image")
        return prediction,dict(workflow=gh["path"],dataset=dataset,image=image)
    ra,ea=inputs(source)
    rb,eb=inputs(donor)
    original=match_grade_inputs(source,donor,ra,rb,ea,eb)
    prefix=f"logs/run_evaluation/prediction-{donor['run']}-1/deepseek-flash/{donor['instance']}/"
    with ZipFile(STORE/str(donor["run"])/"evaluation.zip") as z:
        applied=z.read(prefix+"patch.diff")
        tests=z.read(prefix+"test_output.txt")
        outcome=json.loads(z.read("evidence/outcome.json"))
    check(applied==original and tests and outcome["has_test_output"] and outcome["official_status"]==donor["status"]
          and outcome["instance_id"]==donor["instance"],"Independent actual patch, test output or grade differs")
    scorer_files=(ea["workflow"],"scripts/evaluate.sh","scripts/official_evaluation.py","requirements/evaluation.txt")
    return dict(source_run=source["run"],donor_run=donor["run"],status=donor["status"],sha=source["sha"],
                grading_manifest_sha256=hashlib.sha256(compact(ea)).hexdigest(),
                grader_sha256={p:hashlib.sha256(git_blob(source["sha"],p)).hexdigest() for p in scorer_files},
                prediction_jsonl_sha256=hashlib.sha256(ra).hexdigest(),applied_patch_sha256=hashlib.sha256(applied).hexdigest(),
                test_output_sha256=hashlib.sha256(tests).hexdigest())


def totals(rows):
    return {"n":len(rows), "solved":sum(r["status"]=="resolved" for r in rows),
            **{k:sum(r[k] for r in rows) for k in ("model_calls","tool_calls","rounded_minutes","seconds","recovered","triggers","low_yield_repeats")},
            "empty":sum(r["empty"] for r in rows),"timeouts":sum(len(r["timeouts"]) for r in rows),
            "peak_prompt":max((r["peak_prompt"] for r in rows),default=None),
            "cny":str(sum((Decimal(r["cny"]) for r in rows),Decimal(0))),
            "fixed_offpeak_cny":str(sum((Decimal(r["fixed_offpeak_cny"]) for r in rows),Decimal(0))),
            "usage":dict(sum((Counter(r["usage"]) for r in rows),Counter()))}


def screen(candidate, control, rules):
    if not candidate["n"] or candidate["n"]!=control["n"]:
        return "incomplete"
    if candidate["triggers"]<rules["minimum_observed_trigger"]:
        return "no_trigger"
    solved,base=candidate["solved"],control["solved"]
    if solved<base or (solved>base and base==0):
        return "lower_resolution" if solved<base else "undefined_per_solve_control"
    upper=1+Decimal(rules["max_other_increase"])
    lower=1-Decimal(rules["min_cost_or_calls_reduction"])
    c={k:Decimal(str(candidate[k])) for k in METRICS}
    b={k:Decimal(str(control[k])) for k in METRICS}
    c_scale, b_scale = (base, solved) if solved>base else (1,1)
    if any(c[k]*c_scale>b[k]*upper*b_scale for k in METRICS):
        return "efficiency_regression"
    if solved>base:
        return "qualified"
    return "qualified" if any(b[k]>0 and c[k]<=b[k]*lower for k in ("model_calls","cny")) else "no_gain"


def paired(candidate,control):
    check(candidate["instance"]==control["instance"],"Incorrect pair")
    check(candidate["contract"]==control["contract"] and candidate["models"]==control["models"],
          "Task, model, resource limit or runtime contract differs")
    check(candidate["wires"][0]==control["wires"][0],"First request differs across comparison arms")
    def first_difference(a,b):
        for i,(x,y) in enumerate(zip(a,b),1):
            if x!=y:
                return i
        return None
    return dict(instance=candidate["instance"],first_action_difference=first_difference(candidate["actions"],control["actions"]),
                first_request_difference=first_difference(candidate["wires"],control["wires"]),
                overlapping_calls=min(len(control["wires"]),len(candidate["wires"])),
                extra_candidate_calls=max(0,len(candidate["wires"])-len(control["wires"])),
                extra_control_calls=max(0,len(control["wires"])-len(candidate["wires"])),
                same_fingerprints=candidate["fingerprints"]==control["fingerprints"],
                resolution_delta=int(candidate["status"]=="resolved")-int(control["status"]=="resolved"),
                model_call_delta=candidate["model_calls"]-control["model_calls"],
                tool_call_delta=candidate["tool_calls"]-control["tool_calls"],
                seconds_delta=candidate["seconds"]-control["seconds"],
                cost_delta=str(Decimal(candidate["cny"])-Decimal(control["cny"])),
                fixed_offpeak_cost_delta=str(Decimal(candidate["fixed_offpeak_cny"])-Decimal(control["fixed_offpeak_cny"])))


def choose(qualified, groups):
    if len(qualified)<=1:
        return next(iter(qualified),"full")
    common=set.intersection(*[{r["instance"] for r in groups[arm]} for arm in qualified])
    check(bool(common),"No common comparison instances")
    def key(arm):
        t=totals([r for r in groups[arm] if r["instance"] in common])
        n=t["solved"]
        return (-n,*(Decimal(str(t[k]))/n if n else Decimal("Infinity") for k in ("cny","model_calls","tool_calls")),
                arm!="execution-recovery")
    return min(qualified,key=key)


def comparison(spec, measured, controls, rules):
    arms=sorted({c["policy"] for c in spec["cells"] if c["policy"]!="full"})
    comparisons,groups={},{}
    for arm in arms:
        expected=[c["instance"] for c in spec["cells"] if c["policy"]==arm]
        check(len(expected)==len(set(expected)), "Duplicate instance within comparison")
        cr,br,pairs,missing=[],[],[],[]
        for instance in expected:
            c,b=measured.get((instance,arm)),controls.get(instance)
            if c is None or b is None or c["status"] not in SCORED or b["status"] not in SCORED:
                missing.append(instance)
                continue
            pairs.append(paired(c,b))
            cr.append(c)
            br.append(b)
        groups[arm]=cr
        a,b=totals(cr),totals(br)
        result="incomplete" if missing else screen(a,b,rules)
        comparisons[arm]=dict(candidate=a,control=b,pairs=pairs,missing=missing,expected=len(expected),screen=result)
        if pairs:
            for metric in ("model_call_delta","tool_call_delta","cost_delta","fixed_offpeak_cost_delta","seconds_delta"):
                deltas=[Decimal(str(p[metric])) for p in pairs]
                sensitivity=[sum(deltas)-d for d in deltas] if len(deltas)>1 else []
                comparisons[arm][metric]={"median":str(median(deltas)),
                                          "leave_one_total_range":[str(min(sensitivity)),str(max(sensitivity))] if sensitivity else []}
    winner=choose([a for a,v in comparisons.items() if v["screen"]=="qualified"],groups)
    return comparisons, (None if any(v["missing"] for v in comparisons.values()) or not arms else winner)


def git_blob(revision,path):
    check(re.fullmatch(r"[a-f0-9]{40}",revision) is not None,"Incomplete experiment commit")
    return subprocess.check_output(["git","-C",str(ROOT),"-c","safe.directory="+ROOT.as_posix(),
                                    "cat-file","blob",revision+":"+path])


def discovery_freeze(data, protocol):
    cells=protocol["waves"]["discovery"]["cells"]
    observed=[r for r in data["agents"] if r["wave"]=="discovery"]
    keyed={(r["instance"],r["policy"]):r for r in observed}
    registered=[(c["instance"],c["policy"]) for c in cells]
    check(len(registered)==len(set(registered))==len(keyed)==len(observed)==7 and set(registered)==set(keyed)
          and all(r["status"] in SCORED for r in observed), "Seven complete preregistered agent scores are required")
    historical={r["instance"]:r for r in data["historical"]}
    check({i:r["run"] for i,r in historical.items()}==protocol["historical_full"], "Historical control differs")
    comparisons,winner=comparison(protocol["waves"]["discovery"],keyed,historical,protocol["selection"])
    check(winner is not None and winner==data["discovery_choice"], "Discovery selection is unavailable or inconsistent")
    check(not any(r.get("wave")=="validation" for r in data["agents"]) and
          not any(r["wave"]=="validation" and r["reason"]!="not_dispatched" for r in data["pending"]),
          "Cannot freeze after independent validation was dispatched")
    revisions={r["sha"] for r in observed}
    check(len(revisions)==1,"Discovery arms used different source commits")
    revision=revisions.pop()
    frozen=json.loads(git_blob(revision,"experiments/decision-protocol.json"))
    check(all(frozen[k]==protocol[k] for k in ("historical_full","selection","baseline_revision"))
          and frozen["waves"]["discovery"]==protocol["waves"]["discovery"], "Original discovery protocol differs")
    return dict(frozen_policy=winner,implementation_commit=revision,baseline_revision=protocol["baseline_revision"],
                implementation_sha256={path:hashlib.sha256(git_blob(revision,path)).hexdigest() for path in ALGORITHM_FILES},
                rules=protocol["selection"],historical_full=protocol["historical_full"],
                discovery_runs=[{k:keyed[pair][k] for k in ("instance","policy","run","status")} for pair in registered],
                comparisons=comparisons)


def verify_validation_source(revision, winner, discovery, registration):
    freeze=json.loads(git_blob(revision,"experiments/decision-selection.json"))
    spec=json.loads(git_blob(revision,"experiments/decision-protocol.json"))["waves"]["validation"]
    check(freeze["frozen_policy"]==winner and spec==registration
          and {r["sha"] for r in discovery}=={freeze["implementation_commit"]}
          and {(r["instance"],r["policy"],r["run"],r["status"]) for r in discovery}==
              {(r["instance"],r["policy"],r["run"],r["status"]) for r in freeze["discovery_runs"]},
          "Validation registration or selection differs from the actual discovery evidence")
    hashes={path:hashlib.sha256(git_blob(revision,path)).hexdigest() for path in ALGORITHM_FILES}
    check(hashes==freeze["implementation_sha256"],"Validation changed the frozen implementation")


def write_freeze(selection,path):
    # Exclusive creation keeps an archived selection immutable across later invocations.
    payload=json.dumps(selection,indent=2,ensure_ascii=False,allow_nan=False)+"\n"
    with path.open("x",encoding="utf8",newline="\n") as stream:
        stream.write(payload)


def recommendation(discovery,validation):
    if discovery is None:
        return "discovery_incomplete"
    if discovery=="full":
        return "retain_full_after_discovery"
    if validation is None:
        return "independent_comparison_incomplete"
    return "retain_full_after_validation" if validation=="full" else "validation_supports_selected_arm"


def analyze():
    protocol=read(PROTOCOL)
    ledger=read(LEDGER) if LEDGER.exists() else []
    check(len(ledger)==len({r["ticket"] for r in ledger}),"Duplicate dispatch ticket")
    historical={}
    for store in OLD_STORES:
        for row in read(store/"ledger.json"):
            if protocol["historical_full"].get(row["instance"])==row.get("run"):
                check(row["policy"]=="full" and row["instance"] not in historical,"Historical control mismatch")
                historical[row["instance"]]=audit_agent(store/str(row["run"]),row)
    check(set(historical)==set(protocol["historical_full"]),"A historical control is missing")
    registered={ticket(w,c):(w,c) for w,s in protocol["waves"].items() for c in s["cells"]}
    agents,candidates,pending=[],[],[]
    operations=[]
    for row in ledger:
        wave,cell=registered[row["ticket"]]
        check(wave==row["wave"] and all(row[k]==v for k,v in cell.items()), "Ledger does not match registered cell")
        if row["state"]!="finished":
            pending.append(dict(wave=wave,cell=cell,run=row.get("run"),reason=row["state"]))
            continue
        folder=STORE/str(row["run"])
        if wave=="candidate":
            verify_files(folder,row)
            audit=official_candidate(folder,row)
            candidates.append(dict(source=row["source_run"],instance=row["instance"],run=row["run"],
                                   sha256=row["candidate_sha256"],status=row["status"],minutes=row["rounded_job_minutes"],
                                   original_status="empty_patch",audit=audit))
        elif row.get("status") not in SCORED or row.get("uncertain") or row.get("uncertain_tariff"):
            reason=row.get("failure_reason") or row["status"]
            if row["run"]==SPHINX_SOURCE_RUN and row["status"]=="unscored" and not row.get("uncertain") and not row.get("uncertain_tariff"):
                abort=original_abort(folder)
                agents.append(dict(audit_agent(folder,row),wave=wave,original_failure=abort))
                reason=abort["reason"]
            pending.append(dict(wave=wave,cell=cell,run=row["run"],reason=reason))
        else:
            agents.append(dict(audit_agent(folder,row),wave=wave))
    seen={r["ticket"] for r in ledger}
    for k,(w,c) in registered.items():
        if k not in seen:
            (operations if w=="validation-regrade" else pending).append(dict(wave=w,cell=c,reason="not_dispatched"))
    comparisons={}
    winner=None
    validation_choice=None
    equivalent=None
    for wave in ("discovery","validation"):
        if wave not in protocol["waves"] or not protocol["waves"][wave].get("enabled",True):
            continue
        local={(r["instance"],r["policy"]):r for r in agents if r["wave"]==wave}
        controls=historical if wave=="discovery" else {i:r for (i,arm),r in local.items() if arm=="full"}
        c,selection=comparison(protocol["waves"][wave],local,controls,protocol["selection"])
        comparisons[wave]=c
        if wave=="discovery":
            winner=selection
        else:
            check(winner not in (None,"full") and set(c)=={winner},"Validation arm differs from discovery selection")
            for rev in {r["sha"] for r in ledger if r["wave"]=="validation"}:
                verify_validation_source(rev,winner,[r for r in agents if r["wave"]=="discovery"],protocol["waves"][wave])
            validation_choice=selection
            by_run={r["run"]:r for r in local.values()}
            if SPHINX_SOURCE_RUN in by_run and SPHINX_DONOR_RUN in by_run:
                source,donor=by_run[SPHINX_SOURCE_RUN],by_run[SPHINX_DONOR_RUN]
                identity=equivalent_score(source,donor)
                reused=dict(local)
                reused[source["instance"],source["policy"]]=dict(source,status=identity["status"])
                extra,alternate=comparison(protocol["waves"][wave],reused,controls,protocol["selection"])
                equivalent=dict(identity=identity,comparisons=extra,descriptive_choice=alternate)
    known=[r for r in ledger if r["state"]=="finished" and r.get("estimated_cny") is not None
           and not r.get("uncertain") and not r.get("uncertain_tariff")]
    held_money=sum((Decimal(r["held_cny"]) for r in ledger),Decimal(0))
    held_minutes=sum(r["held_minutes"] for r in ledger)
    return dict(discovery_choice=winner,validation_choice=validation_choice,recommendation=recommendation(winner,validation_choice),
                comparisons=comparisons,historical=list(historical.values()),agents=agents,
                candidates=candidates,pending=pending,operations=operations,equivalent_input=equivalent,stage_runs=len(ledger),
                validation_inference_runs=sum(r["wave"]=="validation" and r["state"]=="finished" for r in ledger),
                priced_completed_runs=len(known),known_cny=str(sum((Decimal(r["estimated_cny"]) for r in known),Decimal(0))),
                held_minutes=held_minutes,held_cny=str(held_money),
                available_minutes=protocol["runner_minutes"]-held_minutes,
                available_cny=str(Decimal(protocol["api_budget_cny"])-held_money),
                rounded_minutes=sum(r["rounded_job_minutes"] for r in ledger if r["state"]=="finished"))


def markdown(data):
    rows=data["historical"]+data["agents"]
    sections=["# Execution Recovery and Decision Policies by Instance","模型调用与 Token 取自已结算请求。费用按服务端用量及调用时段记录。"
              "所有已完成的配对均核对首请求、任务镜像、模型参数、预算、主动预测与官方评分。"]
    sections+=["## Model Submissions",table(["来源","实例","策略","官方状态","终态","模型 / 工具","输入 / 输出","命中 / 未命中",
                 "峰值输入","时段费用 ¥","统一低峰 ¥","工作流秒","恢复 / 超时","决策提示"],
                 [[r.get("wave","历史 Full"),r["instance"],r["policy"],f"[{r['status']}]({run_url(r['run'])})",
                   r["termination"],f"{r['model_calls']} / {r['tool_calls']}",f"{r['usage']['prompt_tokens']} / {r['usage']['completion_tokens']}",
                   f"{r['usage']['prompt_cache_hit_tokens']} / {r['usage']['prompt_cache_miss_tokens']}",r["peak_prompt"],r["cny"],r["fixed_offpeak_cny"],
                   r["seconds"],f"{r['recovered']} / {len(r['timeouts'])}",len(r["notes"])] for r in rows])]
    sections+=["## Independent Scoring of Terminal Candidates",table(["实例","原运行","候选 SHA-256","原主动结果","候选评分","评分异常","Runner 分钟"],
              [[r["instance"],r["source"],r["sha256"],r["original_status"],
                f"[{r['status']}]({run_url(r['run'])})",
                r["audit"].get("failure_reason"),r["minutes"]] for r in data["candidates"]])]
    scored=[r for r in data["candidates"] if r["status"] in ("resolved","unresolved")]
    passed=[r for r in scored if r["status"]=="resolved"]
    sections.append(f"已获官方逐题评分的候选补丁 {len(scored)} 份，其中 {len(passed)} 份通过。"
                    f"这批补丁来自 {len({r['instance'] for r in scored})} 个不同实例，"
                    f"至少一份候选通过的实例有 {len({r['instance'] for r in passed})} 个。原主动提交成绩保持单列。")
    groups=[]
    for wave,arms in data["comparisons"].items():
        for arm,stats in arms.items():
            for name,values in (("Full",stats["control"]),(arm,stats["candidate"])):
                groups.append([wave,arm,name,f"{values['n']}/{stats['expected']}",values["solved"],values["triggers"],
                               values["model_calls"],values["tool_calls"],values["cny"],stats["screen"]])
    sections+=["## Paired Policy Comparisons","开发筛选使用预注册门槛。独立配对沿用同一尺度作描述性对照，逐题结果保留于上表。",
               table(["批次","配对候选","策略","已配对 / 预注册","解决","触发","模型","工具","时段费用 ¥","筛选"],groups),
               {"discovery_incomplete":"开发配对尚不完整。",
                "retain_full_after_discovery":"开发配对完整，所有候选均未通过预注册条件，默认保留 Full。",
                "independent_comparison_incomplete":"开发样本选出了执行恢复策略，独立验证中有实例缺少一臂的官方评分。",
                "retain_full_after_validation":"独立配对完整，候选未通过筛选条件，默认保留 Full。",
                "validation_supports_selected_arm":"独立配对完整，候选通过筛选条件。"}[data["recommendation"]],
               f"已结算 {data['priced_completed_runs']}/{data['stage_runs']} 个已派发运行，已核实用量对应 ¥{data['known_cny']}。"
               f"Runner 合计 {data['rounded_minutes']} 分钟，按作业向上取整。"]
    if data["pending"]:
        sections+=["## Missing Independent Scores",table(["批次","实例","策略","状态"],[[r["wave"],r["cell"]["instance"],
            r["cell"]["policy"],r["reason"]] for r in data["pending"]])]
    if data["equivalent_input"]:
        extra=data["equivalent_input"]
        identity=extra["identity"]
        source=next(r for r in rows if r["run"]==identity["source_run"])
        failure=source["original_failure"]
        sections+=["## Comparison Using Identical Grading Inputs",
                   f"Sphinx 原运行 {source['run']} 模型步骤 {failure['inference_step_seconds']} 秒，提交了预测。"
                   f"首次评分步骤 {failure['failed_grade_step_seconds']} 秒，数据准备进程以 134 退出。该运行独立成绩为 unscored。"
                   f"另一臂运行 {identity['donor_run']} 的官方成绩为 {identity['status']}。两次原始预测 JSONL 的完整字节、"
                   f"任务、评测修订、镜像和环境参数一致，评分端实际应用补丁 SHA-256 为 {identity['applied_patch_sha256']}。"
                   f"下面按相同输入归并评分。效率统计覆盖 {data['validation_inference_runs']} 次独立推理的实际账本。",
                   table(["策略","配对数","解决","模型","工具","费用 ¥","Runner 分钟"],[
                       [arm,t["n"],t["solved"],t["model_calls"],t["tool_calls"],t["cny"],t["rounded_minutes"]]
                       for arm_type in ("control","candidate") for name,c in extra["comparisons"].items()
                       for arm,t in [("full" if arm_type=="control" else name,c[arm_type])]])]
    if data["operations"]:
        sections+=["## Supplementary Grading Records",table(["批次","实例","状态"],[[r["wave"],r["cell"]["instance"],r["reason"]]
                   for r in data["operations"]])]
    return "\n\n".join(sections)+"\n"


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--markdown",type=Path)
    p.add_argument("--freeze-discovery",action="store_true",help="Create the write-once discovery selection before validation")
    args=p.parse_args()
    report=analyze()
    if args.freeze_discovery:
        write_freeze(discovery_freeze(report,read(PROTOCOL)),ROOT/"experiments/decision-selection.json")
    save(STORE/"results.json",report)
    if args.markdown:
        with args.markdown.open("x",encoding="utf8") as f:
            f.write(markdown(report))
    print("Archived agent/candidate/missing:",len(report["agents"]),len(report["candidates"]),len(report["pending"]))
    print("Development selection:",report["discovery_choice"])
