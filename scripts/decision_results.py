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
from zipfile import ZipFile

from harness.context import make_policy
from harness.replay import wire_messages
from scripts.adaptive_report import prediction_audit, sampled_resources
from scripts.context_study import ROOT, diagnostics, read, save
from scripts.decision_study import LEDGER, PROTOCOL, STORE, candidate_stats, ticket
from scripts.deepseek_model import compact, peak_cost, read_usage
from scripts.study_report import table


SCORED = {"resolved", "unresolved", "empty_patch"}
METRICS = ("model_calls", "tool_calls", "cny")
OLD_STORES = tuple(ROOT/"artifacts"/s for s in ("context-study", "adaptive-study"))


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
    check(audit["verified"] is True,"Official prediction bytes or status could not be verified")
    details=diagnostics(folder,row["instance"])
    low=peak_cost(usage["prompt_cache_hit_tokens"],usage["prompt_cache_miss_tokens"],usage["completion_tokens"])/2
    return dict(instance=row["instance"],policy=row["policy"],run=row["run"],sha=row["sha"],status=row["status"],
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


def totals(rows):
    return {"n":len(rows), "solved":sum(r["status"]=="resolved" for r in rows),
            **{k:sum(r[k] for r in rows) for k in ("model_calls","tool_calls","rounded_minutes","seconds","recovered","triggers")},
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
                same_fingerprints=candidate["fingerprints"]==control["fingerprints"],
                resolution_delta=int(candidate["status"]=="resolved")-int(control["status"]=="resolved"),
                model_call_delta=candidate["model_calls"]-control["model_calls"],
                cost_delta=str(Decimal(candidate["cny"])-Decimal(control["cny"])))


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
            if c is None or b is None:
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
            for metric in ("model_call_delta","cost_delta"):
                deltas=[Decimal(str(p[metric])) for p in pairs]
                sensitivity=[sum(deltas)-d for d in deltas] if len(deltas)>1 else []
                comparisons[arm][metric]={"median":str(median(deltas)),
                                          "leave_one_total_range":[str(min(sensitivity)),str(max(sensitivity))] if sensitivity else []}
    winner=choose([a for a,v in comparisons.items() if v["screen"]=="qualified"],groups)
    return comparisons, (None if any(v["missing"] for v in comparisons.values()) or not arms else winner)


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
    for row in ledger:
        wave,cell=registered[row["ticket"]]
        check(wave==row["wave"] and all(row[k]==v for k,v in cell.items()), "Ledger does not match registered cell")
        if row["state"]!="finished":
            pending.append(dict(wave=wave,cell=cell,run=row.get("run"),reason=row["state"]))
            continue
        folder=STORE/str(row["run"])
        if wave=="candidate":
            verify_files(folder,row)
            audit=candidate_stats(folder,row)
            check(audit["status"]==row["status"] and row["model_calls"]==0,"Candidate grade differs")
            candidates.append(dict(source=row["source_run"],instance=row["instance"],run=row["run"],
                                   sha256=row["candidate_sha256"],status=row["status"],minutes=row["rounded_job_minutes"],
                                   original_status="empty_patch",audit=audit["candidate_audit"]))
        elif row.get("status") not in SCORED or row.get("uncertain") or row.get("uncertain_tariff"):
            pending.append(dict(wave=wave,cell=cell,run=row["run"],reason=row.get("failure_reason") or row["status"]))
        else:
            agents.append(dict(audit_agent(folder,row),wave=wave))
    seen={r["ticket"] for r in ledger}
    pending.extend(dict(wave=w,cell=c,reason="not_dispatched") for k,(w,c) in registered.items() if k not in seen)
    comparisons={}
    winner=None
    validation_choice=None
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
            validation_choice=selection
    known=[r for r in ledger if r["state"]=="finished" and r.get("estimated_cny") is not None
           and not r.get("uncertain") and not r.get("uncertain_tariff")]
    held_money=sum((Decimal(r["held_cny"]) for r in ledger),Decimal(0))
    held_minutes=sum(r["held_minutes"] for r in ledger)
    return dict(discovery_choice=winner,validation_choice=validation_choice,comparisons=comparisons,historical=list(historical.values()),agents=agents,
                candidates=candidates,pending=pending,stage_runs=len(ledger),
                priced_completed_runs=len(known),known_cny=str(sum((Decimal(r["estimated_cny"]) for r in known),Decimal(0))),
                held_minutes=held_minutes,held_cny=str(held_money),
                available_minutes=protocol["runner_minutes"]-held_minutes,
                available_cny=str(Decimal(protocol["api_budget_cny"])-held_money),
                rounded_minutes=sum(r["rounded_job_minutes"] for r in ledger if r["state"]=="finished"))


def markdown(data):
    rows=data["historical"]+data["agents"]
    sections=["# 执行恢复与决策实验逐题指标","模型调用与 Token 取自已结算请求。费用按服务端用量及调用时段记录。"
              "所有已完成的配对均核对首请求、任务镜像、模型参数、预算、主动预测与官方评分。"]
    sections+=["## 主动提交",table(["来源","实例","策略","官方状态","终态","模型 / 工具","输入 / 输出","命中 / 未命中",
                 "峰值输入","时段费用 ¥","统一低峰 ¥","工作流秒","恢复 / 超时","决策提示"],
                 [[r.get("wave","历史 Full"),r["instance"],r["policy"],f"[{r['status']}](https://github.com/CY-999/CodingHarness/actions/runs/{r['run']})",
                   r["termination"],f"{r['model_calls']} / {r['tool_calls']}",f"{r['usage']['prompt_tokens']} / {r['usage']['completion_tokens']}",
                   f"{r['usage']['prompt_cache_hit_tokens']} / {r['usage']['prompt_cache_miss_tokens']}",r["peak_prompt"],r["cny"],r["fixed_offpeak_cny"],
                   r["seconds"],f"{r['recovered']} / {len(r['timeouts'])}",len(r["notes"])] for r in rows])]
    sections+=["## 独立候选验收",table(["实例","原运行","候选 SHA-256","原主动结果","候选评分","Runner 分钟"],
              [[r["instance"],r["source"],r["sha256"],r["original_status"],
                f"[{r['status']}](https://github.com/CY-999/CodingHarness/actions/runs/{r['run']})",r["minutes"]] for r in data["candidates"]])]
    groups=[]
    for wave,arms in data["comparisons"].items():
        for arm,stats in arms.items():
            for name,values in (("Full",stats["control"]),(arm,stats["candidate"])):
                groups.append([wave,arm,name,f"{values['n']}/{stats['expected']}",values["solved"],values["triggers"],
                               values["model_calls"],values["tool_calls"],values["cny"],stats["screen"]])
    sections+=["## 配对筛选",table(["批次","配对候选","策略","已配对 / 预注册","解决","触发","模型","工具","时段费用 ¥","筛选"],groups),
               f"已结算 {data['priced_completed_runs']}/{data['stage_runs']} 个已派发运行，已核实用量对应 ¥{data['known_cny']}。"
               f"逐作业计 {data['rounded_minutes']} 分钟，含预留可用 ¥{data['available_cny']}、{data['available_minutes']} 分钟。"]
    if data["pending"]:
        sections+=["## 尚缺证据",table(["批次","实例","策略","状态"],[[r["wave"],r["cell"]["instance"],
            r["cell"]["policy"],r["reason"]] for r in data["pending"]])]
    return "\n\n".join(sections)+"\n"


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--markdown",type=Path)
    args=p.parse_args()
    report=analyze()
    save(STORE/"results.json",report)
    if args.markdown:
        with args.markdown.open("x",encoding="utf8") as f:
            f.write(markdown(report))
    print("Archived agent/candidate/missing:",len(report["agents"]),len(report["candidates"]),len(report["pending"]))
    print("Development selection:",report["discovery_choice"])
