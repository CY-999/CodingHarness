"""Screen context policies on fixed historical agent decisions, with no transport or evaluator."""
from collections import Counter
from functools import lru_cache
import hashlib
import json
from statistics import median
import time
from zipfile import ZipFile

from harness.adaptive import attach_receipts
from harness.context import make_policy
from harness.replay import ProxyTokenizer, wire_messages
from scripts.context_diagnosis import references
from scripts.context_study import ROOT, STORE as HISTORICAL, read
from scripts.deepseek_model import compact


POLICIES = ("full", "mask", "stable-evidence", "verified-evidence")
OUT = ROOT / "artifacts/adaptive-study"


def run_archive(row, count):
    folder = HISTORICAL / str(row["run"])
    file = folder / "inference-evidence.zip"
    manifest = read(folder / "collection.json")
    if not manifest["complete"] or manifest["identity"]["run_id"] != row["run"]:
        raise ValueError("Historical archive is incomplete")
    if hashlib.sha256(file.read_bytes()).hexdigest() != manifest["sha256"][file.name]:
        raise ValueError("Unexpected historical evidence digest")
    with ZipFile(file) as archive:
        original = json.loads(archive.read("trajectory.json"))["messages"]
        tools = [json.loads(line) for line in archive.read("tools.jsonl").splitlines()]
    history = attach_receipts(original, tools)
    if wire_messages(history) != wire_messages(original):
        raise ValueError("Attaching local receipts changed canonical messages")
    source = {"instance":row["instance"], "run":row["run"], "source_policy":row["policy"],
              "source_sha256":manifest["sha256"][file.name], "policies":{}}
    for name in POLICIES:
        policy = make_policy(name)
        stats, prev, per_step, seen_tools = Counter(), [], [], set()
        for idx, response in enumerate(history):
            extra = response.get("extra",{})
            if response["role"] != "assistant" or "response" not in extra:
                continue
            canonical = wire_messages(history[:idx])
            begin = time.perf_counter_ns()
            selected = wire_messages(policy.select(history[:idx]))
            elapsed = time.perf_counter_ns() - begin
            if len(selected) != len(canonical) or any(
                a!=b and (a["role"]!="tool" or dict(a,content=b["content"])!=b)
                for a,b in zip(canonical,selected)
            ):
                raise ValueError("Selection changed tool protocol or non-observation messages")
            encoded = list(map(compact,selected))
            weights = [count(e) for e in encoded]
            common = next((n for n,(a,b) in enumerate(zip(prev,encoded)) if a!=b), min(len(prev),len(encoded)))
            first_change = next((n for n,(a,b) in enumerate(zip(canonical,selected)) if a!=b),None)
            action = " ".join(a["command"] for a in extra.get("actions",[]))
            wanted = references(action)
            linked = set().union(*(references(m["content"]) & wanted for m in canonical if m["role"]=="tool"))
            visible = set().union(*(references(m.get("content") or "") & wanted for m in selected),
                                  *(references(compact(m["tool_calls"]).decode()) & wanted for m in selected if m.get("tool_calls")))
            sizes = sum(weights)
            stats.update(steps=1, message_tokens=sizes, prefix_tokens=sum(weights[:common]), selector_ns=elapsed,
                         rewrites=int(common<len(prev)), linked=len(linked), missing=len(linked-visible))
            prev = encoded
            new_tools = [m for m in selected if m["role"]=="tool" and m["tool_call_id"] not in seen_tools]
            seen_tools.update(m["tool_call_id"] for m in new_tools)
            for m in new_tools:
                stats.update(verification=int("[Verification" in m["content"]), excerpts=int("[Evidence excerpt" in m["content"]),
                             duplicates=int("[Repeated observation" in m["content"]))
            per_step.append(dict(step=len(per_step)+1,tokens=sizes,common_tokens=sum(weights[:common]),
                                 changed=first_change is not None,missing=sorted(linked-visible)))
        if name!="mask" and stats["rewrites"]:
            raise ValueError(f"Sealed prefix changed in {row['run']}/{name}")
        source["policies"][name] = {"totals":dict(stats), "steps":per_step,
            "first_treated":next((s["step"] for s in per_step if s["changed"]),None),
            "peak":max((s["tokens"] for s in per_step),default=0)}
    return source


def main():
    vocab = ProxyTokenizer()
    count = lru_cache(maxsize=8192)(vocab.count)
    rows = [r for r in read(HISTORICAL/"ledger.json") if r["model_calls"]]
    if len(rows)!=28:
        raise ValueError("Expected the 28 frozen inference archives")
    runs = [run_archive(r,count) for r in rows]
    totals = {}
    for name in POLICIES:
        measures = [r["policies"][name] for r in runs]
        sums = sum((Counter(m["totals"]) for m in measures), Counter())
        totals[name] = dict(sums, peak=max(m["peak"] for m in measures),
                            median_run_input=median(m["totals"]["message_tokens"] for m in measures),
                            changed_runs=sum(m["first_treated"] is not None for m in measures))
    OUT.mkdir(parents=True,exist_ok=True)
    result = dict(tokenizer_sha256=vocab.digest,totals=totals,runs=runs)
    path = OUT / "offline.json"
    if path.exists():
        # Preserve the registered artifact, including its original timing and file digest.
        # Wall-clock measurements vary across replays; every other field must agree.
        selection = ROOT / "experiments/adaptive-selection.json"
        if selection.exists():
            expected = read(selection)["offline_evidence"]["source_digest"]
            if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
                raise ValueError("Registered offline artifact digest mismatch")
        frozen = read(path)
        def without_timing(record):
            groups = list(record["totals"].values())
            groups.extend(p["totals"] for r in record["runs"] for p in r["policies"].values())
            for group in groups:
                group.pop("selector_ns",None)
            return record
        if without_timing(frozen) != without_timing(result):
            raise ValueError("Counterfactual replay differs from the frozen offline evidence")
        print("Verified all deterministic fields of the frozen offline evidence")
    else:
        with path.open("x",encoding="utf8") as f:
            json.dump(result,f,indent=2,ensure_ascii=False)
            f.write("\n")
    print(json.dumps(totals,indent=2))


if __name__=="__main__":
    main()
