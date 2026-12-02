"""Recheck registered original predictions using a grading runner's temporary recipient."""
import argparse
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
from zipfile import ZIP_DEFLATED, ZipFile

from scripts import benchmark_study as study, context_study as base
from scripts.decision_study import OWNER, REPO_ID, ledger_lock
from scripts.runtime_check import REPO, ROOT, api
from scripts.study_archive import CERTS, KEYS, local_archive, openssl

WORKFLOW=".github/workflows/benchmark-rescore.yml"
PLAN=ROOT/"experiments/benchmark-rescores.json"
STORE=study.STORE/"rescores"
LEDGER=STORE/"ledger.json"
MAX_INPUT=60000
ROLES=("active","fallback")
ASTROPY_REVIEW="astropy__astropy-14182"
REQUESTS_REVIEW="psf__requests-2317"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def file_data(folder, archive, name):
    m=base.read(folder/"collection.json")
    data=(folder/archive).read_bytes()
    if not m["complete"] or m["identity"]["run_id"]!=int(folder.name) or digest(data)!=m["sha256"][archive]:
        raise ValueError("Original artifact receipt differs")
    with ZipFile(io.BytesIO(data)) as z:
        if z.namelist().count(name)!=1:
            raise ValueError("Missing or duplicated original evidence")
        return z.read(name)


def original(instance, row, role):
    folder=study.STORE/str(row["run"])
    source=base.read(folder/"collection.json")["identity"]
    if (source["head_sha"]!=row["sha"] or source["workflow"]!=study.WORKFLOW or source["attempt"]!=1 or
            source["repo"]!=REPO or row["instance"]!=instance or role not in ROLES):
        raise ValueError("Unexpected source provenance")
    receipt=json.loads(file_data(folder,"inference-evidence.zip","delivery.json"))
    prefix="fallback/" if role=="fallback" else ""
    raw=file_data(folder,"prediction.zip",prefix+"prediction.jsonl")
    obj=json.loads(raw)
    if (set(obj)!={"instance_id","model_name_or_path","model_patch"} or obj["instance_id"]!=instance
            or obj["model_name_or_path"]!="deepseek-flash" or len(raw.splitlines())!=1 or
            receipt["arm"]!=row["arm"] or receipt["instance_id"]!=instance or receipt["run_id"]!=f"{row['run']}-1"
            or receipt["source"]!=row.get("source")):
        raise ValueError("Original submission identity mismatch")
    patch=obj["model_patch"].encode()
    if role=="fallback" and receipt["source"]!="fallback":
        raise ValueError("No source-authorized fallback")
    ref="delivered" if role=="fallback" else "active"
    if (len(patch),digest(patch))!=(receipt[ref+"_bytes"],receipt[ref+"_patch_sha256"]):
        raise ValueError("Original patch differs from recorded delivery")
    return dict(source_run=row["run"],source_sha=row["sha"],arm=row["arm"],role=role,
                jsonl_sha256=digest(raw),patch_sha256=digest(patch),patch_bytes=len(patch)),raw


def registration(instance,rows):
    """Take all nonempty submitted predictions from the two frozen arms."""
    if instance not in {p[0][0] for p in study.pairs()}:
        raise ValueError("Outside the frozen runnable set")
    pair=sorted((r for r in rows if r["instance"]==instance),key=lambda r:r["arm"])
    if [r["arm"] for r in pair]!=["A","B"] or any(r["state"]!="finished" for r in pair):
        raise ValueError("Need a complete original inference pair")
    records=[]
    for row in pair:
        if row.get("source") is None:
            folder=study.STORE/str(row["run"])
            capture=base.read(folder/"collection.json")
            if (not capture["complete"] or capture["identity"]!={"repo":REPO,"run_id":row["run"],
                    "workflow":study.WORKFLOW,"head_sha":row["sha"],"attempt":1}
                    or "prediction.zip" in capture["sha256"] or (folder/"prediction.zip").exists()):
                raise ValueError("Undocumented or untrusted original submission")
            continue
        for role in ROLES if row.get("source")=="fallback" else ("active",):
            record,_=original(instance,row,role)
            if record["patch_bytes"]:
                records.append(record)
    if not records:
        raise ValueError("No original nonempty predictions")
    return records


def verify_group(instance):
    if instance not in {p[0][0] for p in study.pairs()}:
        raise ValueError("Outside the frozen runnable set")
    records=base.read(PLAN)["cases"][instance]
    if not 1<=len(records)<=4:
        raise ValueError("Invalid number of original predictions")
    fields={"source_run","source_sha","arm","role","jsonl_sha256","patch_sha256","patch_bytes"}
    if any(set(r)!=fields or r["arm"] not in {"A","B"} or r["role"] not in ROLES or type(r["source_run"]) is not int
           or r["source_run"]<=0 or type(r["patch_bytes"]) is not int
           or not re.fullmatch("[a-f0-9]{40}",r["source_sha"])
           or not all(re.fullmatch("[a-f0-9]{64}",r[k]) for k in ("jsonl_sha256","patch_sha256"))
           or not 0<r["patch_bytes"]<=4*1024*1024 for r in records):
        raise ValueError("Invalid registered prediction metadata")
    if len({(r["arm"],r["role"]) for r in records})!=len(records):
        raise ValueError("Duplicate original arm and role")
    return records


def batch_ticket(instance,records):
    return "grade-"+digest(json.dumps([instance,records],sort_keys=True,separators=(",",":")).encode())[:20]


def pack(instance,records,score_id,cert,raws):
    payload=io.BytesIO()
    with ZipFile(payload,"w",compression=ZIP_DEFLATED) as z:
        z.writestr("binding",f"{score_id}/{batch_ticket(instance,records)}/{digest(cert)}")
        for n,(record,data) in enumerate(zip(records,raws,strict=True)):
            if digest(data)!=record["jsonl_sha256"]:
                raise ValueError("Packet source differs from registration")
            z.writestr(str(n),data)
    with tempfile.TemporaryDirectory() as temp:
        pem=Path(temp)/"recipient.pem"
        pem.write_bytes(cert)
        cipher=openssl("cms","-encrypt","-binary","-aes-256-gcm","-outform","DER","-recip",pem,
                       "-keyopt","rsa_padding_mode:oaep","-keyopt","rsa_oaep_md:sha256",data=payload.getvalue())
    encoded=base64.b64encode(cipher)
    if len(encoded)>MAX_INPUT:
        raise ValueError("Encrypted batch exceeds the bounded dispatch capacity")
    return encoded.decode("ascii")


def unpack(instance,records,score_id,work,cipher):
    clear=openssl("cms","-decrypt","-binary","-inform","DER","-inkey",work/"key",data=cipher)
    cert=(work/"recipient.pem").read_bytes()
    with ZipFile(io.BytesIO(clear)) as z:
        names=["binding",*[str(i) for i in range(len(records))]]
        if (z.namelist()!=names or any(f.file_size>26*1024*1024 for f in z.infolist()) or
            z.read("binding").decode()!=f"{score_id}/{batch_ticket(instance,records)}/{digest(cert)}"):
            raise ValueError("Envelope is not bound to this runner and registration")
        for i,record in enumerate(records):
            raw=z.read(str(i))
            if digest(raw)!=record["jsonl_sha256"]:
                raise ValueError("Received JSONL digest mismatch")
            item=json.loads(raw)
            if (set(item)!={"instance_id","model_name_or_path","model_patch"} or item["instance_id"]!=instance
                    or item["model_name_or_path"]!="deepseek-flash" or
                    (len(item["model_patch"].encode()),digest(item["model_patch"].encode()))!=(record["patch_bytes"],record["patch_sha256"])):
                raise ValueError("Received official scoring input differs")
            (work/f"{i}.jsonl").write_bytes(raw)


def trusted(run,role,ticket,commit,score_id):
    if (run["path"]!=WORKFLOW or run["head_sha"]!=commit or run["run_attempt"]!=1 or run["head_branch"]!="main"
            or run["event"]!="workflow_dispatch" or run["display_title"]!=f"rescore/{role}/{ticket}/{score_id}"
            or any(run[k]["login"]!=OWNER for k in ("actor","triggering_actor")) or
            any(run[k]["id"]!=REPO_ID or run[k]["private"] for k in ("repository","head_repository"))):
        raise ValueError("Untrusted handoff workflow")


def github(path):
    return json.loads(api(path,stdout=subprocess.PIPE).stdout)


def find(role,ticket,commit,score_id):
    runs=github("actions/workflows/benchmark-rescore.yml/runs?branch=main&event=workflow_dispatch&per_page=100")
    found=[r for r in runs["workflow_runs"] if r["display_title"]==f"rescore/{role}/{ticket}/{score_id}"]
    if len(found)>1:
        raise ValueError("Ambiguous scoring run")
    if found:
        trusted(found[0],role,ticket,commit,score_id)
        return found[0]


def artifact(run,name,*,optional=False):
    listing=github(f"actions/runs/{run['id']}/artifacts?per_page=100")
    found=[a for a in listing["artifacts"] if a["name"]==name]
    if not found and optional:
        return None
    if len(found)!=1 or found[0]["expired"]:
        raise ValueError("Missing or duplicated temporary handoff artifact")
    a=found[0]
    if a["workflow_run"]["id"]!=run["id"] or a["workflow_run"]["head_sha"]!=run["head_sha"]:
        raise ValueError("Artifact source mismatch")
    data=api(f"actions/artifacts/{a['id']}/zip",stdout=subprocess.PIPE).stdout
    if a["digest"]!="sha256:"+digest(data):
        raise ValueError("GitHub handoff digest mismatch")
    return data


def member(archive,name,maximum):
    with ZipFile(io.BytesIO(archive)) as z:
        if z.namelist()!=[name] or not 0<z.getinfo(name).file_size<=maximum:
            raise ValueError("Unexpected handoff artifact contents")
        return z.read(name)


def receive(instance,records,score_id,commit,work):
    ticket=batch_ticket(instance,records)
    deadline=time.monotonic()+240
    while time.monotonic()<deadline:
        relay=find("relay",ticket,commit,score_id)
        if relay and relay["status"]=="completed":
            if relay["conclusion"]!="success":
                raise RuntimeError("Ciphertext relay did not complete")
            cipher=member(artifact(relay,"ciphertext"),"ciphertext.der",MAX_INPUT)
            unpack(instance,records,score_id,work,cipher)
            (work/"relay.json").write_text(json.dumps({"score":score_id,"relay":relay["id"],"ciphertext_sha256":digest(cipher)}))
            return
        time.sleep(5)
    raise TimeoutError("Encrypted handoff did not arrive within its deadline")


def build_receipt(target,instance):
    """Read the editable installation phase before official test output begins."""
    wheel_list=target/"evidence/build-wheel-sha256.txt"
    wheels={}
    if wheel_list.exists():
        for line in wheel_list.read_text().splitlines():
            checksum,name=line.split(maxsplit=1)
            wheels[name]=checksum
    receipt={"wheel_count":len(wheels),"setuptools":{n:h for n,h in wheels.items() if n.startswith("setuptools-")},
             "editable_install":"not_observed"}
    outputs=list((target/"logs/run_evaluation").glob(f"*/deepseek-flash/{instance}/test_output.txt"))
    if len(outputs)!=1:
        return receipt
    data=outputs[0].read_bytes()
    receipt["test_output_sha256"]=digest(data)
    lines=data.decode("utf8","replace").splitlines()
    starts=[i for i,line in enumerate(lines) if re.match(r"^\+ (?:[^ ]*/)?(?:pip|python -m pip) install\b",line)]
    if not starts:
        return receipt
    start=starts[-1]
    end=next((i for i in range(start+1,len(lines)) if lines[i].startswith("+ ")),len(lines))
    section=lines[start+1:end]
    receipt["install_log_lines"]=[start+1,end]
    if any(re.search(r"^Successfully installed (?:\S+ )*astropy-[^ ]+",s) for s in section):
        receipt["editable_install"]="succeeded"
    elif any(re.match(r"\s*(?:ERROR:|error: subprocess-exited-with-error)",s) for s in section):
        receipt["editable_install"]="failed"
    return receipt


def requests_receipt(probe):
    from scripts.score_requests_environment import PROBE_OK

    status="not_observed"
    if probe is not None:
        status="passed" if PROBE_OK.encode("ascii") in probe.splitlines() else "failed"
    return {"fixture":"isolated-http-https-tcp","probe":status,"sha256":digest(probe) if probe is not None else None}


def run_score(instance,records,work):
    stage=work/"stage"
    stage.mkdir()
    (stage/"handoff.json").write_bytes((work/"relay.json").read_bytes())
    for i,record in enumerate(records):
        target=stage/(record["arm"]+"-"+record["role"])
        target.mkdir()
        raw=work/f"{i}.jsonl"
        if digest(raw.read_bytes())!=record["jsonl_sha256"]:
            raise ValueError("Original file changed before isolated scoring")
        env={k:os.environ[k] for k in ("PATH","LD_LIBRARY_PATH","LANG","RUNNER_TEMP","HOME","RUNNER_OS",
                                       "GITHUB_ACTIONS","GITHUB_SHA","GITHUB_RUN_ID","GITHUB_RUN_ATTEMPT")}
        env["FORMAL_EVALUATION"]="true"
        if instance==ASTROPY_REVIEW:
            env["EVAL_ASTROPY_BUILD_REVIEW"]="true"
        if instance==REQUESTS_REVIEW:
            env["EVAL_REQUESTS_TLS_REVIEW"]="true"
        if subprocess.check_output(["docker","ps","-aq"],env=env).strip():
            raise ValueError("Unexpected pre-existing containers before independent grading")
        with (target/"console.log").open("wb") as log:
            proc=subprocess.run(["timeout","-k","5","450","bash","scripts/evaluate.sh",instance,str(raw)],
                                env=env,stdout=log,stderr=subprocess.STDOUT)
        for name in ("evidence","logs"):
            if Path(name).exists():
                Path(name).rename(target/name)
        if instance==ASTROPY_REVIEW:
            base.save(target/"build.json",build_receipt(target,instance))
        if instance==REQUESTS_REVIEW:
            probe=target/"evidence/requests-environment.log"
            base.save(target/"environment.json",requests_receipt(probe.read_bytes() if probe.is_file() else None))
        (target/"provenance.json").write_text(json.dumps(dict(record,instance=instance,scorer_exit=proc.returncode)))


def dispatch(role,instance,ticket,commit,score_id,limit,encrypted=""):
    fields={"role":role,"instance":instance,"ticket":ticket,"expected_sha":commit,"score_id":str(score_id),
            "limit":str(limit),"ciphertext":encrypted}
    # No plaintext prediction, private key, or bearer token is a dispatch input.
    subprocess.run(["gh","workflow","run","benchmark-rescore.yml","-R",REPO,"--ref","main","--json"],
                   input=json.dumps(fields).encode(),capture_output=True,check=True,timeout=45)


def reviewed():
    git=["git","-C",str(ROOT),"-c",f"safe.directory={ROOT.as_posix()}"]
    commit=subprocess.check_output([*git,"rev-parse","HEAD"],text=True).strip()
    repo=json.loads(subprocess.check_output(["gh","api","repos/"+REPO]))
    who=json.loads(subprocess.check_output(["gh","api","user"]))["login"]
    if (repo["id"]!=REPO_ID or repo["fork"] or repo["private"] or who!=OWNER or repo["default_branch"]!="main" or
            github("git/ref/heads/main")["object"]["sha"]!=commit):
        raise ValueError("Only reviewed owner-operated public main may grade")
    if (openssl("pkey","-in",KEYS/"archive.key","-pubout").strip()!=
            openssl("x509","-in",CERTS/"archive.pem","-pubkey","-noout").strip()):
        raise ValueError("Operator cannot recover evidence from this archive recipient")
    import yaml
    subprocess.run([*git,"diff","--quiet","HEAD","--","scripts","experiments","requirements","harness",WORKFLOW],check=True)
    spec=yaml.safe_load(subprocess.check_output([*git,"show","HEAD:"+WORKFLOW]))
    if (set(spec.get("on",spec.get(True,{})))!={"workflow_dispatch"} or set(spec["jobs"])!={"score","relay"}
            or any(j["runs-on"]!="ubuntu-24.04" or j.get("strategy") for j in spec["jobs"].values())
            or spec["permissions"]!={"contents":"read","actions":"read"}
            or spec["jobs"]["score"]["timeout-minutes"]!="${{ fromJSON(inputs.limit) }}"
            or spec["jobs"]["relay"]["timeout-minutes"]!=2 or "secrets." in str(spec).replace("secrets.GITHUB_TOKEN","")):
        raise ValueError("Scorer configuration differs from the budget/security contract")
    return commit


def settle(row,runs,folder):
    seconds=minutes=0
    for run in runs:
        jobs=github(f"actions/runs/{run['id']}/attempts/1/jobs")["jobs"]
        role="score" if run["id"]==row["score_run"] else "relay"
        base.save(folder/(role+"-run.json"),run)
        base.save(folder/(role+"-jobs.json"),jobs)
        elapsed,billed,_=base.budget_minutes(jobs,{"score":row["limit"],"relay":2})
        seconds+=elapsed
        minutes+=billed
    row.update(state="finished",held_minutes=minutes,rounded_job_minutes=minutes,runner_seconds=seconds)


def verified_outcomes(instance,records,folder,run,relay_id,cipher_digest):
    result={}
    with ZipFile(folder/"evaluation.zip") as z:
        if len(set(z.namelist()))!=len(z.namelist()):
            raise ValueError("Duplicate scoring evidence")
        if "handoff.json" not in z.namelist():
            return {r["arm"]+"-"+r["role"]:"unscored" for r in records}
        if json.loads(z.read("handoff.json"))!={"score":run["id"],"relay":relay_id,"ciphertext_sha256":cipher_digest}:
            raise ValueError("Scorer received a different encrypted handoff")
        for r in records:
            key=r["arm"]+"-"+r["role"]
            prefix=key+"/"
            status="unscored"
            if prefix+"provenance.json" in z.namelist():
                provenance=json.loads(z.read(prefix+"provenance.json"))
                if any(provenance[k]!=v for k,v in r.items()) or provenance["instance"]!=instance:
                    raise ValueError("Scored provenance differs from registration")
                if instance==REQUESTS_REVIEW:
                    name=prefix+"evidence/requests-environment.log"
                    note=requests_receipt(z.read(name) if name in z.namelist() else None)
                    if json.loads(z.read(prefix+"environment.json"))!=note:
                        raise ValueError("Offline fixture receipt differs from its independent preflight")
                    if note["probe"]!="passed":
                        result[key]="unscored"
                        continue
                if prefix+"evidence/outcome.json" in z.namelist():
                    outcome=json.loads(z.read(prefix+"evidence/outcome.json"))
                    if outcome["instance_id"]!=instance: raise ValueError("Wrong official case")
                    status=outcome["official_status"]
                    if status not in {"resolved","unresolved","infra_failure","evaluation_error","unclassified"}:
                        raise ValueError("Unexpected official status for a registered nonempty prediction")
                    report_id=f"prediction-{run['id']}-1"
                    summary=json.loads(z.read(prefix+f"evidence/deepseek-flash.{report_id}.json"))
                    if summary["submitted_ids"]!=[instance] or summary["total_instances"]!=1:
                        raise ValueError("Wrong official scoring population")
                    if status in ("resolved","unresolved"):
                        if instance==REQUESTS_REVIEW and provenance["scorer_exit"]!=0:
                            raise ValueError("Requests scoring did not complete after its fixture preflight")
                        log=prefix+f"logs/run_evaluation/{report_id}/deepseek-flash/{instance}/"
                        detail=json.loads(z.read(log+"report.json"))[instance]
                        if (digest(z.read(log+"patch.diff"))!=r["patch_sha256"] or summary[status+"_ids"]!=[instance]
                                or detail["resolved"] is not (status=="resolved")
                                or ((detail["patch_successfully_applied"] or status=="resolved") and
                                    (not detail["patch_successfully_applied"] or not z.getinfo(log+"test_output.txt").file_size))):
                            raise ValueError("Official regrade evidence mismatch")
                    elif status=="unclassified":
                        status="unscored"
                    elif summary[{"infra_failure":"infra_failure_ids","evaluation_error":"error_ids"}[status]]!=[instance]:
                        raise ValueError("Unverified official infrastructure disposition")
            result[key]=status
    return result


def drive(instance):
    records=verify_group(instance)
    commit=reviewed()
    ticket=batch_ticket(instance,records)
    limit=6+8*len(records)
    STORE.mkdir(parents=True,exist_ok=True)
    with ledger_lock(study.LEDGER),ledger_lock(LEDGER):
        rows=base.read(study.LEDGER)
        if any(r["state"]!="finished" for r in rows):
            raise RuntimeError("Main trial still active")
        cash,clock=study.available(rows,base.read(study.PREFLIGHT))
        if (len(rows)<2*len(study.pairs()) and cash>=2*study.BUDGET and clock>=2*(study.LIMIT+1)
                and not any(r.get("uncertain") or r.get("uncertain_tariff") for r in rows)):
            raise RuntimeError("Registered original pairs have priority")
        if registration(instance,rows)!=records: raise ValueError("Original pair differs from registration")
        ledger=base.read(LEDGER) if LEDGER.exists() else []
        row=next((r for r in ledger if r["ticket"]==ticket),None)
        if row is None:
            if any(r["state"]!="finished" for r in ledger): raise RuntimeError("Existing regrade still active")
            reserve=limit+4  # two jobs, advance allowance of one minute for each
            if clock-sum(r["held_minutes"] for r in ledger)<reserve: raise RuntimeError("Insufficient free runner reserve")
            if find("score",ticket,commit,0): raise RuntimeError("Unowned existing remote regrade")
            row=dict(ticket=ticket,instance=instance,sha=commit,limit=limit,held_minutes=reserve,held_cny="0",
                     state="score_intent",sources=records,created=time.time())
            ledger.append(row)
            base.save(LEDGER,ledger)
            dispatch("score",instance,ticket,commit,0,limit)
        if row["sha"]!=commit: raise ValueError("Revision changed after reservation")
        if row["state"]=="finished": return
        deadline=time.monotonic()+60*(limit+3)
        while time.monotonic()<deadline:
            score=find("score",ticket,commit,0)
            if score:
                row["score_run"]=score["id"]
                relay=find("relay",ticket,commit,score["id"])
                if relay and row["state"]=="score_intent":
                    raise ValueError("Remote relay exists without a local dispatch intent")
                if relay: row["relay_run"]=relay["id"]
                if score["status"]=="completed" and (not relay or relay["status"]=="completed"):
                    if not relay and row["state"]=="relay_intent":
                        raise RuntimeError("Cannot release an ambiguous relay reservation")
                    folder=STORE/str(score["id"])
                    folder.mkdir(exist_ok=True)
                    row["outcomes"]={r["arm"]+"-"+r["role"]:"unscored" for r in records}
                    wire=artifact(score,"evaluation",optional=True)
                    if wire:
                        (folder/"sealed-evaluation.zip").write_bytes(wire)
                        row["wire_sha256"]=digest(wire)
                        clear=local_archive(folder/"sealed-evaluation.zip","evaluation")
                        (folder/"evaluation.zip").write_bytes(clear)
                        row["evidence_sha256"]=digest(clear)
                        try:
                            row["outcomes"]=verified_outcomes(instance,records,folder,score,row.get("relay_run"),row.get("ciphertext_sha256"))
                        except (KeyError,ValueError,TypeError):
                            row["evidence_error"]="incomplete_or_inconsistent_official_evidence"
                    row["conclusion"]=score["conclusion"]
                    settle(row,[score]+([relay] if relay else []),folder)
                    base.save(LEDGER,ledger)
                    return
                if row["state"]=="score_intent" and score["status"]!="completed":
                    outer=artifact(score,"recipient",optional=True)
                    if outer:
                        cert=member(outer,"recipient.pem",8192)
                        raw=[original(instance,next(x for x in rows if x["run"]==r["source_run"]),r["role"])[1] for r in records]
                        payload=pack(instance,records,score["id"],cert,raw)
                        row.update(state="relay_intent",recipient_sha256=digest(cert),ciphertext_sha256=digest(base64.b64decode(payload)))
                        base.save(LEDGER,ledger)
                        dispatch("relay",instance,ticket,commit,score["id"],limit,payload)
                base.save(LEDGER,ledger)
            elif time.time()-row["created"]>240:
                raise RuntimeError("Unmatched scoring reservation; do not redispatch")
            time.sleep(6)
        raise TimeoutError("Receipt collection exceeded the bounded attempt; resume by ticket")


def main():
    p=argparse.ArgumentParser(description=__doc__)
    commands=p.add_subparsers(dest="cmd",required=True)
    generate=commands.add_parser("register")
    generate.add_argument("instances",nargs="+")
    for name in ("drive","check","receive","score"):
        c=commands.add_parser(name)
        c.add_argument("instance")
        if name in ("receive","score"): c.add_argument("work",type=Path)
    a=p.parse_args()
    if a.cmd=="register":
        report={
            "scope":"Identical nonempty predictions from both arms of each listed case. No additional inference.",
            "analysis":"Fill an unavailable primary verdict only with a verified official regrade. Keep definitive original verdicts and report their environment sensitivity separately.",
            "cases":{case:registration(case,base.read(study.LEDGER)) for case in a.instances},
        }
        if len(report["cases"])!=len(a.instances): raise ValueError("Duplicate case")
        with PLAN.open("x",encoding="utf8") as f: f.write(json.dumps(report,indent=2)+"\n")
        return
    if a.cmd=="drive":
        drive(a.instance)
        return
    records=verify_group(a.instance)
    if os.environ["TICKET"]!=batch_ticket(a.instance,records) or int(os.environ["LIMIT"])!=6+8*len(records):
        raise ValueError("Unregistered case, transport or deadline")
    if a.cmd=="receive":
        receive(a.instance,records,int(os.environ["GITHUB_RUN_ID"]),os.environ["GITHUB_SHA"],a.work)
    if a.cmd=="score": run_score(a.instance,records,a.work)


if __name__=="__main__": main()
