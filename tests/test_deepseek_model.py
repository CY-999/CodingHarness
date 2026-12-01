"""Offline billing and upstream tool-call contract tests."""

import json
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from minisweagent.exceptions import FormatError, LimitsExceeded

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from deepseek_model import DeepSeekModel, ProviderError


def fake_reply():
    return {
        "model": "deepseek-flash", "id": "offline", "created": 1796108400,
        "choices": [{"finish_reason": "tool_calls", "message": {
            "role": "assistant", "content": None, "tool_calls": [
                {"type": "function", "id": "call1", "function": {"name": "bash", "arguments": '{"command":"pwd"}'}}
            ]}}],
        "usage": {"prompt_tokens": 19, "completion_tokens": 2, "total_tokens": 21,
                  "prompt_cache_hit_tokens": 3, "prompt_cache_miss_tokens": 16},
    }


class ModelTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.model = DeepSeekModel(
            api_key="synthetic-model-credential", ledger_path=Path(temp.name) / "ledger",
            max_calls=1, budget_cny="0.99", observation_template="{{ output.output }}",
            format_error_template="{{ error }}",
        )
        self.prompt = [{"role": "user", "content": "Show directory", "extra": {"host_only": "hidden"}}]

    def test_tool_call_accounting_and_count_limit(self):
        with patch.object(self.model, "_post", return_value=fake_reply()) as post:
            msg = self.model.query(self.prompt)
            body = json.loads(post.call_args.args[0])
            self.assertNotIn("extra", body["messages"][0])
            self.assertEqual(body["thinking"], {"type": "disabled"})
            self.assertEqual(body["tools"][0]["function"]["name"], "bash")
            self.assertEqual(msg["extra"]["actions"], [{"command": "pwd", "tool_call_id": "call1"}])
            observations = self.model.format_observation_messages(msg, [
                {"returncode": 0, "exception_info": "", "output": "/testbed"}
            ])
            self.assertEqual(observations[0]["content"], "/testbed")
            self.assertEqual(observations[0]["tool_call_id"], "call1")
            self.assertEqual(self.model.cost_upper_cny, Decimal("0.00004812"))
            with self.assertRaises(LimitsExceeded):
                self.model.query(self.prompt)
            self.assertEqual(post.call_count, 1)

    def test_unmetered_or_malformed_reply(self):
        reply = fake_reply()
        reply["usage"]["prompt_cache_miss_tokens"] = 17
        with patch.object(self.model, "_post", return_value=reply) as post:
            for _ in range(2):
                with self.assertRaises(ProviderError):
                    self.model.query(self.prompt)
            self.assertEqual(post.call_count, 1)
        records = [json.loads(line) for line in self.model.path.read_text().splitlines()]
        self.assertEqual([r["event"] for r in records], ["reserved", "unknown_charge"])
        self.assertEqual(self.model.cost_upper_cny, Decimal(records[0]["reserve_cny"]))

    def test_format_error_still_records_billed_call(self):
        reply = fake_reply()
        reply["choices"][0]["message"]["tool_calls"] = []
        with patch.object(self.model, "_post", return_value=reply):
            with self.assertRaises(FormatError) as err:
                self.model.query(self.prompt)
        self.assertEqual(err.exception.messages[0]["extra"]["response"], reply)
        self.assertEqual(self.model.calls, 1)
        self.assertEqual(self.model.cost_upper_cny, Decimal("0.00004812"))

    def test_reject_before_sending(self):
        with patch.object(self.model, "_post") as post:
            with self.assertRaises(LimitsExceeded):
                self.model.complete([{"role": "user", "content": "x" * 131072}])
            self.model.budget = Decimal("0.001")
            with self.assertRaises(LimitsExceeded):
                self.model.query(self.prompt)
            with self.assertRaises(ProviderError):
                self.model.query([{"role": "user", "content": "synthetic-model-credential"}])
            post.assert_not_called()
            self.assertEqual(self.model.calls, 0)
            self.assertEqual(self.model.cost_upper_cny, 0)


if __name__ == "__main__":
    unittest.main()
