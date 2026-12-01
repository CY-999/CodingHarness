import gzip
import json
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from harness.context import FullHistory, make_policy
from harness.replay import bash_schema, payload_for, replay, sha256, wire_messages
from scripts.deepseek_model import compact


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
                                 "response_id":reply["id"], "cost_estimate_cny":"0.001"}])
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
        history.append({"role":"tool", "tool_call_id":action["tool_call_id"], "content":f"evidence {t}",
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
    def test_archived_mask_and_recursive_summary(self):
        for name in ("mask","summary"):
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
                self.assertEqual(actual["matched_settlement_state"]["input_tokens"], 1700 if name=="summary" else 1600)
                self.assertEqual(len(actual["auxiliary_requests"]),1 if name=="summary" else 0)
                if name=="summary":
                    log = folder/"inference-evidence/context.jsonl"
                    event = json.loads(log.read_bytes())
                    event["source_sha256"]="wrong"
                    log.write_text(json.dumps(event),encoding="utf8")
                    self.assertRaisesRegex(ValueError,"summary digest",replay,folder)
