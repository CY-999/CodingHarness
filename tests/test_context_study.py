from decimal import Decimal
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from scripts import context_study as study


def finished(**kw):
    return dict({"instance":"one", "policy":"full", "wave":"runtime", "ticket":"prior",
                 "state":"finished", "held_cny":"1", "held_minutes":20}, **kw)


class Scheduling(unittest.TestCase):
    def test_pending_runs_and_double_reservations(self):
        rows = []
        row = study.reserve(rows,"a","full","runtime","sha")
        self.assertEqual(study.available(rows),(Decimal("7.01"),279))
        with self.assertRaises(RuntimeError):
            study.reserve(rows,"b","full","runtime","sha")
        row["state"] = "finished"
        with self.assertRaises(ValueError):
            study.reserve(rows,"a","full","runtime","sha")
        row["uncertain"] = True
        with self.assertRaises(RuntimeError):
            study.reserve(rows,"a","mask","paired","sha")

    def test_pair_requires_space_for_both_arms(self):
        for prior in (finished(held_cny="6.03"), finished(held_minutes=259)):
            with self.subTest(prior=prior), self.assertRaises(RuntimeError):
                study.reserve([prior],"a","mask","paired","sha")
        study.reserve([finished(held_cny="6.02",held_minutes=258)],"a","mask","paired","sha")

    def test_candidate_zero_cost_separate_time_and_patch_equality(self):
        rows = [finished(held_cny="8",held_minutes=288)]
        row = study.reserve(rows,"issue","runtime-candidate","candidate","abc")
        self.assertEqual(study.available(rows),(Decimal(0),0))
        patch_bytes = b"fixture"
        row.update(source_run=3, source_candidate_sha256=hashlib.sha256(patch_bytes).hexdigest())
        self.assertEqual(study.run_identity(row),(study.CANDIDATE_WORKFLOW,"candidate/3"))
        with TemporaryDirectory() as temp:
            path = Path(temp)
            for kind, value in (
                    ("run",dict(id=4,head_sha="abc",conclusion="success",created_at="2026-12-01T10:00:00Z",
                                updated_at="2026-12-01T10:01:00Z")),
                    ("jobs",{"jobs":[dict(name="export",runner_id=123,conclusion="success",started_at="2026-12-01T10:00:00Z",
                                         completed_at="2026-12-01T10:00:03Z"),
                                      dict(name="evaluation",runner_id=234,conclusion="success",started_at="2026-12-01T10:00:04Z",
                                         completed_at="2026-12-01T10:00:59Z")]})):
                study.save(path/f"github-{kind}.json",value)
            with ZipFile(path/"candidate-prediction.zip","w") as z:
                z.writestr("prediction.jsonl",json.dumps(dict(instance_id="issue",model_name_or_path="runtime-candidate",
                                                               model_patch=patch_bytes.decode())))
            for graded in (patch_bytes,b"changed"):
                with ZipFile(path/"evaluation.zip","w") as z:
                    z.writestr("evidence/outcome.json",json.dumps({"instance_id":"issue","official_status":"unresolved"}))
                    z.writestr("logs/run_evaluation/prediction-4-1/runtime-candidate/issue/patch.diff",graded)
                if graded == patch_bytes:
                    metrics = study.analyze(path,row)
                    self.assertTrue(metrics["applied_candidate_verified"])
                    self.assertEqual(metrics["model_calls"],0)
                    self.assertEqual(metrics["held_cny"],"0")
                    self.assertEqual(metrics["rounded_job_minutes"],2)
                else:
                    with self.assertRaisesRegex(ValueError,"different patch bytes"):
                        study.analyze(path,row)

    def test_recover_existing_intent_without_second_dispatch(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            row = study.reserve([],"item","full","runtime","sha")
            study.save(folder/"ledger.json",[row])
            def done(r):
                r.update(state="finished",status="unresolved",estimated_cny="0",uncertain=False)
                return True
            with patch.object(study,"STORE",folder), patch.object(study,"LEDGER",folder/"ledger.json"), \
                 patch.object(study,"tasks",return_value=[("item","full")]), \
                 patch.object(study,"review",return_value="sha"), patch.object(study,"find_run",return_value=12), \
                 patch.object(study,"finish",side_effect=done), patch("subprocess.run") as dispatch:
                study.drive("runtime")
            dispatch.assert_not_called()
            self.assertEqual(study.read(folder/"ledger.json")[0]["run"],12)

    def test_missing_charge_evidence_not_released(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            jobs = [{"name":"inference","runner_id":123,"conclusion":"failure",
                     "started_at":"2026-12-01T10:00:00Z","completed_at":"2026-12-01T10:01:01Z",
                     "steps":[{"name":"Run context agent","conclusion":"failure"}]}]
            study.save(folder/"github-jobs.json",{"jobs":jobs})
            study.save(folder/"github-run.json",{"id":1,"head_sha":"a","conclusion":"failure",
                       "created_at":jobs[0]["started_at"],"updated_at":jobs[0]["completed_at"]})
            row = study.analyze(folder,{"instance":"fixture"})
            self.assertTrue(row["uncertain"])
            self.assertEqual((row["held_cny"],row["rounded_job_minutes"]),("0.99",2))
            jobs[0]["steps"][0]["conclusion"]="skipped"
            study.save(folder/"github-jobs.json",{"jobs":jobs})
            row = study.analyze(folder,{"instance":"fixture"})
            self.assertFalse(row["uncertain"])
            self.assertEqual(row["held_cny"],"0")
            with ZipFile(folder/"inference-evidence.zip","w") as archive:
                archive.writestr("model_calls.jsonl",json.dumps({"call":1,"event":"reserved"}))
            self.assertTrue(study.analyze(folder,{"instance":"fixture"})["uncertain"])

    def test_rescore_verifies_original_arm_selection_and_preserves_pair_capacity(self):
        rows = [finished(held_cny="8",held_minutes=282)]
        row = study.reserve(rows,study.REQUESTS_CASE,"full-regrade","requests-regrade","a")
        self.assertEqual((row["held_minutes"],row["held_cny"]),(9,"0"))
        with self.assertRaises(RuntimeError):
            study.reserve([finished(held_cny="8",held_minutes=283)],study.REQUESTS_CASE,
                          "mask-regrade","requests-regrade","a")
        patch_bytes = b"original patch\n"
        with TemporaryDirectory() as temp:
            root = Path(temp)
            original = root/"12"
            original.mkdir()
            archive = original/"prediction.zip"
            with ZipFile(archive,"w") as z:
                z.writestr("prediction.jsonl",json.dumps(dict(instance_id=study.REQUESTS_CASE,
                           model_name_or_path="deepseek-flash",model_patch=patch_bytes.decode())))
            source = finished(instance=study.REQUESTS_CASE,policy="full",wave="paired",sha="source",run=12)
            study.save(original/"collection.json",dict(complete=True,identity=dict(repo=study.REPO,run_id=12,workflow=study.WORKFLOW,
                       head_sha="source",attempt=1),sha256={archive.name:hashlib.sha256(archive.read_bytes()).hexdigest()}))
            row.update(study.rescore_source(row,source,root))
            with self.assertRaises(ValueError):
                study.rescore_source(row,dict(source,policy="mask"),root)
            self.assertEqual(study.run_identity(row),(study.RESCORE_WORKFLOW,"rescore/12"))
            destination = root/"14"
            destination.mkdir()
            for run_id, graded, valid in [(12,patch_bytes,True),(11,patch_bytes,False),(12,b"changed",False)]:
                with ZipFile(destination/"job-logs.zip","w") as z:
                    z.writestr("evaluation/3_Run actions_download-artifact@"+"a"*40+".txt",
                               f"timeZ   name: prediction\ntimeZ   run-id: {run_id}\n")
                with ZipFile(destination/"evaluation.zip","w") as z:
                    z.writestr(f"logs/run_evaluation/prediction-14-1/deepseek-flash/{study.REQUESTS_CASE}/patch.diff",graded)
                result = {"run":14,"status":"unresolved"}
                if valid:
                    study.verify_rescore(destination,row,result)
                    self.assertTrue(result["applied_prediction_verified"])
                else:
                    with self.assertRaises(ValueError):
                        study.verify_rescore(destination,row,result)
