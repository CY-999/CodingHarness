"""Collect a zero-inference credit receipt and account for the public runner."""
import argparse
from datetime import datetime
from decimal import Decimal
import hashlib
import io
import json
import math
from pathlib import Path
import subprocess
from zipfile import ZipFile

from scripts.runtime_check import REPO, ROOT
from scripts.repository import REPO_ID
from scripts.study_archive import KEYS, MEMBER, decrypt


def github(path):
    return subprocess.check_output(["gh","api",f"repos/{REPO}"+path], timeout=60)


def collect(run_id):
    run=json.loads(github(f"/actions/runs/{run_id}"))
    repo=json.loads(github(""))
    if (repo["id"]!=REPO_ID or repo["private"] or repo["fork"] or run["head_repository"]["id"]!=repo["id"]
            or run["path"]!=".github/workflows/benchmark-credit.yml" or run["head_branch"]!="main"
            or run["event"]!="workflow_dispatch" or run["actor"]["login"]!="CY-999" or run["triggering_actor"]["login"]!="CY-999"
            or run["run_attempt"]!=1 or run["conclusion"]!="success"):
        raise ValueError("Unverified credit check")
    job,=json.loads(github(f"/actions/runs/{run_id}/jobs"))["jobs"]
    if job["name"]!="balance" or job["labels"]!=["ubuntu-24.04"] or job["conclusion"]!="success":
        raise ValueError("Unexpected credit check runner")
    seconds=(datetime.fromisoformat(job["completed_at"])-datetime.fromisoformat(job["started_at"])).total_seconds()
    artifact,=json.loads(github(f"/actions/runs/{run_id}/artifacts"))["artifacts"]
    if artifact["name"]!="credit-receipt" or artifact["expired"]:
        raise ValueError("Missing credit receipt")
    wire=github(f"/actions/artifacts/{artifact['id']}/zip")
    if "sha256:"+hashlib.sha256(wire).hexdigest()!=artifact["digest"]:
        raise ValueError("Credit artifact digest mismatch")
    with ZipFile(io.BytesIO(wire)) as outer:
        if outer.namelist()!=[MEMBER]:
            raise ValueError("Unexpected credit envelope")
        with ZipFile(io.BytesIO(decrypt(outer.read(MEMBER),KEYS/"archive.key"))) as inner:
            receipt=json.loads(inner.read("credit.json"))
    amount=Decimal(receipt["available_cny"])
    if receipt["run"]!=run_id or receipt["sha"]!=run["head_sha"] or not amount.is_finite():
        raise ValueError("Credit origin mismatch")
    receipt.update(runner_minutes=max(1,math.ceil(seconds/60)),github_public_standard_free=True,
                   artifact_sha256=artifact["digest"],workflow_seconds=seconds)
    dest=ROOT/"artifacts/benchmark-study"
    dest.mkdir(parents=True,exist_ok=True)
    out=dest/"preflight.json"
    if out.exists() and json.loads(out.read_bytes())!=receipt:
        raise ValueError("Existing phase credit receipt differs")
    (dest/"sealed-credit.zip").write_bytes(wire)
    out.write_text(json.dumps(receipt,indent=2)+"\n",encoding="utf8")
    print(f"Receipt verified; phase-usable credit CNY {min(max(amount,0),15)}, standard runner {receipt['runner_minutes']} min.")


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=int)
    collect(parser.parse_args().run)
