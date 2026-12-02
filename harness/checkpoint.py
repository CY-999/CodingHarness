"""Controller-owned, single-run checkpoints and explicit candidate exports."""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from typing import Callable

from .git_capture import MAX_PATCH_BYTES


class CheckpointError(RuntimeError):
    """A corrupt, stale or ambiguous state must not drive another action."""


def _json(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class WorkspaceSnapshot:
    head: str
    index_sha256: str
    patch: str

    def __post_init__(self):
        if (not re.fullmatch("[a-f0-9]{40}", self.head)
                or not re.fullmatch("[a-f0-9]{64}", self.index_sha256)
                or len(self.patch.encode("utf-8")) > MAX_PATCH_BYTES):
            raise ValueError("Invalid workspace capture")

    @property
    def stamp(self) -> dict:
        return {"head": self.head, "index_sha256": self.index_sha256,
                "patch_sha256": _sha(self.patch.encode("utf-8"))}


class DockerWorkspace:
    def __init__(self, container_id: str, base_commit: str):
        if not re.fullmatch("[0-9a-f]{64}", container_id) or not re.fullmatch("[0-9a-f]{40}", base_commit):
            raise ValueError("Expected the immutable container ID and base commit")
        self.container_id, self.base_commit = container_id, base_commit

    def capture(self) -> WorkspaceSnapshot:
        helper = Path(__file__).with_name("git_capture.py").read_bytes()
        # Outer timeout also covers Docker transport. Keep all file parsing,
        # Git processing and temporary output inside the isolated task container.
        raw = subprocess.check_output(
            ["docker", "exec", "-i", "-w", "/testbed", self.container_id,
             "/usr/bin/timeout", "-k", "2s", "25s", "/opt/miniconda3/bin/python",
             "-I", "-", self.base_commit], input=helper, timeout=30, stderr=subprocess.DEVNULL)
        return WorkspaceSnapshot(**json.loads(raw))


Capture = Callable[[], WorkspaceSnapshot]


@contextmanager
def _locked(path: Path):
    # A persistent sidecar inode with an OS-released lock protects concurrent
    # controllers. The saved revision separately detects stale in-memory writers.
    with path.with_name(path.name + ".lock").open("a+b") as stream:
        if os.name == "nt":
            import msvcrt
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            try:
                yield
            finally:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                yield
            finally:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _atomic(path: Path, data: bytes, *, replace: bool = True):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix="." + path.name,
                                     delete=False) as temporary:
        temp = Path(temporary.name)
        try:
            temporary.write(data)
            temporary.flush()
            os.fsync(temporary.fileno())
        except BaseException:
            temporary.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        if replace:
            os.replace(temp, path)
        else:
            # Publish a fully written file, with an OS-level no-clobber guarantee.
            # An unrelated writer need not know about the checkpoint lock.
            os.link(temp, path)
        if os.name == "posix":
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        temp.unlink(missing_ok=True)


def _read(path: Path) -> dict:
    try:
        doc = json.loads(path.read_bytes())
        s = doc["state"]
        if (s["version"] != 1 or doc["sha256"] != _sha(_json(s))
                or type(s["revision"]) is not int or s["revision"] < 1):
            raise ValueError("Integrity or schema mismatch")
        return s
    except (ValueError, KeyError, TypeError, UnicodeError) as exc:
        raise CheckpointError("Invalid checkpoint") from exc


class CheckpointManager:
    def __init__(self, path: Path, state: dict, redact):
        self.path = Path(path)
        self._state = state
        self._redact = tuple(x for x in redact if x)

    @property
    def state(self) -> dict:
        return deepcopy(self._state)

    @staticmethod
    def _identity(run_id, instance_id, base_commit, workspace_id):
        if not all(isinstance(k, str) and k for k in (run_id, instance_id, workspace_id)):
            raise ValueError("Missing run, instance or workspace identity")
        if not re.fullmatch("[0-9a-f]{40}", base_commit):
            raise ValueError("Expected a frozen base commit")
        return dict(run_id=run_id, instance_id=instance_id, base_commit=base_commit, workspace_id=workspace_id)

    @classmethod
    def create(cls, path: Path, *, run_id, instance_id, base_commit, workspace_id, redact=()):
        identity = cls._identity(run_id, instance_id, base_commit, workspace_id)
        state = dict(version=1, revision=0, identity=identity, messages=[], budget={}, runtime={},
                     actions={}, pending_action=None, sealed_workspace=None, candidate=None,
                     termination=None, submission=None)
        manager = cls(path, state, redact)
        manager.path.parent.mkdir(parents=True, exist_ok=True)
        manager._write(state)
        return manager

    @classmethod
    def restore(cls, path: Path, *, run_id, instance_id, base_commit, workspace_id, capture: Capture, redact=()):
        state = _read(Path(path))
        if state["identity"] != cls._identity(run_id, instance_id, base_commit, workspace_id):
            raise CheckpointError("Task or container identity mismatch")
        if state["termination"] or state["pending_action"] or not state["sealed_workspace"]:
            raise CheckpointError("No recoverable complete boundary")
        if capture().stamp != state["sealed_workspace"]:
            raise CheckpointError("Workspace differs from sealed checkpoint")
        return cls(path, state, redact)

    @classmethod
    def inspect(cls, path: Path) -> dict:
        """Verify and read evidence without opening a controller for execution."""
        return _read(Path(path))

    def _clean(self, item):
        if isinstance(item, str):
            for secret in self._redact:
                item = item.replace(secret, "[REDACTED]")
            return item
        if isinstance(item, (list, tuple)):
            return [self._clean(x) for x in item]
        if isinstance(item, dict):
            return {self._clean(k): self._clean(v) for k, v in item.items()}
        return item

    def _write(self, state, *, replacing_workspace=False):
        # Never advance an in-memory state on a failed disk commit.
        revision = self._state["revision"]
        state = self._clean(deepcopy(state))
        state["revision"] = revision + 1
        record = _json({"state": state, "sha256": _sha(_json(state))})
        with _locked(self.path):
            if self.path.exists():
                disk = _read(self.path)
                expected = self._state["identity"] if replacing_workspace else state["identity"]
                if disk["identity"] != expected or disk["revision"] != revision:
                    raise CheckpointError("Checkpoint exists or controller is stale")
            elif revision:
                raise CheckpointError("Checkpoint disappeared")
            _atomic(self.path, record)
        self._state = state

    def replace_workspace(self, old, new, stamp):
        """Bind the single rebuilt container to the pending action and its last complete candidate."""
        state = self._open()
        candidate = state.get("candidate") or {}
        if (state["identity"]["workspace_id"] != old or not state["pending_action"]
                or state.get("workspace_recovery") or old == new or not re.fullmatch(r"[0-9a-f]{64}",new)
                or candidate.get("reason") != "completed_boundary" or candidate.get("workspace_stamp") != stamp):
            raise CheckpointError("Cannot authenticate replacement workspace")
        state["workspace_recovery"] = {"previous_container":old, "container":new, "action_id":state["pending_action"],
                                       "workspace_stamp":stamp}
        state["identity"]["workspace_id"] = new
        self._write(state,replacing_workspace=True)

    def _open(self) -> dict:
        if self._state["termination"]:
            raise CheckpointError("Run is terminal")
        return self.state

    def snapshot(self, messages: list, budget: dict, *, runtime: dict | None = None):
        s = self._open()
        s.update(messages=messages, budget=budget, sealed_workspace=None)
        if runtime is not None:
            s["runtime"] = runtime
        self._write(s)

    def begin_action(self, action_id: str, action: dict):
        s = self._open()
        if not action_id or s["pending_action"] or action_id in s["actions"]:
            raise CheckpointError("Action pending or already claimed")
        s["actions"][action_id] = {"action": action, "started_at": _now(), "status": "pending"}
        s.update(pending_action=action_id, sealed_workspace=None)
        self._write(s)

    def finish_action(self, action_id: str, feedback: dict):
        s = self._open()
        if s["pending_action"] != action_id or action_id not in s["actions"]:
            raise CheckpointError("No matching pending action")
        s["actions"][action_id].update(feedback=feedback, finished_at=_now(), status="recorded")
        s["pending_action"] = None
        self._write(s)

    def _capture(self, capture: Capture, reason, evidence) -> tuple[dict, dict]:
        snap = capture()
        if any(secret in snap.patch for secret in self._redact):
            raise CheckpointError("Sensitive candidate suppressed")
        candidate = dict(source="runtime_worktree", reason=reason, captured_at=_now(),
                         workspace_stamp=snap.stamp, sha256=snap.stamp["patch_sha256"],
                         patch=snap.patch, evidence=list(evidence))
        return snap.stamp, candidate

    def seal_workspace(self, capture: Capture, *, messages=None, budget=None, runtime=None):
        s = self._open()
        if s["pending_action"]:
            raise CheckpointError("Cannot seal a pending action")
        s["sealed_workspace"], s["candidate"] = self._capture(capture, "completed_boundary", ())
        for key, value in (("messages", messages), ("budget", budget), ("runtime", runtime)):
            if value is not None:
                s[key] = value
        self._write(s)

    def finalize(self, reason: str, *, capture: Capture | None = None, evidence=(), submitted_patch: str | None = None):
        s = self._open()
        termination = dict(reason=reason, at=_now(), capture="not_requested")
        if capture is not None:
            try:
                _, s["candidate"] = self._capture(capture, reason, evidence)
                termination["capture"] = "current"
            except Exception as exc:
                # Retain an earlier sealed candidate, with its original timestamp
                # and stamp. Do not relabel it as the terminal working tree.
                termination.update(capture="unavailable", capture_error=type(exc).__name__)
        if submitted_patch is not None:
            s["submission"] = {"source": "agent_submission", "sha256": _sha(submitted_patch.encode()),
                               "bytes": len(submitted_patch.encode())}
        s.update(termination=termination, sealed_workspace=None)
        self._write(s)

    def export_candidate(self, path: Path):
        export_candidate(self.path, path)


def export_candidate(checkpoint: Path, output: Path, *, if_available: bool = False) -> bool:
    """Export only a verified, nonempty terminal diff with no in-flight action."""
    s = CheckpointManager.inspect(Path(checkpoint))
    output = Path(output)
    if os.path.lexists(output):
        raise CheckpointError("Output already exists")
    entry = s["candidate"]
    if (s["pending_action"] is not None or not s["termination"]
            or s["termination"]["capture"] != "current" or not entry or not entry["patch"]):
        if if_available:
            return False
        raise CheckpointError("No eligible terminal candidate (absent, stale, empty or pending action)")
    digest = _sha(entry["patch"].encode("utf-8"))
    if (entry["source"] != "runtime_worktree" or entry["reason"] != s["termination"]["reason"]
            or entry["sha256"] != digest or entry["workspace_stamp"]["patch_sha256"] != digest):
        raise CheckpointError("Candidate provenance or digest mismatch")
    record = {"instance_id": s["identity"]["instance_id"],
              "model_name_or_path": "runtime-candidate", "model_patch": entry["patch"]}
    try:
        _atomic(output, _json(record) + b"\n", replace=False)
    except FileExistsError as exc:
        raise CheckpointError("Output already exists") from exc
    return True


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Export a verified runtime candidate for separate official scoring.")
    parser.add_argument("checkpoint", type=Path)
    parser.add_argument("candidate_jsonl", type=Path)
    parser.add_argument("--if-available", action="store_true",
                        help="Succeed without output if this checkpoint has no eligible candidate.")
    args = parser.parse_args()
    try:
        exported = export_candidate(args.checkpoint, args.candidate_jsonl, if_available=args.if_available)
    except (CheckpointError, OSError, KeyError, TypeError, ValueError) as error:
        parser.exit(1, f"Candidate export failed ({type(error).__name__})\n")
    print("Candidate exported" if exported else "No eligible candidate")
