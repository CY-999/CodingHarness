import hashlib
import json
from pathlib import Path
import unittest

from scripts import freeze_formal_tasks as freeze, study_tasks


class FormalTasks(unittest.TestCase):
    def test_sealed_population_and_separate_interfaces(self):
        root = study_tasks.ROOT / "experiments"
        registration = json.loads((root / "formal-tasks.json").read_bytes())
        cases = [row["instance_id"] for row in registration["tasks"]]
        self.assertEqual(60, len(set(cases)))
        self.assertEqual(hashlib.sha256("\n".join(sorted(cases)).encode()).hexdigest(), freeze.HOLDOUT_DIGEST)
        self.assertEqual(cases, sorted(cases, key=lambda case: freeze.rank("holdout", case)))
        for old in ("tasks.json", "context-tasks.json", "adaptive-tasks.json", "decision-tasks.json"):
            self.assertTrue(set(cases).isdisjoint(t["instance_id"] for t in json.loads((root/old).read_bytes())["tasks"]))
        for row in registration["tasks"]:
            case = row["instance_id"]
            with self.subTest(case=case):
                self.assertFalse(set(row) & {"patch","test_patch","eval_script","FAIL_TO_PASS","PASS_TO_PASS"})
                if case in freeze.RESTRICTED:
                    self.assertEqual(row["status"], "restricted")
                    self.assertNotIn("problem_statement",row)
                    with self.assertRaises(ValueError):
                        study_tasks.lookup(case, formal=True)
                    continue
                task = study_tasks.lookup(case, formal=True)
                self.assertEqual(task["image_digest"],row["image_digest"])
                self.assertNotIn("wheel_lock", task)
                self.assertNotIn("build_system", task)
                lock = study_tasks.lookup(case, formal=True, evaluation_metadata=True)["wheel_lock"]
                if lock:
                    self.assertIn(lock, study_tasks.FORMAL_BUILD_LOCKS)
                    self.assertTrue((study_tasks.ROOT / lock).is_file())
                with self.assertRaises(ValueError):
                    study_tasks.lookup(case, study=True)
