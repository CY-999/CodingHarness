"""Lifecycle hooks around the upstream loop. The environment is supplied by the isolated launcher."""

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
import time
from typing import Protocol

from minisweagent.agents.default import DefaultAgent
from minisweagent.exceptions import Submitted

from .context import ContextPolicy, FullHistory
from .adaptive import AdaptiveEvidence, local_receipt


@dataclass(frozen=True)
class RuntimeOptions:
    calibrated_budget: bool = True
    checkpoints: bool = True
    structured_tools: bool = True
    visible_feedback: bool = False

    def __post_init__(self):
        if self.visible_feedback and not self.structured_tools:
            raise ValueError("Visible evidence requires structured tools")


class RuntimeModel(Protocol):
    def query(self, messages: list[dict]) -> dict: ...
    def budget_snapshot(self) -> dict: ...


class RequestView:
    def __init__(self, model, policy: ContextPolicy):
        self.transport, self.policy = model, policy

    def query(self, messages):
        # An experimental policy cannot mutate canonical messages, including tool metadata.
        history = messages if type(self.policy) is FullHistory else deepcopy(messages)
        return self.transport.query(self.policy.select(history))

    def __getattr__(self, name):
        return getattr(self.transport, name)


class ActionJournal:
    def __init__(self, backend, checkpoint, emit, *, source_evidence=False):
        self.backend, self.checkpoint, self.emit = backend, checkpoint, emit
        self.turn = self.ordinal = 0
        self.source_evidence = source_evidence

    def __getattr__(self, name):
        return getattr(self.backend, name)

    def execute(self, action):
        self.ordinal += 1
        action_id = f"{self.turn}/{self.ordinal}"
        if self.checkpoint:
            self.checkpoint.begin_action(action_id, action)
        self.emit("action_started", action_id=action_id, tool_call_id=action.get("tool_call_id"))
        try:
            result = self.backend.execute(action)
        except Submitted:
            self.finish(action_id, {"status": "submitted", "returncode": 0})
            raise
        except Exception as exc:
            # An interrupted command may have changed disk. Leave the claim outstanding.
            self.emit("action_interrupted", action_id=action_id, error=type(exc).__name__)
            raise
        self.finish(action_id, {"status": "returned", "returncode": result["returncode"],
                                "exception_info": result.get("exception_info", "")})
        observed = getattr(self.backend, "last_event", None)
        if self.source_evidence and observed:
            result = dict(result, extra=dict(result.get("extra",{}), local_evidence=local_receipt(observed)))
        return result

    def finish(self, action_id, feedback):
        observed = getattr(self.backend, "last_event", None)
        if observed:
            feedback = {**feedback, "execution_index": observed["index"],
                        "test": observed.get("test"), "pipeline": observed.get("pipeline")}
        if self.checkpoint:
            self.checkpoint.finish_action(action_id, feedback)
        self.emit("action_finished", action_id=action_id, **feedback)


def termination(raw: str) -> str:
    return {
        "Submitted": "completed", "ContextLimit": "context_limit",
        "BudgetLimit": "budget_limit", "CallLimit": "call_limit",
        "LimitsExceeded": "step_or_cost_limit", "TokenLimit": "token_limit",
        "TimeExceeded": "task_timeout", "ToolTimeout": "tool_timeout",
        "EnvironmentFailure": "environment_failure", "ProviderError": "model_error",
        "RepeatedFormatError": "model_format_error", "InterruptedError": "controller_interrupted",
    }.get(raw, "unexpected_error")


class RuntimeAgent(DefaultAgent):
    """Use upstream run, step, action formatting and termination unchanged."""

    def __init__(self, model: RuntimeModel, backend, *, checkpoint=None, capture=None,
                 context: ContextPolicy | None = None, record: Callable[[dict], None],
                 trajectory: Callable[[dict], None], **agent_config):
        super().__init__(RequestView(model, context or FullHistory()),
                         ActionJournal(backend, checkpoint, self.emit, source_evidence=isinstance(context,AdaptiveEvidence)),
                         **agent_config)
        self.checkpoint, self.capture = checkpoint, capture
        self.record, self.trajectory = record, trajectory
        self.resume_state = None
        self.outcome = None

    def emit(self, kind, **fields):
        self.record({"event": kind, "time_unix": time.time(), **fields})

    def _counters(self):
        return {"n_calls": self.n_calls, "cost": self.cost, "start_time": self._start_time,
                "format_errors": self.n_consecutive_format_errors,
                "tool_calls": self.env.backend.tool_calls,
                "backend_type": type(self.env.backend).__qualname__,
                "context_type": type(self.model.policy).__qualname__,
                "context_state": self.model.policy.snapshot() if hasattr(self.model.policy, "snapshot") else None,
                "visible_feedback": getattr(self.env.backend, "visible_feedback", False),
                "task": self.extra_template_vars["task"], "config": self.config.model_dump(mode="json")}

    def run(self, task="", **kwargs):
        if self.outcome is not None:
            raise RuntimeError("Each runtime owns exactly one task")
        self.emit("task_started", resumed=self.resume_state is not None)
        try:
            info = super().run(task, **kwargs)
        except Exception as exc:
            self._finalize(type(exc).__name__, None)
            raise
        self._finalize(info["exit_status"], info.get("submission") if info["exit_status"] == "Submitted" else None)
        return info

    def _finalize(self, raw, submission):
        self.outcome = {"reason": termination(raw), "upstream_status": raw}
        if self.checkpoint:
            # Upstream appends observations after a whole batch. A later timeout or
            # submission can leave earlier completed actions only in the journal.
            actions = self.checkpoint.state["actions"]
            evidence = [{"action_id": action_id, "status": receipt["status"],
                         "tool_call_id": receipt["action"].get("tool_call_id"),
                         "execution_index": receipt.get("feedback", {}).get("execution_index")}
                        for action_id, receipt in actions.items()]
            self.checkpoint.finalize(raw, capture=self.capture, submitted_patch=submission, evidence=evidence)
        self.emit("task_finished", **self.outcome)

    def run_from_checkpoint(self, task, **kwargs):
        """Pass a manager returned by restore(), the same live workspace and reconciled model."""
        if self.checkpoint is None:
            raise ValueError("Missing restored checkpoint")
        state = self.checkpoint.state
        prior = state["runtime"]
        live_id = getattr(self.env.backend, "container_id", None)
        if (live_id != state["identity"]["workspace_id"]
                or not state.get("sealed_workspace") or state["budget"] != self.model.budget_snapshot()
                or state["sealed_workspace"] != self.capture().stamp
                or prior["backend_type"] != type(self.env.backend).__qualname__
                or prior["context_type"] != type(self.model.policy).__qualname__
                or prior["visible_feedback"] != getattr(self.env.backend, "visible_feedback", False)
                or task != prior["task"] or prior["config"] != self.config.model_dump(mode="json")):
            raise ValueError("Cannot resume from this model, task or runtime configuration")
        if hasattr(self.model.policy, "restore"):
            self.model.policy.restore(prior["context_state"])
        self.resume_state = state
        self.n_calls, self.cost = prior["n_calls"], prior["cost"]
        self._start_time, self.n_consecutive_format_errors = prior["start_time"], prior["format_errors"]
        self.env.backend.tool_calls = prior["tool_calls"]
        return self.run(task, **kwargs)

    def add_messages(self, *messages):
        if self.resume_state is not None and not self.messages:
            if [m["role"] for m in messages] != ["system", "user"]:
                raise ValueError("Unexpected upstream initialization")
            prior = self.resume_state["messages"]
            self.resume_state = None
            return super().add_messages(*prior)
        return super().add_messages(*messages)

    def query(self):
        if self.checkpoint:
            self.checkpoint.snapshot(self.messages, self.model.budget_snapshot(), runtime=self._counters())
        self.emit("query_started", attempt=self.n_calls + 1, history_messages=len(self.messages))
        return super().query()

    def execute_actions(self, message):
        actions = message.get("extra", {}).get("actions", [])
        ids = [a.get("tool_call_id") for a in actions]
        if (any(not isinstance(i, str) or not i for i in ids) or len(set(ids)) != len(ids)
                or any(not isinstance(a.get("command"), str) or not a["command"].strip() for a in actions)):
            raise ValueError("Invalid or duplicate action in model response")
        self.env.turn, self.env.ordinal = len(self.messages), 0
        if self.checkpoint:
            self.checkpoint.snapshot(self.messages, self.model.budget_snapshot(), runtime=self._counters())
        return super().execute_actions(message)

    def save(self, path=None, *extra_dicts):
        capture = self.capture
        if self.checkpoint and self.env.source_evidence and self.messages[-1]["role"]=="tool":
            # One existing capture per completed batch. Its stamp describes the batch boundary only.
            try:
                snap = capture()
            except Exception:
                self.trajectory(self.serialize(*extra_dicts))
                raise
            self.messages[-1]["extra"]["workspace_patch_sha256"] = snap.stamp["patch_sha256"]
            capture = lambda: snap
        data = self.serialize(*extra_dicts)
        self.trajectory(data)
        if self.checkpoint:
            fields = dict(messages=self.messages, budget=self.model.budget_snapshot(), runtime=self._counters())
            if self.messages[-1]["role"] == "exit":
                self.checkpoint.snapshot(**fields)
            else:
                self.checkpoint.seal_workspace(capture, **fields)
        return data
