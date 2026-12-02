"""Score-only handoff integrity, isolation and accounting using synthetic predictions."""
import base64
from contextlib import chdir
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import yaml
from scripts import benchmark_rescore as rs


class RescoreTests(unittest.TestCase):
    case = "synthetic__project-1"
    score = 751
    relay = 752
    ciphertext_digest = "0" * 64

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.records = []
        self.raws = []
        for arm, role in [("A", "active"), ("B", "fallback")]:
            patch_text = "synthetic content for " + arm + "\n"
            row = {"instance_id": self.case, "model_name_or_path": "deepseek-flash", "model_patch": patch_text}
            raw = json.dumps(row).encode() + b"\n"
            self.raws.append(raw)
            self.records.append(dict(source_run=100 + len(self.raws), source_sha="a"*40, arm=arm, role=role,
                                     jsonl_sha256=rs.digest(raw), patch_sha256=rs.digest(patch_text.encode()),
                                     patch_bytes=len(patch_text.encode())))

    def cert(self, folder):
        rs.openssl("req", "-x509", "-newkey", "rsa:3072", "-nodes", "-days", "1", "-sha256",
                   "-subj", "/CN=synthetic-score", "-keyout", folder/"key", "-out", folder/"recipient.pem")
        return (folder/"recipient.pem").read_bytes()

    def session_registration(self):
        self.case=rs.REQUESTS_REVIEW
        self.records[1]["role"]="active"
        old=rs.batch_ticket(self.case,self.records)
        correction=dict(environment=rs.SESSION_CA,instance=self.case,parent_ticket=old,parent_score_run=123,
                        parent_evidence_sha256="f"*64,fixture_sha256=rs.fixture_revision())
        plan=self.root/"manifest.json"
        rs.base.save(plan,dict(scoring_correction=correction,cases={self.case:self.records}))
        self.enterContext(patch.object(rs,"PLAN",plan))
        return old

    def test_additional_ticket_binds_both_originals_and_environment(self):
        old=self.session_registration()
        corrected=rs.batch_ticket(self.case,self.records,rs.SESSION_CA)
        self.assertNotEqual(old,corrected)
        for case,records in [(rs.ASTROPY_REVIEW,self.records),(self.case,self.records[:1]),
                             (self.case,[dict(r,source_run=333) for r in self.records])]:
            with self.assertRaises(ValueError):
                rs.batch_ticket(case,records,rs.SESSION_CA)
        with self.assertRaises(ValueError):
            rs.batch_ticket(self.case,self.records,"arbitrary")
        with patch.object(rs,"fixture_revision",return_value={}), self.assertRaises(ValueError):
            rs.batch_ticket(self.case,self.records,rs.SESSION_CA)
        with self.assertRaises(ValueError):
            rs.verify_session_parent(self.case,self.records,[])
        with self.assertRaises(ValueError):
            rs.verify_session_parent(self.case,self.records,[{"ticket":old,"state":"score_intent"}])
        for i,raw in enumerate(self.raws):
            self.raws[i]=json.dumps(dict(json.loads(raw),instance_id=self.case)).encode()+b"\n"
            self.records[i]["jsonl_sha256"]=rs.digest(self.raws[i])
        self.session_registration()
        pem=self.cert(self.root)
        wire=base64.b64decode(rs.pack(self.case,self.records,self.score,pem,self.raws,rs.SESSION_CA))
        with self.assertRaises(ValueError):
            rs.unpack(self.case,self.records,self.score,self.root,wire)
        rs.unpack(self.case,self.records,self.score,self.root,wire,rs.SESSION_CA)

    def test_second_attempt_reserves_once_and_never_overwrites_first(self):
        old=self.session_registration()
        parent={"ticket":old,"score_run":123,"state":"finished","held_minutes":4}
        main_path=self.root/"original-ledger.json"
        review_path=self.root/"review-ledger.json"
        credit_path=self.root/"preflight.json"
        rs.base.save(main_path,[dict(state="finished")])
        rs.base.save(review_path,[parent])
        rs.base.save(credit_path,{})
        for obj,attr,value in [(rs,"LEDGER",review_path),(rs,"STORE",self.root),(rs.study,"LEDGER",main_path),
                               (rs.study,"PREFLIGHT",credit_path)]:
            self.enterContext(patch.object(obj,attr,value))
        for obj,func,value in [(rs,"reviewed","a"*40),(rs,"verify_group",self.records),
                (rs,"registration",self.records),(rs.study,"pairs",[]),(rs,"verify_session_parent",parent)]:
            self.enterContext(patch.object(obj,func,return_value=value))
        post=self.enterContext(patch.object(rs,"dispatch",side_effect=RuntimeError("synthetic interrupted POST")))
        with patch.object(rs.study,"available",return_value=(0,29)):
            with self.assertRaisesRegex(RuntimeError,"Insufficient"):
                rs.drive(self.case,rs.SESSION_CA)
        self.assertEqual(rs.base.read(review_path),[parent])
        with patch.object(rs.study,"available",return_value=(0,30)), patch.object(rs,"find",return_value=None):
            with self.assertRaisesRegex(RuntimeError,"interrupted POST"):
                rs.drive(self.case,rs.SESSION_CA)
        rows=rs.base.read(review_path)
        self.assertEqual(rows[0],parent)
        self.assertEqual((rows[1]["parent_score_run"],rows[1]["environment"],rows[1]["held_minutes"]),(123,rs.SESSION_CA,26))
        with patch.object(rs.study,"available",return_value=(0,30)), patch.object(rs,"find",side_effect=RuntimeError("poll only")):
            with self.assertRaisesRegex(RuntimeError,"poll only"):
                rs.drive(self.case,rs.SESSION_CA)
        self.assertEqual(post.call_count,1)

    def test_encrypted_exact_bytes_job_and_recipient_binding(self):
        pem = self.cert(self.root)
        wire = base64.b64decode(rs.pack(self.case, self.records, self.score, pem, self.raws), validate=True)
        self.assertNotIn(b"synthetic content", wire)
        with self.assertRaises(ValueError):
            rs.unpack(self.case, self.records, self.score+1, self.root, wire)
        wrong = self.root/"wrong"
        wrong.mkdir()
        self.cert(wrong)
        with self.assertRaises(subprocess.CalledProcessError):
            rs.unpack(self.case, self.records, self.score, wrong, wire)
        with self.assertRaises(subprocess.CalledProcessError):
            rs.unpack(self.case, self.records, self.score, self.root, wire[:-1]+bytes([wire[-1]^1]))
        with self.assertRaises(ValueError):
            rs.pack(self.case, self.records, self.score, pem, self.raws[::-1])
        rs.unpack(self.case, self.records, self.score, self.root, wire)
        self.assertEqual(self.raws, [(self.root/f"{i}.jsonl").read_bytes() for i in range(2)])

    def test_registration_preserves_active_and_only_authorized_nonempty_fallback(self):
        pair = [{"instance": self.case,"state":"finished","arm":arm,"source":source}
                for arm,source in [("B","fallback"),("A","active")]]
        def source(case, row, role):
            self.assertEqual(case,self.case)
            if role=="active" and row["arm"]=="B":
                return {"patch_bytes":0},b""
            return self.records[0 if row["arm"]=="A" else 1],b""
        with patch.object(rs.study, "pairs", return_value=[[(self.case,"A"),(self.case,"B")]]), \
                patch.object(rs, "original", side_effect=source) as read:
            self.assertEqual(rs.registration(self.case,pair),self.records)
            self.assertEqual(read.call_count,3)
            with self.assertRaises(ValueError):
                rs.registration(self.case,pair[:1])
            with self.assertRaises(ValueError):
                rs.registration("outside-set",pair)

    def test_registration_reads_hash_checked_formal_archives(self):
        rows=[]
        for rec,raw in zip(self.records,self.raws):
            rid=rec["source_run"]
            folder=self.root/str(rid)
            folder.mkdir()
            row=dict(run=rid,sha=rec["source_sha"],instance=self.case,state="finished",arm=rec["arm"],source=rec["role"])
            rows.append(row)
            is_fallback=rec["role"]=="fallback"
            empty=dict(json.loads(raw),model_patch="")
            active=(json.dumps(empty).encode()+b"\n") if is_fallback else raw
            receipt=dict(arm=rec["arm"],run_id=f"{rid}-1",instance_id=self.case,source=rec["role"],
                         active_bytes=0 if is_fallback else rec["patch_bytes"],
                         active_patch_sha256=rs.digest(b"") if is_fallback else rec["patch_sha256"],
                         delivered_bytes=rec["patch_bytes"],delivered_patch_sha256=rec["patch_sha256"])
            with ZipFile(folder/"inference-evidence.zip","w") as z:
                z.writestr("delivery.json",json.dumps(receipt))
            with ZipFile(folder/"prediction.zip","w") as z:
                z.writestr("prediction.jsonl",active)
                if is_fallback:
                    z.writestr("fallback/prediction.jsonl",raw)
            archived_name="CY-999/CodingHarness" if rec["arm"]=="A" else rs.REPO
            identity=dict(run_id=rid,head_sha=rec["source_sha"],workflow=rs.study.WORKFLOW,repo=archived_name,attempt=1)
            rs.base.save(folder/"collection.json",dict(complete=True,identity=identity,
                         sha256={p.name:rs.digest(p.read_bytes()) for p in folder.glob("*.zip")}))
        with patch.object(rs.study,"STORE",self.root), patch.object(rs.study,"pairs",return_value=[[(self.case,"A"),(self.case,"B")]]):
            self.assertEqual(rs.registration(self.case,rows),self.records)
            rows[1]["source"]="active"
            with self.assertRaises(ValueError):
                rs.registration(self.case,rows)
            rows[1]["source"]="fallback"
            with ZipFile(folder/"prediction.zip","a") as z:
                z.writestr("tampered","changed")
            with self.assertRaises(ValueError):
                rs.registration(self.case,rows)

    def official(self, *, wrong=False, environment=None):
        record = self.records[0]
        rid = f"prediction-{self.score}-1"
        prefix = "A-active/"
        logs = prefix+f"logs/run_evaluation/{rid}/deepseek-flash/{self.case}/"
        with ZipFile(self.root/"evaluation.zip", "w") as file:
            file.writestr("handoff.json",json.dumps({"score":self.score,"relay":self.relay,"ciphertext_sha256":self.ciphertext_digest}))
            provenance=dict(record,instance=self.case,scorer_exit=0)
            if environment is not None: provenance["environment"]=environment
            file.writestr(prefix+"provenance.json",json.dumps(provenance))
            file.writestr(prefix+"evidence/outcome.json",json.dumps({"instance_id":self.case,"official_status":"resolved"}))
            file.writestr(prefix+f"evidence/deepseek-flash.{rid}.json",json.dumps({"total_instances":1,"submitted_ids":[self.case],"resolved_ids":[self.case]}))
            file.writestr(logs+"report.json",json.dumps({self.case:{"resolved":True,"patch_successfully_applied":True}}))
            file.writestr(logs+"patch.diff",b"wrong" if wrong else json.loads(self.raws[0])["model_patch"].encode())
            file.writestr(logs+"test_output.txt",b"synthetic test passed")

    def test_verdict_uses_original_digest_official_reports_and_received_ticket(self):
        args = self.case,self.records,self.root,{"id":self.score},self.relay
        self.official()
        self.assertEqual(rs.verified_outcomes(*args,self.ciphertext_digest),
                         {"A-active":"resolved","B-fallback":"unscored"})
        with self.assertRaises(ValueError):
            rs.verified_outcomes(*args,"1"*64)
        self.official(wrong=True)
        with self.assertRaises(ValueError):
            rs.verified_outcomes(*args,self.ciphertext_digest)

    def test_build_receipt_separates_install_from_test_output(self):
        logs=self.root/"logs/run_evaluation/synthetic/deepseek-flash"/rs.ASTROPY_REVIEW
        logs.mkdir(parents=True)
        (self.root/"evidence").mkdir()
        (self.root/"evidence/build-wheel-sha256.txt").write_text("a"*64+"  setuptools-68.0.0-py3-none-any.whl\n")
        success="+ pip install -e .\nSuccessfully installed astropy-5.dev\n+ echo start\nERROR: unrelated tests"
        failure="+ pip install -e .\n  ERROR: missing build dependency\n+ echo start\nSuccessfully installed astropy-fake"
        for log,expected in [(success,"succeeded"),(failure,"failed"),("+ pytest","not_observed")]:
            path=logs/"test_output.txt"
            path.write_text(log)
            rec=rs.build_receipt(self.root,rs.ASTROPY_REVIEW)
            self.assertEqual(rec["editable_install"],expected)
            self.assertEqual(rec["test_output_sha256"],rs.digest(path.read_bytes()))
            self.assertEqual(rec["wheel_count"],1)
        lock=(rs.ROOT/"requirements/astropy-rescore.txt").read_text()
        self.assertIn("setuptools==68.0.0 --hash=sha256:11e52c67415a381d10d6b462ced9cfb97066179f0e871399e006c4ab101fc85f",lock)

    def test_requests_fixture_applies_only_to_registered_review_case(self):
        from scripts.score_requests_environment import PROBE_OK

        host={name:"synthetic" for name in ("LD_LIBRARY_PATH","LANG","RUNNER_TEMP","HOME","RUNNER_OS",
                    "GITHUB_ACTIONS","GITHUB_SHA","GITHUB_RUN_ID","GITHUB_RUN_ATTEMPT")}
        host.update(GH_TOKEN="synthetic-host-only",EVAL_REQUESTS_TLS_REVIEW="true")
        for i,case in enumerate([rs.REQUESTS_REVIEW,self.case]):
            work=self.root/str(i)
            work.mkdir()
            (work/"relay.json").write_text("{}")
            (work/"0.jsonl").write_bytes(self.raws[0])
            def grade(command,**kwargs):
                env=kwargs["env"]
                self.assertEqual(env.get("EVAL_REQUESTS_TLS_REVIEW"),"true" if case==rs.REQUESTS_REVIEW else None)
                self.assertNotIn("GH_TOKEN",env)
                self.assertIn("scripts/evaluate.sh",command)
                Path("evidence").mkdir()
                (Path("evidence")/"requests-environment.log").write_text(PROBE_OK+"\n",encoding="ascii")
                return subprocess.CompletedProcess(command,0)
            with chdir(self.root), patch.dict(os.environ,host), patch.object(subprocess,"check_output",return_value=b""), \
                    patch.object(subprocess,"run",side_effect=grade):
                rs.run_score(case,self.records[:1],work)
            note=work/"stage/A-active/environment.json"
            if case==rs.REQUESTS_REVIEW:
                self.assertEqual(json.loads(note.read_bytes())["probe"],"passed")
            else:
                self.assertFalse(note.exists())

    def test_requests_grade_requires_sealed_passing_probe_and_matching_hash(self):
        from scripts.score_requests_environment import PROBE_OK

        self.case=rs.REQUESTS_REVIEW
        args=self.case,self.records,self.root,{"id":self.score},self.relay,self.ciphertext_digest
        for body,expected in [(None,"unscored"),(b"fixture unavailable","unscored"),
                              (PROBE_OK.encode("ascii")+b"\n","resolved")]:
            self.official()
            with ZipFile(self.root/"evaluation.zip","a") as z:
                if body is not None:
                    z.writestr("A-active/evidence/requests-environment.log",body)
                z.writestr("A-active/environment.json",json.dumps(rs.requests_receipt(body)))
            self.assertEqual(rs.verified_outcomes(*args)["A-active"],expected)
        self.official()
        with ZipFile(self.root/"evaluation.zip","a") as z:
            z.writestr("A-active/evidence/requests-environment.log",b"failed")
            z.writestr("A-active/environment.json",json.dumps(rs.requests_receipt(PROBE_OK.encode("ascii"))))
        with self.assertRaises(ValueError):
            rs.verified_outcomes(*args)

    def test_second_grade_requires_native_session_probe_and_environment_receipt(self):
        from scripts.score_requests_environment import PROBE_OK,SESSION_CA_OK

        self.session_registration()
        args=self.case,self.records,self.root,{"id":self.score},self.relay,self.ciphertext_digest
        network=PROBE_OK.encode()
        for body,expected in [(None,"unscored"),(b"native session rejected fixture certificate","unscored"),
                              (SESSION_CA_OK.encode()+b"\n","resolved")]:
            self.official(environment=rs.SESSION_CA)
            with ZipFile(self.root/"evaluation.zip","a") as z:
                z.writestr("A-active/evidence/requests-environment.log",network)
                if body is not None:
                    z.writestr("A-active/evidence/requests-session-ca.log",body)
                z.writestr("A-active/environment.json",json.dumps(rs.requests_receipt(network,body,rs.SESSION_CA)))
            self.assertEqual(rs.verified_outcomes(*args,environment=rs.SESSION_CA)["A-active"],expected)
            with self.assertRaises(ValueError):
                rs.verified_outcomes(*args)

    def test_workflow_and_per_job_minute_receipts(self):
        spec = yaml.safe_load((rs.ROOT/rs.WORKFLOW).read_text(encoding="utf-8"))
        self.assertEqual(spec["permissions"],{"actions":"read","contents":"read"})
        self.assertEqual(set(spec.get("on",spec.get(True))),{"workflow_dispatch"})
        self.assertNotIn("secrets.",str(spec))
        git = Path(shutil.which("git"))
        bash = git.resolve().parents[1]/"bin/bash.exe"
        for name, job in spec["jobs"].items():
            self.assertEqual(job["runs-on"],"ubuntu-24.04")
            self.assertIn("github.sha == inputs.expected_sha",job["if"])
            self.assertIn("github.actor == 'CY-999'",job["if"])
            for step in job["steps"]:
                if "run" in step:
                    subprocess.run([str(bash) if bash.is_file() else "bash","-n"],input=step["run"].encode(),check=True)
                if step.get("uses","").startswith("actions/upload-artifact"):
                    expected={"relay":{"ciphertext.der"},"score":{"recipient.pem","sealed-evaluation"}}
                    self.assertIn(step["with"]["path"].rsplit("/",1)[1],expected[name])
        self.assertEqual(spec["jobs"]["score"]["timeout-minutes"],"${{ fromJSON(inputs.limit) }}")
        self.assertEqual(spec["jobs"]["relay"]["timeout-minutes"],2)
        jobs = [{"name":"score","conclusion":"success","runner_id":3,
                 "started_at":"2026-12-01T00:00:00Z","completed_at":"2026-12-01T00:02:01Z"},
                {"name":"relay","conclusion":"skipped","runner_id":0}]
        other = [{"name":"score","conclusion":"skipped","runner_id":0},
                 dict(jobs[0], name="relay",completed_at="2026-12-01T00:00:06Z")]
        row={"limit":22,"score_run":self.score}
        with patch.object(rs,"github",side_effect=[{"jobs":jobs},{"jobs":other}]):
            rs.settle(row,[{"id":self.score},{"id":self.relay}],self.root)
        self.assertEqual((row["state"],row["held_minutes"],row["runner_seconds"]),("finished",4,127))
        self.assertTrue((self.root/"relay-jobs.json").is_file())


if __name__ == "__main__":
    unittest.main()
