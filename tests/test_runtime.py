import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from minisweagent.exceptions import Submitted

from harness.budget import BudgetManager
from harness.context import make_policy
from harness.checkpoint import CheckpointManager, WorkspaceSnapshot
from harness.execution import EnvironmentFailure, ToolTimeout
from harness.runtime import RuntimeAgent, RuntimeOptions
from scripts.deepseek_model import DeepSeekModel, ProviderError


class Backend:
    """Records fixture messages in memory. No host process execution."""
    container_id = "docker-fixture"
    def __init__(self, fault=None):
        self.fault, self.tool_calls = fault, 0

    def execute(self, action):
        self.tool_calls += 1
        if self.fault:
            raise self.fault
        if action["command"] == "fixture-submit":
            raise Submitted({"role": "exit", "content": "model patch",
                             "extra": {"exit_status": "Submitted", "submission": "model patch"}})
        return {"output": "fixture observed", "exception_info": "", "returncode": 0}

    def serialize(self):
        return {}

    def get_template_vars(self):
        return {}


def reply(command):
    return {"id": "offline", "created": 1796108400, "model": "deepseek-flash",
            "choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
                {"id": "test-call", "type": "function",
                 "function": {"name": "bash", "arguments": json.dumps({"command": command})}}]},
                         "finish_reason": "tool_calls"}],
            "usage": {"prompt_tokens": 23, "completion_tokens": 4, "total_tokens": 27,
                      "prompt_cache_hit_tokens": 3, "prompt_cache_miss_tokens": 20}}


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path = Path(d.name)
        self.identity = dict(run_id="fixture", instance_id="issue", base_commit="a"*40, workspace_id="docker-fixture")
        self.cp = CheckpointManager.create(self.path/"state", **self.identity)
        self.snap = WorkspaceSnapshot("a"*40, "0"*64, "worktree patch")
        self.events, self.trajectories = [], []

    def model(self, *, manager=None, resume=None, **cfg):
        settings = dict(api_key="offline-synthetic-key", ledger_path=self.path/"ledger",
                        budget_cny="0.99", max_calls=4, format_error_template="{{ error }}",
                        observation_template="{{ output.output }}", budget_manager=manager, resume_checkpoint=resume)
        return DeepSeekModel(**(settings | cfg))

    def agent(self, model, backend, cls=RuntimeAgent, **cfg):
        return cls(model, backend, record=self.events.append, trajectory=self.trajectories.append,
                   **(dict(checkpoint=self.cp, capture=lambda: self.snap, system_template="system",
                           instance_template="{{ task }}", cost_limit=0) | cfg))

    def test_complete_and_options_disabled(self):
        self.assertRaises(ValueError, RuntimeOptions, structured_tools=False, visible_feedback=True)
        model = self.model()
        agent = self.agent(model, Backend(), checkpoint=None)
        with patch.object(model, "_post", return_value=reply("fixture-submit")):
            self.assertEqual(agent.run("task")["submission"], "model patch")
        self.assertEqual(agent.outcome["reason"], "completed")
        self.assertEqual(self.cp.state["revision"], 1)
        self.assertEqual(self.trajectories[-1]["info"]["submission"], "model patch")

    def test_adaptive_receipt_and_version_are_written_at_completed_boundary(self):
        model = self.model()
        backend = Backend()
        backend.last_event = {"index":1, "test":{"state":"failed","scope":["x.py"],"invocation":"pytest x.py"},
                              "pipeline":{"returncodes":[1]}}
        policy = make_policy("verified-evidence")
        agent = self.agent(model, backend, context=policy)
        with patch.object(model, "_post", side_effect=[reply("pytest x.py"),reply("fixture-submit")]):
            self.assertEqual(agent.run("repair x.py")["exit_status"], "Submitted")
        history = self.trajectories[-1]["messages"]
        index = next(i for i,m in enumerate(history) if m["role"]=="tool")
        self.assertEqual(history[index]["extra"]["workspace_patch_sha256"],self.snap.stamp["patch_sha256"])
        self.assertEqual(history[index]["extra"]["local_evidence"]["state"],"failed")
        self.assertIn("local pytest failed; scope=x.py",policy.select(history[:index+1])[-1]["content"])

    def test_model_error_keeps_reservation_and_workspace(self):
        model = self.model(manager=BudgetManager())
        agent = self.agent(model, Backend())
        with patch.object(model, "_post", side_effect=TimeoutError), self.assertRaises(ProviderError):
            agent.run("task")
        state = self.cp.state
        self.assertEqual(agent.outcome["reason"], "model_error")
        self.assertTrue(state["budget"]["unsettled"])
        self.assertEqual(state["candidate"]["patch"], "worktree patch")
        self.assertIsNone(state["submission"])
        self.assertRaises(ProviderError, self.model, resume=state["budget"])

    def test_budget_stops_before_transport_and_separates_candidate(self):
        limits = [("ContextLimit", BudgetManager(context_limit=512), "0.99"),
                  ("TokenLimit", BudgetManager(max_total_tokens=128), "0.99"),
                  ("BudgetLimit", BudgetManager(), "0.0001")]
        for name, guard, money in limits:
            with self.subTest(reason=name):
                model = self.model(manager=guard, budget_cny=money, ledger_path=self.path/(name+".jsonl"))
                cp = CheckpointManager.create(self.path/(name+".json"), **self.identity)
                agent = self.agent(model, Backend(), checkpoint=cp)
                with patch.object(model, "_post") as post:
                    result = agent.run("task")
                    post.assert_not_called()
                self.assertEqual(result["exit_status"], name)
                self.assertFalse(result["submission"])
                self.assertEqual(cp.state["termination"]["reason"], name)
                self.assertEqual(cp.state["candidate"]["patch"], self.snap.patch)

    def test_submission_mid_batch_preserves_prior_receipt(self):
        two = reply("fixture-first")
        call = reply("fixture-submit")["choices"][0]["message"]["tool_calls"][0]
        two["choices"][0]["message"]["tool_calls"].append(dict(call, id="second"))
        model = self.model()
        with patch.object(model, "_post", return_value=two):
            self.agent(model, Backend()).run("task")
        state = self.cp.state
        self.assertFalse(any(m["role"] == "tool" for m in state["messages"]))
        self.assertEqual([e["tool_call_id"] for e in state["candidate"]["evidence"]], ["test-call", "second"])

    def test_paid_ledger_rejects_reset_token_counters_and_preserves_measured_overrun(self):
        model = self.model(manager=BudgetManager())
        with patch.object(model, "_post", return_value=reply("fixture")):
            model.complete([{"role": "user", "content": "offline"}], max_tokens=32)
        stale = model.budget_snapshot()
        stale["manager"] = BudgetManager().snapshot()
        self.assertRaises(ProviderError, self.model, resume=stale, manager=BudgetManager())
        response = reply("fixture")
        response["usage"].update(prompt_tokens=50000, prompt_cache_miss_tokens=49997, total_tokens=50004)
        with patch.object(model, "_post", return_value=response) as post, self.assertRaises(ProviderError):
            model.complete([{"role": "user", "content": "offline"}], max_tokens=32)
        self.assertEqual(post.call_count, 1)
        event = json.loads(model.path.read_bytes().splitlines()[-1])
        self.assertTrue(model.blocked)
        self.assertEqual(event["event"], "reserve_breach")
        self.assertEqual(event["usage"]["prompt_tokens"], 50000)
        self.assertEqual(event["retained_cny"], event["measured_peak_cny"])

    def test_tool_error_is_not_retried_and_terminal_snapshot_survives(self):
        for fault, reason in [(EnvironmentFailure(), "environment_failure"), (ToolTimeout(), "tool_timeout")]:
            with self.subTest(reason=reason):
                model = self.model(ledger_path=self.path/reason)
                manager = CheckpointManager.create(self.path/(reason+".json"), **self.identity)
                backend = Backend(fault)
                agent = self.agent(model, backend, checkpoint=manager)
                with patch.object(model, "_post", return_value=reply("fixture-only")), self.assertRaises(type(fault)):
                    agent.run("task")
                self.assertEqual(backend.tool_calls, 1)
                self.assertEqual(agent.outcome["reason"], reason)
                self.assertEqual(manager.state["termination"]["capture"], "current")
                self.assertTrue(manager.state["pending_action"])

    def test_resume_complete_turn_preserves_paid_ledger_and_action_sequence(self):
        class PowerLoss(BaseException):
            pass
        class SimulatedCrash(RuntimeAgent):
            def save(self, *args):
                super().save(*args)
                raise PowerLoss()

        manager = BudgetManager()
        model = self.model(manager=manager)
        with patch.object(model, "_post", return_value=reply("fixture-first")), self.assertRaises(PowerLoss):
            self.agent(model, Backend(), SimulatedCrash).run("task")
        restored = CheckpointManager.restore(self.path/"state", capture=lambda: self.snap, **self.identity)
        state = restored.state["budget"]
        fresh = self.model(manager=BudgetManager.restore(state["manager"]), resume=state)
        backend = Backend()
        agent = self.agent(fresh, backend, checkpoint=restored)
        backend.container_id = "different-live-workspace"
        with self.assertRaises(ValueError):
            agent.run_from_checkpoint("task")
        backend.container_id = "docker-fixture"
        with patch.object(fresh, "_post", return_value=reply("fixture-submit")) as post:
            self.assertEqual(agent.run_from_checkpoint("task")["submission"], "model patch")
            self.assertEqual(post.call_count, 1)
        self.assertEqual(fresh.calls, 2)
        self.assertEqual(backend.tool_calls, 2)
        self.assertEqual(len(restored.state["actions"]), 2)
        self.assertEqual(restored.state["candidate"]["patch"], "worktree patch")
        self.assertEqual(restored.state["submission"]["source"], "agent_submission")
        self.assertRaises(ProviderError, self.model, manager=manager, resume=state)
