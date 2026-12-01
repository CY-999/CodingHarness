"""Assert the no-API experiment actually exercised the container and separated its artifacts."""

import hashlib
import json
from pathlib import Path

from harness.checkpoint import CheckpointManager


def verify(root: Path):
    evidence = root / "inference-evidence"
    state = CheckpointManager.inspect(evidence / "checkpoint.json")
    status = json.loads((evidence / "status.json").read_bytes())
    events = [json.loads(line) for line in (evidence / "tools.jsonl").read_bytes().splitlines()]
    submission = json.loads((root / "prediction/prediction.jsonl").read_bytes())
    candidate = json.loads((root / "candidate-prediction/prediction.jsonl").read_bytes())
    assert status["experiment"] == "deterministic_fault_injection"
    assert status["model_calls"] == 0 and status["cost_upper_cny"] == "0"
    assert status["synthetic_responses"] == 1 and status["tool_calls"] == 2
    assert state["termination"]["reason"] == "CallLimit" and state["termination"]["capture"] == "current"
    assert state["pending_action"] is None and state["submission"] is None and not submission["model_patch"]
    assert len(events) == 2 and events[1]["returncode"] == 0 and events[1]["pipeline"]["returncodes"] == [1, 0]
    assert candidate["model_name_or_path"] == "runtime-candidate"
    patch = candidate["model_patch"]
    assert "runtime-checkpoint-fixture.txt" in patch and "+checkpoint integration fixture" in patch
    assert hashlib.sha256(patch.encode()).hexdigest() == state["candidate"]["sha256"]
    print("Verified isolated actions, masked pipeline, call limit, empty submission and distinct candidate")


if __name__ == "__main__":
    verify(Path("."))
