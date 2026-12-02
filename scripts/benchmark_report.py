"""Reconstruct the sealed Lite cohort's outcomes, paired effects, and resource use."""
import argparse
from collections import Counter
from datetime import datetime
from decimal import Decimal
import hashlib
import json
from math import ceil, comb, floor
from pathlib import Path
import random
from statistics import median
from zipfile import Path as ZipPath, ZipFile

from scripts.analyze_runs import resources
from scripts.study_report import table


ROOT = Path(__file__).resolve().parents[1]
STORE = ROOT / "artifacts/benchmark-study"
DENOMINATOR = 60
HOLDOUT = "7ab1d1f8ba01089cbdab8a393a425bf7af5034034d81614ab06d4b78f5443c8b"
SCORED = {"resolved", "unresolved", "empty_patch"}
METRICS = ("model_calls", "tool_calls", "estimated_cny", "uniform_peak_cny", "prompt_tokens",
           "completion_tokens", "prompt_cache_hit_tokens", "prompt_cache_miss_tokens",
           "peak_prompt", "workflow_seconds", "rounded_job_minutes")


def read(path):
    return json.loads(path.read_bytes())


def zip_json(path, name):
    if path.is_file():
        with ZipFile(path) as archive:
            if name in archive.namelist():
                return json.loads(archive.read(name))
    return {}


def grading_durations(path):
    durations={}
    if path.is_file():
        with ZipFile(path) as archive:
            for name in archive.namelist():
                if name.endswith("evidence/run.log"):
                    marks=[]
                    for line in archive.read(name).decode(errors="replace").splitlines():
                        parts=line.split()
                        if len(parts)==2 and len(parts[0])==20 and parts[0].endswith("Z") and parts[0][10]=="T":
                            try:
                                marks.append(datetime.fromisoformat(parts[0]))
                            except ValueError:
                                continue
                    if len(marks)>=2:
                        durations[name.removesuffix("evidence/run.log").rstrip("/") or "active"]=int(
                            (marks[-1]-marks[0]).total_seconds())
    return durations


def resource_samples(folder):
    phases = {}
    for archive_name, members, disk_field, memory_field in (
        ("inference-evidence.zip", {"inference": "resources.csv"}, "free_bytes", "mem_available_kib"),
        ("evaluation.zip", {"active_grading": "evidence/resources.csv",
                            "fallback_grading": "fallback/evidence/resources.csv"},
         "docker_fs_free_bytes", "host_mem_available_kib"),
    ):
        path = folder / archive_name
        if path.is_file():
            with ZipFile(path) as archive:
                for label, member in members.items():
                    measurements = resources(ZipPath(archive, member), disk_field, memory_field)
                    if measurements:
                        phases[label] = measurements
    return phases


def effect(pairs):
    """Candidate minus comparator; retain all registered cases for missing-outcome bounds."""
    signs = []
    lower = upper = 0
    for candidate, baseline in pairs:
        x = int(candidate == "resolved") if candidate in SCORED else None
        y = int(baseline == "resolved") if baseline in SCORED else None
        lower += (x if x is not None else 0) - (y if y is not None else 1)
        upper += (x if x is not None else 1) - (y if y is not None else 0)
        if x is not None and y is not None:
            signs.append(x-y)
    n = len(signs)
    gain, loss = signs.count(1), signs.count(-1)
    discordant = gain+loss
    p = min(1., 2*sum(comb(discordant,k) for k in range(min(gain,loss)+1))/2**discordant) if n else None
    interval = None
    if n:
        rng = random.Random(20261202)
        samples = sorted(100*sum(rng.choices(signs,k=n))/n for _ in range(10000))
        interval = [samples[floor(.025*(len(samples)-1))],samples[ceil(.975*(len(samples)-1))]]
    return dict(paired=n, gains=gain, losses=loss, percentage_points=100*(gain-loss)/n if n else None,
                exact_mcnemar_p=p, paired_bootstrap_95_pp=interval,
                all_registered_effect_bounds_pp=[100*lower/len(pairs),100*upper/len(pairs)])


def metric(row, name):
    value=(row.get("usage") or {}).get(name,row.get(name))
    return None if value is None else Decimal(str(value))


def arm_summary(rows):
    values = {}
    for name in METRICS:
        known = [v for r in rows if (v:=metric(r,name)) is not None]
        values[name] = {"n":len(known),"sum":str(sum(known,Decimal(0))),
                        "median":str(median(known)) if known else None,
                        "max":str(max(known)) if known else None}
    hits = Decimal(values["prompt_cache_hit_tokens"]["sum"])
    tokens = Decimal(values["prompt_tokens"]["sum"])
    return dict(rows=len(rows), metrics=values, cache_hit_rate=float(hits/tokens) if tokens else None,
                terminations=dict(Counter(r.get("termination") or "unknown" for r in rows)),
                delivery_sources=dict(Counter(r["delivery"].get("source","unknown") for r in rows)),
                delivery_reasons=dict(Counter(r["delivery"].get("reason","unknown") for r in rows)))


def paired_efficiency(cases):
    out={}
    for name in METRICS:
        values=[]
        for case in cases:
            a,b=(case["runs"].get(k,{}) for k in ("A","B"))
            x,y=metric(a,name),metric(b,name)
            if x is not None and y is not None:
                values.append(y-x)
        total=sum(values,Decimal(0))
        without=[total-v for v in values] if len(values)>1 else []
        out[name]=dict(n=len(values),sum=str(total),median=str(median(values)) if values else None,
                       leave_one_out=[str(min(without)),str(max(without))] if without else [])
    return out


def audited_row(r):
    folder=STORE/str(r["run"])
    collection=read(folder/"collection.json")
    if not collection["complete"] or collection["identity"]["run_id"]!=r["run"]:
        raise ValueError("Missing immutable archive receipt")
    for name,digest in collection["sha256"].items():
        with (folder/name).open("rb") as f:
            if hashlib.file_digest(f,"sha256").hexdigest()!=digest:
                raise ValueError(f"Archive differs for {r['run']} / {name}")
    delivery=zip_json(folder/"inference-evidence.zip","delivery.json")
    if delivery and (delivery["instance_id"]!=r["instance"] or delivery["arm"]!=r["arm"]):
        raise ValueError("Wrong delivery source")
    for prefix,key in (("","status"),("fallback/","fallback_status")):
        outcome=r.get(key)
        if outcome not in SCORED:
            continue
        archive=folder/"evaluation.zip"
        note=zip_json(archive,prefix+"evidence/outcome.json")
        if note.get("instance_id")!=r["instance"] or note["official_status"]!=outcome:
            raise ValueError("Official outcome differs from ledger")
        if outcome in {"resolved","unresolved"}:
            pred=zip_json(folder/"prediction.zip",prefix+"prediction.jsonl")
            with ZipFile(archive) as z:
                paths=[n for n in z.namelist() if n.startswith(prefix+"logs/run_evaluation/")
                       and n.endswith("/"+r["instance"]+"/patch.diff")]
                if len(paths)!=1 or z.read(paths[0])!=pred["model_patch"].encode():
                    raise ValueError("Official scorer applied different prediction bytes")
                path=paths[0].rsplit("/",1)[0]
                detail=json.loads(z.read(path+"/report.json"))[r["instance"]]
                if detail.get("resolved")!=(outcome=="resolved") or (outcome=="resolved" and not detail.get("patch_successfully_applied")):
                    raise ValueError("Official instance report disagrees")
    keys=("arm","run","sha","status","fallback_status","failure_reason","termination","usage","uniform_peak_cny",
          "estimated_cny","model_calls","tool_calls","peak_prompt","workflow_seconds","rounded_job_minutes","uncertain")
    row={k:r.get(k) for k in keys}
    row["archive_sha256"] = {
        name: digest for name, digest in collection["sha256"].items()
        if name in {"sealed-inference-evidence.zip", "sealed-prediction.zip", "sealed-evaluation.zip"}
    }
    row["grading_phase_seconds"]=grading_durations(folder/"evaluation.zip")
    row["resource_samples"]=resource_samples(folder)
    row["delivery"]={k:delivery[k] for k in ("source","reason","active_bytes","delivered_bytes","active_patch_sha256",
                                             "delivered_patch_sha256") if k in delivery}
    return row


def collect_rescores(cases):
    from scripts import benchmark_rescore as rescore

    if not rescore.LEDGER.is_file():
        return [], 0, 0
    by_id = {case["instance"]: case for case in cases}
    ledger = read(rescore.LEDGER)
    collected = []
    minutes = 0
    for row in ledger:
        if row["state"] != "finished":
            continue
        case = by_id[row["instance"]]
        records = rescore.verify_group(case["instance"])
        if row["sources"] != records or "original_outcomes" in case:
            raise ValueError("Duplicate regrade or provenance differs from registration")
        folder = rescore.STORE / str(row["score_run"])
        elapsed = billed = 0
        for role in ("score", "relay"):
            if row.get(role+"_run") is not None:
                jobs = read(folder / (role+"-jobs.json"))
                seconds, charge, _ = rescore.base.budget_minutes(jobs, {"score": row["limit"], "relay": 2})
                elapsed += seconds
                billed += charge
        if (elapsed != row["runner_seconds"] or billed != row["rounded_job_minutes"]
                or billed != row["held_minutes"] or Decimal(row["held_cny"]) != 0):
            raise ValueError("Regrade usage disagrees with GitHub job receipts")
        outcomes = {r["arm"] + "-" + r["role"]: "unscored" for r in records}
        if row.get("evidence_sha256"):
            for name, digest in (("evaluation.zip", row["evidence_sha256"]),
                                 ("sealed-evaluation.zip", row["wire_sha256"])):
                with (folder / name).open("rb") as f:
                    if hashlib.file_digest(f, "sha256").hexdigest() != digest:
                        raise ValueError("Regrade archive digest changed")
            if not row.get("evidence_error"):
                outcomes = rescore.verified_outcomes(case["instance"], records, folder,
                    {"id": row["score_run"]}, row.get("relay_run"), row.get("ciphertext_sha256"))
        if outcomes != row["outcomes"]:
            raise ValueError("Regrade verdict differs from independent check")
        case["original_outcomes"] = case["outcomes"].copy()
        sensitivity = case["outcomes"].copy()
        for r in records:
            arm = r["arm"]
            source = case["runs"][arm]
            delivered = "C" if arm == "B" else "A+"
            if source["run"] != r["source_run"] or source["sha"] != r["source_sha"]:
                raise ValueError("Regrade source is not the original arm")
            prefix = "active" if r["role"] == "active" else "delivered"
            delivery = source["delivery"]
            if (delivery["source"] != r["role"] or delivery[prefix+"_bytes"] != r["patch_bytes"]
                    or delivery[prefix+"_patch_sha256"] != r["patch_sha256"]):
                raise ValueError("Regrade prediction does not match verified original delivery")
            systems = [delivered] if r["role"] == "fallback" else [arm, delivered]
            outcome = outcomes[arm + "-" + r["role"]]
            for key in systems:
                sensitivity[key] = outcome
                if case["outcomes"][key] not in SCORED and outcome in SCORED:
                    case["outcomes"][key] = outcome
        case["rescore_outcomes"] = sensitivity
        published = {k: row.get(k) for k in ("instance","sha","score_run","relay_run","conclusion",
                         "evidence_error","wire_sha256","sources","outcomes","rounded_job_minutes","runner_seconds")}
        checks = {}
        for r in records:
            prefix = r["arm"]+"-"+r["role"]
            build = zip_json(folder/"evaluation.zip", prefix+"/build.json")
            service = zip_json(folder/"evaluation.zip", prefix+"/environment.json")
            if build:
                checks[prefix] = {k:build[k] for k in ("wheel_count","editable_install")}
            if service:
                checks[prefix] = {k:service[k] for k in ("fixture","probe")}
        published["environment_checks"] = checks
        collected.append(published)
        minutes += row["rounded_job_minutes"]
    return collected, minutes, sum(r["held_minutes"] for r in ledger)


def build():
    manifest=read(ROOT/"experiments/formal-tasks.json")
    tasks=manifest["tasks"]
    ids=[t["instance_id"] for t in tasks]
    if len(set(ids))!=len(ids) or len(ids)!=DENOMINATOR or hashlib.sha256("\n".join(sorted(ids)).encode()).hexdigest()!=HOLDOUT:
        raise ValueError("Sealed cohort differs")
    ledger=read(STORE/"ledger.json") if (STORE/"ledger.json").exists() else []
    done=[r for r in ledger if r["state"]=="finished"]
    runs={(r["instance"],r["arm"]):audited_row(r) for r in done}
    if len(runs)!=len(done) or any(i not in ids or arm not in ("A","B") for i,arm in runs):
        raise ValueError("Duplicate or foreign benchmark cell")
    cases=[]
    for task in tasks:
        i=task["instance_id"]
        rs={k:runs[i,k] for k in ("A","B") if (i,k) in runs}
        status={}
        for arm,system in (("A","A+"),("B","C")):
            r=rs.get(arm,{})
            active=r.get("status") or (task["status"] if task["status"]!="ready" else "not_run")
            status[arm]=active
            status[system]=(r.get("fallback_status") or "unscored") if r.get("delivery",{}).get("source")=="fallback" else active
        cases.append(dict(instance=i,eligibility=task["status"],reason=task.get("reason"),runs=rs,outcomes=status))
    rescored, score_minutes, score_held = collect_rescores(cases)
    variants={k:dict(Counter(c["outcomes"][k] for c in cases)) for k in ("A","B","C","A+")}
    comparisons={f"{x}-{y}":effect([(c["outcomes"][x],c["outcomes"][y]) for c in cases])
                 for x,y in (("B","A"),("C","B"),("C","A"),("C","A+"),("A+","A"))}
    summaries={arm:arm_summary([r for (i,k),r in runs.items() if k==arm]) for arm in ("A","B")}
    performance={}
    for name,counts in variants.items():
        arm="A" if name in ("A","A+") else "B"
        selected=[c for c in cases if arm in c["runs"]]
        submitted=[c for c in selected if c["runs"][arm]["delivery"]]
        empty_key="active_bytes" if arm==name else "delivered_bytes"
        solved=counts.get("resolved",0)
        scored=sum(n for s,n in counts.items() if s in SCORED)
        metrics=summaries[arm]["metrics"]
        def per_success(metric_name):
            v=metrics[metric_name]
            if not solved or v["n"]!=len(selected):
                return None
            return str(Decimal(v["sum"])/solved)
        performance[name]=dict(confirmed_resolved=solved,scored=scored,registered=DENOMINATOR,
            without_verdict=DENOMINATOR-scored,confirmed_rate=solved/DENOMINATOR,
            possible_rate_upper=(solved+DENOMINATOR-scored)/DENOMINATOR,
            scored_resolved_rate=solved/scored if scored else None,
            explicit_predictions=len(submitted),empty_predictions=sum(c["runs"][arm]["delivery"][empty_key]==0 for c in submitted),
            abnormal_terminations=sum(c["runs"][arm]["termination"]!="Submitted" for c in submitted),
            added_fallback_predictions=sum(c["runs"][arm]["delivery"]["source"]=="fallback" for c in submitted) if name!=arm else 0,
            cny_per_confirmed_success=per_success("estimated_cny"),uniform_cny_per_confirmed_success=per_success("uniform_peak_cny"),
            calls_per_confirmed_success=per_success("model_calls"))
    credit=read(STORE/"preflight.json")
    return dict(denominator=DENOMINATOR,completed_runs=len(done),rescores=rescored,
                phase_jobs_minutes=credit["runner_minutes"]+score_minutes+sum(r["rounded_job_minutes"] for r in done),
                held_minutes=credit["runner_minutes"]+score_held+sum(r["held_minutes"] for r in ledger),
                priced_cny=str(sum((Decimal(r["estimated_cny"]) for r in done if r.get("estimated_cny") is not None),Decimal(0))),
                unpriced=sum(r.get("estimated_cny") is None for r in done),
                held_cny=str(sum((Decimal(r["held_cny"]) for r in ledger),Decimal(0))),outcomes=variants,comparisons=comparisons,
                performance=performance,arms=summaries,
                paired_efficiency=paired_efficiency(cases),cases=cases)


def render(d):
    blocks=["# 封存 60 题逐例结果","A 与 B 分别为独立的原始基线、Reliable Runtime 推理。C 和 A+ 在相同轨迹上应用冻结的兜底规则。"
            "每个作业链接对应原推理及独立官方评分。"]
    def cell(row,arm,key):
        r=row["runs"].get(arm,{})
        score=row["outcomes"][key]
        return f"[{score}](https://github.com/CY-999/CodingHarness/actions/runs/{r['run']})" if r else score
    blocks.append(table(["实例","A","B","C","A+","A / B 模型调用","A / B 工具","A / B 时段费用 ¥","B 交付依据"],
                        [[c["instance"],cell(c,"A","A"),cell(c,"B","B"),c["outcomes"]["C"],c["outcomes"]["A+"],
                          *[" / ".join(str(c["runs"].get(a,{}).get(k,"—")) for a in ("A","B")) for k in
                            ("model_calls","tool_calls","estimated_cny")],
                          c["runs"].get("B",{}).get("delivery",{}).get("reason") or c["reason"] or "—"] for c in d["cases"]]))
    blocks.extend(["## 完整配对与未判边界",
                   table(["对照","有评分的配对","新增 / 退化","差值 pp","配对 bootstrap 95% 区间","精确双侧 p","全 60 差值边界 pp"],
                         [[k,v["paired"],f"{v['gains']} / {v['losses']}",f"{v['percentage_points']:.2f}" if v["paired"] else "—",
                           str([round(x,2) for x in v["paired_bootstrap_95_pp"]]) if v["paired"] else "—",
                           f"{v['exact_mcnemar_p']:.4g}" if v["paired"] else "—",
                           str([round(x,2) for x in v["all_registered_effect_bounds_pp"]])] for k,v in d["comparisons"].items()]),
                   "## B 减 A 的逐题资源差异",
                   table(["指标","配对数","总差","中位数","剔除单题的总差范围"],
                         [[k,v["n"],v["sum"],v["median"]," 至 ".join(v["leave_one_out"])] for k,v in d["paired_efficiency"].items()])])
    if d["rescores"]:
        case_by_id = {case["instance"]: case for case in d["cases"]}
        reviews = []
        for review in d["rescores"]:
            case = case_by_id[review["instance"]]
            for source in review["sources"]:
                arm, role = source["arm"], source["role"]
                variant = arm if role == "active" else {"A": "A+", "B": "C"}[arm]
                run = review["score_run"]
                reviews.append([case["instance"], variant, case["original_outcomes"][variant],
                    review["outcomes"][arm+"-"+role], str(source["source_run"]),
                    f"[{run}](https://github.com/CY-999/CodingHarness/actions/runs/{run})"])
        blocks.extend(["## 原预测的独立环境复验",
            "原评分有效时保留在主表。原评分缺失且复验有可核验结果时补入主表。两次评分使用相同的原预测字节。",
            table(["实例","系统","原评分","复验","来源作业","复验作业"], reviews)])
    return "\n\n".join(blocks)+"\n"


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--publish",action="store_true")
    args=parser.parse_args()
    report=build()
    data=json.dumps(report,ensure_ascii=False,indent=2)+"\n"
    (STORE/"results.json").write_text(data,encoding="utf8")
    if args.publish:
        (ROOT/"docs/benchmark-cases.md").write_text(render(report),encoding="utf8")
        (ROOT/"experiments/benchmark-results.json").write_text(data,encoding="utf8")
    print(report["outcomes"],report["priced_cny"],report["phase_jobs_minutes"])
