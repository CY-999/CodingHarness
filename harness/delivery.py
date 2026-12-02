"""Decide final delivery after the agent loop, using only controller-owned inference evidence."""
from hashlib import sha256
import json
import re
import subprocess

from .checkpoint import CheckpointError, CheckpointManager, WorkspaceSnapshot, _atomic


BUDGET_EXITS = {"CallLimit", "ContextLimit", "TokenLimit", "BudgetLimit", "LimitsExceeded", "TimeExceeded"}


def _digest(patch):
    return sha256(patch.encode("utf-8")).hexdigest()


def idle_container(container):
    """The frozen backend starts exactly one sleep process; reject detached workers, including zombies."""
    if not re.fullmatch(r"[0-9a-f]{64}", container):
        return False
    pid = subprocess.check_output(["docker", "inspect", "--format", "{{.State.Pid}}", container],
                                  text=True, timeout=5).strip()
    processes = subprocess.check_output(["docker", "top", container, "-eo", "pid"],
                                        text=True, timeout=5).split()
    return pid.isdecimal() and int(pid) > 0 and processes == ["PID", pid]


def completed_actions(arm, trajectory, tools, count):
    """Match each actual receipt to an action the model requested, in order."""
    expected = [action["command"] for m in trajectory["messages"] if m["role"] == "assistant"
                for action in m.get("extra", {}).get("actions", [])]
    if count == 0 or count != len(tools) or expected != [t["command"] for t in tools]:
        return False
    for index, tool in enumerate(tools, 1):
        rc = tool.get("returncode")
        if tool["index"] != index or type(rc) is not int or rc < 0 or rc in {124, 137}:
            return False
        if arm == "A" and tool.get("exception") != "":
            return False
        if arm == "B" and (tool.get("status") != "completed" or tool.get("timed_out") is not False
                           or tool.get("completion_confirmed") is not True):
            return False
    return True


def checkpoint_candidate(state, identity, reason, tools):
    candidate = state.get("candidate") or {}
    termination = state.get("termination") or {}
    if (state["identity"] != identity or state["pending_action"] is not None or state["submission"] is not None
            or termination.get("capture") != "current" or termination.get("reason") != reason
            or candidate.get("source") != "runtime_worktree" or candidate.get("reason") != reason):
        raise CheckpointError("incomplete_checkpoint")
    actions = state["actions"]
    if len(actions) != len(tools):
        raise CheckpointError("incomplete_checkpoint_actions")
    seen = set()
    for row in actions.values():
        feedback = row.get("feedback") or {}
        idx = feedback.get("execution_index")
        if (row["status"] != "recorded" or feedback.get("status") != "returned" or type(idx) is not int
                or idx in seen or not 1 <= idx <= len(tools)
                or row["action"]["command"] != tools[idx-1]["command"]
                or feedback.get("returncode") != tools[idx-1].get("returncode")):
            raise CheckpointError("incomplete_checkpoint_actions")
        seen.add(idx)
    stamp = candidate["workspace_stamp"]
    snap = WorkspaceSnapshot(stamp["head"], stamp["index_sha256"], candidate["patch"])
    if snap.stamp != stamp or candidate["sha256"] != stamp["patch_sha256"] or snap.head != identity["base_commit"]:
        raise CheckpointError("candidate_digest_or_base_mismatch")
    return snap


def deliver(*, arm, identity, status, prediction, evidence, fallback, capture, idle, budget, secret=""):
    """A reads its first stamp after termination. B compares the terminal checkpoint to a live recapture."""
    reason = status["exit_status"]
    active = prediction["model_patch"]
    if (arm not in {"A", "B"} or prediction["instance_id"] != identity["instance_id"]
            or prediction["model_name_or_path"] != "deepseek-flash"):
        raise ValueError("Unexpected delivery identity")
    if fallback.exists():
        raise FileExistsError(fallback)
    receipt = dict(arm=arm, instance_id=identity["instance_id"], run_id=identity["run_id"], termination=reason,
                   source="active" if reason == "Submitted" else "none", reason="active_submission",
                   active_patch_sha256=_digest(active), delivered_patch_sha256=_digest(active),
                   active_bytes=len(active.encode()), delivered_bytes=len(active.encode()), workspace_stamp=None)
    if reason == "Submitted":
        return receipt
    if active:
        raise ValueError("Nonempty prediction without an active submission")
    if reason not in BUDGET_EXITS:
        return dict(receipt, reason="termination_ineligible")
    try:
        ledger = budget()
        if ledger["unsettled"] or ledger["calls"] != status["model_calls"]:
            return dict(receipt, reason="unsettled_model_call")
        receipt["budget"] = {k:ledger[k] for k in ("calls","max_calls","budget_cny","cost_upper_cny","ledger_sha256")}
        messages = json.loads((evidence/"trajectory.json").read_bytes())
        if not messages["messages"] or messages["messages"][-1]["extra"].get("exit_status") != reason:
            return dict(receipt, reason="termination_receipt_mismatch")
        tools = [json.loads(line) for line in (evidence/"tools.jsonl").read_bytes().splitlines()]
        if not completed_actions(arm, messages, tools, status["tool_calls"]):
            return dict(receipt, reason="action_receipts_incomplete")
        if not idle():
            return dict(receipt, reason="workspace_busy")
        if arm == "B":
            first = checkpoint_candidate(CheckpointManager.inspect(evidence/"checkpoint.json"), identity, reason, tools)
        else:
            first = capture()
        if first.head != identity["base_commit"] or first != capture() or not idle():
            return dict(receipt, reason="workspace_changed")
        if not first.patch or secret and secret in first.patch:
            return dict(receipt, reason="empty_or_sensitive_candidate")
    except CheckpointError as exc:
        return dict(receipt, reason="checkpoint_rejected", error_type=type(exc).__name__)
    except (OSError, ValueError, KeyError, TypeError, IndexError, subprocess.SubprocessError) as exc:
        return dict(receipt, reason="evidence_unavailable", error_type=type(exc).__name__)
    data = json.dumps(dict(prediction, model_patch=first.patch), ensure_ascii=False) + "\n"
    _atomic(fallback, data.encode("utf-8"), replace=False)
    return dict(receipt, source="fallback", reason="eligible_budget_exit", workspace_stamp=first.stamp,
                delivered_patch_sha256=first.stamp["patch_sha256"], delivered_bytes=len(first.patch.encode()))
