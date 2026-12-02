from datetime import datetime
from decimal import Decimal
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

import yaml
from scripts import benchmark_study as study
from scripts.deepseek_model import BEIJING


class BenchmarkStudyTests(unittest.TestCase):
    def test_pair_reservation_counts_preflight_and_cannot_split_pair(self):
        credit={"provider_available":True,"github_public_standard_free":True,
                "available_cny":"20","runner_minutes":1}
        pair=[("project__project-1","B"),("project__project-1","A")]
        rows=[]
        self.assertTrue(study.reserve_pair(rows,pair,"frozen",credit))
        self.assertEqual(study.available(rows,credit),(Decimal("13.02"),745))
        with self.assertRaises(ValueError):
            study.reserve_pair(rows,pair,"frozen",credit)
        self.assertFalse(study.reserve_pair([],pair,"frozen",dict(credit,available_cny="1.97")))
        self.assertFalse(study.reserve_pair([],pair,"frozen",dict(credit,runner_minutes=747)))

    def test_uniform_grader_repair_cannot_change_inference(self):
        rec={"provider_available":True,"github_public_standard_free":True,"available_cny":"15","runner_minutes":1}
        rows=[]
        self.assertTrue(study.reserve_pair(rows,[("i","A"),("i","B")],"old",rec,"model"))
        self.assertTrue(study.reserve_pair(rows,[("j","B"),("j","A")],"repair",rec,"model"))
        with self.assertRaises(RuntimeError):
            study.reserve_pair(rows,[("k","A"),("k","B")],"other",rec,"another_model")

    def test_official_rejected_patch_is_not_a_pass_and_missing_proof_is_unscored(self):
        with TemporaryDirectory() as tmp:
            folder=Path(tmp)
            row={"instance":"i","run":9}
            with ZipFile(folder/"prediction.zip","w") as archive:
                archive.writestr("prediction.jsonl",json.dumps({"model_patch":"body"}))
            with ZipFile(folder/"evaluation.zip","w") as archive:
                archive.writestr("evidence/outcome.json",json.dumps({"instance_id":"i","official_status":"unresolved"}))
                archive.writestr("evidence/deepseek-flash.prediction-9-1.json",json.dumps({
                    "total_instances":1,"submitted_ids":["i"],"unresolved_ids":["i"]}))
            self.assertEqual(study.recorded_grade(folder,row)[0],"unscored")
            root="logs/run_evaluation/prediction-9-1/deepseek-flash/i/"
            with ZipFile(folder/"evaluation.zip","a") as archive:
                archive.writestr(root+"patch.diff",b"body")
                archive.writestr(root+"report.json",json.dumps({"i":{"resolved":False,"patch_successfully_applied":False}}))
            self.assertEqual(study.recorded_grade(folder,row),("unresolved",None))

    def test_completed_prediction_bytes_and_optional_fallback(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            for path in ("prediction","fallback-prediction","inference-evidence"):
                (root/path).mkdir()
            instance="example__example-1"
            row={"instance_id":instance,"model_name_or_path":"deepseek-flash","model_patch":""}
            active=root/"prediction/prediction.jsonl"
            extra=root/"fallback-prediction/prediction.jsonl"
            active.write_bytes(json.dumps(row).encode()+b"\n")
            extra.write_bytes(json.dumps(dict(row,model_patch="candidate")).encode()+b"\n")
            rec={"instance_id":instance,"arm":"B","run_id":"10-1","source":"fallback",
                 "active_bytes":0,"active_patch_sha256":study.sha(b""),
                 "delivered_bytes":9,"delivered_patch_sha256":study.sha(b"candidate")}
            receipt=root/"inference-evidence/delivery.json"
            receipt.write_text(json.dumps(dict(rec,source="active")))
            with self.assertRaises(ValueError):
                study.stage_predictions(instance,"B",root/"rejected",root=root,run_id="10-1")
            receipt.write_text(json.dumps(rec))
            dst=root/"handoff"
            study.stage_predictions(instance,"B",dst,root=root,run_id="10-1")
            self.assertEqual((dst/"active/prediction.jsonl").read_bytes(),active.read_bytes())
            self.assertEqual((dst/"fallback/prediction.jsonl").read_bytes(),extra.read_bytes())
            self.assertEqual((root/"prediction/fallback/prediction.jsonl").read_bytes(),extra.read_bytes())

    def test_owner_only_and_secret_scope(self):
        spec=yaml.safe_load((study.ROOT/study.WORKFLOW).read_bytes())
        self.assertEqual(set(spec.get(True,spec.get("on",{}))),{"workflow_dispatch"})
        self.assertEqual(spec["permissions"],{"contents":"read"})
        job=spec["jobs"]["study"]
        self.assertEqual((job["runs-on"],job["timeout-minutes"]),("ubuntu-24.04",study.LIMIT))
        for requirement in ("github.repository_id == '1478942632'", "github.actor == 'CY-999'",
                            "github.run_attempt == 1","!github.event.repository.private","github.sha == inputs.expected_sha"):
            self.assertIn(requirement,job["if"])
        carrying=[s["name"] for s in job["steps"] if "secrets." in str(s)]
        self.assertEqual(carrying,["Run context agent"])
        score=next(s for s in job["steps"] if s.get("id")=="grade")
        self.assertIn("env -i ", score["run"])

    def test_tariff_boundaries(self):
        t=datetime(2026,12,2,13,53,tzinfo=BEIJING).timestamp()
        self.assertFalse(study.safe_window(t,t+480))
        self.assertTrue(study.safe_window(t,t+240))
