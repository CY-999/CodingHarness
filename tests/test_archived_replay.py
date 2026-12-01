"""Replay the private archived baseline when available in a research checkout."""
from pathlib import Path
import unittest

from harness.replay import ProxyTokenizer, metrics, replay


ARCHIVES = Path(__file__).resolve().parents[1] / "artifacts"
RUNS = ("46602051354", "46605564773", "46606638306", "46607472674", "46608332221")


class ArchivedReplay(unittest.TestCase):
    @unittest.skipUnless(all((ARCHIVES / run / "inference-evidence/trajectory.json").is_file()
                             for run in RUNS), "Private baseline archive unavailable")
    def test_frozen_request_pairs_and_unsent_boundary(self):
        tokenizer = ProxyTokenizer()
        runs = [replay(ARCHIVES / run, tokenizer=tokenizer) for run in RUNS]
        rows = [row for run in runs for row in run["steps"]]
        self.assertEqual(len(rows), 100)
        self.assertEqual(sum(run["events"]["action"] for run in runs), 123)
        self.assertEqual(sum(run["events"]["observation"] for run in runs), 119)
        self.assertEqual(metrics(rows, "guard")["mae"], 4397.76)
        self.assertEqual(metrics(rows, "original_upper")["mae"], 33736.97)
        blocked = runs[1]["blocked_request"]
        self.assertIsNone(blocked["recorded_actual"])
        self.assertEqual(blocked["guard"] + blocked["output_reserve"], 39651)
