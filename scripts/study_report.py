"""Render frozen development comparisons from private archived study results, without network access."""
import argparse
from collections import Counter
from decimal import Decimal
import json
from pathlib import Path
import re
from statistics import median
from zipfile import ZipFile

if __package__:
    from .repository import run_url
else:
    from repository import run_url


ROOT = Path(__file__).resolve().parents[1]
STORE = ROOT / "artifacts/context-study"
OFFICIAL = {"resolved", "unresolved", "empty_patch"}
LABELS = {"runtime/full": "旧题 Full", "paired/full": "新题 Full", "paired/mask": "新题 Mask",
          "summary/summary": "新题 Summary", "summary-check/summary": "旧题 Summary",
          "summary-length/summary-2048": "探索性 Summary 2048"}
HANDOFF_STATUSES = ("accepted_used", "rejected_output_limit", "accepted_no_observed_use", "unverified_missing")


def load(path):
    return json.loads(path.read_bytes())


def table(header, rows):
    values = [header, ["---"] * len(header), *rows]
    return "\n".join("| " + " | ".join(str(c) if c is not None else "—" for c in row) + " |" for row in values)


def rate(n, d):
    return f"{n}/{d} ({n/d:.1%})" if d else "—"


def money(n):
    return "—" if n is None else f"{Decimal(n):.5f}"


def complete_sum(rows, field):
    values = [r.get(field) for r in rows]
    return None if None in values else sum(map(Decimal, values), Decimal(0))


def score(row):
    if row is None:
        return "未派发"
    label = row.get("status") if row.get("state") == "finished" else "待对账"
    return (f"[{label}]({run_url(row['run'])})"
            if row.get("run") else label)


def transitions(pairs):
    count = Counter()
    for left, right in pairs:
        if not left or not right or left.get("status") not in OFFICIAL or right.get("status") not in OFFICIAL:
            count["incomplete"] += 1
        else:
            count[(left["status"] == "resolved", right["status"] == "resolved")] += 1
    return [count[k] for k in ((False,True), (True,False), (True,True), (False,False), "incomplete")]


def group_counts(rows, planned):
    done = [r for r in rows if r["state"] == "finished"]
    counts = Counter(r["status"] for r in done)
    scored = sum(counts[k] for k in OFFICIAL)
    return [planned, len(rows), len(done), scored, rate(counts["resolved"],planned),rate(counts["resolved"],len(rows)),
            rate(counts["resolved"],scored), counts["empty_patch"], counts["infra_failure"], len(done)-scored]


def trace_cost(row, trace):
    """Only attribute primary/auxiliary costs if the settled total independently reconciles."""
    if (trace.get("integrity") not in ("verified","partial") or "rounds" not in trace
            or row.get("estimated_cny") is None):
        return None, None
    calls = trace["rounds"]
    if (len(calls) != row["settled_calls"] or any(c.get("estimated_cny") is None for c in calls)
            or any(c["purpose"] not in ("summary","agent") for c in calls)):
        if trace["integrity"] == "partial":
            return None, None
        raise ValueError(f"Incomplete verified call costs in {row['run']}")
    aux = sum((Decimal(c["estimated_cny"]) for c in calls if c["purpose"] == "summary"), Decimal(0))
    main = sum((Decimal(c["estimated_cny"]) for c in calls if c["purpose"] == "agent"), Decimal(0))
    if aux + main != Decimal(row["estimated_cny"]):
        raise ValueError(f"Trace costs differ from ledger in {row['run']}")
    return main, aux


def handoff_counts(row, trace):
    if not row["summary_calls"]:
        return Counter()
    summary = trace.get("summary_usage", {})
    counts = summary.get("handoff_status_counts")
    if trace.get("integrity") not in ("verified","partial") or counts is None:
        return None
    if (set(counts) - set(HANDOFF_STATUSES) or any(type(n) is not int or n < 0 for n in counts.values())
            or sum(counts.values()) != summary["settled"] or summary["settled"] != row["summary_calls"]):
        raise ValueError(f"Inconsistent summary handoff counts in {row['run']}")
    return Counter(counts)


def handoff_text(counts):
    return "—" if counts is None else " / ".join(str(counts.get(k,0)) for k in HANDOFF_STATUSES)


def frozen_rows(original, previous):
    result = {}
    for r in original["runs"]:
        i = r["instance_id"]
        if i not in previous:
            continue
        if i in result:
            raise ValueError("Duplicate frozen development result")
        lo, hi = r["model"]["estimated_cny_range"]
        result[i] = {"run":r["run"], "state":"finished", "status":r["official"]["official_status"],
                     "termination":r["exit_status"], "estimated_cny":lo if lo==hi else None,
                     "model_calls":r["model"]["reserved_attempts"],"peak_prompt":r["model"]["peak_billed_input_tokens"]}
    if set(result) != set(previous):
        raise ValueError("Missing frozen development result")
    return result


def clean_requests_probe(folder, instance):
    archive = folder/"evaluation.zip"
    if not archive.is_file():
        return False
    with ZipFile(archive) as z:
        files = z.namelist()
        outputs = [p for p in files if p.endswith(f"/{instance}/test_output.txt")]
        if "evidence/requests-environment.log" not in files or len(outputs)!=1:
            return False
        probe = z.read("evidence/requests-environment.log").decode("utf8","replace")
        log = z.read(outputs[0]).decode("utf8","replace")
        return ("Verified isolated TCP timeout" in probe and not re.search(
            r"recursive dependency involving fixture|fixture '[^']+' not found|^ERROR tests/|"
            r"^FAILED [^\n]*::test_https_warnings\b",log,re.M))


def context_behavior(traces):
    """Keep episode-level endpoints separate from pooled message sizes and action counts."""
    rows = []
    for group,label in LABELS.items():
        wave,policy = group.split("/")
        runs = [r for r in traces["runs"] if (r.get("wave"),r.get("policy"),r.get("integrity")) ==
                (wave,policy,"verified")]
        if not runs:
            continue
        starts, ends, peaks, roles = [], [], [], Counter()
        commands, same, reads, changed, long_logs = 0,0,0,0,0
        selected, original, common, all_messages = 0,0,0,0
        for run in runs:
            prim = [r["input_tokens"] for r in run["rounds"] if r["purpose"]=="agent" and "input_tokens" in r]
            if prim:
                starts.append(prim[0])
                ends.append(prim[-1])
                peaks.append(max(prim))
            roles.update(run["proxy_roles_sent_all"])
            for item in run["rounds"]:
                sent = sum(item["input_roles_proxy"].values())
                all_messages += sent
                common += item["previous_complete_prefix_proxy"]
                if item["purpose"] == "agent" and "canonical_roles_proxy" in item:
                    selected += sent
                    original += sum(item["canonical_roles_proxy"].values())
            actions = run["tools"]
            repeats = actions["exact_command_repeats"]
            commands += len(repeats)
            same += sum(r["same_rendered_output"] is True for r in repeats)
            reads += len(actions["literal_file_revisits"])
            changed += sum(bool(r["intervening_possible_write"]) for r in actions["literal_file_revisits"])
            long_logs += len(actions["long_rendered_test_logs"])
        sizes = " / ".join(f"{roles[k]/roles.total():.1%}" for k in ("system","user","assistant","tool")) if roles.total() else "—"
        lengths = " / ".join(f"{median(v):,.0f}" for v in (starts,ends,peaks)) if starts else "—"
        rows.append([label,len(runs),lengths,sizes,f"{selected/original:.1%}" if original else "—",
                     f"{common/all_messages:.1%}" if all_messages else "—",commands,same,reads,changed,long_logs])
    if not rows:
        return []
    return ["## Context Growth and Repeated Observations",
            table(["组别","核验轨迹","每题首轮 / 末轮 / 峰值输入中位数",
                   "system / user / assistant / tool 占比","主调用选择后 / 同轨迹完整历史","相邻请求完整共同前缀占比",
                   "命令原样重复","其中反馈原样重复",
                   "文件路径再访","其中间隔可能写入","至少 2 KiB 的测试反馈"],rows),
            "首末轮与峰值采用服务端报告的主模型输入 Token。角色占比按各次实际请求的消息累加，用固定代理分词器估计，包含摘要请求，不计工具 schema。"
            "同轨迹比例固定实际动作序列，按主调用消息的代理 Token 加权。完整前缀比包括辅助调用，工具定义改变时计零。服务端的真实命中见用量表。"
            "文件路径再访可包含不同范围的读取。期间的写入依据命令文本识别。重新验证修改与读取新行都有可能产生重复计数。"]


def action_divergence(traces):
    pairs = traces.get("paired_paths", [])
    if not pairs:
        return []
    return ["## First Divergence Between Paired Runs",
            table(["实例","首请求字节相同","首次命令批文本不同的轮次","首次真正屏蔽旧观测的请求"],
                  [[p["instance"],p["same_initial_request"],p["first_different_command_batch"],
                    p["first_masked_request"]] for p in pairs]),
            "比较同一实例的完整 HTTP 请求体哈希与按顺序拼成的工具命令批哈希。首批不同可以只是命令写法不同。"
            "若早于屏蔽触发，之后的解题和费用差异同时包含两条独立采样路径的影响。"]


def rescore_section(cells,new,store):
    case = "psf__requests-3362"
    entries, corrected = [], {}
    for policy in ("full","mask"):
        r = cells.get(("requests-regrade",case,policy+"-regrade"))
        if r is None:
            continue
        source = cells.get(("paired",case,policy))
        if not source or source["state"]!="finished" or str(source["run"])!=str(r["source_run"]) or r["source_policy"]!=policy:
            raise ValueError("Unmatched paired source for supplementary scoring")
        if r["state"]=="finished" and (r["model_calls"] or Decimal(r["estimated_cny"])!=0 or any(r["usage"].values())):
            raise ValueError("Paired regrading has unexpected paid model calls")
        valid = (r["state"]=="finished" and r["status"] in OFFICIAL and r.get("applied_prediction_verified")
                 and clean_requests_probe(store/str(r["run"]),case))
        if valid:
            corrected[policy] = r
        entries.append([policy,score(source),score(r),r.get("applied_prediction_verified"),bool(valid),
                        r.get("runner_seconds"),r.get("rounded_job_minutes"),r["held_minutes"]])
    if not entries:
        return []
    sections = ["## Grading Environment Sensitivity on Requests",table(["条件","初评","复评","补丁字节核验","满足全部环境采用条件",
                                                        "Runner 秒","逐作业进位分","预算占用分"],entries)]
    if (len(corrected)==2 and corrected["full"]["head_sha"]==corrected["mask"]["head_sha"]):
        arm_counts = []
        for policy,r in corrected.items():
            rows = [cells.get(("paired",i,policy)) for i in new]
            old = sum(1 for x in rows if x and x.get("status")=="resolved")
            adjusted = old - int(cells["paired",case,policy]["status"]=="resolved") + int(r["status"]=="resolved")
            arm_counts.append([policy,rate(old,len(new)),rate(adjusted,len(new))])
        sections += [table(["条件","初评解决/预定","替换同一题环境后的解决/预定"],arm_counts)]
    else:
        sections += ["两臂尚未同时满足同一评分版本、同补丁、真实夹具探针成功及无残余已知环境错误条件，未计算替换后的组解决率。"]
    return sections


def render(result, traces, baseline, previous, new, store=STORE):
    cases = {("runtime",i,"full") for i in previous} | {("paired",i,p) for i in new for p in ("full","mask")}
    cases |= {("summary",i,"summary") for i in new[:2]} | {("summary-check",previous[0],"summary")}
    cases |= {("summary-length",i,"summary-2048") for i in new[:2]}
    cases.add(("candidate",previous[0],"runtime-candidate"))
    if "psf__requests-3362" in new:
        cases |= {("requests-regrade","psf__requests-3362",p+"-regrade") for p in ("full","mask")}
    cells = {}
    for row in result["rows"]:
        key = row["wave"], row["instance"], row["policy"]
        if key not in cases or key in cells:
            raise ValueError(f"Unregistered or duplicate study cell {key}")
        cells[key] = row
    by_run = {str(t["run"]):t for t in traces["runs"]}
    old = frozen_rows(baseline,previous)
    sections = ["# Context Policies by Instance",
                "表内记录冻结的探索性开发样本。运行链接对应原始 GitHub Actions 作业。原始基线取自历史运行，同一新增题的 Full 与 Mask 使用相同的 Runtime 和验收环境。"]
    base_pairs = [(old[i],cells.get(("runtime",i,"full"))) for i in previous]
    new_pairs = [(cells.get(("paired",i,"full")),cells.get(("paired",i,"mask"))) for i in new]
    base_table = []
    for i, (a,b) in zip(previous,base_pairs):
        b = b or {}
        base_table.append([i,score(a),a["termination"],score(b or None),b.get("termination"),
                           f'{a["model_calls"]} / {b.get("model_calls","—")}',
                           f'{a["peak_prompt"]} / {b.get("peak_prompt","—")}',
                           f'{money(a["estimated_cny"])} / {money(b.get("estimated_cny"))}'])
    sections += ["## Runtime Comparison on Baseline Tasks", table(["实例","冻结基线","终止","Reliable Full","终止","调用 旧 / 新",
                                            "峰值输入 旧 / 新","费用 ¥ 旧 / 新"],base_table)]
    paired = []
    for i,(left,right) in zip(new,new_pairs):
        third = cells.get(("summary",i,"summary"))
        exploratory = cells.get(("summary-length",i,"summary-2048"))
        both = all(r and r.get("state")=="finished" and not r.get("uncertain") for r in (left,right))
        diff = (right["usage"]["prompt_tokens"]-left["usage"]["prompt_tokens"]) if both else None
        cost_delta = (Decimal(right["estimated_cny"])-Decimal(left["estimated_cny"])) if both and all(
            r.get("estimated_cny") is not None for r in (left,right)) else None
        paired.append([i,score(left),score(right),score(third) if i in new[:2] else "未列入补充批次",
                       score(exploratory) if i in new[:2] else "—",
                       diff,money(cost_delta)])
    sections += ["## Paired Development Instances",table(["实例","Full","Observation Masking","LLM Summarization","探索性 Summary 2048",
                                        "Mask − Full 输入 Token","Mask − Full ¥"],paired)]
    comparison = [["历史基线 → Reliable Full",*transitions(base_pairs)],["Full → Mask",*transitions(new_pairs)]]
    if any(k[0]=="summary" for k in cells):
        matched = []
        for i in new[:2]:
            full = cells.get(("paired",i,"full"))
            summary = cells.get(("summary",i,"summary"))
            if i == "psf__requests-3362" and summary:
                full = cells.get(("requests-regrade",i,"full-regrade"))
                if not (full and full.get("applied_prediction_verified") and
                        clean_requests_probe(store/str(full["run"]),i) and
                        (summary.get("status")=="empty_patch" or clean_requests_probe(store/str(summary["run"]),i))):
                    full = None
            matched.append((full,summary))
        comparison.append(["同评分环境 Full → Summary",*transitions(matched)])
    if any(k[0]=="summary-check" for k in cells):
        comparison.append(["旧题 Full → Summary",*transitions([(cells.get(("runtime",previous[0],"full")),
                                                                cells.get(("summary-check",previous[0],"summary")))])])
    sections += ["## Paired Outcome Transitions", table(["对照","未解决→解决","解决→未解决","均解决","均未解决","无完整可判配对"],comparison),
                 "empty_patch 计为可判定的未解决，官方跳过其测试。基础设施失败、缺失评分及未派发的臂列入不可判配对。"]
    if any(k[0]=="summary" for k in cells):
        sections.append("Requests 摘要行使用补充夹具。只在其评分环境和原 Full 补丁的复验均通过环境核验时，才将两者计入 Full → Summary 转换。")
    outcomes, resources, individual, signals = [], [], [], []
    for group,label in LABELS.items():
        wave,policy = group.split("/")
        rows = [v for (w,i,p),v in cells.items() if (w,p)==(wave,policy)]
        if not rows and wave.startswith("summary"):
            continue
        planned = sum((w,p)==(wave,policy) for w,i,p in cases)
        outcomes.append([label,*group_counts(rows,planned)])
        done = [r for r in rows if r["state"]=="finished"]
        counters, summary_usage = Counter(), Counter()
        main_costs, aux_costs, term, trace_states = [], [], Counter(), Counter()
        run_handoffs = []
        changed, linked, missing, masked_failures = 0,0,0,0
        for r in done:
            counters.update(r["usage"])
            summary_usage.update(r["summary_usage"])
            tr = by_run.get(str(r["run"]),{})
            counts = handoff_counts(r,tr) if wave.startswith("summary") else None
            run_handoffs.append(counts)
            trace_states[tr.get("integrity","缺失")] += 1
            if tr.get("integrity")=="verified":
                if tr.get("first_changed_agent_call") is not None:
                    changed += 1
                evidence = tr.get("linked_evidence",{})
                linked += evidence.get("linked_refs",0)
                missing += evidence.get("absent_from_view",0)
            cost,aux = trace_cost(r,tr)
            main_costs.append(cost)
            aux_costs.append(aux)
            term[r["termination"] or "unknown"] += 1
            masked_failures += r["masked_pipeline_failures"]
            u = r["usage"]
            individual.append([r["instance"],label,score(r),r["termination"],f'{u["prompt_tokens"]:,} / {u["completion_tokens"]:,}',
                               r["peak_prompt"],rate(u["prompt_cache_hit_tokens"],u["prompt_tokens"]),
                               f'{r["model_calls"]} / {r["summary_calls"]} / {r["tool_calls"]}',handoff_text(counts),
                               money(r["estimated_cny"]),
                               r["workflow_seconds"],r["runner_seconds"]])
        columns = ["prompt_tokens","completion_tokens","prompt_cache_hit_tokens"]
        inp,out,hit = [counters[k] for k in columns]
        peak = (Decimal("0.04")*hit + 2*counters["prompt_cache_miss_tokens"] + 8*out)/1_000_000
        resources.append([label,f"{inp:,} / {out:,}",f'{summary_usage["prompt_tokens"]:,} / {summary_usage["completion_tokens"]:,}',
                          rate(hit,inp),money(complete_sum(done,"estimated_cny")), money(peak) if all(
                              not r["uncertain"] for r in done) else "—",
                          money(sum(main_costs,Decimal(0))) if None not in main_costs else "—",
                          money(sum(aux_costs,Decimal(0))) if None not in aux_costs else "—",
                          round(sum(r["summary_latency_s"] for r in done),2),sum(r["runner_seconds"] for r in done),
                          sum(r["rounded_job_minutes"] for r in done),sum(r["held_minutes"] for r in rows)])
        signals.append([label,", ".join(f"{k}={v}" for k,v in sorted(term.items())),
                        ", ".join(f"{k}={v}" for k,v in sorted(trace_states.items())),changed,
                        f"{missing}/{linked}" if linked else "—", masked_failures,
                        handoff_text(sum(run_handoffs,Counter())) if run_handoffs and None not in run_handoffs else "—"])
    sections += ["## Outcome Denominators",table(["组别","预定","派发记录","已结束","可判","确认解决/预定","解决/派发","解决/可判","空补丁","基础设施失败","已结束但不可判"],outcomes),
                 "派发记录包括尚待对账的意图。基础设施失败包含在最后一列。任一工作流的 success 仅表示作业成功结束。",
                 "## Measured Token and Resource Usage",table(["组别","总输入 / 输出 Token","含摘要输入 / 输出","缓存命中","总费用 ¥","统一峰价等值 ¥","主模型 ¥","摘要 ¥","摘要延迟秒","Runner 秒","逐作业进位分","预算占用分"],resources),
                 "费用按服务端用量和时段计算，完整计价未知记为 —。峰价等值统一按每百万命中、未命中与输出 Token 的 0.04、2、8 元换算，可区分时段折扣和策略开销。摘要占总用量的一部分。Runner 秒取作业起止时长，逐作业进位是账单估计，预算占用另含安全余量及未完成预留。",
                 "## Per-Run Measurements",table(["实例","条件","官方结果","终止","输入 / 输出","单轮输入峰值","缓存命中","请求/含摘要/工具","交接使用/截断/未见使用/未核实","费用 ¥","端到端秒","Runner 秒"],individual),
                 "摘要交接按辅助请求计数。交接使用要求在后续主请求中找到相同摘要，截断要求响应长度、输出上限与退出证据相符。已接受但未见后续使用、证据不足的请求各自单列。",
                 "## Trajectory Diagnostics",table(["组别","终止状态","轨迹核验","实际改变发送历史的运行","后续动作引用在视图缺失/已关联","外层成功但管道阶段失败","交接使用/截断/未见使用/未核实"],signals),
                 "引用依据路径、符号等字面关联。轨迹计数限于通过核验的请求视图。字面匹配用于定位候选证据，其对后续决策的影响需要干预实验测量。"]
    audit = cells.get(("candidate",previous[0],"runtime-candidate"))
    if audit:
        source = cells.get(("runtime",previous[0],"full"))
        if not source or source["state"] != "finished" or str(audit["source_run"]) != str(source["run"]):
            raise ValueError("Candidate audit has no matching full-context parent")
        if audit["state"] == "finished" and (audit["model_calls"] != 0
                or Decimal(audit["estimated_cny"]) != 0 or any(audit["usage"].values())):
            raise ValueError("Score-only candidate audit reports model usage")
        sections += ["## Independent Candidate Grading",
                     table(["实例","原始主动提交","候选评分","字节与源一致","Runner 秒","逐作业进位分","预算占用分"],
                           [[previous[0], score(source), score(audit),audit.get("applied_candidate_verified"),
                             audit.get("runner_seconds"),audit.get("rounded_job_minutes"),audit["held_minutes"]]]),
                     "候选评分使用原始运行的终态工作区。原模型主动提交的评分保持在原组。候选单列，不进入解决率分母或模型用量组。"]
    sections += context_behavior(traces)
    sections += action_divergence(traces)
    sections += rescore_section(cells,new,store)
    finished = [r for r in cells.values() if r["state"]=="finished"]
    sections += ["## Aggregate Resource Usage",
                 table(["已结束作业组","已结算费用 ¥","Runner 秒","逐作业进位分","预算占用分（含待对账）"],
                       [[len(finished),money(complete_sum(finished,"estimated_cny")),
                         sum(r["runner_seconds"] for r in finished),
                         sum(r["rounded_job_minutes"] for r in finished),
                         sum(r["held_minutes"] for r in cells.values())]])]
    return "\n\n".join(sections)+"\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--store", type=Path, default=STORE)
    args = parser.parse_args()
    prev = [t["instance_id"] for t in load(ROOT/"experiments/tasks.json")["tasks"] if t["role"]=="development"]
    new = [t["instance_id"] for t in load(ROOT/"experiments/context-tasks.json")["tasks"]]
    text = render(load(args.store/"results.json"),load(args.store/"trace-diagnosis.json"),
                  load(ROOT/"artifacts/baseline-analysis.json"),prev,new,args.store)
    args.out.parent.mkdir(parents=True,exist_ok=True)
    with args.out.open("x",encoding="utf8") as f:
        f.write(text)


if __name__=="__main__":
    main()
