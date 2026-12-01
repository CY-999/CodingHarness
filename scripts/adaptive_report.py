"""Audit isolated study archives and compare task-matched runs. No network or model calls."""
import argparse
from collections import Counter
from decimal import Decimal
import gzip
import hashlib
import json
from pathlib import Path
from statistics import median
from zipfile import ZipFile

from harness.adaptive import attach_receipts
from harness.replay import ProxyTokenizer, replay, wire_messages
from scripts.context_study import ROOT, STORE as HISTORICAL, diagnostics, read, save
from scripts.deepseek_model import compact
from scripts.study_report import table
from scripts.study_traces import analyze


STORE = ROOT/"artifacts/adaptive-study"
SCORED = {"resolved", "unresolved", "empty_patch"}
METRICS = ("model_calls","tool_calls","low_yield","input","output","miss","peak_prompt","cny","workflow_seconds")


def view_metrics(messages, tools, views):
    annotated = attach_receipts(messages, tools)
    raw = {m["tool_call_id"]:m for m in annotated if m["role"]=="tool"}
    tests = {key:m["extra"]["local_evidence"] for key,m in raw.items()
             if m["extra"]["local_evidence"]["state"] in {"passed","failed","error"}}
    answers = [(i,m) for i,m in enumerate(messages) if m["role"]=="assistant" and "response" in m.get("extra",{})]
    if len(answers)!=len(views):
        raise ValueError("Request views and completed model decisions differ")
    seen, failed, changed_failed, markers = set(), set(), set(), Counter()
    prior_raw, prior_sent, prior_changed = [], [], False
    counts, signals, recognized_tests = Counter(), [], []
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
            if (raw[key]["extra"].get("returncode") not in (None,0) or receipt["state"] in {"failed","error"}
                    or any(rc!=0 for rc in receipt.get("exits") or [])):
                failed.add(key)
                if source!=shown:
                    # An appended verification note preserves the complete observation body.
                    body = shown["content"].rsplit("\n[Verification ",1)[0]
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
            tail = text.splitlines()[-1] if text else ""
            if tail.startswith("[Verification ") and tail.endswith("]") and not source["content"].endswith(tail):
                markers["Verification"] += 1
                signals.append({"call":call,"tool_id":key,"source_test_scope":tests.get(key,{}).get("scope"),
                                "stale":"earlier local checks may be stale" in tail,
                                "scope_conflict":"conflicting local outcomes" in tail or "unresolved failing scope" in tail})
        for action in answer.get("extra",{}).get("actions",[]):
            receipt = tests.get(action["tool_call_id"])
            if receipt:
                recognized_tests.append((call,receipt["scope"]))
    for signal in signals:
        following = [(n,s) for n,s in recognized_tests if n>=signal["call"]]
        signal["next_test_call"] = following[0][0] if following else None
        scope = signal["source_test_scope"]
        signal["next_same_scope_call"] = next((n for n,s in following if s==scope),None) if scope and scope!="unknown" else None
    return {"requests":len(views),"visible_tools":len(seen),"failed_tools_visible":len(failed),
            "failed_body_ever_changed":len(changed_failed),"markers":dict(markers),
            "signals":signals,"prefix":dict(counts)}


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
    result.update(input=measured.get("prompt_tokens"),output=measured.get("completion_tokens"),
                  hit=measured.get("prompt_cache_hit_tokens"),miss=measured.get("prompt_cache_miss_tokens"),
                  cny=float(row["estimated_cny"]) if reconciled and row.get("estimated_cny") is not None else None,
                  settled_usage=u if row.get("settled_calls") else None)
    d=diagnostics(folder,row["instance"])
    result.update(candidate_bytes=d["candidate_bytes"],local_test_states=d["local_test_states"],
                  official_test_counts=d["official_test_counts"],flags=d["official_flags"])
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


def comparison(rows,group,ids,policy,baseline):
    cells={(r["instance"],r["policy"]):r for r in rows if r["wave"]==group}
    samples=[]
    for instance in ids:
        a,b=cells.get((instance,baseline)),cells.get((instance,policy))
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
    return dict(group=group,candidate=policy,control=baseline,samples=samples,summary=summary)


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
    return {"rows":rows,"contrasts":controls,"historical_n":len(history),"stage_n":len(current),
            "stage_rounded_minutes":sum(r.get("rounded_job_minutes",0) for r in current),
            "stage_held_minutes":sum(r["held_minutes"] for r in current),
            "stage_held_cny":str(sum((Decimal(r["held_cny"]) for r in current),Decimal(0)))}


def render(data):
    rows=data["rows"]
    blocks=["# 自适应上下文逐题计量",
            "train 中的 Full 和 Mask 来自冻结历史。validation 三臂均为本阶段真实运行。ablation 和 confirm 单列。"
            "费用按分项用量与服务端时段估算，时间单位为秒。低收益代理计命令与渲染反馈都相同、期间未识别到可能写入的重复。"
            "改写命令、换行范围、变动时间戳及以不同命令执行同一测试会漏计。写入识别也可能漏判，完全相同的重测仍可能承担确认作用。"]
    for wave in ("train","ablation","confirm","validation"):
        group=[r for r in rows if r["wave"]==wave]
        if not group: continue
        lines=[]
        for r in sorted(group,key=lambda x:(x["instance"],x["policy"])):
            url=f"https://github.com/CY-999/CodingHarness/actions/runs/{r['run']}"
            lines.append([r["instance"],r["policy"],f"[{r['status']}]({url})",r["termination"],r["model_calls"],r["tool_calls"],
                          r.get("low_yield"),f'{fmt(r["input"])} / {fmt(r["output"])}',r["miss"],r["peak_prompt"],fmt(r["cny"]),
                          r["workflow_seconds"],r.get("first_changed"),r.get("candidate_bytes") if r["empty_patch"] else "—"])
        blocks+=[f"## {wave}",table(["实例","策略","官方结果","终止","请求","工具","低收益代理","输入 / 输出","未命中输入",
            "峰值输入","费用 ¥","端到端秒","首次改写请求","空提交保全字节"],lines)]
    lines=[]
    for (wave,policy) in sorted({(r["wave"],r["policy"]) for r in rows}):
        g=[r for r in rows if (r["wave"],r["policy"])==(wave,policy)]
        total=lambda k: sum(r[k] for r in g) if all(r.get(k) is not None for r in g) else None
        lines.append([wave,policy,len(g),sum(r["status"]=="resolved" for r in g),sum(r["status"] in SCORED for r in g),
                      sum(r["empty_patch"] is True for r in g),total("model_calls"),total("tool_calls"),total("low_yield"),
                      total("input"),total("output"),total("miss"),f'{total("hit")/total("input"):.1%}'
                      if total("input") and total("hit") is not None else "—",
                      fmt(total("cny")),total("rounded_job_minutes")])
    blocks+=["## 分组总量",table(["批次","策略","完成","解决","可判","空提交","请求","工具","低收益代理","输入","输出",
                                 "未命中","命中率","费用 ¥","Runner 进位分"],lines)]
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
        blocks+=["## 已发送上下文与后续本地验证",
                 table(["批次","实例","策略","改写请求/全部","规范前缀保持/相邻","选后前缀保持/相邻","受影响前缀保持/受影响相邻",
                        "校验提示/可见工具反馈","后续有测试/提示","同范围后续测试/范围已知提示","正文曾变/可见失败反馈"],inspected),
                 "前缀逐消息按实际请求序列化字节核验；受影响相邻指前后至少一个请求改写过工具反馈。"
                 "每条工具反馈首次进入请求时计一次提示。后续测试须有本地 pytest 结果回执，包含模型看到提示后当轮发出的命令；"
                 "多条提示可能共享一次后续测试。该时间关系不能证明提示促使重测。失败反馈含非零退出、失败测试或管道内失败，"
                 "单纯追加校验提示仍计原反馈正文完整保留。原始工具流及模型可见正文分别保留于私有运行的 tools.jsonl 和 trajectory.json 中。"]
    failed=[r for r in rows if r.get("failure_archives") is not None]
    if failed:
        blocks+=["## 未解决及异常运行证据",table(["批次","实例","运行","官方结果","轨迹核验","私有归档"],[
            [r["wave"],r["instance"],r["run"],r["status"],r["integrity"],", ".join(r["failure_archives"]) or "无归档"] for r in failed]),
            "逐步失败输出保留在对应运行的原始归档中。用量证据不足显示为 —，已知部分结算量保存在 results.json 的 settled_usage。"]
    for c in data["contrasts"]:
        values=[[k,v["n"],fmt(v["total"]),fmt(v["median"])," 至 ".join(map(fmt,v["leave_one_range"])) if v["leave_one_range"] else "—"]
                for k,v in c["summary"].items()]
        blocks += [f"## {c['group']} 的 {c['candidate']} 减 {c['control']}",table(
            ["指标","完整配对数","配对差总和","逐题差中位数","任意剔除一题后的总差范围"],values)]
    blocks.append("每个配对在 results.json 中保存基线提交、镜像、Runtime 选项、模型及任务限制的差异，首请求一致性、模型版本与服务端指纹一致性，"
                  "以及首次不同的命令批和首次改写请求。历史对照来自不同时间的独立采样，完全相同的初始请求仍可能得到不同决策。")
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
