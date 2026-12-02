"""Register and independently grade archived, unsubmitted terminal patches. No model transport."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import tempfile
from zipfile import ZipFile

from harness.checkpoint import CheckpointManager, export_candidate
from scripts.study_tasks import lookup

ROOT=Path(__file__).resolve().parents[1]
MANIFEST=ROOT/"experiments/terminal-candidates.json"
REPO="CY-999/CodingHarness"
REPO_ID=1478942632
SOURCE_WORKFLOW=".github/workflows/adaptive-study.yml"
PENDING_TIMEOUTS={46672588787,46676733582}


def read(path):
    return json.loads(path.read_bytes())


def digest(data):
    return hashlib.sha256(data).hexdigest()


def write_new(path, data):
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open("x",encoding="utf8",newline="\n") as stream:
        json.dump(data,stream,ensure_ascii=False,indent=2)
        stream.write("\n")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def origin(run, artifact, entry):
    rid,head=entry["source_run"],entry["source_head_sha"]
    require(run["id"]==rid and run["run_attempt"]==1 and run["event"]=="workflow_dispatch"
            and run["path"]==SOURCE_WORKFLOW and run["head_branch"]=="main" and run["head_sha"]==head
            and run["status"]=="completed" and run["actor"]["login"]=="CY-999"
            and all(run[k]["id"]==REPO_ID and run[k]["full_name"]==REPO for k in ("repository","head_repository"))
            and run["display_title"]==f'adaptive/{entry["source_ticket"]}/{entry["policy"]}/{entry["instance_id"]}',
            "Source workflow identity mismatch")
    provenance=artifact["workflow_run"]
    require(artifact["id"]==entry["artifact_id"] and artifact["name"]=="inference-evidence"
            and artifact["digest"]=="sha256:"+entry["artifact_sha256"] and not artifact["expired"]
            and provenance["id"]==rid and provenance["head_sha"]==head and provenance["head_branch"]=="main"
            and provenance["repository_id"]==provenance["head_repository_id"]==REPO_ID,
            "Source artifact identity mismatch or artifact expired")


def preserved_prediction(archive,entry):
    rid,case=entry["source_run"],entry["instance_id"]
    with archive.open("rb") as f:
        require(hashlib.file_digest(f,"sha256").hexdigest()==entry["artifact_sha256"],"Invalid source archive checksum")
    with ZipFile(archive) as source, tempfile.TemporaryDirectory() as tmp:
        cp=Path(tmp)/"checkpoint.json"
        require(source.namelist().count("checkpoint.json")==1,"Expected exactly one checkpoint")
        cp.write_bytes(source.read("checkpoint.json"))
        state=CheckpointManager.inspect(cp)
        c=state["candidate"]
        term=state["termination"]
        task=lookup(case,study=True)
        require(state["identity"]["instance_id"]==case and state["identity"]["run_id"]==f"{rid}-1"
                and state["identity"]["base_commit"]==task["base_commit"]==c["workspace_stamp"]["head"]
                and state["submission"] is None and term["capture"]=="current"
                and term["reason"]==entry["termination"]==c["reason"] and c["source"]=="runtime_worktree",
                "Checkpoint not an unsubmitted current terminal capture from the registered task")
        raw=c["patch"].encode("utf8")
        require(raw and digest(raw)==entry["candidate_sha256"]==c["sha256"]==c["workspace_stamp"]["patch_sha256"]
                and len(raw)==entry["candidate_bytes"],"Terminal patch content mismatch")
        if state["pending_action"] is None:
            require(not entry["pending_timeout"],"Missing registered timeout")
            path=Path(tmp)/"prediction.jsonl"
            export_candidate(cp,path)
            return read(path)
        # These are already immutable archived bytes. Never resume, mark complete, or
        # export an in-flight runtime action. Require the same diff at the preceding boundary.
        require(rid in PENDING_TIMEOUTS and case=="mwaskom__seaborn-2848" and entry["pending_timeout"]
                and term["reason"]=="ToolTimeout","Unexpected pending action")
        action=state["actions"][state["pending_action"]]
        records=[json.loads(line) for line in source.read("tools.jsonl").splitlines()]
        last=records[-1]
        stamps=[m["extra"]["workspace_patch_sha256"] for m in state["messages"] if m["role"]=="tool"
                and m.get("extra",{}).get("workspace_patch_sha256")]
        require(stamps and stamps[-1]==c["sha256"] and action["status"]=="pending"
                and last["command"]==action["action"]["command"] and last["status"]=="tool_timeout" and last["timed_out"]
                and last["timeout_source"]=="container_deadline" and last["docker_returncode"]==124
                and last["completion_confirmed"] is False,"Cannot corroborate archived timeout snapshot")
        return {"instance_id":case,"model_name_or_path":"runtime-candidate","model_patch":c["patch"]}


def graded_hashes(artifacts,cases):
    hashes=set()
    for base in (artifacts,artifacts/"context-study",artifacts/"adaptive-study"):
        for folder in base.iterdir():
            if not folder.name.isdigit() or not folder.is_dir():
                continue
            p=folder/"evaluation.zip"
            if p.is_file():
                with ZipFile(p) as z:
                    names=set(z.namelist())
                    for name in names:
                        parts=name.split("/")
                        if len(parts)<3 or parts[-1]!="patch.diff" or parts[-2] not in cases:
                            continue
                        report=name.removesuffix("patch.diff")+"report.json"
                        if report in names and json.loads(z.read(report))[parts[-2]].get("patch_successfully_applied") is True:
                            hashes.add((parts[-2],digest(z.read(name))))
            for path in (folder/"evaluation").glob("logs/run_evaluation/*/*/*/patch.diff"):
                case=path.parent.name
                report=path.with_name("report.json")
                if case in cases and report.is_file() and read(report)[case].get("patch_successfully_applied") is True:
                    hashes.add((case,digest(path.read_bytes())))
    return hashes


def inventory(artifacts):
    base=artifacts/"adaptive-study"
    rows=read(base/"ledger.json")
    require(len(rows)==len({r["run"] for r in rows})==30 and all(r["state"]=="finished" for r in rows),
            "Expected all original thirty completed runs")
    old={r["run"]:r for r in read(base/"results.json")["rows"] if not r["historical"]}
    counts=Counter(original_active_submission=0,empty_terminal_candidate=0,
                   previously_graded_same_bytes=0,duplicate_candidate=0)
    selected=[]
    for row in rows:
        rid,case=row["run"],row["instance"]
        f=base/str(rid)
        require(old[rid]["prediction_audit"]["verified"] is True,"Original official submission is unverified")
        if row["status"]!="empty_patch":
            counts["original_active_submission"]+=1
            continue
        require(old[rid]["prediction_audit"]["state"]=="verified_official_empty","Original was not officially empty")
        archive=f/"inference-evidence.zip"
        with ZipFile(archive) as z:
            state=json.loads(z.read("checkpoint.json"))["state"]
        c=state["candidate"] or {}
        if not c.get("patch"):
            counts["empty_terminal_candidate"]+=1
            continue
        artifact,=[a for a in read(f/"github-artifacts.json")["artifacts"] if a["name"]=="inference-evidence"]
        entry={"source_run":rid,"source_head_sha":row["sha"],"source_ticket":row["ticket"],"wave":row["wave"],
               "policy":row["policy"],"instance_id":case,"termination":row["termination"],
               "pending_timeout":state["pending_action"] is not None,"candidate_sha256":c["sha256"],
               "candidate_bytes":len(c["patch"].encode("utf8")),"artifact_id":artifact["id"],
               "artifact_sha256":artifact["digest"].removeprefix("sha256:")}
        require(read(f/"collection.json")["sha256"][archive.name]==entry["artifact_sha256"],"Archive collection hash differs")
        origin(read(f/"github-run.json"),artifact,entry)
        preserved_prediction(archive,entry)
        selected.append(entry)
    graded=graded_hashes(artifacts,{e["instance_id"] for e in selected})
    cells=[];seen=set()
    for e in selected:
        key=e["instance_id"],e["candidate_sha256"]
        if key in graded:
            counts["previously_graded_same_bytes"]+=1
        elif key in seen:
            counts["duplicate_candidate"]+=1
        else:
            cells.append(e)
            seen.add(key)
    return {"source_workflow":SOURCE_WORKFLOW,"original_runs":len(rows),"exclusions":dict(counts),
            "selection":"Original official empty submission, current nonempty terminal capture, registered before candidate grading; deduplicate by instance and exact patch SHA-256.",
            "cells":cells}


def registered(rid,case,sha):
    cells=read(MANIFEST)["cells"]
    matches=[e for e in cells if (e["source_run"],e["instance_id"],e["candidate_sha256"])==(rid,case,sha)]
    require(len(matches)==1,"Unregistered candidate")
    return matches[0]


def verify_grade(entry, root, run_id):
    iid=entry["instance_id"]
    result={"instance_id":iid,**{k:entry[k] for k in ("source_run","source_head_sha","candidate_sha256",
            "candidate_bytes","pending_timeout","termination")},"original_status":"empty_patch",
            "candidate_official_status":"unscored","official_applied_sha256":None,"official_applied_bytes":None,
            "applied_prediction_verified":None}
    report=root/"evidence"/f"runtime-candidate.prediction-{run_id}-1.json"
    if not report.is_file():
        return result
    official=read(report)
    require(official["total_instances"]==1 and official["submitted_ids"]==[iid],"Unexpected official graded population")
    for key in ("resolved","unresolved","empty_patch","error","infra_failure"):
        if iid in official.get(key+"_ids",[]):
            result["candidate_official_status"]=key
    path=root/"logs"/"run_evaluation"/f"prediction-{run_id}-1"/"runtime-candidate"/iid
    if (path/"patch.diff").is_file():
        raw=(path/"patch.diff").read_bytes()
        result.update(official_applied_sha256=digest(raw),official_applied_bytes=len(raw))
        if (path/"report.json").is_file():
            status=result["candidate_official_status"]
            record=read(path/"report.json")[iid]
            result["applied_prediction_verified"]=(digest(raw)==entry["candidate_sha256"] and len(raw)==entry["candidate_bytes"]
                and record["patch_successfully_applied"] is True and status in {"resolved","unresolved"}
                and record["resolved"]==(status=="resolved"))
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    commands=parser.add_subparsers(dest="operation",required=True)
    p=commands.add_parser("inventory");p.add_argument("output",type=Path)
    for name in ("source","export","audit"):
        p=commands.add_parser(name)
        p.add_argument("source_run",type=int);p.add_argument("instance");p.add_argument("sha")
        if name=="source":
            p.add_argument("run",type=Path);p.add_argument("listing",type=Path)
        elif name=="export":
            p.add_argument("archive",type=Path);p.add_argument("output",type=Path)
        else:
            p.add_argument("grade_run",type=int)
    a=parser.parse_args()
    if a.operation=="inventory":
        write_new(a.output,inventory(ROOT/"artifacts"))
        return
    e=registered(a.source_run,a.instance,a.sha)
    if a.operation=="source":
        listing=read(a.listing)
        art,=[v for v in listing["artifacts"] if v["name"]=="inference-evidence"]
        origin(read(a.run),art,e)
        print(e["artifact_id"])
    elif a.operation=="export":
        pred=preserved_prediction(a.archive,e)
        a.output.parent.mkdir(parents=True,exist_ok=True)
        with a.output.open("x",encoding="utf8",newline="\n") as f:
            f.write(json.dumps(pred,ensure_ascii=False)+"\n")
    else:
        result=verify_grade(e,Path.cwd(),a.grade_run)
        write_new(Path("evidence/candidate-audit.json"),result)
        require(result["applied_prediction_verified"] is True,"Missing byte-verified official grading")


if __name__=="__main__":
    main()
