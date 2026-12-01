"""Audit study request views and diagnose private trajectories offline. Reads no evaluator test content."""
from collections import Counter
from decimal import Decimal
from functools import lru_cache
import argparse
import gzip
import hashlib
import json
from pathlib import Path
import re
from zipfile import BadZipFile, ZipFile

from harness.context import MASK_TEXT, SUMMARY_LIMITS, SUMMARY_OUTPUT
from harness.replay import ProxyTokenizer, wire_messages
from scripts.analyze_runs import tool_analysis
from scripts.context_diagnosis import references, tool_kind
from scripts.context_study import STORE, read, save
from scripts.deepseek_model import compact, peak_cost, read_usage


def require(condition, message):
    if not condition:
        raise ValueError(message)


def prefix(a, b):
    return next((i for i, (left, right) in enumerate(zip(a, b)) if left != right), min(len(a), len(b)))


def ledger_rows(archive, filename):
    if filename not in archive.namelist():
        return []
    return [json.loads(line) for line in archive.read(filename).splitlines()]


WRITE_HINT = re.compile(r"\.write_(?:text|bytes)\(|\bopen\([^\n]{0,150}?,\s*['\"][wa]"
                        r"|\bsed\s+-i\b|\b(?:patch|apply_patch)\b|\b(?:cat|printf|echo)\b[^\n]{0,120} >[^>]")


def action_evidence(tools, messages):
    repeated = tool_analysis(tools, messages)
    outputs = {m["tool_call_id"]:m["content"] for m in messages if m["role"] == "tool"}
    actions = [a for m in messages for a in m.get("extra",{}).get("actions",[])]
    # A multi-action turn can terminate before its suffix. Use sequential
    # matching and leave unmatched final actions without attributed observations.
    by_index, latest, repeat_events, edits, searches, long_tests = {}, {}, [], [], [], []
    for tool, action in zip(tools, actions):
        if tool["command"] != action["command"]:
            break
        i = tool["index"]
        cmd = tool["command"].strip()
        output = outputs.get(action.get("tool_call_id"))
        group = tool_kind(cmd)
        if group == "search":
            searches.append(i)
        if group == "test" and output is not None and len(output.encode()) >= 2048:
            long_tests.append({"index":i, "rendered_bytes":len(output.encode()),
                               "stdout_bytes":len(tool.get("stdout","").encode()),
                               "stderr_bytes":len(tool.get("stderr","").encode())})
        output_hash = hashlib.sha256(output.encode()).hexdigest() if output is not None else None
        if cmd in latest:
            prev = latest[cmd]
            repeat_events.append({"type":group, "prior":prev, "current":i,
                                  "same_rendered_output":output_hash == by_index[prev] if output_hash else None,
                                  "intervening_possible_write":[n for n in edits if prev < n < i]})
        if tool.get("returncode") == 0 and WRITE_HINT.search(cmd):
            edits.append(i)
        by_index[i], latest[cmd] = output_hash, i
    repeated_reads = []
    for path, indices in repeated["repeated_file_read_candidates"].items():
        for prev, current in zip(indices,indices[1:]):
            repeated_reads.append({"file":path, "prior":prev, "current":current,
                                   "same_rendered_output":by_index[prev]==by_index[current]
                                   if by_index.get(prev) and by_index.get(current) else None,
                                   "intervening_possible_write":[n for n in edits if prev < n < current]})
    return {"observations_attributed":len(by_index), "actions_recorded":len(tools),
            "exact_command_repeats":repeat_events, "literal_file_revisits":repeated_reads,
            "search_indices":searches, "possible_write_indices":edits,
            "long_rendered_test_logs":long_tests,
            "repeated_identical_rendered_observations":repeated["repeated_identical_tool_message_indices"]}


def analyze(archive_path, policy, tokenizer):
    with ZipFile(archive_path) as z:
        if "request_views.jsonl.gz" not in z.namelist():
            return {"integrity":"no selected views captured"}
        trajectory = json.loads(z.read("trajectory.json")) if "trajectory.json" in z.namelist() else {}
        status = json.loads(z.read("status.json")) if "status.json" in z.namelist() else {}
        messages = trajectory.get("messages",[])
        logs = ledger_rows(z,"model_calls.jsonl")
        tools = ledger_rows(z,"tools.jsonl")
        summary_events = {e["response_id"]:e for e in ledger_rows(z,"context.jsonl") if e["event"] == "summary"}
        with gzip.open(z.open("request_views.jsonl.gz"), "rb") as data:
            views = [json.loads(line) for line in data]
    reserves = {e["call"]:e for e in logs if e["event"] == "reserved"}
    settled = {e["call"]:e for e in logs if e["event"] == "settled"}
    require([v["call"] for v in views] == list(range(1,len(views)+1)), "nonsequential view indices")
    require(list(reserves) == [v["call"] for v in views], "selected views and reservations differ")
    require(len(reserves)==sum(e["event"]=="reserved" for e in logs), "duplicate reservation")
    require(len(settled)==sum(e["event"]=="settled" for e in logs), "duplicate settlement")
    response_to_index = {m["extra"]["response"]["id"]:i for i,m in enumerate(messages) if "response" in m.get("extra",{})}
    observations = action_evidence(tools,messages)
    count = lru_cache(maxsize=4096)(tokenizer.count)
    @lru_cache(maxsize=4096)
    def msg_hash(encoded):
        return hashlib.sha256(encoded).digest()
    prior, rounds, warnings = [], [], []
    role_totals, canonical_totals = Counter(), Counter()
    signals = Counter()
    earliest_changed = None
    summary_by_id = {}
    last_accepted = None
    for view in views:
        n, body, purpose = view["call"], view["payload"], view["purpose"]
        reservation = reserves[n]
        sent = body["messages"]
        encoded = [compact(m) for m in sent]
        require(hashlib.sha256(compact(body)).hexdigest() == reservation["wire_sha256"], f"wire SHA call {n}")
        require(purpose in ("summary","agent") and reservation["purpose"] == purpose, f"purpose call {n}")
        require(bool(body.get("tools")) == (purpose == "agent"), f"tool schema purpose call {n}")
        sizes = Counter()
        roles = Counter()
        lengths = []
        for m, raw in zip(sent,encoded):
            lengths.append(count(raw))
            roles[m["role"]] += lengths[-1]
            sizes[m["role"]] += len(raw)
        require(sizes == reservation["prompt_message_bytes_by_role"], f"role bytes call {n}")
        role_totals.update(roles)
        schema = compact({k:v for k,v in body.items() if k!="messages"})
        keys = tuple(map(msg_hash,encoded))
        best = max((prefix(keys,other) for previous_schema,other in prior if schema == previous_schema), default=0)
        adjacent = prefix(keys,prior[-1][1]) if prior and prior[-1][0]==schema else 0
        item = {"call":n, "purpose":purpose, "input_roles_proxy":dict(roles),
                "previous_complete_prefix_proxy":sum(lengths[:adjacent]),
                "longest_prior_complete_prefix_proxy":sum(lengths[:best])}
        prior.append((schema,keys))
        event = settled.get(n)
        rounds.append(item)
        item["wire_sha256"] = reservation["wire_sha256"]
        if purpose == "agent" and last_accepted is not None:
            accepted, text = last_accepted
            if any(m.get("role") == "assistant" and m.get("content") == "[Historical handoff]\n" + text
                   for m in sent):
                accepted["handoff_status"] = "accepted_used"
                accepted.setdefault("first_main_call_with_handoff", n)
        if not event:
            warnings.append(f"request {n} has no verified settlement")
            continue
        require(event["purpose"]==purpose, f"settled purpose call {n}")
        usage = read_usage(event)
        item.update(input_tokens=usage["prompt_tokens"], output_tokens=usage["completion_tokens"],
                    cache_hit_tokens=usage["prompt_cache_hit_tokens"], cache_miss_tokens=usage["prompt_cache_miss_tokens"],
                    estimated_cny=event["cost_estimate_cny"], latency_s=event["latency_seconds"])
        # A bookkeeping counterfactual at identical usage, not a latency or
        # actual policy effect. Discounts depend on tier as well as cache hits.
        tariff = event.get("tariff")
        if tariff in ("off_peak","peak"):
            all_miss = peak_cost(0,usage["prompt_tokens"],usage["completion_tokens"])
            if tariff == "off_peak":
                all_miss /= 2
            item["same_usage_all_miss_cny"] = str(all_miss)
        response_id = event["response_id"]
        if purpose == "summary":
            require(policy in SUMMARY_LIMITS and body.get("max_tokens") == reservation.get("max_tokens")
                    == SUMMARY_LIMITS[policy], f"summary policy output limit {n}")
            entry = summary_events.get(response_id)
            if entry:
                require(event["finish_reason"]=="stop" and entry.get("summary","").strip()
                        and entry.get("max_tokens", SUMMARY_OUTPUT) == body["max_tokens"],
                        f"summary response call {n}")
                summary_by_id[response_id] = entry["summary"]
                last_accepted = (item, entry["summary"])
                item.update(handoff_status="accepted_no_observed_use", summary_cut=entry["cut"], summary_chars=len(entry["summary"]),
                            summary_content_sha256=hashlib.sha256(entry["summary"].encode()).hexdigest())
            else:
                last = messages[-1] if messages else {}
                error = "Invalid or incomplete summary response"
                limit = body.get("max_tokens")
                verified_cutoff = (
                    n == len(views) and event.get("finish_reason") == "length" and isinstance(limit,int)
                    and limit == reservation.get("max_tokens") == usage["completion_tokens"]
                    and status.get("exit_status") == trajectory.get("info",{}).get("exit_status") == "ValueError"
                    and last.get("role") == "exit" and last.get("extra",{}).get("exit_status") == "ValueError"
                    and status.get("error") == last.get("content") == error
                )
                item["handoff_status"] = "rejected_output_limit" if verified_cutoff else "unverified_missing"
                if not verified_cutoff:
                    warnings.append(f"summary {n} settled without accepted handoff")
            item.update(finish_reason=event.get("finish_reason"), requested_max_output=body.get("max_tokens"))
            continue
        idx = response_to_index.get(response_id)
        if idx is None:
            warnings.append(f"agent response {n} has no canonical trajectory entry")
            continue
        response = messages[idx]
        require(response["extra"]["response"]["usage"] == event["usage"],f"response usage call {n}")
        canonical = wire_messages(messages[:idx])
        original_roles = Counter()
        for m in canonical:
            original_roles[m["role"]] += count(compact(m))
        canonical_totals.update(original_roles)
        require(policy != "full" or sent == canonical, f"full view differs from history at call {n}")
        if earliest_changed is None and sent != canonical:
            earliest_changed = n
        next_cmd = " ".join(a["command"] for a in response["extra"].get("actions",[]))
        item["action_batch_sha256"] = hashlib.sha256(compact(
            [a["command"] for a in response["extra"].get("actions", [])])).hexdigest()
        wanted = references(next_cmd)
        old_tools = {m["tool_call_id"]:m["content"] for m in canonical if m["role"]=="tool"}
        new_tools = {m["tool_call_id"]:m["content"] for m in sent if m["role"]=="tool"}
        same = {k for k,content in old_tools.items() if new_tools.get(k)==content}
        require(set(new_tools)<=set(old_tools), f"invented tool call ID {n}")
        if policy=="mask":
            require(len(sent)==len(canonical) and all(a==b or
                (a["role"]=="tool" and b==dict(a,content=MASK_TEXT)) for a,b in zip(canonical,sent)), f"mask protocol {n}")
        elif policy in SUMMARY_LIMITS and sent!=canonical:
            handoffs = [m["content"].removeprefix("[Historical handoff]\n") for m in sent if m["role"]=="assistant"
                        and str(m.get("content","")).startswith("[Historical handoff]\n")]
            require(len(handoffs)==1 and handoffs[0] in summary_by_id.values(), f"summary handoff provenance {n}")
        matched = set().union(*(references(text)&wanted for text in old_tools.values()))
        visible = set().union(*(references(m.get("content") or "")&wanted for m in sent),
                              *(references(compact(m.get("tool_calls",[])).decode())&wanted for m in sent if m.get("tool_calls")))
        signals.update(linked_refs=len(matched), absent_from_view=len(matched-visible),
                       exact_tools_retained=len(same), canonical_tools=len(old_tools))
        links = [{"source_tool_call_id":k, "retained_verbatim":k in same,
                  "identifiers":sorted(references(text)&wanted)[:8]}
                 for k,text in old_tools.items() if references(text)&wanted]
        item.update(canonical_roles_proxy=dict(original_roles), canonical_tools=len(old_tools),
                    retained_tools=len(same), removed_tool_ids=sorted(set(old_tools)-same),
                    next_action_reference_count=len(matched), references_missing_from_view=sorted(matched-visible),
                    same_literal_links_to_next_action=links)
    sums = [r for r in rounds if r["purpose"]=="summary" and "input_tokens" in r]
    known = [r for r in sums if r["estimated_cny"] is not None]
    return {"integrity":"verified" if not warnings else "partial", "warnings":warnings,
            "returned_models":sorted({e["response_model"] for e in settled.values() if e.get("response_model")}),
            "provider_fingerprints":sorted({e["system_fingerprint"] for e in settled.values()
                                            if e.get("system_fingerprint")}),
            "tokenizer_sha256":tokenizer.digest, "wire_hashes_verified":len(views),
            "first_changed_agent_call":earliest_changed, "proxy_roles_sent_all":dict(role_totals),
            "proxy_roles_canonical_agent":dict(canonical_totals), "linked_evidence":dict(signals),
            "summary_usage":{"settled":len(sums), "input_tokens":sum(r["input_tokens"] for r in sums),
                             "handoff_status_counts":dict(Counter(r["handoff_status"] for r in sums)),
                             "output_tokens":sum(r["output_tokens"] for r in sums),
                             "latency_s":round(sum(r["latency_s"] for r in sums),3),
                             "known_cny":str(sum((Decimal(r["estimated_cny"]) for r in known),Decimal(0))),
                             "known_cost_count":len(known)}, "tools":observations,"rounds":rounds}


def paired_paths(results):
    """Compare commands verbatim before treatment. Different text need not imply different intent."""
    rows = {(r["instance"], r["policy"]): r for r in results if r["wave"] == "paired"}
    comparisons = []
    for (instance, arm), full in rows.items():
        mask = rows.get((instance, "mask"))
        if arm != "full" or not mask or not all(r.get("integrity") == "verified" for r in (full, mask)):
            continue
        a, b = full["rounds"], mask["rounds"]
        if not a or not b:
            continue
        first_difference = next((i for i, (x,y) in enumerate(zip(a,b),1)
                                 if x.get("action_batch_sha256") != y.get("action_batch_sha256")), None)
        treatment = mask["first_changed_agent_call"]
        comparisons.append({"instance": instance, "same_initial_request": a[0]["wire_sha256"] == b[0]["wire_sha256"],
                            "common_length": min(len(a),len(b)), "first_different_command_batch": first_difference,
                            "first_masked_request": treatment, "diverged_before_mask": (
                                first_difference < treatment if first_difference and treatment else None)})
    return comparisons


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store",type=Path,default=STORE)
    args = parser.parse_args()
    tokenizer = ProxyTokenizer()
    results = []
    for row in read(args.store/"ledger.json"):
        item = {k:row.get(k) for k in ("wave","instance","policy","run","state","status","termination")}
        folder = args.store/str(row.get("run"))
        file = folder/"inference-evidence.zip"
        if row["wave"] in {"requests-regrade", "candidate"}:
            item["integrity"] = "score-only; no model request expected"
        elif file.is_file() and row["state"] == "finished":
            try:
                item.update(analyze(file,row["policy"],tokenizer))
            except (ValueError,KeyError,TypeError,OSError,EOFError,BadZipFile) as e:
                item.update(integrity="inconsistent", detail=str(e)[:220])
        else:
            item["integrity"] = "archive unavailable"
        results.append(item)
    save(args.store/"trace-diagnosis.json",{"method":"Role sizes and common complete-message prefixes use a proxy encoder. "
        "References link future command literals with canonical observations. Visible references can also be retained "
        "elsewhere. Possible writes and repeated outputs are heuristic signals, not proof of redundancy or causation.",
        "runs":results, "paired_paths":paired_paths(results)})
    print(dict(Counter(r["integrity"] for r in results)))


if __name__=="__main__":
    main()
