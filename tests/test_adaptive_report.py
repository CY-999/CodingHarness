import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from harness.replay import wire_messages
from scripts.adaptive_report import measure, view_metrics


def answer(key, command):
    action = {"tool_call_id":key,"command":command}
    return {"role":"assistant","content":"","extra":{"response":{"id":key},"actions":[action]},
            "tool_calls":[{"id":key,"type":"function","function":{"name":"bash","arguments":json.dumps({"command":command})}}]}


class AdaptiveReportTests(unittest.TestCase):
    def test_actual_prefix_and_receipt_chronology(self):
        cmd = "python -m pytest t.py"
        messages = [{"role":"user","content":"example"}, answer("a",cmd),
                    {"role":"tool","tool_call_id":"a","content":"original trace","extra":{"returncode":1}},
                    answer("b",cmd),{"role":"tool","tool_call_id":"b","content":"passed","extra":{"returncode":0}},
                    {"role":"assistant","content":"","extra":{"response":{"id":"last"},"actions":[]}}]
        tools = [dict(index=i,command=cmd,returncode=rc,test=dict(scope=["t.py"],state=state))
                 for i,rc,state in [(1,1,"failed"),(2,0,"passed")]]
        views = [{"payload":{"messages":wire_messages(messages[:i])}} for i in (1,3,5)]
        for v in views[1:]:
            v["payload"]["messages"][2]["content"] += "\n[Verification local pytest failed]"
        audit = view_metrics(messages,tools,views)
        self.assertEqual(audit["prefix"]["raw_prefix_kept"],2)
        self.assertEqual(audit["prefix"]["selected_prefix_kept"],2)
        self.assertEqual(audit["prefix"]["affected_transitions"],2)
        self.assertEqual(audit["failed_body_ever_changed"],0)
        self.assertEqual(audit["signals"][0]["next_same_scope_call"],2)
        self.assertEqual(audit["visible_tools"],2)
        views[-1]["payload"]["messages"][2]["content"]="masked"
        audit = view_metrics(messages,tools,views)
        self.assertEqual(audit["prefix"]["affected_prefix_kept"],1)
        self.assertEqual(audit["failed_body_ever_changed"],1)
        views[-1]["payload"]["messages"][0]["content"]="mutated issue"
        with self.assertRaisesRegex(ValueError,"protocol"):
            view_metrics(messages,tools,views)

    def test_failed_missing_usage_and_partial_evidence_do_not_become_zero(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            (folder/"job-logs.zip").touch()
            row = dict(instance="x",status="unscored",usage={"prompt_tokens":0,"completion_tokens":0},
                       model_calls=None,settled_calls=0,uncertain=True,estimated_cny=None)
            with patch("scripts.adaptive_report.evidence",return_value={"integrity":"no inference archive"}):
                missing = measure(row,folder,None)
                self.assertIsNone(missing["input"])
                self.assertIsNone(missing["cny"])
                self.assertEqual(missing["failure_archives"],["job-logs.zip"])
                known = measure(dict(row,model_calls=0,uncertain=False,estimated_cny="0"),folder,None)
                self.assertEqual(known["input"],0)
                self.assertEqual(known["cny"],0)
                partial = measure(dict(row,model_calls=2,settled_calls=1,usage={"prompt_tokens":135}),folder,None)
                self.assertIsNone(partial["input"])
                self.assertEqual(partial["settled_usage"],{"prompt_tokens":135})
