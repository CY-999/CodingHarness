"""Render the formal cohort's Chinese findings from audited, local evidence."""
import argparse
from collections import Counter
from decimal import Decimal
from pathlib import Path

from harness.delivery import BUDGET_EXITS
from scripts.benchmark_report import ROOT, SCORED, STORE, read, rescore_table
from scripts.study_report import table


def fmt(value, places=2):
    return "—" if value is None else f"{Decimal(str(value)):,.{places}f}"


def percent(value):
    return "—" if value is None else fmt(Decimal(str(value)) * 100) + "%"


def interval(values, places=2):
    return " 至 ".join(fmt(x, places) for x in values) if values else "—"


def audit_match(results, audit):
    arms = {(r["instance"], r["arm"]): r for r in audit["arms"]}
    if len(arms) != len(audit["arms"]):
        raise ValueError("Duplicate audit cell")
    verified, checks = {}, Counter()
    for case in results["cases"]:
        for arm, result in case["runs"].items():
            key = case["instance"], arm
            record = arms.get(key)
            if not record or record["evidence"] == "pending":
                checks["awaiting_audit"] += 1
                continue
            if result["run"] != record["run"]:
                raise ValueError("Wrong run attached to a formal cell")
            checks[record["evidence"]] += 1
            if record["evidence"] != "verified":
                continue
            d, summary = record["delivery"], result["delivery"]
            if ((d["source"], d["active_sha256"], d["delivered_sha256"], d["grade"], d["additional_grade"]) !=
                (summary["source"], summary["active_patch_sha256"], summary["delivered_patch_sha256"], result["status"], result["fallback_status"])
                or record["model"]["calls"] != result["model_calls"] or record["tools"] != result["tool_calls"]
                or record["terminal"] != result["termination"] or d["additional_model_calls"] != 0):
                raise ValueError("Published result and independent receipt disagree")
            verified[key] = record
    return verified, checks


def select_examples(cases):
    def gain(c, x, y):
        return c["outcomes"][x] == "resolved" and c["outcomes"][y] in {"empty_patch", "unresolved"}
    def failed_fallback(c):
        return c["runs"]["B"]["delivery"].get("source") == "fallback" and c["outcomes"]["C"] == "unresolved"
    cases = [c for c in cases if "A" in c["runs"] and "B" in c["runs"]]
    seen, selected = set(), []
    for kind, predicate in (("C 同轨迹新增解决",lambda c:gain(c,"C","B")),
                            ("B 主动解决转换",lambda c:gain(c,"B","A")),
                            ("B 主动解决回退",lambda c:gain(c,"A","B")),
                            ("C 兜底交付仍未解",failed_fallback),
                            ("A、B 均主动解决",lambda c:c["outcomes"]["A"] == c["outcomes"]["B"] == "resolved"),
                            ("C 已交付但缺少可判评分",lambda c:c["runs"]["B"]["delivery"].get("delivered_bytes",0)>0
                             and c["outcomes"]["C"] not in SCORED)):
        candidate = next((c for c in cases if c["instance"] not in seen and predicate(c)),None)
        if candidate:
            seen.add(candidate["instance"])
            selected.append((kind,candidate))
    return selected


def delivery_diagnostics(cases, verified):
    reasons = {
        "termination_ineligible":"终止类型不在兜底范围",
        "unsettled_model_call":"模型用量尚未结算","termination_receipt_mismatch":"终态回执不一致",
        "action_receipts_incomplete":"动作完成回执不完整","workspace_busy":"工作区仍有进程",
        "workspace_changed":"两次采集的工作树不一致","checkpoint_rejected":"检查点校验失败",
        "evidence_unavailable":"完整性证据不可用","empty_or_sensitive_candidate":"捕获为空或含敏感内容"}
    rule_table, tool_table, refused = [], [], {}
    for arm,system in (("A","A+"),("B","C")):
        rows = [c["runs"][arm] for c in cases if arm in c["runs"]]
        receipts = [r for r in rows if r.get("delivery")]
        fired = [r for r in receipts if r["termination"] in BUDGET_EXITS]
        passed = [r for r in fired if r["delivery"]["source"] == "fallback"]
        counts = Counter(c["outcomes"][system] for c in cases
                         if c["runs"].get(arm,{}).get("delivery",{}).get("source") == "fallback")
        denied = Counter(r["delivery"]["reason"] for r in receipts if r["delivery"]["source"] == "none")
        refused[system] = denied
        rule_table.append([system,len(receipts),sum(r["termination"]!="Submitted" for r in receipts),len(fired),
                           len(fired)-len(passed)-denied["empty_or_sensitive_candidate"],denied["empty_or_sensitive_candidate"],
                           len(passed),counts["resolved"],counts["unresolved"],len(passed)-counts["resolved"]-counts["unresolved"]])
        tools = [r for (_,s),r in verified.items() if s == arm]
        total = sum(r["tools"] for r in tools)
        repeats = sum(r["exact_repeat_commands"] for r in tools)
        timeouts = sum(r["timed_out_tools"] for r in tools)
        tool_table.append([arm,len(tools),total if tools else "—",repeats if tools else "—",
                           percent(repeats/total if total else None),
                           f"{timeouts} / {sum(r['timed_out_tools']>0 for r in tools)}" if tools else "—"])
    blocks = [table(["口径","有交付记录","非主动终止","预算或时间触发","证据未通过","空或敏感候选",
                     "实际纳入","已解","官方未解","尚无可判结论"],rule_table),
              "触发数只含冻结规则列明的终态。上游步限为 50、原始 cost_limit 为 0，因此 LimitsExceeded 对应步限。"
              "CallLimit、BudgetLimit、ContextLimit、TokenLimit 与 TimeExceeded 分别表示调用、人民币、上下文、累计 Token 和墙钟上限。"
              "官方未解决数只计实际纳入且收到 unresolved 判定的附加预测。"]
    observed = sorted(set(refused["A+"]) | set(refused["C"]))
    if observed:
        blocks.append(table(["未兜底的回执原因","A+","C"],[[f"{reasons.get(code, '其他回执')}（{code}）",
                            refused["A+"][code],refused["C"][code]] for code in observed]))
    blocks.extend([table(["原始推理臂","已审计轨迹","工具执行","重复命令","占工具执行比例","超时信号次数 / 涉及轨迹数"],tool_table),
        "同一轨迹内，逐字相同命令在首次之后的每次执行计为一次重复，可能包含修改后的必要复测。"
        "超时信号取结构化超时标记或退出码 124、137；这些退出码也可能来自命令自身或资源中断。"])
    return blocks


def provider_diagnostics(verified):
    rates, identities = [], []
    for arm in ("A","B"):
        models = [record["model"] for (_,s),record in verified.items() if s == arm]
        tariffs, seen, counts = Counter(), Counter(), Counter()
        ambiguous = 0
        for m in models:
            if m["calls"] != sum(m["tariff_counts"].values()):
                raise ValueError("Tariff counts differ from verified calls")
            tariffs.update(m["tariff_counts"])
            names = m["response_models"]
            seen.update(names)
            if m["calls"] and len(names) == 1:
                counts[names[0]] += m["calls"]
            elif m["calls"]:
                ambiguous += m["calls"]
        for name in sorted(seen):
            identities.append([arm,name,seen[name],counts[name]])
        if ambiguous:
            identities.append([arm,"多标识轨迹，无法逐次分配","—",ambiguous])
        guard = [m for m in models if m.get("calibrated_guard_breaches") is not None and m.get("hard_breach") is not None]
        rates.append([arm,len(models),sum(m["calls"] for m in models),
                      *[tariffs[t] for t in ("peak","off_peak","unknown")],len(guard),
                      sum(m["calibrated_guard_breaches"] for m in guard) if guard else "—",
                      sum(m["hard_breach"] is True for m in guard) if guard else "—"])
    return [table(["臂","实际响应中的模型标识","出现轨迹数","可归属请求数或待分配请求数"],identities),
            "冻结请求指定 deepseek-flash、关闭 thinking、temperature=0、top_p=1。表中标识来自服务端响应。"
            "若服务端仅返回别名，底层模型权重的具体部署版本仍未知。",
            table(["臂","已审计轨迹","已结算请求","峰时","低价时段","费率未知","有守卫数据轨迹",
                   "输入估算越界次数","触及硬界轨迹数"],rates),
            "费率以请求和响应时间核验。输入估算越界指服务端实测输入超过当次预估上界；A 采用整包字节估算，"
            "B 采用已结算前缀的校准估算，出现越界后退回整包估算。硬界按轨迹计数，涵盖实测输入与预留输出之和"
            "超过上下文上限、实测输入超过整包字节上界，或输出超过预留上限。未发送的被拦请求体现在终止状态中。"]


def termination_comparison(cases):
    pairs = [c for c in cases if {"A","B"} <= c["runs"].keys()]
    groups = {}
    for case in pairs:
        groups.setdefault(case["runs"]["B"]["termination"] or "unknown",[]).append(case)
    def counts(group, arm, metric):
        values = [c["runs"][arm].get(metric) for c in group]
        return sum(values) if all(x is not None for x in values) else None
    rows = []
    for cause,group in sorted(groups.items()):
        cells=[]
        for metric in ("model_calls","tool_calls"):
            cells.append(" / ".join("—" if (x:=counts(group,arm,metric)) is None else str(x) for arm in ("A","B")))
        solved = " / ".join(str(sum(c["outcomes"][s]=="resolved" for c in group)) for s in ("A","B","C"))
        rows.append([cause,len(group),*cells,solved])
    blocks=[table(["B 终止状态","配对数","A / B 模型调用","A / B 工具执行","A / B / C 确认解决"],rows)]
    def call_delta(group):
        a,b=(counts(group,k,"model_calls") for k in ("A","B"))
        return b-a if a is not None and b is not None else None
    timeouts=groups.get("ToolTimeout",[])
    if timeouts:
        other=[c for c in pairs if c["runs"]["B"]["termination"]!="ToolTimeout"]
        x,y,z=(call_delta(g) for g in (timeouts,other,pairs))
        if None not in (x,y,z):
            blocks.append(f"按 B 的终止状态事后分层，{len(timeouts)} 条工具超时轨迹的 B−A 模型调用差为 {x:+d}，"
                          f"其余 {len(other)} 题为 {y:+d}，全部合计 {z:+d}。"
                          + ("总体调用数下降主要来自超时后提前停止。" if x<0<y and z<0 else "")
                          + "该分层描述观察到的终态，无法单独估计超时处理的因果效应。")
    return blocks


def render(results, audit):
    verified, checks = audit_match(results, audit)
    cases, perf, comps = results["cases"], results["performance"], results["comparisons"]
    n, done = results["denominator"], results["completed_runs"]
    if n != 60 or len(cases) != n or len({c["instance"] for c in cases}) != n:
        raise ValueError("Expected the sealed 60-instance cohort")
    a, b, c = (perf[s] for s in ("A","B","C"))
    count_pairs = sum(set(x["runs"]) == {"A","B"} for x in cases)
    unavailable = Counter(x["eligibility"] for x in cases if x["eligibility"] != "ready")
    repos = Counter(x["instance"].rsplit("-",1)[0].replace("__","/") for x in cases)
    largest = "、".join(f"{name}（{n} 题）" for name,n in sorted(repos.items(),key=lambda item:(-item[1],item[0]))[:3])
    blocks = ["# 封存 SWE-bench Lite 子集的正式评测",
        f"在预先封存的 {n} 题中，共有 {done} 次已归档作业、{count_pairs} 题具有 A、B 双臂记录。"
        f"原始 mini-SWE-agent（A）、Reliable Runtime + Full Context（B）和增加终态兜底交付的系统（C）"
        f"分别确认解决 **{a['confirmed_resolved']}/{n}、{b['confirmed_resolved']}/{n}、{c['confirmed_resolved']}/{n}**。"
        f"C 有 {c['without_verdict']} 题尚无可判结果。该队列是 SWE-bench Lite 测试集的预注册子集。"
        " [逐题记录](benchmark-cases.md) · [公开数值与补丁摘要](../experiments/benchmark-results.json)",
        "## 官方评分与交付",
        "A 与 B 各自独立推理，模型参数、实例镜像、单任务限额和官方评分环境相同。A+ 复用 A 的轨迹，C 复用 B 的轨迹。"
        "两种兜底口径均保留主动提交，只为满足冻结完整性条件的预算终态增加预测。"
        "下表的确认率以 60 为分母；可判样本含官方空补丁。空补丁率与异常终止率以有交付记录的推理为分母。",
        table(["口径","已解 / 可判","60 题确认率","可判题解决率","未判","空补丁 / 有记录","异常终止 / 有记录","新增送评","每确认解决 1 题费用 ¥（时段 / 峰价）"],
              [[s,f"{p['confirmed_resolved']} / {p['scored']}",percent(p["confirmed_rate"]),percent(p["scored_resolved_rate"]),p["without_verdict"],
                f"{p['empty_predictions']} / {p['explicit_predictions']}",f"{p['abnormal_terminations']} / {p['explicit_predictions']}",
                p["added_fallback_predictions"],f"{fmt(p['cny_per_confirmed_success'],4)} / {fmt(p['uniform_cny_per_confirmed_success'],4)}"]
               for s,p in ((s,perf[s]) for s in ("A","B","C","A+"))]),
        "每确认解决一题的费用将该臂全部推理费用分摊到已确认解决数，含失败和未判任务的已知费用。"
        + (f"预注册清单中有 {sum(unavailable.values())} 题在推理前被标记为受限或不可运行，仍保留在分母。"
           if unavailable else ""),
        "## 同题转换与统计不确定性",
        table(["对照（前者减后者）","可判配对","新增 / 回退","解决率差 pp","配对 bootstrap 95% 区间 pp","精确 McNemar 双侧 p","全 60 题差值边界 pp"],
              [[k,v["paired"],f"{v['gains']} / {v['losses']}",fmt(v["percentage_points"]),
                interval(v["paired_bootstrap_95_pp"]),fmt(v["exact_mcnemar_p"],4),interval(v["all_registered_effect_bounds_pp"])]
               for k,v in comps.items()]),
        f"B 相对 A 有 {comps['B-A']['gains']} 题从未解转为已解、{comps['B-A']['losses']} 题从已解变为未解。"
        f"C 相对 B 在同一轨迹上新增解决 {comps['C-B']['gains']} 题。"
        "配对差与区间使用双方均有可判结论的实例。60 题边界将缺失成绩分别取可能的两端；区间反映本次题目配对的变化。"
        "每种方法每题只有一条采样轨迹，A 与 B 的独立采样仍可能造成差异。C 与 B、A+ 与 A 的同轨迹比较可直接归因于交付规则。"
        f"封存题来自 {len(repos)} 个仓库，数量最多的三个为 {largest}。结论受该仓库构成、可判覆盖及单次采样影响，"
        "推广到完整 Lite 或其他模型需要独立证据。",
        "## 推理效率、预算利用与缓存"]
    metrics = (("model_calls","模型调用",1),("tool_calls","工具执行",1),("estimated_cny","实际时段费用 ¥",5),
               ("uniform_peak_cny","统一峰价费用 ¥",5),("prompt_tokens","输入 Token",1),("completion_tokens","输出 Token",1),
               ("prompt_cache_hit_tokens","缓存命中 Token",1),("prompt_cache_miss_tokens","缓存未命中 Token",1),
               ("peak_prompt","峰值输入 Token",1),("workflow_seconds","端到端时长 s",1),("rounded_job_minutes","Runner 分钟",1))
    efficiency = []
    for key,label,places in metrics:
        ma,mb = (results["arms"][s]["metrics"][key] for s in ("A","B"))
        pair = results["paired_efficiency"][key]
        def total_and_median(m):
            if key == "peak_prompt":
                return f"{fmt(m['max'],places)} / {fmt(m['median'],places)}" if m["n"] else "—"
            return f"{fmt(m['sum'],places)} / {fmt(m['median'],places)}" if m["n"] else "—"
        efficiency.append([label,total_and_median(ma),total_and_median(mb),pair["n"],fmt(pair["median"],places),
                           interval(pair["leave_one_out"],places)])
    blocks.extend([table(["指标","A 总计 / 逐题中位数","B 总计 / 逐题中位数","可配对","B−A 逐题差中位数",
                          "剔除任一题后 B−A 合计范围"],efficiency),
        f"A、B 的累计输入缓存命中率分别为 {percent(results['arms']['A']['cache_hit_rate'])}、{percent(results['arms']['B']['cache_hit_rate'])}。"
        "峰值输入一行列出各臂最大值与逐题中位数。端到端时长包括排队、推理、评分与归档；Runner 分钟按作业向上取整。"
        "统一峰价按每百万命中输入 ¥0.04、未命中输入 ¥2、输出 ¥8 重算；实际时段费用由已结算用量和分时费率计算。",
        *provider_diagnostics(verified), *termination_comparison(cases), "## 兜底交付与轨迹核验"])
    fees = results["paired_efficiency"]["estimated_cny"]
    peak = results["paired_efficiency"]["uniform_peak_cny"]
    if fees["n"] and peak["n"]:
        sensitivity = fees["leave_one_out"]
        reversal = len(sensitivity)==2 and Decimal(sensitivity[0])<0<Decimal(sensitivity[1])
        blocks.insert(-1,f"{fees['n']} 个费用可配对实例的 B−A 时段费用合计 ¥{fmt(fees['sum'],8)}，"
                      f"逐题差中位数 ¥{fmt(fees['median'],8)}。"
                      + ("剔除任一单题的总差范围跨零，费用方向对个别题目敏感。" if reversal else "")
                      + f"统一峰价下配对总差为 ¥{fmt(peak['sum'],8)}，剔一题总差范围为 ¥{interval(peak['leave_one_out'],8)}。")
    shared = []
    for case in cases:
        key = case["instance"]
        if (key,"A") in verified and (key,"B") in verified:
            p = audit["pairs"][key]
            v = verified[key,"B"]
            if (p["evidence"] != "verified" or p["c_source_run"] != v["run"] or
                    p["c_source_trajectory_sha256"] != v["trajectory_sha256"] or p["c_extra_model_calls"] != 0):
                raise ValueError("Unverified shared trajectory")
            shared.append(p)
    q = sum(p["first_request_equal"] is True for p in shared)
    distinct = sum(p["first_request_equal"] is True and p["first_distinct_action"] == 1 for p in shared)
    model_calls = sum(v["model"]["calls"] for v in verified.values())
    gains={}
    for variant,arm in (("A+","A"),("C","B")):
        gains[variant]={case["instance"] for case in cases if case["outcomes"][variant]=="resolved"
                        and case["outcomes"][arm] in {"unresolved","empty_patch"}}
    shared_gains=sorted(gains["A+"] & gains["C"])
    extra_runs = []
    for arm,variant in (("A","A+"),("B","C")):
        admitted = [v for (i,s),v in verified.items() if s == arm and v["delivery"]["source"] == "fallback"]
        diff = comps[variant+"-"+arm]
        additional_time = []
        for case in cases:
            r = case["runs"].get(arm,{})
            if (case["instance"],arm) in verified and r.get("delivery",{}).get("source") == "fallback":
                value = r.get("grading_phase_seconds",{}).get("fallback")
                if value is not None:
                    additional_time.append(value)
        extra_runs.append([variant,perf[variant]["added_fallback_predictions"],len(admitted),diff["gains"],diff["losses"],
                          sum(v["delivery"]["additional_model_calls"] for v in admitted) if admitted else "—",
                          f"{len(additional_time)} / {sum(additional_time)}" if additional_time else "—"])
    blocks.extend([table(["口径","规则新增预测","独立核验新增预测","可判新增解决","可判回退","已核验额外模型调用",
                         "有额外评分时长记录数 / 总秒数"],extra_runs),
        f"A+ 与 C 同轨迹兜底各新增解决 {len(gains['A+'])}、{len(gains['C'])} 题，其中 {len(shared_gains)} 题重合。"
        + ("共同新增解决的实例为 " + "、".join(shared_gains) + "。" if shared_gains else "")
        + "两臂共享的交付收益应与独立采样下的 Runtime 差异分别解读。",
        f"原始请求与响应逐笔核验覆盖 {len(verified)}/{done} 臂、{model_calls:,} 次调用。"
        f"{len(shared)} 个双臂样本可比较首请求，其中 {q} 个首请求字节一致；其中 {distinct} 个在首次模型动作就出现分歧。"
        f"对已核验的 B→C，报告逐题绑定相同的轨迹 SHA-256；后处理只增加必要的工作树检查和官方评分。"
        + (f"其余审计状态为 {dict((k,v) for k,v in sorted(checks.items()) if k != 'verified')}。" if done != len(verified) else ""),
        table(["终止状态","A 次数","B 次数"],[[k,results["arms"]["A"]["terminations"].get(k,0),
              results["arms"]["B"]["terminations"].get(k,0)] for k in sorted(set(results["arms"]["A"]["terminations"])
              | set(results["arms"]["B"]["terminations"]))]),
        *delivery_diagnostics(cases,verified),
        "## 代表性实例",
        "按封存清单顺序，在下列实际出现的转换或终态中各取首个尚未引用的实例。选例仅用于解释已报告的逐题结果。"])
    examples = []
    for kind,case in select_examples(cases):
        arow,brow = (case["runs"][s] for s in ("A","B"))
        final = brow.get("delivery",{})
        examples.append([kind,case["instance"]," / ".join(case["outcomes"][s] for s in ("A","B","C","A+")),
                         f"{arow.get('model_calls')} / {brow.get('model_calls')}",brow.get("termination") or "—",
                         f"{final.get('source','—')} / {final.get('delivered_bytes','—')}"])
    if examples:
        blocks.append(table(["类型","实例","A / B / C / A+ 官方状态","A / B 模型调用","B 终止","C 来源 / 字节"],examples))
    else:
        blocks.append("当前没有符合选例条件的双臂记录。")
    paid, holds = (Decimal(results[k]) for k in ("priced_cny","held_cny"))
    blocks.extend(["## 资源与可复现范围",
        f"API 已按实际时段核算 ¥{fmt(paid,6)}，费用未知的已归档作业 {results['unpriced']} 个。"
        f"含未结算预留的累计金额为 ¥{fmt(holds,6)}，¥15 上限内的剩余额度为 ¥{fmt(Decimal(15)-holds,6)}。"
        f"预检与已归档作业合计 {results['phase_jobs_minutes']} 个标准 Runner 分钟；"
        f"含在途预留共 {results['held_minutes']} 分钟，相对 800 分钟上限剩余 {800-results['held_minutes']} 分钟。"
        "按作业取整的分钟数用于控制免费额度。",
        "终态兜底的完整性校验、主动提交优先和未知动作拒收已有单元、回放与 Docker 夹具证据。"
        "开发实验中 10 份异常终态候选有 4 份通过官方评分，覆盖 2 个实例；这些成绩只解释交付机制的研发动机。"
        "历史上下文遮蔽减少输入但可能降低缓存命中，独立开发样本上的执行恢复也未形成稳定解决率优势。"
        "本次正式推理冻结 Full Context。 [架构与交付规则](benchmark-delivery.md) · [缓存研究](context-results.md) · [开发候选验收](decision-results.md)",
        "机器可读的逐题汇总可公开复核。持有本地加密研究归档及解密权限时，从仓库根目录依次运行 "
        "`python -m scripts.benchmark_audit`、`python -m scripts.benchmark_report --publish`、`python -m scripts.benchmark_findings`。"
        "报告只发布可追溯的汇总数据。原始请求、工具命令和补丁正文存放于受控研究归档中。"])
    if results.get("rescores"):
        notes = {
            "psf__requests-2317": "Requests 的两份原预测遇到网络基础设施错误。修复提供隔离的真实 HTTP 和 HTTPS 服务、不同主机名的普通 HTTP 服务及 TCP 超时条件。",
            "astropy__astropy-14182": "Astropy 的原评分运行了目标测试，但可编辑安装报告构建依赖缺失。该题在相同 wheelhouse 增补固定版本 setuptools 后做敏感性复验。",
        }
        explanations = "".join(notes.get(i, "") for i in dict.fromkeys(r["instance"] for r in results["rescores"]))
        blocks.extend(["## 原预测的环境复验", explanations +
            "每次复验使用同一原预测，模型调用增量为零。主分析保留已有可判原成绩，原基础设施异常由最新一轮环境合格、"
            "且官方证据完备的复验补齐。各轮均独立列出，作业分钟按批次计一次。",rescore_table(results)])
        for review in results["rescores"]:
            if review.get("environment") != "requests-session-ca":
                continue
            checks = review["environment_checks"].values()
            counts = {(s["pytest_summary"]["passed"], s["pytest_summary"]["failed"]) for s in checks
                      if s.get("pytest_summary")}
            if len(counts) == 1 and all(s.get("pytest_summary") for s in checks):
                passed, failed = counts.pop()
                blocks.append(f"Requests 最终复验的两臂均记录 pytest 通过 {passed} 项、失败 {failed} 项。"
                              "上表的官方解决状态只采用已登记的目标和回归用例。")
    samples = []
    for phase, label in (("inference", "推理及镜像准备"), ("active_grading", "主动预测评分"),
                         ("fallback_grading", "新增兜底预测评分")):
        observed = [r["resource_samples"][phase] for case in cases for r in case["runs"].values()
                    if phase in r.get("resource_samples", {})]
        if observed:
            samples.append([label, len(observed), sum(x["sample_count"] for x in observed),
                fmt(max(x["peak_disk_growth_bytes"] for x in observed)/2**30),
                fmt(min(x["min_disk_free_bytes"] for x in observed)/2**30),
                fmt(min(x["min_mem_available_kib"] for x in observed)/2**20)])
    if samples:
        blocks.extend(["## Runner 实测容量",
            table(["阶段","有采样作业","采样点","相对阶段起点最大磁盘增长 GiB","最少剩余磁盘 GiB","最少可用内存 GiB"], samples),
            "容量来自原始作业中的宿主采样。各阶段独立取极值，时长与内存均包含控制进程和容器开销。"])
    return "\n\n".join(blocks) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results",type=Path,default=ROOT/"experiments/benchmark-results.json")
    parser.add_argument("--audit",type=Path,default=STORE/"audit.json")
    parser.add_argument("--output",type=Path,default=ROOT/"docs/benchmark-results.md")
    args = parser.parse_args()
    args.output.write_text(render(read(args.results),read(args.audit)),encoding="utf-8")


if __name__ == "__main__":
    main()
