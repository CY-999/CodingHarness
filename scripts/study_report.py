"""Render frozen development comparisons from private archived study results, without network access."""
import argparse
from collections import Counter
from decimal import Decimal
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STORE = ROOT / "artifacts/context-study"
OFFICIAL = {"resolved", "unresolved", "empty_patch"}
LABELS = {"runtime/full": "旧题 Full", "paired/full": "新题 Full", "paired/mask": "新题 Mask",
          "summary/summary": "新题 Summary", "summary-check/summary": "旧题 Summary"}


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
    return (f"[{label}](https://github.com/CY-999/CodingHarness/actions/runs/{row['run']})"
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
    return [planned, len(rows), len(done), scored, rate(counts["resolved"],len(rows)),
            rate(counts["resolved"],scored), counts["empty_patch"], counts["infra_failure"], len(done)-scored]


def trace_cost(row, trace):
    """Only attribute primary/auxiliary costs if the settled total independently reconciles."""
    if trace.get("integrity") != "verified" or row.get("estimated_cny") is None:
        return None, None
    calls = trace["rounds"]
    if (len(calls) != row["settled_calls"] or any(c.get("estimated_cny") is None for c in calls)
            or any(c["purpose"] not in ("summary","agent") for c in calls)):
        raise ValueError(f"Incomplete verified call costs in {row['run']}")
    aux = sum((Decimal(c["estimated_cny"]) for c in calls if c["purpose"] == "summary"), Decimal(0))
    main = sum((Decimal(c["estimated_cny"]) for c in calls if c["purpose"] == "agent"), Decimal(0))
    if aux + main != Decimal(row["estimated_cny"]):
        raise ValueError(f"Trace costs differ from ledger in {row['run']}")
    return main, aux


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


def render(result, traces, baseline, previous, new):
    cases = {("runtime",i,"full") for i in previous} | {("paired",i,p) for i in new for p in ("full","mask")}
    cases |= {("summary",i,"summary") for i in new[:2]} | {("summary-check",previous[0],"summary")}
    cases.add(("candidate",previous[0],"runtime-candidate"))
    cells = {}
    for row in result["rows"]:
        key = row["wave"], row["instance"], row["policy"]
        if key not in cases or key in cells:
            raise ValueError(f"Unregistered or duplicate study cell {key}")
        cells[key] = row
    by_run = {str(t["run"]):t for t in traces["runs"]}
    old = frozen_rows(baseline,previous)
    sections = ["# 上下文实验逐题计量",
                "仅计当前冻结的探索性开发样本。链接指向各次私库运行。原始基线来自历史运行；同一新增题的 Full、Mask 共享本次 Runtime 与验收环境。"]
    base_pairs = [(old[i],cells.get(("runtime",i,"full"))) for i in previous]
    new_pairs = [(cells.get(("paired",i,"full")),cells.get(("paired",i,"mask"))) for i in new]
    base_table = []
    for i, (a,b) in zip(previous,base_pairs):
        b = b or {}
        base_table.append([i,score(a),a["termination"],score(b or None),b.get("termination"),
                           f'{a["model_calls"]} / {b.get("model_calls","—")}',
                           f'{a["peak_prompt"]} / {b.get("peak_prompt","—")}',
                           f'{money(a["estimated_cny"])} / {money(b.get("estimated_cny"))}'])
    sections += ["## 旧题 Runtime 对照", table(["实例","冻结基线","终止","Reliable Full","终止","调用 旧 / 新",
                                            "峰值输入 旧 / 新","费用 ¥ 旧 / 新"],base_table)]
    paired = []
    for i,(left,right) in zip(new,new_pairs):
        third = cells.get(("summary",i,"summary"))
        both = all(r and r.get("state")=="finished" and not r.get("uncertain") for r in (left,right))
        diff = (right["usage"]["prompt_tokens"]-left["usage"]["prompt_tokens"]) if both else None
        cost_delta = (Decimal(right["estimated_cny"])-Decimal(left["estimated_cny"])) if both and all(
            r.get("estimated_cny") is not None for r in (left,right)) else None
        paired.append([i,score(left),score(right),score(third) if i in new[:2] else "未列入补充批次",
                       diff,money(cost_delta)])
    sections += ["## 新题配对",table(["实例","Full","Observation Masking","LLM Summarization",
                                        "Mask − Full 输入 Token","Mask − Full ¥"],paired)]
    comparison = [["历史基线 → Reliable Full",*transitions(base_pairs)],["Full → Mask",*transitions(new_pairs)]]
    if any(k[0]=="summary" for k in cells):
        comparison.append(["Full → Summary",*transitions([(cells.get(("paired",i,"full")),
                                                           cells.get(("summary",i,"summary"))) for i in new[:2]])])
    if any(k[0]=="summary-check" for k in cells):
        comparison.append(["旧题 Full → Summary",*transitions([(cells.get(("runtime",previous[0],"full")),
                                                                cells.get(("summary-check",previous[0],"summary")))])])
    sections += ["## 解决状态转移", table(["对照","未解决→解决","解决→未解决","均解决","均未解决","无完整可判配对"],comparison),
                 "empty_patch 计为可判定的未解决，官方跳过其测试。基础设施失败、缺失评分及未派发的臂列入不可判配对。"]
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
        changed, linked, missing, masked_failures = 0,0,0,0
        for r in done:
            counters.update(r["usage"])
            summary_usage.update(r["summary_usage"])
            tr = by_run.get(str(r["run"]),{})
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
                               f'{r["model_calls"]} / {r["summary_calls"]} / {r["tool_calls"]}',money(r["estimated_cny"]),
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
                        f"{missing}/{linked}" if linked else "—", masked_failures])
    sections += ["## 结果分母",table(["组别","预定","派发记录","已结束","可判","解决/派发","解决/可判","空补丁","基础设施失败","已结束但不可判"],outcomes),
                 "派发记录包括尚待对账的意图。基础设施失败包含在最后一列；任一工作流的 success 仅表示作业成功结束。",
                 "## 真实用量",table(["组别","总输入 / 输出 Token","含摘要输入 / 输出","缓存命中","总费用 ¥","统一峰价等值 ¥","主模型 ¥","摘要 ¥","摘要延迟秒","Runner 秒","逐作业进位分","预算占用分"],resources),
                 "费用按服务端用量和时段计算，完整计价未知记为 —。峰价等值统一按每百万命中、未命中与输出 Token 的 0.04、2、8 元换算，可区分时段折扣和策略开销。摘要占总用量的一部分。Runner 秒取作业起止时长，逐作业进位是账单估计，预算占用另含安全余量及未完成预留。",
                 "## 每次运行",table(["实例","条件","官方结果","终止","输入 / 输出","单轮输入峰值","缓存命中","请求/含摘要/工具","费用 ¥","端到端秒","Runner 秒"],individual),
                 "## 轨迹诊断计数",table(["组别","终止状态","轨迹核验","实际改变发送历史的运行","后续动作引用在视图缺失/已关联","外层成功但管道阶段失败"],signals),
                 "引用依据路径、符号等字面关联；轨迹计数限于通过核验的请求视图。关联缺失无法单独证明该信息在后续决策中具有因果作用。",
                 f'阶段保守剩余额度 ¥{result["remaining_reservation_cny"]}，Runner {result["remaining_reservation_minutes"]} 分钟。']
    audit = cells.get(("candidate",previous[0],"runtime-candidate"))
    if audit:
        source = cells.get(("runtime",previous[0],"full"))
        if not source or source["state"] != "finished" or str(audit["source_run"]) != str(source["run"]):
            raise ValueError("Candidate audit has no matching full-context parent")
        if audit["state"] == "finished" and (audit["model_calls"] != 0
                or Decimal(audit["estimated_cny"]) != 0 or any(audit["usage"].values())):
            raise ValueError("Score-only candidate audit reports model usage")
        sections += ["## 已保全候选的独立验收",
                     table(["实例","原始主动提交","候选评分","字节与源一致","Runner 秒","逐作业进位分","预算占用分"],
                           [[previous[0], score(source), score(audit),audit.get("applied_candidate_verified"),
                             audit.get("runner_seconds"),audit.get("rounded_job_minutes"),audit["held_minutes"]]]),
                     "候选评分使用原始运行的终态工作区。原模型主动提交的评分保持在原组；候选单列，不进入解决率分母或模型用量组。"]
    finished = [r for r in cells.values() if r["state"]=="finished"]
    sections += ["## 阶段资源总计",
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
                  load(ROOT/"artifacts/baseline-analysis.json"),prev,new)
    args.out.parent.mkdir(parents=True,exist_ok=True)
    with args.out.open("x",encoding="utf8") as f:
        f.write(text)


if __name__=="__main__":
    main()
