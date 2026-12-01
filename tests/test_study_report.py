from decimal import Decimal
import unittest

from scripts.study_report import group_counts, render, trace_cost, transitions


class ReportTests(unittest.TestCase):
    def test_pair_coverage_counts_empty_patches_and_retains_infrastructure_failures(self):
        def done(status):
            return {"state":"finished","status":status}
        empty, solved, infra = (done(k) for k in ("empty_patch","resolved","infra_failure"))
        self.assertEqual(transitions([(empty,solved),(solved,empty),(solved,infra),(None,None)]),
                         [1,1,0,0,2])
        group = group_counts([empty,solved,infra,{"state":"dispatch_intent"}],10)
        self.assertEqual(group,[10,4,3,2,"1/4 (25.0%)","1/2 (50.0%)",1,1,1])

    def test_paid_summarization_reconciliation(self):
        row = {"run":1,"settled_calls":2,"estimated_cny":"0.00008"}
        tr = {"integrity":"verified","rounds":[{"purpose":"agent","estimated_cny":"0.00005"},
                                              {"purpose":"summary","estimated_cny":"0.00003"}]}
        self.assertEqual(trace_cost(row,tr),(Decimal("0.00005"),Decimal("0.00003")))
        self.assertEqual(trace_cost(row,{"integrity":"partial"}),(None,None))
        row["estimated_cny"]="0.00009"
        with self.assertRaises(ValueError):
            trace_cost(row,tr)

    def test_candidate_uses_runner_only_and_keeps_original_empty_score(self):
        u = {"prompt_tokens":10, "completion_tokens":5,"prompt_cache_hit_tokens":0,"prompt_cache_miss_tokens":10}
        source = dict(wave="runtime", instance="old", policy="full", state="finished", run=99,
                      status="empty_patch", termination="CallLimit", model_calls=1,tool_calls=1,summary_calls=0,
                      summary_usage={},usage=u,settled_calls=1,peak_prompt=10,estimated_cny="0.01",uncertain=False,
                      masked_pipeline_failures=0,summary_latency_s=0,workflow_seconds=50,runner_seconds=42,
                      rounded_job_minutes=1,held_minutes=2)
        audit = dict(wave="candidate",instance="old",policy="runtime-candidate",state="finished",run=100,
                     source_run=99,status="resolved",model_calls=0,estimated_cny="0",usage={},
                     applied_candidate_verified=True,runner_seconds=77,rounded_job_minutes=2,held_minutes=3)
        baseline = {"runs":[{"run":11,"instance_id":"old","official":{"official_status":"empty_patch"},
                             "exit_status":"ContextLimit","model":{"estimated_cny_range":["0.01","0.01"],
                             "reserved_attempts":1,"peak_billed_input_tokens":10}}]}
        results = {"rows":[source,audit],"remaining_reservation_cny":"7.99","remaining_reservation_minutes":295}
        report = render(results,{"runs":[]},baseline,["old"],["newA","newB"])
        self.assertIn("| 2 | 0.01000 | 119 | 3 | 5 |",report)
        self.assertEqual(report.count("/runs/100)"),1)
        self.assertIn("| 旧题 Full | 1 | 1 | 1 | 1 | 0/1",report)
        audit["model_calls"] = 1
        with self.assertRaisesRegex(ValueError,"model usage"):
            render(results,{"runs":[]},baseline,["old"],["newA","newB"])
