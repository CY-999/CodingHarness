import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from harness.budget import BudgetManager
from harness.replay import bash_schema
from scripts.benchmark_audit import Discrepancy, paid_calls, paired
from scripts.deepseek_model import DeepSeekModel


class FormalUsageAudit(unittest.TestCase):
    def test_wire_response_and_tariff_are_checked_and_output_is_content_free(self):
        events, views = [], []
        timestamp = 1796198400
        command = "synthetic action, never executed"
        reply = {"role": "assistant", "content": "synthetic response", "tool_calls": [{"id": "one", "type": "function",
                 "function": {"name": "bash", "arguments": json.dumps({"command": command})}}]}
        raw = {"id": "synthetic-provider-id", "model": "deepseek-flash", "created": timestamp, "system_fingerprint": "synthetic-backend",
               "choices": [{"message": reply, "finish_reason": "tool_calls"}], "usage": {"prompt_tokens": 24, "completion_tokens": 8,
               "prompt_cache_hit_tokens": 16, "prompt_cache_miss_tokens": 8, "total_tokens": 32}}
        msgs = [{"role": "user", "content": "synthetic issue"}]
        with TemporaryDirectory() as work:
            ledger = Path(work) / "calls"
            transport = DeepSeekModel(api_key="unusable-test-credential", ledger_path=ledger, max_calls=50, budget_cny="0.99",
                                      budget_manager=BudgetManager(calibrated=False),
                                      record_view=lambda n,p,v: views.append(dict(call=n,purpose=p,payload=v)))
            with patch.object(transport, "_post", return_value=raw), patch("scripts.deepseek_model.time.time", return_value=timestamp):
                transport.complete(msgs, tools=[bash_schema()])
            events = [json.loads(line) for line in ledger.read_bytes().splitlines()]
        msgs.append(dict(reply, extra={"response": raw, "actions": [{"tool_call_id": "one", "command": command}]}))
        out = paid_calls("A", msgs, views, events)
        self.assertEqual(out["usage"]["total_tokens"], 32)
        self.assertEqual(out["calls"], 1)
        for sensitive in ("synthetic", command):
            self.assertNotIn(sensitive, json.dumps(out))
        events[1]["cost_estimate_cny"] = "0.1"
        with self.assertRaisesRegex(Discrepancy, "tariff_cost"):
            paid_calls("A", msgs, views, events)
        events[1]["event"] = "unknown_charge"
        self.assertEqual(paid_calls("A", msgs, views, events)["evidence"], "unknown_charge")

    def test_missing_pair_and_unknown_backend_do_not_imply_equivalence(self):
        self.assertEqual(paired({}, {})["evidence"], "incomplete_pair")
        model = {"requests": ["q"], "decisions": ["a"], "responses":["r"], "fingerprints":[None]}
        a = {"evidence":"verified", "model": model, "contract":{"image":"same"}}
        b = dict(a, model=dict(model, responses=["s"]), run=123, trajectory_sha256="hash", delivery={"additional_model_calls":0})
        comparison = paired(a,b)
        self.assertTrue(comparison["first_request_equal"])
        self.assertEqual(comparison["first_distinct_response"], 1)
        self.assertIsNone(comparison["first_response_backend_equal"])
        self.assertEqual(comparison["c_source_run"], 123)
