"""Audit isolated study archives and compare task-matched runs. No network or model calls."""
import argparse
from collections import Counter
from decimal import Decimal
import gzip
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
from statistics import median
from zipfile import Path as ZipPath, ZipFile

from harness.adaptive import attach_receipts
from harness.replay import ProxyTokenizer, replay, wire_messages
from scripts.analyze_runs import resources
from scripts.context_study import ROOT, STORE as HISTORICAL, diagnostics, read, save
from scripts.deepseek_model import compact, peak_cost
from scripts.repository import run_url
from scripts.study_report import table
from scripts.study_traces import analyze


STORE = ROOT/"artifacts/adaptive-study"
SCORED = {"resolved", "unresolved", "empty_patch"}
METRICS = ("model_calls","tool_calls","low_yield","input","output","miss","peak_prompt","cny","fixed_offpeak_cny","workflow_seconds")
READINESS = re.compile(r"\[Readiness patch ([0-9a-f]{12}); no repository pytest result has been linked "
                       r"to this patch by the runtime\.\]")
PYTEST_LAUNCH_ERROR = re.compile(r"(?:(?:[^\n]*/)?python(?:[23](?:\.\d+)?)?: No module named ['\"]?pytest['\"]?"
                                 r"|(?:[^\n]*?(?:bash|sh): (?:line \d+: )?)?pytest: (?:command not found|not found))")


def pytest_execution(event):
    output="\n".join(event.get(k,"") for k in ("stdout","stderr")).strip()
    codes=(event.get("pipeline") or {}).get("returncodes") or [event.get("returncode")]
    if codes[0] not in (None,0) and PYTEST_LAUNCH_ERROR.fullmatch(output):
        return "launcher_unavailable"
    # A nonzero process, collection error or 'collected N items' supplies no
    # positive evidence that a test body ran. Use a pytest node or session summary.
    for line in output.splitlines():
        text=line.strip(" =\t")
        if (re.match(r"^(?:PASSED|FAILED|XFAIL|XPASS) [^\s]+::\S+",text)
                or re.match(r"^[^\s]+::\S+ (?:PASSED|FAILED|XFAIL|XPASS)\b",text)):
            return "test_result_observed"
        if (re.fullmatch(r"(?:\d+ (?:passed|failed|xfailed|xpassed|skipped|deselected|warnings?|errors?)(?:, )?)+"
                         r" in [\d.]+s(?: \([^)]+\))?",text)
                and re.search(r"\b[1-9]\d* (?:passed|failed|xfailed|xpassed)\b",text)):
            return "test_result_observed"
    return "execution_unconfirmed"


def scoped_repo_test(action, receipt):
    targets = receipt["exact_targets"]
    if not targets:
        return False
    for target in targets:
        path = PurePosixPath(target.split("::",1)[0])
        if not path.parts or ".." in path.parts or path.is_absolute() and not path.is_relative_to("/testbed"):
            return False
    parts=[s.strip() for s in action["command"].strip().removeprefix("cd /testbed && ").split("|")]
    return (parts[0]==receipt["invocation"]
            and bool(re.fullmatch(r"(?:python3? -m )?pytest(?: [a-zA-Z0-9_./:@%+=,-]+| 2>&1)+",parts[0]))
            and all(re.fullmatch(r"(?:head|tail)(?: -(?:n )?\d+)?",s) for s in parts[1:]))


def selected_notes(original, projected):
    notes = {}
    body = projected
    while body!=original:
        head,sep,tail = body.rpartition("\n")
        if not sep or original.endswith("\n"+tail):
            break
        ready = READINESS.fullmatch(tail)
        if ready:
            notes["readiness"] = ready[1]
        elif tail.startswith("[Verification ") and tail.endswith("]"):
            notes["verification"] = tail
        else:
            break
        body = head
    return body,notes


def view_metrics(messages, tools, views):
    annotated = attach_receipts(messages, tools)
    raw = {m["tool_call_id"]:m for m in annotated if m["role"]=="tool"}
    tests = {key:m["extra"]["local_evidence"] for key,m in raw.items()
             if m["extra"]["local_evidence"]["state"] in {"passed","failed","error"}}
    prior_stamp,prior_stamps = None,{}
    for k,m in raw.items():
        prior_stamps[k],prior_stamp = prior_stamp,m["extra"].get("workspace_patch_sha256")
    # A settled model call can become a format-error feedback message. Its input
    # remains a real request even though no tool action was available to execute.
    answers = [(i,m) for i,m in enumerate(messages) if "response" in m.get("extra",{})]
    if len(answers)!=len(views):
        raise ValueError("Request views and completed model decisions differ")
    seen, failed, changed_failed, markers = set(), set(), set(), Counter()
    prior_raw, prior_sent, prior_changed = [], [], False
    counts, signals, readiness, recognized_tests = Counter(), [], [], []
    tool_pos=0
    for call,((i,answer),view) in enumerate(zip(answers,views),1):
        canonical = wire_messages(messages[:i])
        sent = view["payload"]["messages"]
        if (len(sent)!=len(canonical) or any(a!=b and (a["role"]!="tool" or dict(a,content=b.get("content"))!=b)
                                             for a,b in zip(canonical,sent))):
            raise ValueError("Request selection altered protocol fields")
        raw_wire = list(map(compact,canonical))
        sent_wire = list(map(compact,sent))
        changed = raw_wire!=sent_wire
        counts["affected_requests"] += changed
        if prior_raw:
            raw_ok = raw_wire[:len(prior_raw)]==prior_raw
            sent_ok = sent_wire[:len(prior_sent)]==prior_sent
            counts["transitions"] += 1
            counts["raw_prefix_kept"] += raw_ok
            counts["selected_prefix_kept"] += sent_ok
            if changed or prior_changed:
                counts["affected_transitions"] += 1
                counts["affected_prefix_kept"] += sent_ok
        prior_raw,prior_sent,prior_changed = raw_wire,sent_wire,changed
        for source,shown in zip(canonical,sent):
            if source["role"]!="tool":
                continue
            key = source["tool_call_id"]
            receipt = raw[key]["extra"]["local_evidence"]
            body,notes = selected_notes(source["content"],shown["content"])
            if (raw[key]["extra"].get("returncode") not in (None,0) or receipt["state"] in {"failed","error"}
                    or any(rc!=0 for rc in receipt.get("exits") or [])):
                failed.add(key)
                if body!=source["content"]:
                    changed_failed.add(key)
            if key in seen:
                continue
            seen.add(key)
            if source==shown:
                continue
            text = shown["content"]
            markers["Evidence excerpt"] += text.startswith("[Evidence excerpt ")
            markers["Repeated observation"] += text.startswith("[Repeated observation ")
            tail = notes.get("verification")
            if tail:
                markers["Verification"] += 1
                signals.append({"call":call,"tool_id":key,"source_test_scope":tests.get(key,{}).get("scope"),
                                "stale":"earlier local checks may be stale" in tail,
                                "scope_conflict":"conflicting local outcomes" in tail or "unresolved failing scope" in tail})
            if "readiness" in notes:
                stamp=raw[key]["extra"].get("workspace_patch_sha256","")
                if (not isinstance(stamp,str) or not re.fullmatch("[0-9a-f]{64}",stamp) or stamp==hashlib.sha256(b"").hexdigest()
                        or stamp[:12]!=notes["readiness"] or readiness):
                    raise ValueError("Readiness note disagrees with its sealed source or repeats")
                markers["Readiness"] += 1
                readiness.append({"call":call,"tool_id":key,"source_patch_sha256":stamp})
        batch=answer.get("extra",{}).get("actions",[])
        for action in batch:
            k=action["tool_call_id"]
            if k not in raw:
                continue
            event=tools[tool_pos]
            tool_pos+=1
            if event["command"]!=action["command"]:
                raise ValueError("Tool output and recorded action differ")
            receipt = tests.get(k)
            if receipt:
                stamp=raw[k]["extra"].get("workspace_patch_sha256")
                bounded=(len(batch)==1 and prior_stamps[k]==stamp and scoped_repo_test(action,receipt))
                recognized_tests.append({"call":call,"tool_index":event["index"],"scope":receipt["scope"],
                    "runtime_state":receipt["state"],"execution_evidence":pytest_execution(event),
                    "scoped_sealed_patch":stamp if bounded else None})
    for signal in signals:
        following = [(t["call"],t["scope"]) for t in recognized_tests if t["call"]>=signal["call"]
                     and t["execution_evidence"]!="launcher_unavailable"]
        signal["next_test_call"] = following[0][0] if following else None
        scope = signal["source_test_scope"]
        signal["next_same_scope_call"] = next((n for n,s in following if s==scope),None) if scope and scope!="unknown" else None
    for notice in readiness:
        following = [t for t in recognized_tests if t["call"]>=notice["call"]]
        notice["next_runtime_receipt_call"]=following[0]["call"] if following else None
        observed=[t for t in following if t["execution_evidence"]=="test_result_observed"]
        notice["next_test_call"] = observed[0]["call"] if observed else None
        notice["next_repo_test_with_same_sealed_patch"] = next((t["call"] for t in observed
            if t["scoped_sealed_patch"]==notice["source_patch_sha256"]),None)
        notice["next_launcher_unavailable_call"]=next((t["call"] for t in following
            if t["execution_evidence"]=="launcher_unavailable"),None)
    return {"requests":len(views),"visible_tools":len(seen),"failed_tools_visible":len(failed),
            "failed_body_ever_changed":len(changed_failed),"markers":dict(markers),
            "signals":signals,"readiness":readiness,"pytest_receipts":recognized_tests,"prefix":dict(counts)}


def evidence(folder, row, vocab):
    meta = read(folder/"collection.json")
    if not meta["complete"] or meta["identity"]["run_id"]!=row["run"] or meta["identity"]["head_sha"]!=row["sha"]:
        raise ValueError("Archive identity mismatch")
    for name, digest in meta["sha256"].items():
        with (folder/name).open("rb") as f:
            if hashlib.file_digest(f,"sha256").hexdigest()!=digest:
                raise ValueError("Archive checksum mismatch")
    path = folder/"inference-evidence.zip"
    if not path.exists():
        return {"integrity":"no inference archive"}
    t = analyze(path,row["policy"],vocab)
    if t.get("integrity")!="verified":
        return {"integrity":t["integrity"],"detail":t.get("warnings",t.get("detail"))}
    rep = replay(folder,tokenizer=vocab)
    if (rep["recorded_policy"]!=row["policy"] or rep["exit_status"]!=row["termination"]
            or len(t["rounds"])!=row["model_calls"] or len(rep["steps"])!=len(t["rounds"])
            or rep["events"].get("execution_record",0)!=row["tool_calls"]):
        raise ValueError("Replay and provider evidence disagree")
    for step, req in zip(rep["steps"],t["rounds"]):
        if not step["selected_matches_recorded"] or step["selected_actual"]!=req["input_tokens"]:
            raise ValueError("Reconstructed request differs from recorded input")
    q = t["tools"]
    repeated = q["exact_command_repeats"]
    with ZipFile(path) as z:
        record = json.loads(z.read("trajectory.json"))
        status = json.loads(z.read("status.json"))
        config = record["info"]["config"]
        contract = {"base_commit":status["base_commit"],"image":status["image"],"runtime_options":status["runtime_options"],
                    "agent_limits":{k:config["agent"][k] for k in ("step_limit","cost_limit","wall_time_limit_seconds")},
                    "model_limits":{k:config["model"][k] for k in ("model_name","max_tokens","context_upper_limit","per_task_budget_cny","max_calls")},
                    "environment_timeout":config["environment"]["timeout"]}
        trajectory = record["messages"]
        tools = [json.loads(line) for line in z.read("tools.jsonl").splitlines()] if "tools.jsonl" in z.namelist() else []
        with gzip.open(z.open("request_views.jsonl.gz"),"rt", encoding="utf8") as f:
            audit = view_metrics(trajectory,tools,[json.loads(line) for line in f])
    return {"integrity":"verified", "first_changed":t["first_changed_agent_call"],
            "actions":[r["action_batch_sha256"] for r in t["rounds"]], "first_wire":t["rounds"][0]["wire_sha256"] if t["rounds"] else None,
            "low_yield":sum(r["same_rendered_output"] is True and not r["intervening_possible_write"] for r in repeated),
            "revisits":len(q["literal_file_revisits"]), "possible_writes":len(q["possible_write_indices"]),
            "markers":audit["markers"],"view_audit":audit,"run_contract":contract,
            "models":t["returned_models"],"fingerprints":t["provider_fingerprints"],
            "linked_evidence":t["linked_evidence"]}


def prediction_audit(folder,row):
    result={"verified":None,"state":"missing_prediction","prediction_bytes":None,"prediction_sha256":None,
            "official_patch_sha256":None,"official_applied":None,"official_empty":None}
    path=folder/"prediction.zip"
    if not path.is_file():
        return result
    with ZipFile(path) as z:
        if "prediction.jsonl" not in z.namelist():
            return result
        pred,=[json.loads(line) for line in z.read("prediction.jsonl").splitlines() if line.strip()]
    case=row["instance"]
    if pred.get("instance_id")!=case or not isinstance(pred.get("model_patch"),str):
        raise ValueError("Prediction instance or patch schema differs")
    raw=pred["model_patch"].encode("utf8")
    result.update(prediction_bytes=len(raw),prediction_sha256=hashlib.sha256(raw).hexdigest(),state="unscored")
    if row.get("status") not in SCORED:
        return result
    result["state"]="missing_official_evidence"
    path=folder/"evaluation.zip"
    if not path.is_file():
        return result
    run=f"prediction-{row['run']}-1"
    model=pred["model_name_or_path"]
    summary_name=f"evidence/{model}.{run}.json"
    prefix=f"logs/run_evaluation/{run}/{model}/{case}/"
    with ZipFile(path) as z:
        names=set(z.namelist())
        if summary_name not in names:
            return result
        summary=json.loads(z.read(summary_name))
        if summary["total_instances"]!=1 or summary["submitted_ids"]!=[case]:
            raise ValueError("Official summary refers to a different population")
        result["official_empty"]=case in summary["empty_patch_ids"]
        if not raw or row["status"]=="empty_patch" or result["official_empty"]:
            ok=not raw and row["status"]=="empty_patch" and result["official_empty"] and prefix+"patch.diff" not in names
            result.update(verified=ok,state="verified_official_empty" if ok else "empty_status_mismatch")
            return result
        if prefix+"patch.diff" not in names or prefix+"report.json" not in names:
            return result
        result["official_patch_sha256"]=hashlib.sha256(z.read(prefix+"patch.diff")).hexdigest()
        record=json.loads(z.read(prefix+"report.json"))[case]
        result["official_applied"]=record["patch_successfully_applied"]
        ok=(result["official_patch_sha256"]==result["prediction_sha256"] and result["official_applied"] is True
            and case in summary[row["status"]+"_ids"] and record["resolved"]==(row["status"]=="resolved"))
        result.update(verified=ok,state="verified_applied" if ok else "patch_or_status_mismatch")
    return result


def sampled_resources(folder):
    result={}
    for job,name,member,disk,mem in [
        ("inference","inference-evidence.zip","resources.csv","free_bytes","mem_available_kib"),
        ("evaluation","evaluation.zip","evidence/resources.csv","docker_fs_free_bytes","host_mem_available_kib")]:
        path=folder/name
        result[job]=None
        if path.is_file():
            with ZipFile(path) as archive:
                result[job]=resources(ZipPath(archive,member),disk,mem)
    return result


def fixed_offpeak_cost(usage, known_tariff):
    if not known_tariff:
        return None
    names=("prompt_tokens","completion_tokens","prompt_cache_hit_tokens","prompt_cache_miss_tokens")
    if any(usage.get(n) is None for n in names):
        return None
    if any(type(usage[n]) is not int or usage[n]<0 for n in names):
        raise ValueError("Invalid complete model usage")
    inp,out,hit,miss=(usage[n] for n in names)
    if inp!=hit+miss:
        raise ValueError("Input tokens do not reconcile with cache accounting")
    return float(peak_cost(hit,miss,out)/2)


def measure(row, folder, vocab):
    z=evidence(folder,row,vocab)
    result={k:row.get(k) for k in ("instance","wave","policy","run","status","termination","model_calls","tool_calls",
            "peak_prompt","workflow_seconds","runner_seconds","rounded_job_minutes","held_minutes","empty_patch","sha",
            "failure_reason","conclusion","uncertain","settled_calls")}
    result.update(z)
    u=row.get("usage") or {}
    calls = row.get("model_calls")
    # Empty aggregates in a failed job can mean absent model evidence. Accept zero only
    # for a reconciled zero-call run. Keep partial, actually billed usage separately.
    reconciled = row.get("uncertain") is False and calls is not None and calls==row.get("settled_calls")
    measured = u if reconciled else {}
    known_tariff = row.get("estimated_cny") is not None and not row.get("uncertain_tariff")
    result.update(input=measured.get("prompt_tokens"),output=measured.get("completion_tokens"),
                  hit=measured.get("prompt_cache_hit_tokens"),miss=measured.get("prompt_cache_miss_tokens"),
                  cny=float(row["estimated_cny"]) if reconciled and known_tariff else None,
                  fixed_offpeak_cny=fixed_offpeak_cost(measured,known_tariff),
                  settled_usage=u if row.get("settled_calls") else None)
    d=diagnostics(folder,row["instance"])
    result.update(candidate_bytes=d["candidate_bytes"],local_test_states=d["local_test_states"],
                  official_test_counts=d["official_test_counts"],flags=d["official_flags"],
                  prediction_audit=prediction_audit(folder,row),resource_samples=sampled_resources(folder))
    if row.get("status")!="resolved" or z["integrity"]!="verified":
        result["failure_archives"] = [name for name in ("inference-evidence.zip","evaluation.zip","job-logs.zip")
                                      if (folder/name).is_file()]
    return result


def fmt(n):
    if n is None: return "—"
    return f"{n:.5f}".rstrip("0").rstrip(".") if isinstance(n,float) else str(n)


def fractions(a,b):
    return f"{a}/{b}" if b else "—"


def diff(a,b,key):
    return b[key]-a[key] if a.get(key) is not None and b.get(key) is not None else None


def comparison(rows,group,ids,policy,baseline,control_group=None):
    cells={(r["instance"],r["policy"]):r for r in rows if r["wave"]==group}
    controls=({(r["instance"],r["policy"]):r for r in rows if r["wave"]==control_group} if control_group else cells)
    samples=[]
    for instance in ids:
        a,b=controls.get((instance,baseline)),cells.get((instance,policy))
        if not a or not b: continue
        valid={a["status"],b["status"]}<=SCORED
        delta={m:diff(a,b,m) for m in METRICS}
        delta["solved"]=int(b["status"]=="resolved")-int(a["status"]=="resolved") if valid else None
        steps=zip(a.get("actions",[]),b.get("actions",[]))
        divergence=next((i for i,(x,y) in enumerate(steps,1) if x!=y),None)
        contract_changes = (sorted(k for k in a["run_contract"].keys() | b["run_contract"].keys()
                                   if a["run_contract"].get(k)!=b["run_contract"].get(k))
                            if a.get("run_contract") and b.get("run_contract") else None)
        samples.append(dict(instance=instance,deltas=delta,
            same_initial_request=(a["first_wire"]==b["first_wire"]) if a.get("first_wire") and b.get("first_wire") else None,
            changed_run_settings=contract_changes,
            same_returned_models=(a["models"]==b["models"] if a.get("models") and b.get("models") else None),
            same_returned_fingerprints=(a["fingerprints"]==b["fingerprints"] if a.get("fingerprints") and b.get("fingerprints") else None),
            first_distinct_action=divergence, first_candidate_change=b.get("first_changed")))
    summary={}
    for metric in ("solved",*METRICS):
        values=[s["deltas"][metric] for s in samples if s["deltas"][metric] is not None]
        if not values: continue
        total=sum(values)
        summary[metric]=dict(n=len(values),total=total,median=median(values),
                      leave_one_range=[min(total-v for v in values),max(total-v for v in values)] if len(values)>1 else None)
    return dict(group=group,candidate=policy,control=baseline,control_group=control_group or group,samples=samples,summary=summary)


def analyze_study():
    config=read(ROOT/"experiments/adaptive-protocol.json")
    selection=read(ROOT/"experiments/adaptive-selection.json")
    validation=[r["instance_id"] for r in read(ROOT/config["validation_manifest"])["tasks"]]
    history=[r for r in read(HISTORICAL/"ledger.json") if r["wave"]=="paired" and r["instance"] in config["train"]]
    if len(history)!=2*len(config["train"]) or any(r["sha"]!="bfbf928c99bb18b1ed3f89485d62b0289479738c" for r in history):
        raise ValueError("Frozen historical controls do not match protocol")
    current=read(STORE/"ledger.json")
    vocab=ProxyTokenizer()
    rows=[dict(measure(r,HISTORICAL/str(r["run"]),vocab),wave="train",historical=True) for r in history]
    for r in current:
        if r["state"]=="finished":
            rows.append(dict(measure(r,STORE/str(r["run"]),vocab),historical=False))
    controls=[]
    for wave,ids,key in (("train",config["train"],"discovery_policy"),("validation",validation,"frozen_policy")):
        if selection.get(key):
            controls.extend(comparison(rows,wave,ids,selection[key],b) for b in ("full","mask"))
    iteration=config.get("iteration")
    if iteration and selection.get("original_incumbent") and any(r["wave"]=="iteration" for r in rows):
        incumbent=selection["original_incumbent"]
        group="train" if incumbent==selection["discovery_policy"] else "ablation"
        controls.append(comparison(rows,"iteration",iteration["instances"],iteration["policy"],incumbent,group))
    return {"rows":rows,"contrasts":controls,"historical_n":len(history),"stage_n":len(current),
            "stage_rounded_minutes":sum(r.get("rounded_job_minutes",0) for r in current),
            "stage_held_minutes":sum(r["held_minutes"] for r in current),
            "stage_held_cny":str(sum((Decimal(r["held_cny"]) for r in current),Decimal(0)))}


def render(data):
    rows=data["rows"]
    blocks=["# Adaptive Context Policies by Instance",
            "开发集的 Full 与 Mask 对照来自已冻结的轨迹，独立验证集的三种策略分别推理。下表另列消融、就绪提示及复验结果。"
            "费用按缓存命中输入、未命中输入和输出的实际用量及请求时段核算。时间单位为秒。"
            "低收益操作的代理指标统计命令和可见反馈均相同、期间未识别出写入的重复动作。"
            "改变命令、读取范围或输出时间戳都会影响计数，原样重测也可能提供有效的验证证据。"]
    cohort_titles = {
        "train": "Development Cohort", "ablation": "Mechanism Ablation",
        "iteration": "Readiness Signals", "confirm": "Replication",
        "validation": "Independent Validation",
    }
    for wave in cohort_titles:
        group=[r for r in rows if r["wave"]==wave]
        if not group: continue
        lines=[]
        for r in sorted(group,key=lambda x:(x["instance"],x["policy"])):
            url=run_url(r['run'])
            lines.append([r["instance"],r["policy"],f"[{r['status']}]({url})",r["termination"],r["model_calls"],r["tool_calls"],
                          r.get("low_yield"),f'{fmt(r["input"])} / {fmt(r["output"])}',r["miss"],r["peak_prompt"],fmt(r["cny"]),fmt(r["fixed_offpeak_cny"]),
                          r["workflow_seconds"],r.get("first_changed"),r.get("candidate_bytes") if r["empty_patch"] else "—"])
        blocks+=[f"## {cohort_titles[wave]}",table(["实例","策略","官方结果","终止","请求","工具","低收益代理","输入 / 输出","未命中输入",
            "峰值输入","时段费用 ¥","统一低峰 ¥","端到端秒","相对规范视图首次改变工具观测的请求","空提交保全字节"],lines)]
    lines=[]
    for (wave,policy) in sorted({(r["wave"],r["policy"]) for r in rows}):
        g=[r for r in rows if (r["wave"],r["policy"])==(wave,policy)]
        total=lambda k: sum(r[k] for r in g) if all(r.get(k) is not None for r in g) else None
        lines.append([wave,policy,len(g),sum(r["status"]=="resolved" for r in g),sum(r["status"] in SCORED for r in g),
                      sum(r["empty_patch"] is True for r in g),total("model_calls"),total("tool_calls"),total("low_yield"),
                      total("input"),total("output"),total("miss"),f'{total("hit")/total("input"):.1%}'
                      if total("input") and total("hit") is not None else "—",
                      fmt(total("cny")),fmt(total("fixed_offpeak_cny")),total("rounded_job_minutes")])
    blocks+=["## Usage and Outcomes by Cohort",table(["批次","策略","完成","解决","可判","空提交","请求","工具","低收益代理","输入","输出",
                                 "未命中","命中率","时段费用 ¥","统一低峰 ¥","Runner 进位分"],lines)]
    known=[r for r in rows if r.get("cny") is not None and r.get("fixed_offpeak_cny") is not None]
    different=sum(r["cny"]!=r["fixed_offpeak_cny"] for r in known)
    blocks.append(f"统一低峰按每百万缓存命中输入 ¥0.02、未命中输入 ¥1、输出 ¥4 重算。"
                  f"共 {len(known)}/{len(rows)} 次运行同时具备完整用量与已核定费率，其中 {different} 次的时段费用与统一低峰结果不同。"
                  "配对表分别列出 cny 与 fixed_offpeak_cny。按同一价格重算仍保留各次运行实测的缓存命中差异。")
    inspected=[]
    for r in rows:
        audit=r.get("view_audit")
        if not audit:
            continue
        p=Counter(audit["prefix"])
        signals=audit["signals"]
        scoped=[s for s in signals if s["source_test_scope"] and s["source_test_scope"]!="unknown"]
        inspected.append([r["wave"],r["instance"],r["policy"],
                          fractions(p["affected_requests"],audit["requests"]),
                          fractions(p["raw_prefix_kept"],p["transitions"]),
                          fractions(p["selected_prefix_kept"],p["transitions"]),
                          fractions(p["affected_prefix_kept"],p["affected_transitions"]),
                          fractions(len(signals),audit["visible_tools"]),
                          fractions(sum(s["next_test_call"] is not None for s in signals),len(signals)),
                          fractions(sum(s["next_same_scope_call"] is not None for s in scoped),len(scoped)),
                          fractions(audit["failed_body_ever_changed"],audit["failed_tools_visible"])])
    if inspected:
        blocks+=["## Request Prefixes and Subsequent Test Evidence",
                 table(["批次","实例","策略","改写请求/全部","规范前缀保持/相邻","选后前缀保持/相邻","受影响前缀保持/受影响相邻",
                        "校验提示/可见工具反馈","后续有测试/提示","同范围后续测试/范围已知提示","正文曾变/可见失败反馈"],inspected),
                 "前缀逐消息按实际请求序列化字节核验；受影响相邻指前后至少一个请求改写过工具反馈。"
                 "每条工具反馈首次进入请求时计一次提示。后续测试须有本地 pytest 结果回执，包含模型看到提示后当轮发出的命令；"
                 "多条提示可能对应同一次后续测试。该指标衡量提示与测试的时间顺序。失败反馈含非零退出、失败测试或管道内失败，"
                 "单纯追加校验提示仍计原反馈正文完整保留。原始工具流及模型可见正文分别保留于私有运行的 tools.jsonl 和 trajectory.json 中。"]
    readiness=[]
    for r in rows:
        if r["policy"]!="readiness-evidence":
            continue
        audit=r.get("view_audit")
        notices=audit.get("readiness",[]) if audit else []
        item=notices[0] if notices else {}
        readiness.append([r["wave"],r["instance"],len(notices) if audit else None,item.get("call"),
                          item.get("next_runtime_receipt_call"),item.get("next_launcher_unavailable_call"),
                          item.get("next_test_call"),item.get("next_repo_test_with_same_sealed_patch"),r["status"]])
    if readiness:
        blocks+=["## Patch Readiness Signals",table(["批次","实例","已发送提示数","首见请求","后续 Runtime 回执",
                                           "pytest 启动失败轮次","有 pytest 用例结果轮次",
                                           "同一补丁的仓库范围测试轮次","官方结果"],readiness),
                 "以首次含提示的实际请求为起点。严格计数要求明确仓库相对目标或 /testbed 内的目标、单动作及相邻批末相同的补丁 SHA。"
                 "用例执行须在工具原始输出中有具体 pytest 节点结果或至少一次执行的会话统计。"
                 "pytest 首阶段非零且输出仅为模块或命令不存在时单列启动失败。只有退出码或收集信息时执行状态未确认。"
                 "原 Runtime 回执及其判定状态保留于 results.json。提示后的测试记录用于核对动作时序。"]
    failed=[r for r in rows if r.get("failure_archives") is not None]
    if failed:
        blocks+=["## Unresolved Instances and Abnormal Terminations",table(["批次","实例","运行","官方结果","轨迹核验","私有归档"],[
            [r["wave"],r["instance"],r["run"],r["status"],r["integrity"],", ".join(r["failure_archives"]) or "无归档"] for r in failed]),
            "逐步失败输出保留在对应运行的原始归档中。用量证据不足显示为 —，已知部分结算量保存在 results.json 的 settled_usage。"]
    for c in data["contrasts"]:
        values=[[k,v["n"],fmt(v["total"]),fmt(v["median"])," 至 ".join(map(fmt,v["leave_one_range"])) if v["leave_one_range"] else "—"]
                for k,v in c["summary"].items()]
        blocks += [f"## {cohort_titles[c['group']]} ({c['candidate']} vs. {c['control']})",table(
            ["指标","完整配对数","配对差总和","逐题差中位数","任意剔除一题后的总差范围"],values)]
    blocks.append("每个配对在 results.json 中保存基线提交、镜像、Runtime 选项、模型及任务限制的差异，首请求一致性、模型版本与服务端指纹一致性，"
                  "以及首次不同的命令批和首次改变规范工具观测的请求。前缀保持另按相邻请求核对。"
                  "历史对照来自不同时间的独立采样，完全相同的初始请求仍可能得到不同决策。")
    return "\n\n".join(blocks)+"\n"


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--markdown",type=Path)
    args=p.parse_args()
    data=analyze_study()
    save(STORE/"results.json",data)
    if args.markdown:
        with args.markdown.open("x",encoding="utf8") as f: f.write(render(data))
    print("Audited",len(data["rows"]),"study and historical rows")


if __name__=="__main__":
    main()
