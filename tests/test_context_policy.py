import json
from pathlib import Path
import unittest
from unittest.mock import Mock

from harness.context import FullHistory, MASK_TEXT, ObservationMasking, RollingSummary, make_policy
from harness.replay import replay


def history(turns):
    items = [{"role": "system", "content": "system"},
             {"role": "user", "content": "original constraints"}]
    for turn in range(turns):
        calls = [{"id": f"{turn}-{i}", "type": "function", "function": {"name": "bash", "arguments": "{}"}}
                 for i in range(2)]
        items.append({"role": "assistant", "content": f"plan {turn}", "tool_calls": calls})
        for call in calls:
            items.append({"role": "tool", "tool_call_id": call["id"], "content": "raw " + call["id"],
                          "extra": {"private_marker": "host-only"}})
    return items


def fake_response():
    return ({"id": "response", "choices": [{"finish_reason": "stop",
                                           "message": {"role": "assistant", "content": "Paths and test status"}}]}, 0)


class ContextTests(unittest.TestCase):
    def test_turn_window_keeps_complete_groups_and_canonical_history(self):
        raw = history(3)
        saved = json.dumps(raw)
        view = ObservationMasking(1).select(raw)
        self.assertEqual(json.dumps(raw), saved)
        self.assertEqual([m["content"] for m in view if m["role"] == "tool"],
                         [MASK_TEXT] * 4 + ["raw 2-0", "raw 2-1"])
        self.assertEqual([(m["role"], m.get("tool_call_id"), m.get("tool_calls")) for m in view],
                         [(m["role"], m.get("tool_call_id"), m.get("tool_calls")) for m in raw])
        self.assertIs(make_policy("full").select(raw), raw)
        self.assertIsInstance(make_policy("full"), FullHistory)
        self.assertRaises(ValueError, ObservationMasking, 0)
        self.assertRaises(ValueError, ObservationMasking(1).restore, {"window": 2})

    def test_incremental_summary_resume_and_api_boundary(self):
        model, record = Mock(), Mock()
        model.complete.return_value = fake_response()
        policy = RollingSummary(model, record, window=1, batch=2)
        short = history(2)
        self.assertEqual(policy.select(short), short)
        raw = history(3)
        first = policy.select(raw)
        self.assertEqual(first[:2], raw[:2])
        self.assertEqual(first[3:], raw[-3:])
        self.assertEqual(first[2]["role"], "assistant")
        self.assertEqual(model.complete.call_args.kwargs, {"max_tokens": 768, "purpose": "summary"})
        prompt = model.complete.call_args.args[0]
        self.assertNotIn("host-only", json.dumps(prompt))
        self.assertNotIn("raw 2-0", json.dumps(prompt))
        self.assertEqual(record.call_count, 1)
        restored = RollingSummary(model, record, window=1, batch=2)
        restored.restore(policy.snapshot())
        self.assertEqual(restored.select(raw), first)
        self.assertEqual(model.complete.call_count, 1)
        self.assertRaises(ValueError, replay, Path("not-read"), policy=policy)
        restored.select(history(5))
        material = json.loads(model.complete.call_args.args[0][1]["content"])
        self.assertEqual(material["previous_summary"], "Paths and test status")
        self.assertNotIn("raw 0-0", json.dumps(material))
        self.assertIn("raw 3-1", json.dumps(material))
        raw[0]["content"] = "different task"
        self.assertRaises(ValueError, policy.select, raw)

    def test_summary_output_only_variant_and_checkpoint_compatibility(self):
        model = Mock()
        model.complete.return_value = fake_response()
        inputs, views = [], []
        for name, limit in (("summary", 768), ("summary-2048", 2048)):
            events = []
            policy = make_policy(name, model, events.append)
            views.append(policy.select(history(15)))
            inputs.append(model.complete.call_args.args)
            self.assertEqual(model.complete.call_args.kwargs, {"purpose":"summary", "max_tokens":limit})
            self.assertEqual(events[0]["max_tokens"], limit)
            state = policy.snapshot()
            self.assertEqual(state["max_tokens"], limit)
            other = make_policy("summary-2048" if limit == 768 else "summary", model)
            with self.assertRaises(ValueError):
                other.restore(state)
            if limit == 768:
                del state["max_tokens"]
                make_policy("summary", model).restore(state)
                with self.assertRaises(ValueError):
                    other.restore(state)
        self.assertEqual(inputs[0], inputs[1])
        self.assertEqual(views[0], views[1])

    def test_missing_or_partial_summary_stops_before_main_action(self):
        model = Mock()
        model.complete.return_value = fake_response()
        model.complete.return_value[0]["choices"][0]["finish_reason"] = "length"
        policy = RollingSummary(model, None, window=1, batch=1)
        with self.assertRaisesRegex(ValueError, "incomplete"):
            policy.select(history(2))
        self.assertEqual(policy.snapshot()["cut"], 0)
        self.assertEqual(model.complete.call_count, 1)
