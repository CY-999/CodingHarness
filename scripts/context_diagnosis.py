"""Measure counterfactual request views against verified full-history archives, without calling a model."""
from __future__ import annotations

import argparse
from collections import Counter
from functools import lru_cache
import json
from pathlib import Path
import re
import time

from harness.context import FullHistory, MASK_TEXT, ObservationMasking
from harness.budget import BudgetManager
from harness.replay import ProxyTokenizer, bash_schema, payload_for, read_json, read_rows, replay, wire_messages
from scripts.deepseek_model import compact


NAMES = re.compile(r"\b(?:[\w./-]+\.py|[A-Za-z]\w{7,})\b")


@lru_cache(maxsize=2048)
def references(text):
    return frozenset(w for w in NAMES.findall(text)
                     if w.endswith(".py") or "_" in w or (w[0].isupper() and not w.isupper()))


def tool_kind(cmd):
    if re.search(r"\b(?:pytest|unittest|tox)\b|manage\.py test|sympy\.test\(", cmd):
        return "test"
    if re.search(r"\b(?:grep|rg|find)\s", cmd):
        return "search"
    if re.search(r"\b(?:cat|sed|head|tail)\s|\.read_text\(", cmd):
        return "read"
    return "other"


def analyze(folder, tokenizer):
    directory = folder / "inference-evidence"
    # Independently verify historical request hashes, tool pairing and counters once.
    verified = replay(folder, tokenizer=tokenizer)
    msgs = read_json(directory / "trajectory.json")["messages"]
    reservations = [x for x in read_rows(directory / "model_calls.jsonl") if x["event"] == "reserved"]
    tool = bash_schema()
    kind = {act["tool_call_id"]: tool_kind(act["command"]) for m in msgs
            for act in m.get("extra", {}).get("actions", [])}
    count = lru_cache(maxsize=1024)(tokenizer.count)
    by_policy = {}
    for name, policy in [("full", FullHistory()), *[(f"mask-{n}", ObservationMasking(n)) for n in (5, 10, 15)]]:
        totals, previous, rows = Counter(), [], []
        by_kind = {k: Counter() for k in ("test", "search", "read", "other")}
        first_divergence = None
        manager, stopped = BudgetManager(), None
        for index, msg in enumerate(msgs):
            if "response" not in msg.get("extra", {}):
                continue
            n = len(rows)
            hist = wire_messages(msgs[:index])
            started = time.perf_counter_ns()
            selected = policy.select(hist)
            elapsed_ns = time.perf_counter_ns() - started
            wire = compact(payload_for(reservations[n], selected, tool))
            size = tokenizer.count(wire)
            quote = manager.estimate(wire, reservations[n]["max_tokens"])
            if quote.blocked_reason and not stopped:
                stopped = {"call": n+1, "reason": quote.blocked_reason}
            if selected == hist and first_divergence is None and not stopped:
                usage = msg["extra"]["response"]["usage"]
                manager.settle(quote, usage["prompt_tokens"], usage["completion_tokens"])
            prefix = 0
            for old, now in zip(previous, selected):
                if old != now:
                    break
                prefix += count(compact(now))
            previous = selected
            action = " ".join(a["command"] for a in msg.get("extra", {}).get("actions", []))
            wanted = references(action)
            matched, visible, elsewhere = set(), set(), set()
            masked, hidden_ids = 0, []
            roles = Counter()
            for i, (raw, view) in enumerate(zip(hist, selected)):
                role = raw["role"]
                roles[role] += count(compact(view))
                if role != "tool":
                    elsewhere.update(references(json.dumps(view, ensure_ascii=False)) & wanted)
                    continue
                ref = references(raw["content"]) & wanted
                matched.update(ref)
                group = by_kind[kind[raw["tool_call_id"]]]
                group["available_proxy"] += count(raw["content"].encode())
                if view["content"] != MASK_TEXT:
                    visible.update(ref)
                    group["retained_proxy"] += count(raw["content"].encode())
                else:
                    masked += 1
                    if ref:
                        hidden_ids.append(i)
            if selected != hist and first_divergence is None:
                first_divergence = n+1
            totals.update(proxy_input=size, potential_prefix=prefix, all_message_proxy=sum(roles.values()),
                          next_action_refs=len(matched), retained_refs=len(matched & visible),
                          absent_refs=len(matched - visible - elsewhere), select_ns=elapsed_ns)
            totals.update({"role_" + k: v for k,v in roles.items()})
            rows.append({"call": n+1, "input_proxy": size, "common_prefix_proxy": prefix,
                         "observations_masked": masked, "evidence_message_indices_masked": hidden_ids,
                         "source_linked_references": sorted(matched),
                         "references_absent_from_view": sorted(matched - visible - elsewhere),
                         "max_output": reservations[n]["max_tokens"],
                         "guard_input_given_known_prefix": quote.prompt_upper,
                         "full_byte_guard_with_output": len(wire)+2048+64*len(selected)+reservations[n]["max_tokens"],
                         "has_recorded_provider_usage": selected == hist})
        by_policy[name] = {"totals": dict(totals), "peak_proxy": max(row["input_proxy"] for row in rows),
                           "first_changed_request": first_divergence,
                           "first_stop_with_available_usage": stopped,
                           "retention_by_type": {k: dict(v) for k,v in by_kind.items()}, "steps": rows}
    return {"instance": verified["instance_id"], "run": folder.name,
            "tokenizer": tokenizer.digest, "policies": by_policy}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folders", type=Path, nargs="+")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if len(set(p.resolve() for p in args.folders)) != len(args.folders):
        parser.error("Duplicate archive")
    tokenizer = ProxyTokenizer()
    results = [analyze(folder, tokenizer) for folder in args.folders]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("x", encoding="utf8") as out:
        json.dump(results, out, ensure_ascii=False, separators=(",", ":"))
        out.write("\n")
    for name in results[0]["policies"]:
        configs = [task["policies"][name] for task in results]
        total = sum((Counter(cfg["totals"]) for cfg in configs), Counter())
        print(name, "input", total["proxy_input"], "peak", max(cfg["peak_proxy"] for cfg in configs),
              "prefix fraction", round(total["potential_prefix"]/total["all_message_proxy"],4),
              "ref retained / all", total["retained_refs"], total["next_action_refs"],
              "absent elsewhere", total["absent_refs"], "selector ms", round(total["select_ns"]/1e6,3))


if __name__ == "__main__":
    main()
