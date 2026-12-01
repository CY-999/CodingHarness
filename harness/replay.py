"""Replay archived mini-SWE-agent 1.1 histories as data. No model or backend."""

import argparse
import ast
from collections import Counter
from copy import deepcopy
import hashlib
from importlib.metadata import distribution
import json
from pathlib import Path
from statistics import fmean, median
from typing import Callable

from tokenizers import Tokenizer

from harness.budget import BudgetManager
from harness.context import ContextPolicy, FullHistory
from scripts.deepseek_model import compact, read_usage


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def read_rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def bash_schema():
    # Read the literal in the frozen source, without initializing the upstream
    # package (which otherwise creates a config directory on import).
    path = (Path(__file__).resolve().parents[1] / "upstream/mini-swe-agent/src"
            / "minisweagent/models/utils/actions_toolcall.py")
    assignments = [n.value for n in ast.parse(path.read_text(encoding="utf-8")).body
                   if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "BASH_TOOL"
                                                        for t in n.targets)]
    if len(assignments) != 1:
        raise ValueError("Cannot identify pinned tool schema")
    return ast.literal_eval(assignments[0])


def wire_messages(history):
    return [{k: v for k, v in msg.items() if k in ("role", "content", "tool_call_id", "tool_calls")}
            for msg in history]


def payload_for(reserved, messages, tool):
    return {"model": reserved["requested_model"], **reserved["parameters"], "messages": messages,
            "max_tokens": reserved["max_tokens"], "stream": False, "tools": [tool]}


def _check(condition, detail):
    if not condition:
        raise ValueError(f"Inconsistent trajectory: {detail}")


class ProxyTokenizer:
    """Diagnostic only. The vocabulary is different from DeepSeek's tokenizer."""
    def __init__(self):
        path = distribution("litellm").locate_file("litellm/litellm_core_utils/tokenizers/anthropic_tokenizer.json")
        self.tokenizer = Tokenizer.from_file(str(path))
        self.digest = sha256(Path(path).read_bytes())

    def count(self, data: bytes) -> int:
        return len(self.tokenizer.encode(data.decode(), add_special_tokens=False).ids)


def replay(folder: Path, *, policy: ContextPolicy | None = None, manager: BudgetManager | None = None,
           on_event: Callable[[dict], None] | None = None, tokenizer: ProxyTokenizer | None = None):
    """Apply a policy to past messages and emit ordered evidence to a trusted observer.

    A changed request never inherits the recorded completion's usage. If its
    budget blocks, the first stop is recorded; subsequent events describe only
    the original history. No predictive claims are made about changed actions.
    """
    policy = policy if policy is not None else FullHistory()
    manager = manager if manager is not None else BudgetManager()
    tokenizer = tokenizer if tokenizer is not None else ProxyTokenizer()
    evidence = folder / "inference-evidence"
    trajectory = read_json(evidence / "trajectory.json")
    status = read_json(evidence / "status.json")
    messages = trajectory["messages"]
    _check(trajectory["trajectory_format"] == "mini-swe-agent-1.1", "unsupported schema")
    _check(bool(messages) and messages[-1]["role"] == "exit", "missing terminal message")
    exit_status = messages[-1]["extra"]["exit_status"]
    _check(exit_status == status["exit_status"] == trajectory["info"]["exit_status"], "exit status")
    ledger = read_rows(evidence / "model_calls.jsonl")
    tools = read_rows(evidence / "tools.jsonl")
    _check(len(ledger) == 2 * status["model_calls"], "unsettled or missing requests")
    _check(len(tools) == status["tool_calls"], "tool count")
    tool_schema = bash_schema()
    steps, history, pending = [], [], {}
    events = Counter()
    observation_sizes = []
    observed_role_totals = Counter()
    token_cache = {}
    tool_index = 0
    first_stop = None
    unmetered_from = None
    blocked = None

    def emit(kind, **fields):
        events[kind] += 1
        if on_event:
            on_event(deepcopy({"event": kind, "instance_id": status["instance_id"], **fields}))

    def describe(reserved, settled=None):
        nonlocal first_stop, unmetered_from
        n = len(steps) + 1
        sent = wire_messages(history)
        original = payload_for(reserved, sent, tool_schema)
        original_wire = compact(original)
        byte_upper = len(original_wire) + 2048 + 64 * len(sent)
        if settled:
            _check(sha256(original_wire) == reserved["wire_sha256"], f"call {n} wire digest")
            _check(byte_upper == reserved["prompt_upper_tokens"], f"call {n} original guard")
            sizes = Counter()
            for m in sent:
                sizes[m["role"]] += len(compact(m))
            _check(dict(sizes) == reserved["prompt_message_bytes_by_role"], f"call {n} role bytes")
        selected = wire_messages(policy.select(deepcopy(history)))
        modified = compact(payload_for(reserved, selected, tool_schema))
        matched = modified == original_wire
        quote = manager.estimate(modified, reserved["max_tokens"])
        actual = read_usage(settled)["prompt_tokens"] if settled else None
        counts = Counter()
        for msg in selected:
            encoded = compact(msg)
            if encoded not in token_cache:
                token_cache[encoded] = tokenizer.count(encoded)
            counts[msg["role"]] += token_cache[encoded]
        if settled and matched:
            observed_role_totals.update(counts)
        output_reserve = reserved["max_tokens"]
        if not matched and unmetered_from is None:
            unmetered_from = n
        row = {"call": n, "original_wire_bytes": len(original_wire), "messages": len(sent),
               "original_upper": byte_upper, "selected_wire_bytes": len(modified),
               "selected_messages": len(selected), "selected_matches_recorded": matched,
               "guard": quote.prompt_upper, "guard_method": quote.method, "output_reserve": output_reserve,
               "original_context_block": byte_upper + output_reserve > 131072,
               "policy_block": quote.blocked_reason, "cumulative_usage_known_before": unmetered_from in (None, n),
               "recorded_actual": actual,
               "selected_actual": actual if matched else None, "proxy_full_wire": tokenizer.count(modified),
               "proxy_by_role": dict(counts), "message_bytes_by_role": reserved.get("prompt_message_bytes_by_role"),
               "tool_schema_bytes": len(compact([tool_schema]))}
        emit("request_check", **row)
        if first_stop is None:
            if quote.blocked_reason:
                first_stop = {"call": n, "reason": quote.blocked_reason}
            elif settled and matched:
                manager.settle(quote, actual, settled["usage"]["completion_tokens"])
        return row

    for message in messages:
        role, extra = message["role"], message.get("extra", {})
        if role == "exit":
            _check(not pending, "pending tool feedback")
            if exit_status == "ContextLimit":
                _check(bool(steps), "missing prior request parameters for unsent reconstruction")
                # The frozen configuration has constant tools, generation parameters and output reservation.
                blocked = describe({k: v for k, v in ledger[-2].items() if k != "prompt_message_bytes_by_role"})
                _check(blocked["original_context_block"], "recorded context stop not reproduced")
            emit("terminal", status=exit_status)
            continue
        if "response" in extra:
            _check(not pending, "missing feedback before next model decision")
            call = len(steps) + 1
            pair = ledger[2*(call-1):2*call]
            _check(len(pair) == 2, "missing ledger pair")
            reserve, settle = pair
            _check((reserve["event"], settle["event"]) == ("reserved", "settled")
                   and reserve["call"] == settle["call"] == call, "ledger order")
            response = extra["response"]
            _check(response["id"] == settle["response_id"] and read_usage(response) == read_usage(settle),
                   f"call {call} provider response")
            if role == "assistant":
                provider_message = response["choices"][0]["message"]
                _check(wire_messages([provider_message]) == wire_messages([message]), "assistant response differs")
                calls = provider_message.get("tool_calls", [])
                decoded = [(t["id"], json.loads(t["function"]["arguments"])["command"]) for t in calls]
                _check(decoded == [(a["tool_call_id"], a["command"]) for a in extra.get("actions", [])],
                       "decoded action differs")
            steps.append(describe(reserve, settle))
            emit("model_response", call=call, message=message, usage=settle["usage"])
            for action in extra.get("actions", []):
                _check(tool_index < len(tools), "missing tool record")
                tool_record = tools[tool_index]
                tool_index += 1
                _check(tool_record["index"] == tool_index and action["command"] == tool_record["command"],
                       f"tool {tool_index} command")
                tool_id = action["tool_call_id"]
                _check(tool_id not in pending, "duplicate pending action")
                emit("action", call=call, index=tool_index, action=action)
                emit("execution_record", call=call, index=tool_index, result=tool_record)
                if not tool_record.get("submitted"):
                    pending[tool_id] = tool_record
        elif role == "tool":
            record = pending.pop(message["tool_call_id"], None)
            _check(record and record["returncode"] == extra["returncode"], "tool feedback identity or exit code")
            encoded = compact(wire_messages([message])[0])
            if encoded not in token_cache:
                token_cache[encoded] = tokenizer.count(encoded)
            size = {"index": record["index"], "wire_bytes": len(encoded), "proxy_tokens": token_cache[encoded]}
            observation_sizes.append(size)
            emit("observation", message=message, **size)
        else:
            _check(role in {"system", "user"}, "unrecognized message")
            emit("message", message=message)
        history.append(message)
    _check(tool_index == len(tools) and 2 * len(steps) == len(ledger), "orphaned evidence")
    return {"instance_id": status["instance_id"], "archive": folder.name, "exit_status": exit_status,
            "events": dict(events), "first_policy_stop": first_stop, "blocked_request": blocked,
            "unknown_cumulative_usage_from_call": unmetered_from,
            "steps": steps, "rendered_observations": observation_sizes,
            "proxy_matched_tokens_by_role": dict(observed_role_totals),
            "matched_settlement_state": manager.snapshot(), "tokenizer_sha256": tokenizer.digest}


def metrics(rows, name):
    diffs = [r[name] - r["recorded_actual"] for r in rows]
    return {"n": len(rows), "mae": round(fmean(map(abs, diffs)), 2),
            "mean_signed": round(fmean(diffs), 2), "median_signed": median(diffs),
            "mean_absolute_relative_percent": round(fmean(abs(d)/r["recorded_actual"] for d, r in zip(diffs, rows))*100, 2),
            "mean_signed_relative_percent": round(fmean(d/r["recorded_actual"] for d, r in zip(diffs, rows))*100, 2),
            "min_signed": min(diffs), "max_signed": max(diffs),
            "under": sum(d < 0 for d in diffs), "over": sum(d > 0 for d in diffs)}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folders", type=Path, nargs="+", help="Archived inference run directories")
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args()
    if len({p.resolve() for p in args.folders}) != len(args.folders):
        cli.error("Duplicate archive")
    vocab = ProxyTokenizer()
    runs = [replay(folder, tokenizer=vocab) for folder in args.folders]
    rows = [r for run in runs for r in run["steps"]]
    result = {"schema_version": 1, "mode": "fixed-history causal replay", "runs": runs,
              "errors": {key: metrics(rows, key) for key in ("original_upper", "guard", "proxy_full_wire")}}
    args.out.parent.mkdir(exist_ok=True, parents=True)
    with args.out.open("x", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, separators=(",", ":"))
        f.write("\n")
    print(json.dumps(result["errors"]))


if __name__ == "__main__":
    main()
