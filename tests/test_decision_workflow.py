import hashlib
import json
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
import errno
from pathlib import Path
import tempfile
from threading import Event
import time
import unittest
from unittest.mock import patch

import yaml

from scripts import context_study, decision_study


class DecisionWorkflow(unittest.TestCase):
    def test_contending_controller_waits_for_original_intent(self):
        with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(max_workers=1) as pool:
            ledger=Path(tmp)/"ledger.json"
            busy=Event()
            sleep=time.sleep
            def wait(seconds):
                busy.set()
                sleep(seconds)
            def contender():
                with decision_study.ledger_lock(ledger,timeout=5):
                    return ledger.read_text()
            with patch.object(decision_study.time,"sleep",side_effect=wait):
                with decision_study._locked(ledger):
                    second=pool.submit(contender)
                    self.assertTrue(busy.wait(3))
                    ledger.write_text("persisted original dispatch")
                self.assertEqual(second.result(timeout=5),"persisted original dispatch")

    def test_lock_deadline_and_body_failures_do_not_repeat_dispatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger=Path(tmp)/"ledger.json"
            with decision_study._locked(ledger), self.assertRaisesRegex(TimeoutError,"ledger busy"):
                with decision_study.ledger_lock(ledger,timeout=0):
                    self.fail("Acquired a busy lock")
            with patch.object(decision_study,"_locked",wraps=decision_study._locked) as acquire:
                with self.assertRaises(PermissionError):
                    with decision_study.ledger_lock(ledger):
                        raise PermissionError(errno.EACCES,"protected I/O failure")
                self.assertEqual(acquire.call_count,1)
            with patch.object(decision_study,"_locked",side_effect=PermissionError(errno.EACCES,"open",str(ledger))) as acquire:
                with self.assertRaises(PermissionError):
                    with decision_study.ledger_lock(ledger):
                        self.fail("Opened an inaccessible ledger")
                self.assertEqual(acquire.call_count,1)

    def test_manual_single_job_artifact_and_credential_boundaries(self):
        workflow = yaml.safe_load((decision_study.ROOT / decision_study.AGENT).read_bytes())
        self.assertEqual(set(workflow.get(True, workflow.get("on"))), {"workflow_dispatch","workflow_call"})
        decision_study.check_workflow(workflow,{"policy":"full"})
        self.assertEqual(workflow["permissions"], {"contents":"read"})
        self.assertEqual(set(workflow["jobs"]), {"study"})
        job = workflow["jobs"]["study"]
        self.assertEqual(job["timeout-minutes"], decision_study.limits({"policy":"full"})["study"])
        steps = job["steps"]
        secret_steps = [s["name"] for s in steps if "secrets." in json.dumps(s)]
        self.assertEqual(secret_steps, ["Run context agent"])
        fixture_index = next(i for i,s in enumerate(steps) if "DockerRecoveryIntegration" in s.get("run",""))
        self.assertLess(fixture_index,next(i for i,s in enumerate(steps) if s.get("name")=="Run context agent"))
        fixture = steps[fixture_index]
        for value in ("scikit-learn__scikit-learn-14087","execution-recovery","discovery"):
            self.assertIn(value, fixture["if"])
        self.assertIn('GHA_RECOVERY_TEST_IMAGE="$TASK_IMAGE"',fixture["run"])
        self.assertIn("INFER_END",fixture["run"])
        uploads = [s["with"] for s in steps if s.get("uses","").startswith("actions/upload-artifact@")]
        self.assertEqual({s["name"] for s in uploads}, {"inference-evidence","prediction","evaluation"})
        self.assertTrue(all(s["path"].startswith("${{ runner.temp }}/sealed-") for s in uploads))
        checkout = [s["with"] for s in steps if s.get("uses","").startswith("actions/checkout@")]
        self.assertEqual([s["path"] for s in checkout], ["inference","evaluation"])
        self.assertTrue(all(not s["persist-credentials"] for s in checkout))
        score = next(s for s in steps if s.get("id")=="score")
        self.assertIn("env -i",score["run"])
        self.assertEqual(score["working-directory"], "evaluation")
        self.assertIn("sha256sum --check prediction.sha256",score["run"])
        self.assertNotIn("DEEPSEEK",score["run"])

    def test_both_entry_points_are_restricted_to_registered_original_protocols(self):
        path = decision_study.ROOT/decision_study.AGENT
        workflow = yaml.safe_load(path.read_bytes())
        job = workflow["jobs"]["study"]
        step = next(s for s in job["steps"] if s.get("name")=="Prepare registered instance")
        self.assertEqual(step["env"]["CALLER_WORKFLOW"],"${{ github.workflow_ref }}")
        for source, module in [(decision_study.AGENT,"decision_study"),
                               (decision_study.adaptive.WORKFLOW,"adaptive_study")]:
            ref = f"CY-999/CodingHarness/{source}@refs/heads/main"
            self.assertIn(ref,job["if"])
            self.assertIn(ref+") protocol=scripts."+module+" ;;",step["run"])
        self.assertIn("*) exit 1 ;;",step["run"])
        definitions = workflow.get(True,workflow.get("on"))
        for key, value in [("secrets",{"ADDITIONAL":{"required":True}}),("inputs",{})]:
            bad = deepcopy(workflow)
            bad.get(True,bad.get("on"))["workflow_call"][key] = value
            with self.assertRaises(ValueError):
                decision_study.check_workflow(bad,{"policy":"full"})
        definitions["pull_request"] = {}
        with self.assertRaises(ValueError):
            decision_study.check_workflow(workflow,{"policy":"full"})

    def test_only_registered_three_field_prediction_crosses_handoff(self):
        case = "django__django-16379"
        pred = {"instance_id":case,"model_name_or_path":"deepseek-flash","model_patch":"a\n±\tb\n"}
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            src = directory/"prediction.jsonl"
            dest = directory/"score-input"
            raw = (json.dumps(pred,ensure_ascii=False)+"\n").encode()
            src.write_bytes(raw)
            decision_study.handoff(case,src,dest)
            self.assertEqual((dest/src.name).read_bytes(),raw)
            self.assertEqual((dest/"prediction.sha256").read_text().split()[0], hashlib.sha256(raw).hexdigest())
            for unsafe in (dict(pred,context="hidden"),dict(pred,instance_id="wrong"),dict(pred,model_patch=None)):
                src.write_text(json.dumps(unsafe),encoding="utf8")
                with self.assertRaises(ValueError):
                    decision_study.handoff(case,src,directory/"rejected")
            self.assertFalse((directory/"rejected").exists())

    def test_single_runner_is_metered_once_and_skipped_model_reserves_no_fee(self):
        row = {"wave":"discovery","instance":"django__django-16379","policy":"decision-recovery"}
        start, end = "2026-12-02T10:00:00Z","2026-12-02T10:02:01Z"
        run = {"id":1,"head_sha":"abc","conclusion":"failure","created_at":start,"updated_at":end}
        job = {"name":"study","runner_id":1,"conclusion":"failure","started_at":start,"completed_at":end,
               "steps":[{"name":"Run context agent","conclusion":"skipped"}]}
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder/"github-run.json").write_text(json.dumps(run))
            (folder/"github-jobs.json").write_text(json.dumps({"jobs":[job]}))
            result = context_study.analyze(folder,row,job_limits=decision_study.limits(row),model_job="study")
            self.assertEqual((result["runner_seconds"],result["rounded_job_minutes"]), (121,3))
            self.assertFalse(result["uncertain"])
            self.assertEqual((result["model_calls"],result["estimated_cny"]), (0,"0"))
