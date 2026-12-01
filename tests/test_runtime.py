import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from minisweagent.exceptions import Submitted

from harness.budget import BudgetManager
from harness.checkpoint import CheckpointManager, WorkspaceSnapshot
from harness.execution import EnvironmentFailure, ToolTimeout
from harness.runtime import RuntimeAgent, RuntimeOptions
from scripts.deepseek_model import DeepSeekModel, ProviderError


class Backend:
    """Records fixture messages in memory. No host process execution."""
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
        with patch.object(fresh, "_post", return_value=reply("fixture-submit")) as post:
            self.assertEqual(agent.run_from_checkpoint("task")["submission"], "model patch")
            self.assertEqual(post.call_count, 1)
        self.assertEqual(fresh.calls, 2)
        self.assertEqual(backend.tool_calls, 2)
        self.assertEqual(len(restored.state["actions"]), 2)
        self.assertEqual(restored.state["candidate"]["patch"], "worktree patch")
        self.assertEqual(restored.state["submission"]["source"], "agent_submission")
        self.assertRaises(ProviderError, self.model, manager=manager, resume=state)
