"""Replay archived mini-SWE-agent 1.1 histories as data. No model or backend."""

import argparse
import ast
from collections import Counter
from copy import deepcopy
import hashlib
import gzip
import zipfile
from importlib.metadata import distribution
import json
from pathlib import Path
from statistics import fmean, median
from typing import Callable

from tokenizers import Tokenizer

from harness.budget import BudgetManager
from harness.adaptive import AdaptiveEvidence, with_receipt
from harness.context import ContextPolicy, FullHistory, SUMMARY_LIMITS, SUMMARY_OUTPUT, make_policy, _digest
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


class StudyViews:
    """Read the actual agent/summary interleave. Projection is checked at its causal boundary."""

    def __init__(self, evidence, ledger, name):
        self.raw = {}
        with (evidence / "request_views.jsonl.gz").open("rb") as packed, \
                gzip.open(packed, "rt", encoding="utf8") as stream:
            for i, line in enumerate(stream, start=1):
                row = json.loads(line)
                _check(row["call"] == i, "study view sequence")
                self.raw[i] = row
        self.summary = None
        if name in SUMMARY_LIMITS:
            # The offline path calls only next_request/current_view. Never give it a transport.
            self.summary = make_policy(name, object())
        self.policy = None if self.summary else make_policy(name)
        events = evidence / "context.jsonl"
        self.events = read_rows(events) if events.is_file() else []
        self.aux = {}
        self.agent_ledger = []
        self.summary_rows = []
        groups = []
        for e in ledger:
            if e["event"] == "reserved":
                _check(e["call"] == len(groups)+1, "study ledger sequence")
                groups.append([e])
            else:
                _check(groups and e["call"] == len(groups) and len(groups[-1]) == 1, "study ledger ending")
                groups[-1].append(e)
        _check(len(groups) == len(self.raw), "study archive view count")
        next_agent = 1
        for group in groups:
            r = group[0]
            archived = self.raw[r["call"]]
            payload = archived["payload"]
            _check(archived["purpose"] == r["purpose"] and sha256(compact(payload)) == r["wire_sha256"],
                   "study request digest or purpose")
            if r["purpose"] == "summary":
                _check(self.summary and "tools" not in payload
                       and payload["max_tokens"] == r["max_tokens"] == self.summary.max_tokens,
                       "unexpected auxiliary request or output limit")
                self.aux.setdefault(next_agent, []).append(group)
            else:
                _check(r["purpose"] == "agent", "unsupported purpose")
                self.agent_ledger.extend(dict(e, provider_call=e["call"], call=next_agent) for e in group)
                next_agent += 1

    def before(self, n, history, manager, apply):
        for group in self.aux.pop(n, []):
            reserve, ending = group[0], group[-1]
            request = self.raw[reserve["call"]]["payload"]
            expected = self.summary.next_request(history)
            _check(expected and expected[1] == request["messages"], "summary source history")
            usage = read_usage(ending) if ending["event"] in {"settled", "reserve_breach"} else None
            if ending["event"] == "settled":
                if apply:
                    quote = manager.estimate(compact(request), request["max_tokens"])
                    _check(not quote.blocked_reason, "observed summary outside replay budget")
                    manager.settle(quote, usage["prompt_tokens"], usage["completion_tokens"])
                if self.events and self.events[0]["response_id"] == ending["response_id"]:
                    event = self.events.pop(0)
                    cut = expected[0]
                    _check(event["event"] == "summary" and event["cut"] == cut
                           and event["source_sha256"] == _digest(history[:cut]), "summary digest or boundary")
                    self.summary.restore({"window":event["window"], "batch":event["batch"], "cut":cut,
                                          "max_tokens":event.get("max_tokens", SUMMARY_OUTPUT),
                                          "digest":event["source_sha256"], "summary":event["summary"]})
            info = {"provider_call": reserve["call"], "status": ending["event"], "usage": usage,
                    "max_tokens": reserve["max_tokens"], "finish_reason": ending.get("finish_reason"),
                    "reserve_cny": reserve["reserve_cny"], "cost_estimate_cny": ending.get("cost_estimate_cny")}
            self.summary_rows.append(info)
            yield info

    def sent(self, history, reserved):
        if self.summary:
            _check(self.summary.next_request(history) is None, "missing verified summary before agent call")
            view = self.summary.current_view(history)
        else:
            view = self.policy.select(history)
        projected = wire_messages(view)
        if "provider_call" in reserved:
            archived = self.raw[reserved["provider_call"]]["payload"]["messages"]
            _check(projected == archived, "recorded study view disagrees with trajectory")
        return projected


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
    as_recorded = policy is None
    policy = policy if policy is not None else FullHistory()
    if getattr(policy, "requires_model", False):
        raise ValueError("Offline replay cannot invoke a model-backed context policy")
    manager = manager if manager is not None else BudgetManager()
    tokenizer = tokenizer if tokenizer is not None else ProxyTokenizer()
    options = (policy, manager, on_event, tokenizer, as_recorded)
    evidence = folder / "inference-evidence"
    if not evidence.is_dir() and (folder / "inference-evidence.zip").is_file():
        with zipfile.ZipFile(folder / "inference-evidence.zip") as archive:
            return _replay(folder, zipfile.Path(archive), *options)
    return _replay(folder, evidence, *options)


def _replay(folder, evidence, policy, manager, on_event, tokenizer, as_recorded):
    trajectory = read_json(evidence / "trajectory.json")
    status = read_json(evidence / "status.json")
    messages = trajectory["messages"]
    _check(trajectory["trajectory_format"] == "mini-swe-agent-1.1", "unsupported schema")
    _check(bool(messages) and messages[-1]["role"] == "exit"
           and all(m["role"] != "exit" for m in messages[:-1]), "invalid terminal message")
    exit_status = messages[-1]["extra"]["exit_status"]
    _check(exit_status == status["exit_status"] == trajectory["info"]["exit_status"], "exit status")
    synthetic = status.get("experiment") == "deterministic_fault_injection"
    ledger_name = "synthetic_calls.jsonl" if synthetic else "model_calls.jsonl"
    ledger = read_rows(evidence / ledger_name)
    count = status["synthetic_responses"] if synthetic else status["model_calls"]
    _check(not synthetic or status["model_calls"] == 0, "synthetic run with billed requests")
    tool_file = evidence / "tools.jsonl"
    tools = read_rows(tool_file) if tool_file.exists() or status["tool_calls"] else []
    _check(sum(e["event"] == "reserved" for e in ledger) == count, "missing requests")
    study = None
    if status.get("study_policy") and count:
        study = StudyViews(evidence, ledger, status["study_policy"])
        ledger = study.agent_ledger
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
    unmatched_attempt = None
    tool_stop = None

    def emit(kind, **fields):
        events[kind] += 1
        if on_event:
            on_event(deepcopy({"event": kind, "instance_id": status["instance_id"], **fields}))

    def describe(reserved, settled=None):
        nonlocal first_stop, unmetered_from
        n = len(steps) + 1
        sent = study.sent(history, reserved) if study else wire_messages(history)
        original = payload_for(reserved, sent, tool_schema)
        original_wire = compact(original)
        byte_upper = len(original_wire) + 2048 + 64 * len(sent)
        if "wire_sha256" in reserved:
            _check(sha256(original_wire) == reserved["wire_sha256"], f"call {n} wire digest")
            _check(byte_upper == reserved["prompt_upper_tokens"], f"call {n} original guard")
            sizes = Counter()
            for m in sent:
                sizes[m["role"]] += len(compact(m))
            _check(dict(sizes) == reserved["prompt_message_bytes_by_role"], f"call {n} role bytes")
        selected = sent if as_recorded else wire_messages(policy.select(deepcopy(history)))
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
               "recorded_actual": None if synthetic else actual,
               "selected_actual": actual if matched and not synthetic else None,
               "proxy_full_wire": tokenizer.count(modified),
               "proxy_by_role": dict(counts), "message_bytes_by_role": reserved.get("prompt_message_bytes_by_role"),
               "tool_schema_bytes": len(compact([tool_schema]))}
        if study:
            row["provider_call"] = reserved.get("provider_call")
            row["canonical_messages"] = len(history)
        if synthetic:
            row["synthetic_prompt_tokens"] = actual
        emit("request_check", **row)
        if first_stop is None:
            if quote.blocked_reason:
                first_stop = {"call": n, "reason": quote.blocked_reason}
            elif settled and matched:
                manager.settle(quote, actual, settled["usage"]["completion_tokens"])
        return row

    for message in messages:
        role, extra = message["role"], message.get("extra", {})
        if study and (role == "exit" or "response" in extra):
            for auxiliary in study.before(len(steps)+1, history, manager, as_recorded and first_stop is None):
                emit("auxiliary_request", **auxiliary)
        if role == "exit":
            if tool_stop:
                _check(tool_stop == exit_status, "tool interruption disagrees with terminal event")
                for record in pending.values():
                    emit("observation_not_rendered", index=record["index"], reason=tool_stop)
            else:
                _check(not pending, "pending tool feedback")
            tail = ledger[2*len(steps):]
            if tail:
                _check(exit_status not in {"Submitted", "CallLimit", "ContextLimit", "BudgetLimit", "TokenLimit"}
                       and 1 <= len(tail) <= 2 and tail[0]["event"] == "reserved"
                       and all(e["call"] == len(steps)+1 for e in tail), "unexpected ledger tail")
                reserve = tail[0]
                last = tail[-1]
                _check(last["event"] in {"reserved", "unknown_charge", "reserve_breach", "settled"},
                       "unrecognized ledger ending")
                # The model may fail after billing but before an assistant action reaches history.
                check = describe(reserve, last if last["event"] == "settled" else None)
                usage = read_usage(last) if last["event"] in {"settled", "reserve_breach"} else None
                if last["event"] == "reserve_breach":
                    _check(usage["prompt_tokens"] > reserve["prompt_upper_tokens"]
                           or usage["completion_tokens"] > reserve["max_tokens"], "unsubstantiated reserve breach")
                unmatched_attempt = {"request": check, "ledger_status": last["event"],
                                     "usage": usage, "reserve_cny": reserve["reserve_cny"],
                                     "retained_peak_cny": last.get("retained_cny", last.get("cost_upper_cny",
                                                                                          reserve["reserve_cny"]))}
                emit("request_without_model_action", **unmatched_attempt)
            elif exit_status in {"ContextLimit", "TokenLimit", "BudgetLimit"}:
                model_config = trajectory["info"].get("config", {}).get("model", {})
                params = ({k: ledger[0][k] for k in ("requested_model", "parameters", "max_tokens")} if ledger else
                          {"requested_model": model_config["model_name"], "parameters": model_config["model_kwargs"],
                           "max_tokens": model_config["max_tokens"]})
                pending_summary = study.summary.next_request(history) if study and study.summary else None
                if pending_summary is not None:
                    # The auxiliary action was blocked before it could generate the next main view.
                    blocked = {"call": len(steps)+1, "purpose": "summary", "policy_block":exit_status,
                               "recorded_actual": None, "selected_actual":None}
                else:
                    blocked = describe(params)
                if exit_status == "ContextLimit" and "runtime_options" not in status:
                    _check(blocked["original_context_block"], "frozen context stop not reproduced")
            emit("terminal", status=exit_status)
            continue
        if "response" in extra:
            _check(not pending and not tool_stop, "missing feedback or interrupted tool before next model decision")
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
                if tool_stop:
                    emit("action_not_executed", call=call, action=action, reason=tool_stop)
                    continue
                _check(tool_index < len(tools), "missing tool record")
                tool_record = tools[tool_index]
                tool_index += 1
                _check(tool_record["index"] == tool_index and action["command"] == tool_record["command"],
                       f"tool {tool_index} command")
                tool_id = action["tool_call_id"]
                _check(tool_id not in pending, "duplicate pending action")
                emit("action", call=call, index=tool_index, action=action)
                emit("execution_record", call=call, index=tool_index, result=tool_record)
                tool_stop = {"submitted": "Submitted", "tool_timeout": "ToolTimeout",
                             "environment_failure": "EnvironmentFailure"}.get(tool_record.get("status"))
                if tool_record.get("submitted"):
                    tool_stop = "Submitted"
                if not tool_stop:
                    pending[tool_id] = tool_record
        elif role == "tool":
            record = pending.pop(message["tool_call_id"], None)
            _check(record and record["returncode"] == extra["returncode"], "tool feedback identity or exit code")
            if isinstance(policy,AdaptiveEvidence) or (study and isinstance(study.policy,AdaptiveEvidence)):
                message = with_receipt(message,record)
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
    _check(tool_index == len(tools), "orphaned tool evidence")
    _check(not study or (not study.aux and not study.events), "orphaned summary evidence")
    return {"instance_id": status["instance_id"], "archive": folder.name, "exit_status": exit_status,
            "evidence_class": "deterministic_fixture" if synthetic else "provider",
            "request_without_model_action": unmatched_attempt,
            "events": dict(events), "first_policy_stop": first_stop, "blocked_request": blocked,
            **({"auxiliary_requests": study.summary_rows, "recorded_policy":status["study_policy"]} if study else {}),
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
    rows = [r for run in runs if run["evidence_class"] == "provider" for r in run["steps"]]
    result = {"schema_version": 1, "mode": "fixed-history causal replay", "runs": runs,
              "errors": {key: metrics(rows, key) for key in ("original_upper", "guard", "proxy_full_wire")} if rows else {}}
    args.out.parent.mkdir(exist_ok=True, parents=True)
    with args.out.open("x", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, separators=(",", ":"))
        f.write("\n")
    print(json.dumps(result["errors"]))


if __name__ == "__main__":
    main()
