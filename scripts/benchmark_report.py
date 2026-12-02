"""Reconstruct the sealed Lite cohort's outcomes, paired effects, and resource use."""
import argparse
from collections import Counter
from decimal import Decimal
import hashlib
import json
from math import ceil, comb, floor
from pathlib import Path
import random
from statistics import median
from zipfile import ZipFile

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
    row["delivery"]={k:delivery[k] for k in ("source","reason","active_bytes","delivered_bytes","active_patch_sha256",
                                             "delivered_patch_sha256") if k in delivery}
    return row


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
    variants={k:dict(Counter(c["outcomes"][k] for c in cases)) for k in ("A","B","C","A+")}
    comparisons={f"{x}-{y}":effect([(c["outcomes"][x],c["outcomes"][y]) for c in cases])
                 for x,y in (("B","A"),("C","B"),("C","A"),("C","A+"),("A+","A"))}
    credit=read(STORE/"preflight.json")
    return dict(denominator=DENOMINATOR,completed_runs=len(done),phase_jobs_minutes=credit["runner_minutes"]+
                sum(r["rounded_job_minutes"] for r in done),held_minutes=credit["runner_minutes"]+sum(r["held_minutes"] for r in ledger),
                priced_cny=str(sum((Decimal(r["estimated_cny"]) for r in done if r.get("estimated_cny") is not None),Decimal(0))),
                unpriced=sum(r.get("estimated_cny") is None for r in done),
                held_cny=str(sum((Decimal(r["held_cny"]) for r in ledger),Decimal(0))),outcomes=variants,comparisons=comparisons,
                arms={a:arm_summary([r for (i,k),r in runs.items() if k==a]) for a in ("A","B")},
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
