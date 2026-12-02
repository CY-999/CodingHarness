"""Replay the decision view on frozen, inference-only histories; never execute a command."""
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import tempfile
from zipfile import ZipFile

from harness.adaptive import attach_receipts
from harness.context import make_policy
from harness.decision import pytest_result
from harness.replay import wire_messages


STORE = Path(__file__).resolve().parents[1] / "artifacts"


def replay(folder, row):
    from harness.execution import final_pipeline
    archive = folder / str(row["run"]) / "inference-evidence.zip"
    manifest = json.loads(archive.with_name("collection.json").read_bytes())
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    if (not manifest["complete"] or manifest["identity"]["run_id"] != row["run"]
            or digest != manifest["sha256"][archive.name]):
        raise ValueError(f"Archive integrity failure at {row['run']}")
    with ZipFile(archive) as stream:
        history = json.loads(stream.read("trajectory.json"))["messages"]
        tools = [json.loads(line) for line in stream.read("tools.jsonl").splitlines()]
    enriched = attach_receipts(history, tools)
    counts, kinds, triggers = Counter(), Counter(), {}
    counts["tool_attempts"] = len(tools)
    counts["recorded_timeouts"] = sum(bool(t.get("timed_out")) for t in tools)
    # attach_receipts validated exact command, call ID, sequence and return code;
    # a submitted/interrupted batch may have records without a rendered observation.
    pending, index = {}, 0
    for message in enriched:
        if message["role"] == "assistant":
            pending = {}
            for call in message.get("tool_calls", []):
                tool = tools[index]
                index += 1
                pending[call["id"]] = tool
                if tool.get("submitted") or tool["status"] in {"submitted","tool_timeout","environment_failure"}:
                    break
        elif message["role"] == "tool":
            event = pending[message["tool_call_id"]]
            extra = message["extra"]
            plan = final_pipeline(event["command"])
            output = extra["raw_output"]
            note = event.get("visible_feedback")
            if note and output.endswith(note):
                output = output[:-len(note)]
            kind = pytest_result(event["test"], (event.get("pipeline") or {}).get("returncodes"), output,
                                 command_prefix=event["command"][:plan.start] if plan else "")
            if "pytest_result" in extra and extra["pytest_result"] != kind:
                raise ValueError("Archived pytest attribution differs")
            extra["pytest_result"] = kind
            kinds[kind] += 1
            counts["observations"] += 1
            counts["stamped_observations"] += int(bool(extra.get("workspace_patch_sha256")))
            counts["budget_observations"] += int(bool(extra.get("decision_budget")))
    if wire_messages(enriched) != wire_messages(history):
        raise ValueError("Joining receipts modified canonical history")
    control, decision = (make_policy(name) for name in ("execution-recovery","decision-recovery"))
    previous = []
    for i, reply in enumerate(enriched):
        # A model format error is recorded in a user-role repair message.
        # Its paid request still consumed the same preceding history.
        if "response" not in reply.get("extra",{}):
            continue
        step = enriched[:i]
        raw = wire_messages(step)
        if wire_messages(control.select(step)) != raw:
            raise ValueError("Execution-only control modified the prompt")
        current = wire_messages(decision.select(step))
        if current[:len(previous)] != previous or len(raw) != len(current):
            raise ValueError("Decision prefix or tool protocol changed")
        counts["requests"] += 1
        counts["prefix_pairs"] += int(bool(previous))
        for j in range(len(previous),len(current)):
            original, selected = raw[j], current[j]
            if original == selected:
                continue
            if (original["role"] != "tool" or dict(selected,content=original["content"]) != original
                    or not selected["content"].startswith(original["content"]+"\n[Decision state ")):
                raise ValueError("Unexpected decision intervention")
            addition = selected["content"][len(original["content"]):]
            label = addition.split("[Decision state ",1)[1].split("]",1)[0]
            if label in triggers:
                raise ValueError("Duplicated a one-shot intervention")
            triggers[label] = {"request":counts["requests"],"tool_call_id":original["tool_call_id"]}
            counts["added_utf8_bytes"] += len(addition.encode())
        previous = current
    counts["auxiliary_calls"] = row.get("summary_calls",0)
    if counts["requests"] + counts["auxiliary_calls"] != row["model_calls"]:
        raise ValueError("Decision count disagrees with the paid call ledger")
    return dict(run=row["run"],instance=row["instance"],policy=row["policy"],sha256=digest,
                totals=dict(counts),pytest=dict(kinds),triggers=triggers)


def main():
    runs = []
    for directory in ("context-study","adaptive-study"):
        folder = STORE / directory
        rows = json.loads((folder/"ledger.json").read_bytes())
        runs.extend(replay(folder,row) for row in rows if row.get("model_calls"))
    if len({r["run"] for r in runs}) != len(runs):
        raise ValueError("Duplicate source runs")
    totals = sum((Counter(r["totals"]) for r in runs), Counter())
    cases = sum((Counter(r["pytest"]) for r in runs), Counter())
    triggers = Counter(k for r in runs for k in r["triggers"])
    summary = dict(archives=len(runs),totals=dict(totals),pytest=dict(cases),triggers=dict(triggers))
    out = STORE/"decision-study"/"replay.json"
    out.parent.mkdir(parents=True,exist_ok=True)
    out.write_text(json.dumps(dict(summary=summary,runs=runs),indent=2)+"\n",encoding="utf-8")
    print(json.dumps(summary,sort_keys=True))


def cli():
    with tempfile.TemporaryDirectory(prefix="patchledger-replay-") as work:
        os.environ.update(MSWEA_GLOBAL_CONFIG_DIR=work,MSWEA_SILENT_STARTUP="1")
        main()


if __name__ == "__main__":
    cli()
