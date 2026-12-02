import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile
import json

from scripts.benchmark_report import effect, paired_efficiency, rescore_environment, use_rescore
from scripts import benchmark_rescore as rs
from scripts.score_requests_environment import PROBE_OK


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

    def test_latest_eligible_grade_keeps_every_original_and_can_lower_the_result(self):
        case={"original_outcomes":{"A":"infra_failure","B":"resolved"},"outcomes":{"A":"infra_failure","B":"resolved"}}
        use_rescore(case,"A","resolved",False,1)
        self.assertEqual(case["outcomes"]["A"],"infra_failure")
        use_rescore(case,"A","resolved",True,2)
        use_rescore(case,"A","unscored",True,3)
        use_rescore(case,"A","unresolved",True,4)
        use_rescore(case,"B","unresolved",True,4)
        self.assertEqual(case["outcomes"],{"A":"unresolved","B":"resolved"})
        self.assertEqual(case["original_outcomes"],{"A":"infra_failure","B":"resolved"})
        self.assertEqual(case["primary_rescore_runs"],{"A":4})

    def test_legacy_fixture_checked_before_session_ca_is_sensitivity_only(self):
        case=rs.REQUESTS_REVIEW
        prefix="B-active/"
        log=prefix+f"logs/run_evaluation/prediction-1-1/deepseek-flash/{case}/"
        report={case:{"tests_status":{"FAIL_TO_PASS":{"success":["one"],"failure":[]},
                                      "PASS_TO_PASS":{"success":[],"failure":["file::test_x"]}}}}
        probe=PROBE_OK.encode()+b"\n"
        with TemporaryDirectory() as temp:
            path=Path(temp)/"evaluation.zip"
            with ZipFile(path,"w") as z:
                z.writestr(prefix+"environment.json",json.dumps(rs.requests_receipt(probe)))
                z.writestr(prefix+"evidence/requests-environment.log",probe)
                z.writestr(log+"report.json",json.dumps(report))
                z.writestr(log+"test_output.txt",b"______ test_x ______\ncertificate verify failed: unable to get local issuer certificate")
            result=rescore_environment(path,case,1,"B-active",None)
        self.assertFalse(result["eligible_for_primary"])
        self.assertEqual(result["disposition"],"residual_fixture_ca_trust")
        self.assertEqual(result["test_counts"]["PASS_TO_PASS"],{"passed":0,"failed":1})
