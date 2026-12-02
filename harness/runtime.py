"""Lifecycle hooks around the upstream loop. The environment is supplied by the isolated launcher."""

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal
import hashlib
import time
from typing import Protocol

from minisweagent.agents.default import DefaultAgent
from minisweagent.exceptions import Submitted

from .context import ContextPolicy, FullHistory
from .adaptive import AdaptiveEvidence, local_receipt
from .decision import RecoveryView, decision_budget
from .execution import ToolTimeout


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
        self.recovery_mode = isinstance(context,RecoveryView)
        super().__init__(RequestView(model, context or FullHistory()),
                         ActionJournal(backend, checkpoint, self.emit,
                                       source_evidence=isinstance(context,AdaptiveEvidence) or self.recovery_mode),
                         **agent_config)
        self.checkpoint, self.capture = checkpoint, capture
        self.record, self.trajectory = record, trajectory
        self.resume_state = None
        self.outcome = None
        self.single_action = False
        if self.recovery_mode:
            if not checkpoint or not capture or not getattr(backend,"recovery_mode",False):
                raise ValueError("Recovery requires structured Docker and a live checkpoint")
            backend.recover_timeout = self._recover_timeout

    def _time_left(self):
        return self.config.wall_time_limit_seconds - (time.time() - self._start_time)

    def _recover_timeout(self, event):
        state = self.checkpoint.state
        candidate = state.get("candidate") or {}
        budget = self.model.budget_snapshot()
        remaining = decision_budget(budget,self._time_left())
        backend = self.env.backend
        if (not self.single_action or state.get("workspace_recovery") or not state.get("pending_action")
                or candidate.get("reason") != "completed_boundary" or not getattr(backend,"restore_source",None)
                or state["identity"]["workspace_id"] != backend.container_id
                or budget["unsettled"] or remaining["calls_left"] < 1 or remaining["seconds_left"] < 35
                or Decimal(remaining["cny_left"]) < Decimal("0.017")):
            event["recovery_refused"] = "No eligible single, funded, complete recovery boundary"
            raise ToolTimeout(event["recovery_refused"])
        stamp = candidate["workspace_stamp"]
        if (stamp["head"] != state["identity"]["base_commit"] or
                hashlib.sha256(candidate["patch"].encode()).hexdigest() != stamp["patch_sha256"]):
            raise ToolTimeout("Unauthenticated source checkpoint")
        old = backend.container_id
        # Reset from controller-owned bytes. No command or partial filesystem from the
        # interrupted invocation is replayed. The launcher verifies every stamp field.
        restored = backend.restore_source(candidate, min(60,remaining["seconds_left"]-5))
        if restored != stamp or self._time_left() < 1:
            raise ToolTimeout("Restored workspace identity or remaining time could not be verified")
        self.checkpoint.replace_workspace(old,backend.container_id,restored)
        return self.checkpoint.state["workspace_recovery"]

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
            capture = None if self.recovery_mode and self.env.backend.uncertain_workspace else self.capture
            self.checkpoint.finalize(raw, capture=capture, submitted_patch=submission, evidence=evidence)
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
        self.single_action = len(actions)==1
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
            if self.recovery_mode:
                self.messages[-1]["extra"]["decision_budget"] = decision_budget(self.model.budget_snapshot(),self._time_left())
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
