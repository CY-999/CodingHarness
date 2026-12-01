import gzip
import json
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from harness.context import FullHistory, make_policy
from harness.replay import ProxyTokenizer, bash_schema, payload_for, replay, sha256, wire_messages
from scripts.deepseek_model import compact
from scripts.study_traces import analyze


def study_fixture(path, name):
    path.mkdir()
    views, ledger, events, tools = [], [], [], []
    history = [{"role":"system", "content":"fixture"}, {"role":"user", "content":"task"}]

    def settle(messages, output, purpose, limit):
        call = len(views) + 1
        reserve = {"event":"reserved", "call":call, "purpose":purpose, "requested_model":"deepseek-flash",
                   "parameters":{}, "max_tokens":limit, "reserve_cny":"0.02"}
        payload = payload_for(reserve, wire_messages(messages), bash_schema())
        if purpose == "summary":
            del payload["tools"]
        views.append({"call":call, "purpose":purpose, "payload":payload})
        sizes = {}
        for msg in payload["messages"]:
            sizes[msg["role"]] = sizes.get(msg["role"],0) + len(compact(msg))
        reserve.update(wire_sha256=sha256(compact(payload)), prompt_message_bytes_by_role=sizes,
                       prompt_upper_tokens=len(compact(payload))+2048+64*len(messages))
        usage = {"prompt_tokens":100, "completion_tokens":2, "total_tokens":102,
                 "prompt_cache_hit_tokens":20, "prompt_cache_miss_tokens":80}
        reply = {"id":f"response-{call}", "choices":[{"finish_reason":"stop", "message":output}], "usage":usage}
        ledger.extend([reserve, {"event":"settled", "purpose":purpose, "call":call, "usage":usage,
                                 "response_id":reply["id"], "cost_estimate_cny":"0.001",
                                 "finish_reason":"stop", "latency_seconds":0.01}])
        return reply

    class Offline:
        def complete(self, messages, *, max_tokens, purpose):
            return settle(messages, {"role":"assistant","content":"mock state"}, purpose, max_tokens), 0

    policy = make_policy(name, Offline(), events.append)
    for t in range(16):
        action = {"command":f"opaque fixture {t}","tool_call_id":f"tool-{t}"}
        msg = {"role":"assistant", "content":"thought", "tool_calls":[
            {"id":action["tool_call_id"], "type":"function",
             "function":{"name":"bash","arguments":json.dumps({"command":action["command"]})}}]}
        response = settle(policy.select(history), msg, "agent", 2048)
        history.append({**msg, "extra":{"response":response,"actions":[action]}})
        tools.append({"command":action["command"], "returncode":0, "index":t+1})
        content = f"evidence {t}"
        if name.endswith("-evidence"):
            content += "\n" + "\n".join(f"fixture {i}" for i in range(600))
        history.append({"role":"tool", "tool_call_id":action["tool_call_id"], "content":content,
                        "extra":{"returncode":0}})
    history.append({"role":"exit","content":"","extra":{"exit_status":"CallLimit"}})
    traj = {"trajectory_format":"mini-swe-agent-1.1","info":{"exit_status":"CallLimit"},"messages":history}
    status = {"instance_id":"local", "exit_status":"CallLimit","study_policy":name,
              "model_calls":len(views),"tool_calls":len(tools)}
    for filename, obj in (("trajectory",traj),("status",status)):
        (path/(filename+".json")).write_text(json.dumps(obj),encoding="utf8")
    for filename, rows in (("model_calls",ledger),("context",events),("tools",tools)):
        (path/(filename+".jsonl")).write_text("\n".join(map(json.dumps,rows)),encoding="utf8")
    with gzip.open(path/"request_views.jsonl.gz","wt",encoding="utf8") as out:
        out.write("\n".join(map(json.dumps,views)))


class StudyReplayTests(unittest.TestCase):
    def test_adaptive_wire_matches_as_recorded(self):
        for name in ("stable-evidence","verified-evidence"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as root:
                folder = Path(root)
                study_fixture(folder/"inference-evidence",name)
                recorded = replay(folder)
                self.assertTrue(all(r["selected_matches_recorded"] for r in recorded["steps"]))
                canonical = replay(folder, policy=FullHistory())
                self.assertFalse(canonical["steps"][-1]["selected_matches_recorded"])

    def test_archived_mask_and_recursive_summary(self):
        for name in ("mask","summary","summary-2048"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as root:
                folder = Path(root)
                study_fixture(folder/"inference-evidence", name)
                with patch.object(socket,"socket",side_effect=AssertionError), \
                        patch.object(subprocess,"Popen",side_effect=AssertionError):
                    actual = replay(folder)
                    alternate = replay(folder, policy=FullHistory())
                self.assertEqual(len(actual["steps"]),16)
                self.assertTrue(all(s["selected_matches_recorded"] for s in actual["steps"]))
                self.assertIsNone(alternate["steps"][-1]["selected_actual"])
                self.assertEqual(actual["matched_settlement_state"]["input_tokens"], 1600 if name=="mask" else 1700)
                self.assertEqual(len(actual["auxiliary_requests"]),0 if name=="mask" else 1)
                if name!="mask":
                    self.assertEqual(actual["auxiliary_requests"][0]["max_tokens"], 768 if name=="summary" else 2048)
                    with ZipFile(folder/"trace.zip", "w") as z:
                        for file in (folder/"inference-evidence").iterdir():
                            z.write(file, file.name)
                    diagnosis = analyze(folder/"trace.zip", name, ProxyTokenizer())
                    self.assertEqual(diagnosis["summary_usage"]["handoff_status_counts"], {"accepted_used":1})
                    self.assertEqual(next(r["first_main_call_with_handoff"] for r in diagnosis["rounds"]
                                          if r["purpose"]=="summary"),17)
                    log = folder/"inference-evidence/context.jsonl"
                    event = json.loads(log.read_bytes())
                    event["source_sha256"]="wrong"
                    log.write_text(json.dumps(event),encoding="utf8")
                    self.assertRaisesRegex(ValueError,"summary digest",replay,folder)
