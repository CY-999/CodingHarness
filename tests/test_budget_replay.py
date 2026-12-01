import copy
import json
from pathlib import Path
import socket
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from harness.budget import BudgetManager
from harness.replay import bash_schema, compact, payload_for, replay, sha256


def wire(history, *, tools=None):
    return compact({"model": "deepseek-flash", "messages": history, "max_tokens": 32, "tools": tools or []})


class BudgetTests(unittest.TestCase):
    def test_causal_anchor_change_detection_and_resume(self):
        manager = BudgetManager()
        first = [{"role": "user", "content": "x" * 6000}]
        second = first + [{"role": "tool", "content": "ok"}]
        initial = manager.estimate(wire(first), 32)
        self.assertEqual(initial.prompt_upper, initial.byte_upper)
        manager.settle(initial, 1800, 4)
        resumed = BudgetManager.restore(json.loads(json.dumps(manager.snapshot())))
        estimate = resumed.estimate(wire(second), 32)
        self.assertEqual(estimate, manager.estimate(wire(second), 32))
        self.assertEqual(estimate.method, "settled_prefix")
        self.assertLess(estimate.prompt_upper, estimate.byte_upper)
        self.assertEqual(estimate.prompt_upper, 1800 + len(wire(second)) - len(wire(first)) + 2048 + 64)
        altered = copy.deepcopy(second)
        altered[0]["content"] = "y" * 6000
        self.assertEqual(resumed.estimate(wire(altered), 32).method, "full_bytes")
        self.assertEqual(resumed.estimate(wire(second, tools=["different"]), 32).method, "full_bytes")
        with self.assertRaisesRegex(ValueError, "Stale"):
            resumed.settle(initial, 1800, 4)
        invalid = manager.snapshot()
        invalid["anchor"]["actual"] = -1
        with self.assertRaises(ValueError):
            BudgetManager.restore(invalid)

    def test_boundaries_output_tokens_and_breach_fail_conservative(self):
        history = [{"role": "user", "content": "abcd"*1200}]
        raw = wire(history)
        upper = BudgetManager().estimate(raw, 32).byte_upper
        exact = BudgetManager(context_limit=upper+32, max_total_tokens=upper+32)
        accepted = exact.estimate(raw, 32)
        self.assertIsNone(accepted.blocked_reason)
        self.assertEqual(BudgetManager(context_limit=upper+31).estimate(raw, 32).blocked_reason, "ContextLimit")
        self.assertEqual(BudgetManager(max_total_tokens=upper+31).estimate(raw, 32).blocked_reason, "TokenLimit")
        exact.settle(accepted, 1000, 10)
        self.assertEqual(exact.estimate(raw, 32).blocked_reason, "TokenLimit")
        manager = BudgetManager()
        manager.settle(manager.estimate(raw, 32), 1000, 10)
        next_quote = manager.estimate(raw, 32)
        manager.settle(next_quote, next_quote.prompt_upper+1, 10)
        self.assertEqual(manager.guard_breaches, 1)
        self.assertEqual(manager.estimate(raw, 32).method, "full_bytes")
        disabled = BudgetManager(calibrated=False)
        disabled.settle(disabled.estimate(raw, 32), 1000, 10)
        self.assertEqual(disabled.estimate(raw, 32).prompt_upper, upper)


def fixture(folder):
    """Synthetic captured command is opaque input and has no execution path."""
    directory = folder / "inference-evidence"
    directory.mkdir()
    user = {"role": "user", "content": "make a patch"}
    tool_call = {"id": "example", "function": {"name": "bash", "arguments": '{"command":"opaque command"}'}}
    message = {"role": "assistant", "content": None, "tool_calls": [tool_call]}
    usage = {"prompt_tokens": 101, "completion_tokens": 21, "prompt_cache_hit_tokens": 0,
             "prompt_cache_miss_tokens": 101, "total_tokens": 122}
    response = {"id": "reply", "choices": [{"message": copy.deepcopy(message)}], "usage": usage}
    message["extra"] = {"response": response, "actions": [{"command": "opaque command", "tool_call_id": "example"}]}
    feedback = {"role": "tool", "tool_call_id": "example", "content": "OK", "extra": {"returncode": 0}}
    messages = [user, message, feedback, {"role": "exit", "extra": {"exit_status": "CallLimit"}}]
    trace = {"trajectory_format": "mini-swe-agent-1.1", "messages": messages, "info": {"exit_status": "CallLimit"}}
    status = {"model_calls": 1, "tool_calls": 1, "instance_id": "fixture", "exit_status": "CallLimit"}
    reserved = {"event": "reserved", "call": 1, "requested_model": "deepseek-flash", "parameters": {}, "max_tokens": 32}
    data = compact(payload_for(reserved, [user], bash_schema()))
    reserved.update(wire_sha256=sha256(data), prompt_upper_tokens=len(data)+2048+64,
                    prompt_message_bytes_by_role={"user": len(compact(user))})
    settled = {"event": "settled", "call": 1, "usage": usage, "response_id": "reply"}
    for file, obj in (("trajectory.json", trace), ("status.json", status)):
        (directory / file).write_text(json.dumps(obj), encoding="utf-8")
    (directory / "model_calls.jsonl").write_text("\n".join(map(json.dumps, [reserved, settled])), encoding="utf-8")
    (directory / "tools.jsonl").write_text(json.dumps({"index": 1, "command": "opaque command", "returncode": 0}),
                                          encoding="utf-8")
    return directory


class ReplayTests(unittest.TestCase):
    def test_partial_tool_batch_and_unrendered_outputs(self):
        for state, reason in (("submitted", "Submitted"), ("tool_timeout", "ToolTimeout"),
                              ("environment_failure", "EnvironmentFailure")):
            with self.subTest(reason=reason), TemporaryDirectory() as root:
                folder = Path(root)
                d = fixture(folder)
                trace = json.loads((d/"trajectory.json").read_text(encoding="utf-8"))
                status = json.loads((d/"status.json").read_text(encoding="utf-8"))
                assistant = trace["messages"][1]
                calls = assistant["tool_calls"]
                for i in range(2):
                    item = copy.deepcopy(calls[0])
                    item["id"] = f"other-{i}"
                    calls.append(item)
                    assistant["extra"]["actions"].append({"tool_call_id": item["id"], "command": "opaque command"})
                assistant["extra"]["response"]["choices"][0]["message"]["tool_calls"] = calls
                trace["messages"].pop(2)  # Upstream batches feedback only after the entire list executes.
                trace["messages"][-1]["extra"]["exit_status"] = reason
                trace["info"]["exit_status"] = status["exit_status"] = reason
                status["tool_calls"] = 2
                tools = [{"index": 1, "command": "opaque command", "returncode": 0, "status": "completed"},
                         {"index": 2, "command": "opaque command", "returncode": None, "status": state}]
                (d/"tools.jsonl").write_text("\n".join(map(json.dumps, tools)), encoding="utf-8")
                (d/"trajectory.json").write_text(json.dumps(trace), encoding="utf-8")
                (d/"status.json").write_text(json.dumps(status), encoding="utf-8")
                result = replay(folder)
                self.assertEqual(result["events"]["action_not_executed"], 1)
                self.assertEqual(result["events"]["observation_not_rendered"], 1)
                self.assertEqual(result["events"]["execution_record"], 2)

    def test_uncertain_model_attempt_and_synthetic_class(self):
        with TemporaryDirectory() as root:
            folder = Path(root)
            d = fixture(folder)
            ledger = d/"model_calls.jsonl"
            status = json.loads((d/"status.json").read_text(encoding="utf-8"))
            status.update(experiment="deterministic_fault_injection", synthetic_responses=1, model_calls=0)
            (d/"status.json").write_text(json.dumps(status), encoding="utf-8")
            ledger.rename(d/"synthetic_calls.jsonl")
            run = replay(folder)
            self.assertEqual(run["evidence_class"], "deterministic_fixture")
            self.assertIsNone(run["steps"][0]["recorded_actual"])
            self.assertEqual(run["steps"][0]["synthetic_prompt_tokens"], 101)
        for last_event in ("unknown_charge", "reserve_breach", "reserved"):
            with self.subTest(event=last_event), TemporaryDirectory() as root:
                folder = Path(root)
                d = fixture(folder)
                trace = json.loads((d/"trajectory.json").read_text(encoding="utf-8"))
                trace["messages"] = [trace["messages"][0], {"role":"exit", "extra":{"exit_status":"ProviderError"}}]
                trace["info"]["exit_status"] = "ProviderError"
                status = {"exit_status":"ProviderError", "model_calls":1, "tool_calls":0, "instance_id":"fixture"}
                (d/"trajectory.json").write_text(json.dumps(trace), encoding="utf-8")
                (d/"status.json").write_text(json.dumps(status), encoding="utf-8")
                (d/"tools.jsonl").unlink()
                ll = d/"model_calls.jsonl"
                reserve, settled = [json.loads(line) for line in ll.read_text(encoding="utf-8").splitlines()]
                reserve["reserve_cny"] = "0.02"
                ending = {"call":1, "event":last_event}
                if last_event == "reserve_breach":
                    settled["usage"].update(completion_tokens=33, total_tokens=134)
                    ending.update(usage=settled["usage"], retained_cny="0.03")
                ledger = [reserve] if last_event == "reserved" else [reserve, ending]
                ll.write_text("\n".join(map(json.dumps,ledger)), encoding="utf-8")
                tail = replay(folder)["request_without_model_action"]
                self.assertEqual(tail["ledger_status"],last_event)
                self.assertEqual(tail["usage"], settled["usage"] if last_event == "reserve_breach" else None)

    def test_order_offline_integrity_and_policy_separation(self):
        with TemporaryDirectory() as root:
            folder = Path(root)
            directory = fixture(folder)
            events = []
            with patch.object(subprocess, "Popen", side_effect=AssertionError("No shell")), \
                    patch.object(socket, "socket", side_effect=AssertionError("No network")):
                result = replay(folder, on_event=events.append)
            self.assertEqual([e["event"] for e in events], ["message", "request_check", "model_response", "action",
                                                            "execution_record", "observation", "terminal"])
            self.assertEqual(result["matched_settlement_state"]["input_tokens"], 101)

            class AlternatePolicy:
                def select(self, history):
                    self.seen = [m["role"] for m in history]
                    history[0]["content"] = "changed"
                    return history

            policy = AlternatePolicy()
            changed = replay(folder, policy=policy)
            self.assertEqual(policy.seen, ["user"])
            self.assertIsNone(changed["steps"][0]["selected_actual"])
            self.assertEqual(changed["unknown_cumulative_usage_from_call"], 1)
            self.assertEqual(changed["matched_settlement_state"]["input_tokens"], 0)
            file = directory / "trajectory.json"
            trace = json.loads(file.read_text(encoding="utf-8"))
            trace["messages"][0]["content"] += "!"
            file.write_text(json.dumps(trace), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "wire digest"):
                replay(folder)


if __name__ == "__main__":
    unittest.main()
