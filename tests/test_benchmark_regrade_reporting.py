"""Independent reporting audit for a matched pair of synthetic review predictions."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from scripts import benchmark_report as report, benchmark_rescore as rescore


class RegradeReporting(unittest.TestCase):
    case_id = rescore.ASTROPY_REVIEW

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        source_store = root / "originals"
        self.enterContext(patch.object(rescore.study, "STORE", source_store))
        self.score, self.relay = 4501, 4502
        self.folder = root / str(self.score)
        self.folder.mkdir()
        self.ledger = root / "ledger.json"
        self.records = []
        self.case = {"instance": self.case_id, "runs": {},
                     "outcomes": {"A":"unresolved","A+":"unresolved","B":"empty_patch","C":"unscored"}}
        amount_hash = "c"*64
        for arm, role, rid in [("A","active",301), ("B","fallback",302)]:
            patch_bytes = ("synthetic "+arm).encode()
            digest = rescore.digest(patch_bytes)
            raw = json.dumps({"instance_id": self.case_id,"model_name_or_path": "deepseek-flash",
                              "model_patch":patch_bytes.decode()}).encode()
            record = dict(arm=arm,role=role,source_sha="a"*40,source_run=rid,
                          patch_bytes=len(patch_bytes),patch_sha256=digest,jsonl_sha256=rescore.digest(raw))
            self.records.append(record)
            self.case["runs"][arm] = dict(arm=arm,run=rid,sha=record["source_sha"],
                delivery=dict(source=role,active_patch_sha256=digest if role=="active" else rescore.digest(b""),
                              delivered_patch_sha256=digest,active_bytes=len(patch_bytes) if role=="active" else 0,
                              delivered_bytes=len(patch_bytes)))
            folder = source_store / str(rid)
            folder.mkdir(parents=True)
            with ZipFile(folder / "prediction.zip","w") as z:
                if role == "fallback":
                    z.writestr("prediction.jsonl",json.dumps(dict(json.loads(raw),model_patch="")))
                z.writestr(("fallback/" if role == "fallback" else "")+"prediction.jsonl",raw)
            with ZipFile(folder / "inference-evidence.zip","w") as z:
                z.writestr("delivery.json",json.dumps(dict(self.case["runs"][arm]["delivery"],
                           arm=arm,instance_id=self.case_id,run_id=f"{rid}-1")))
            rescore.base.save(folder / "collection.json",dict(complete=True,
                identity=dict(repo=rescore.REPO,run_id=rid,workflow=rescore.study.WORKFLOW,head_sha="a"*40,attempt=1),
                sha256={p.name:rescore.digest(p.read_bytes()) for p in folder.glob("*.zip")}))

        zipfile = self.folder/"evaluation.zip"
        with ZipFile(zipfile,"w") as z:
            z.writestr("handoff.json",json.dumps(dict(score=self.score,relay=self.relay,ciphertext_sha256=amount_hash)))
            for record in self.records:
                prefix=record["arm"]+"-"+record["role"]+"/"
                run_id=f"prediction-{self.score}-1"
                log=prefix+f"logs/run_evaluation/{run_id}/deepseek-flash/{self.case_id}/"
                z.writestr(prefix+"provenance.json",json.dumps(dict(record,instance=self.case_id,scorer_exit=0)))
                z.writestr(prefix+"evidence/outcome.json",json.dumps(dict(instance_id=self.case_id,official_status="resolved")))
                z.writestr(prefix+f"evidence/deepseek-flash.{run_id}.json",json.dumps(dict(
                    submitted_ids=[self.case_id],resolved_ids=[self.case_id],total_instances=1)))
                tests={k:{"success":["synthetic"],"failure":[]} for k in ("FAIL_TO_PASS","PASS_TO_PASS")}
                z.writestr(log+"report.json",json.dumps({self.case_id:dict(resolved=True,patch_successfully_applied=True,
                                                                            tests_status=tests)}))
                z.writestr(log+"patch.diff",("synthetic "+record["arm"]).encode())
                output=b"+ pip install -e .\nSuccessfully installed astropy-synthetic\n+ pytest\nsynthetic test receipt\n"
                z.writestr(log+"test_output.txt",output)
                wheel = "setuptools-68.0.0-py3-none-any.whl"
                wheel_hash = rescore.digest(b"synthetic wheel")
                z.writestr(prefix+"evidence/build-wheel-sha256.txt",f"{wheel_hash}  {wheel}\n")
                z.writestr(prefix+"build.json",json.dumps(dict(wheel_count=1,setuptools={wheel:wheel_hash},
                           editable_install="succeeded",test_output_sha256=rescore.digest(output),install_log_lines=[1,2])))
        sealed = self.folder/"sealed-evaluation.zip"
        sealed.write_bytes(b"synthetic wire receipt")
        ticket=rescore.batch_ticket(self.case_id,self.records)
        self.row = dict(state="finished",created=100,instance=self.case_id,ticket=ticket,sha="b"*40,score_run=self.score,
            relay_run=self.relay,sources=self.records,limit=22,rounded_job_minutes=4,held_minutes=4,runner_seconds=127,
            held_cny="0",conclusion="success",outcomes={"A-active":"resolved","B-fallback":"resolved"},
            evidence_sha256=rescore.digest(zipfile.read_bytes()),wire_sha256=rescore.digest(sealed.read_bytes()),
            ciphertext_sha256=amount_hash)
        for role,rid,other,end in [("score",self.score,"relay","00:02:01"),("relay",self.relay,"score","00:00:06")]:
            run = dict(id=rid,path=rescore.WORKFLOW,head_sha=self.row["sha"],run_attempt=1,head_branch="main",
                       status="completed",conclusion="success",event="workflow_dispatch",
                       display_title=f"rescore/{role}/{ticket}/{0 if role=='score' else self.score}",
                       actor={"login":rescore.OWNER},triggering_actor={"login":rescore.OWNER},
                       repository=dict(id=rescore.REPO_ID,private=False),head_repository=dict(id=rescore.REPO_ID,private=False))
            rescore.base.save(self.folder/(role+"-run.json"),run)
            jobs=[dict(name=role,id=rid+1000,run_id=rid,run_attempt=1,head_sha=self.row["sha"],status="completed",conclusion="success",runner_id=3,
                       started_at="2026-12-01T00:00:00Z",completed_at="2026-12-01T"+end+"Z"),
                  dict(name=other,id=rid+2000,run_id=rid,run_attempt=1,head_sha=self.row["sha"],status="completed",conclusion="skipped",runner_id=0)]
            rescore.base.save(self.folder/(role+"-jobs.json"),jobs)
        self.pending=dict(state="score_intent",created=200,instance="synthetic__study-2",ticket="another-ticket",
                          held_minutes=18,held_cny="0")
        for field,value in [("STORE",root),("LEDGER",self.ledger)]:
            self.enterContext(patch.object(rescore,field,value))
        self.enterContext(patch.object(rescore,"verify_group",return_value=self.records))

    def collect(self):
        rescore.base.save(self.ledger,[self.row,self.pending])
        return report.collect_rescores([self.case])

    def test_valid_original_and_nonempty_fallback_follow_separate_outcome_rules(self):
        rows,spent,held=self.collect()
        self.assertEqual((len(rows),spent,held),(1,4,22))
        self.assertEqual(self.case["original_outcomes"],{"A":"unresolved","A+":"unresolved","B":"empty_patch","C":"unscored"})
        self.assertEqual(self.case["outcomes"],{"A":"unresolved","A+":"unresolved","B":"empty_patch","C":"resolved"})
        self.assertEqual(self.case["rescore_attempts"][0]["outcomes"],{"A":"resolved","A+":"resolved","B":"empty_patch","C":"resolved"})
        self.assertEqual(self.case["primary_rescore_runs"], {"C":self.score})

    def test_registration_must_match_audited_original_delivery(self):
        self.case["runs"]["B"]["delivery"]["delivered_patch_sha256"]="d"*64
        with self.assertRaisesRegex(ValueError,"Regrade prediction does not match verified original delivery"):
            self.collect()

    def test_changed_rounded_minutes_cannot_override_job_timestamps(self):
        self.row.update(rounded_job_minutes=1,held_minutes=1)
        with self.assertRaisesRegex(ValueError,"Regrade usage disagrees with GitHub job receipts"):
            self.collect()

    def test_relay_is_charged_when_regrade_could_not_produce_evidence(self):
        self.row.pop("evidence_sha256")
        self.row.pop("wire_sha256")
        self.row.update(outcomes={"A-active":"unscored","B-fallback":"unscored"},conclusion="failure")
        stored=report.read(self.folder/"score-run.json")
        rescore.base.save(self.folder/"score-run.json",dict(stored,conclusion="failure"))
        rows,spent,held=self.collect()
        self.assertEqual((rows[0]["conclusion"],spent,held),("failure",4,22))
        self.assertEqual(self.case["outcomes"],self.case["original_outcomes"])


if __name__=="__main__":
    unittest.main()
