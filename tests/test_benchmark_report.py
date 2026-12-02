import unittest

from scripts.benchmark_report import effect, paired_efficiency


class BenchmarkReportTests(unittest.TestCase):
    def test_unavailable_and_empty_are_distinct_in_paired_analysis(self):
        pairs=[("resolved","empty_patch"),("unresolved","resolved"),("restricted","restricted"),("unscored","resolved")]
        result=effect(pairs)
        self.assertEqual((result["paired"],result["gains"],result["losses"]),(2,1,1))
        self.assertEqual(result["exact_mcnemar_p"],1.)
        self.assertEqual(result["all_registered_effect_bounds_pp"],[-50.,25.])
        self.assertIsNone(effect([("not_run","not_run")])["exact_mcnemar_p"])

    def test_exact_p_and_leave_one_out(self):
        result=effect([("resolved","unresolved")]*6)
        self.assertEqual(result["exact_mcnemar_p"],.03125)
        self.assertEqual(result["paired_bootstrap_95_pp"],[100.,100.])
        data=[{"runs":{"A":{"estimated_cny":"0.20"},"B":{"estimated_cny":"0.10"}}},
              {"runs":{"A":{"estimated_cny":"0.02"},"B":{"estimated_cny":"0.06"}}},
              {"runs":{"A":{"estimated_cny":"0.30"}}}]
        cost=paired_efficiency(data)["estimated_cny"]
        self.assertEqual(cost,dict(n=2,sum="-0.06",median="-0.03",leave_one_out=["-0.10","0.04"]))
