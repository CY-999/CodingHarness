"""Audit delivery decisions possible from the 30 archived pre-registered adaptive runs, offline."""
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from harness.checkpoint import CheckpointError, CheckpointManager
from harness.delivery import BUDGET_EXITS, checkpoint_candidate, completed_actions


def replay(folder):
    run = json.loads((folder/"collection.json").read_bytes())
    if not run["complete"] or str(run["identity"]["run_id"]) != folder.name:
        raise ValueError("Archive identity mismatch")
    for name in ("inference-evidence.zip","prediction.zip"):
        if sha256((folder/name).read_bytes()).hexdigest() != run["sha256"][name]:
            raise ValueError("Archive digest mismatch")
    with ZipFile(folder/"prediction.zip") as z:
        active=json.loads(z.read("prediction.jsonl"))
    with ZipFile(folder/"inference-evidence.zip") as z:
        status=json.loads(z.read("status.json"))
        reason=status["exit_status"]
        if active["instance_id"]!=status["instance_id"]:
            raise ValueError("Original prediction identity mismatch")
        if reason=="Submitted":
            return "active_nonempty" if active["model_patch"] else "active_empty",None
        if active["model_patch"]:
            raise ValueError("Unexpected prediction on historical exception")
        if reason not in BUDGET_EXITS:
            return "termination_ineligible",None
        tools=[json.loads(line) for line in z.read("tools.jsonl").splitlines()]
        if not completed_actions("B",json.loads(z.read("trajectory.json")),tools,status["tool_calls"]):
            return "action_receipts_incomplete",None
        with TemporaryDirectory() as work:
            path=Path(work)/"checkpoint.json"
            path.write_bytes(z.read("checkpoint.json"))
            state=CheckpointManager.inspect(path)
        identity=dict(run_id=f"{folder.name}-1",instance_id=status["instance_id"],base_commit=status["base_commit"],
                      workspace_id=state["identity"]["workspace_id"])
        try:
            snap=checkpoint_candidate(state,identity,reason,tools)
        except CheckpointError:
            return "checkpoint_rejected",None
        if not snap.patch:
            return "empty_terminal_candidate",None
        budget=state["budget"]
        if (budget["unsettled"] or budget["calls"]!=status["model_calls"]
                or sha256(z.read("model_calls.jsonl")).hexdigest()!=budget["ledger_sha256"]):
            return "unsettled_model_call",None
        # Historical containers were removed. Never treat absence of a live
        # process census or second capture as evidence that the workspace was idle.
        return "terminal_bytes_verified_live_state_unknown",snap.stamp["patch_sha256"]


def main():
    archives=Path(__file__).resolve().parents[1]/"artifacts"
    ledger=json.loads((archives/"adaptive-study/ledger.json").read_bytes())
    records=[]
    for row in ledger:
        run=row["run"]
        status,digest=replay(archives/"adaptive-study"/str(run))
        records.append({"run":run,"instance":row["instance"],"status":status,"candidate_sha256":digest})
    counts=dict(Counter(r["status"] for r in records))
    dest=archives/"formal-study"/"delivery-replay.json"
    dest.parent.mkdir(parents=True,exist_ok=True)
    dest.write_text(json.dumps({"counts":counts,"runs":records},indent=2)+"\n",encoding="utf-8")
    print(json.dumps(counts,sort_keys=True))


if __name__=="__main__":
    main()
