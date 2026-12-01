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
    def test_summary_rejection_requires_matching_provider_and_terminal_evidence(self):
        prompt = [{"role":"user", "content":"snapshot"}]
        error = "Invalid or incomplete summary response"
        for policy, cap in (("summary",768), ("summary-2048",2048)):
            body = {"messages":prompt, "max_tokens":cap}
            reserve = {"call":1, "event":"reserved", "purpose":"summary", "max_tokens":cap,
                       "wire_sha256": hashlib.sha256(compact(body)).hexdigest(),
                       "prompt_message_bytes_by_role":{"user":len(compact(prompt[0]))}}
            settled = {"call":1, "event":"settled", "purpose":"summary","response_id":"local",
                       "latency_seconds":0.1, "cost_estimate_cny":"0.001", "finish_reason":"length",
                       "usage":{"prompt_tokens":8, "completion_tokens":cap, "total_tokens":cap+8,
                                "prompt_cache_hit_tokens":0, "prompt_cache_miss_tokens":8}}
            trajectory = {"info":{"exit_status":"ValueError"}, "messages":[
                {"role":"exit", "content":error, "extra":{"exit_status":"ValueError"}}]}
            for terminal, expected in ((error, "rejected_output_limit"), ("different", "unverified_missing")):
                with self.subTest(policy=policy, expected=expected), tempfile.TemporaryDirectory() as tmp:
                    path = Path(tmp)/"fixture.zip"
                    with ZipFile(path,"w") as archive:
                        view = {"call":1,"purpose":"summary","payload":body}
                        archive.writestr("request_views.jsonl.gz",gzip.compress(compact(view)+b"\n"))
                        archive.writestr("trajectory.json",json.dumps(trajectory))
                        archive.writestr("status.json",json.dumps({"exit_status":"ValueError","error":terminal}))
                        archive.writestr("model_calls.jsonl","\n".join(map(json.dumps,[reserve,settled])))
                    result = analyze(path,policy,ProxyTokenizer())
                    self.assertEqual(result["summary_usage"]["handoff_status_counts"],{expected:1})
                    self.assertEqual(result["integrity"], "verified" if terminal == error else "partial")
                    self.assertEqual(result["summary_usage"]["output_tokens"],cap)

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
