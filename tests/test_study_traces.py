import gzip
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

from harness.replay import ProxyTokenizer
from scripts.deepseek_model import compact
from scripts.study_traces import analyze, paired_paths


class StudyTraceTests(unittest.TestCase):
    def test_divergence_can_precede_masking(self):
        base = dict(wave="paired", instance="fixture", integrity="verified")
        def arm(policy, commands, changed):
            return dict(base, policy=policy, first_changed_agent_call=changed, rounds=[
                {"wire_sha256": "initial" if i == 0 else "later", "action_batch_sha256": cmd}
                for i, cmd in enumerate(commands)])
        full = arm("full", ["a", "b", "c"], None)
        mask = arm("mask", ["a", "x", "c"], 3)
        result, = paired_paths([full, mask])
        self.assertTrue(result["same_initial_request"] and result["diverged_before_mask"])
        self.assertEqual(result["first_different_command_batch"], 2)
        mask["first_changed_agent_call"] = None
        self.assertIsNone(paired_paths([full, mask])[0]["diverged_before_mask"])

    def test_archived_wire_and_billed_usage_join(self):
        prompt = [{"role":"user","content":"Investigate example.py"}]
        payload = {"messages":prompt,"tools":[{"type":"function"}]}
        usage = {"prompt_tokens":23, "completion_tokens":2, "total_tokens":25,
                 "prompt_cache_hit_tokens":0, "prompt_cache_miss_tokens":23}
        response = {"id":"fixture","usage":usage}
        trajectory = {"messages":[*prompt,{"role":"assistant","content":"change", "extra":{"response":response,"actions":[]}}]}
        reserve = {"call":1,"event":"reserved","purpose":"agent","wire_sha256":hashlib.sha256(compact(payload)).hexdigest(),
                   "prompt_message_bytes_by_role":{"user":len(compact(prompt[0]))}}
        settled = {"call":1, "event":"settled", "purpose":"agent", "usage":usage, "response_id":"fixture",
                   "latency_seconds":0.1,"cost_estimate_cny":"0.001"}
        with tempfile.TemporaryDirectory() as tmp:
            for tamper in (False,True):
                path = Path(tmp)/f"{tamper}.zip"
                if tamper:
                    payload["messages"][0]["content"] = "different"
                with ZipFile(path,"w") as archive:
                    view = {"call":1,"purpose":"agent","payload":payload}
                    archive.writestr("request_views.jsonl.gz",gzip.compress(compact(view)+b"\n"))
                    archive.writestr("trajectory.json",json.dumps(trajectory))
                    archive.writestr("model_calls.jsonl","\n".join(map(json.dumps,[reserve,settled])))
                if tamper:
                    with self.assertRaisesRegex(ValueError,"wire SHA"):
                        analyze(path,"full",ProxyTokenizer())
                else:
                    result = analyze(path,"full",ProxyTokenizer())
                    self.assertEqual((result["integrity"],result["wire_hashes_verified"]),("verified",1))
                    self.assertEqual(result["rounds"][0]["input_tokens"],23)
