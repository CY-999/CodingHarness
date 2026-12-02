from pathlib import Path
import unittest

import yaml

from scripts import repository
from scripts.benchmark_rescore import PLAN, base, fixture_revision


ROOT = Path(__file__).resolve().parents[1]


class RepositoryIdentityTests(unittest.TestCase):
    def test_archive_rename_retains_remaining_strict_identity_fields(self):
        receipt = dict(repo=repository.REPO, run_id=53, head_sha="a"*40, workflow="registered.yml", attempt=1)
        for name in ("CY-999/CodingHarness", "CY-999/PatchLedger"):
            source = dict(receipt, repo=name)
            self.assertTrue(repository.archive_identity_matches(source, receipt))
            self.assertFalse(repository.archive_identity_matches(dict(source, head_sha="b"*40), receipt))
            self.assertFalse(repository.archive_identity_matches(dict(source, attempt=2), receipt))
            self.assertTrue(repository.original_repository(dict(full_name=name, id=repository.REPO_ID)))
            self.assertFalse(repository.original_repository(dict(full_name=name, id=123)))
        self.assertFalse(repository.original_repository(dict(full_name="other/PatchLedger",id=repository.REPO_ID)))
        self.assertFalse(repository.archive_identity_matches(dict(receipt, repo="other/PatchLedger"),receipt))
        self.assertEqual(repository.run_url(123),"https://github.com/CY-999/PatchLedger/actions/runs/123")

    def test_public_entry_points_and_legacy_raw_artifact_gates(self):
        workflows=ROOT/".github/workflows"
        for name in ("adaptive-study","decision-study","terminal-candidates","benchmark-credit","benchmark-rescore","benchmark","gold"):
            jobs=yaml.safe_load((workflows/(name+".yml")).read_bytes())["jobs"]
            for job in jobs.values():
                guard=job["if"]
                self.assertIn(f"github.repository == '{repository.REPO}'",guard)
                self.assertIn(f"github.repository_id == '{repository.REPO_ID}'",guard)
                self.assertNotIn("CY-999/CodingHarness",guard)
        for name in ("baseline","context-rescore","context-candidate","context-study","runtime-check"):
            jobs=yaml.safe_load((workflows/(name+".yml")).read_bytes())["jobs"]
            for job in jobs.values():
                if not job.get("needs") or "always()" in job.get("if",""):
                    self.assertIn("github.event.repository.private",job["if"])
                    self.assertIn(f"github.repository_id == '{repository.REPO_ID}'",job["if"])
        gold=yaml.safe_load((workflows/"gold.yml").read_bytes())["jobs"]["gold"]
        commands="\n".join(step.get("run","") for step in gold["steps"])
        self.assertIn("bash scripts/evaluate.sh --gold",commands)
        self.assertIn("scripts.study_archive seal evaluation",commands)
        uploads=[s["with"]["path"] for s in gold["steps"] if s.get("uses","").startswith("actions/upload-artifact")]
        self.assertEqual(uploads,["${{ runner.temp }}/sealed-gold"])
        self.assertEqual(fixture_revision(),base.read(PLAN)["scoring_correction"]["fixture_sha256"])


if __name__=="__main__":
    unittest.main()
