import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from scripts.decision_results import (choose, comparison, discovery_freeze, match_grade_inputs, official_candidate, paired,
                                     recommendation, screen, verify_validation_source, write_freeze)


RULES = {"minimum_observed_trigger": 1, "min_cost_or_calls_reduction": "0.10",
         "max_other_increase": "0.15"}


def group(n=4, solved=2, calls=100, tools=100, cost="1", triggers=1):
    return dict(n=n, solved=solved, model_calls=calls, tool_calls=tools, cny=cost, triggers=triggers)


def record(case, solved=True, cost="0.1"):
    return dict(instance=case, status="resolved" if solved else "empty_patch", empty=not solved,
                model_calls=5, tool_calls=5, cny=cost, rounded_minutes=1, fixed_offpeak_cny=cost,
                seconds=45, recovered=0, triggers=1, low_yield_repeats=0, usage={}, timeouts=[], peak_prompt=100,
                contract={"base_commit":"abc"}, models=["flash"], wires=["initial"], actions=["first"],
                fingerprints=["fp"])


class DecisionResults(unittest.TestCase):
    def test_equivalent_score_requires_same_full_jsonl_task_and_grader_contract(self):
        raw=b'{"instance_id":"case","model_name_or_path":"deepseek-flash","model_patch":"diff"}\n'
        a=dict(instance="case",sha="a"*40,contract={"base":"v1"})
        manifest={"image":"digest","dataset":"v1"}
        self.assertEqual(match_grade_inputs(a,a,raw,raw,manifest,manifest),b"diff")
        for b,other,settings in [(dict(a,instance="wrong"),raw,manifest),
                                  (dict(a,contract={"base":"v2"}),raw,manifest),
                                  (a,raw,dict(manifest,image="other")),(a,raw+b"\n",manifest)]:
            with self.assertRaises(ValueError):
                match_grade_inputs(a,b,raw,other,manifest,settings)
        fake=raw.replace(b'"instance_id":"case"',b'"instance_id":"other"')
        with self.assertRaisesRegex(ValueError,"Unexpected scoring input"):
            match_grade_inputs(a,a,fake,fake,manifest,manifest)

    def test_freeze_uses_archived_revision_and_cannot_overwrite_or_follow_validation(self):
        short,long="execution-recovery","decision-recovery"
        cells=[{"instance":i,"policy":p} for p,instances in ((short,"ab"),(long,"abcde")) for i in instances]
        revision="a"*40
        controls=[dict(record(i),run=n) for n,i in enumerate("abcde",1)]
        protocol={"waves":{"discovery":{"cells":cells}},"selection":RULES,"baseline_revision":"b"*40,
                  "historical_full":{r["instance"]:r["run"] for r in controls}}
        arms=[dict(record(c["instance"],cost=".08" if c["policy"]==short else ".09"),
                   sha=revision,run=100+n,policy=c["policy"],wave="discovery") for n,c in enumerate(cells)]
        data={"agents":arms,"historical":controls,"discovery_choice":short,"pending":[]}
        def git_call(argv):
            self.assertTrue(argv[-1].startswith(revision+":"))
            return json.dumps(protocol).encode() if argv[-1].endswith("protocol.json") else b"source-with-LF\n"
        with patch("scripts.decision_results.subprocess.check_output",side_effect=git_call):
            frozen=discovery_freeze(data,protocol)
            self.assertEqual((frozen["implementation_commit"],len(frozen["discovery_runs"])),(revision,7))
            self.assertEqual((frozen["frozen_policy"],frozen["comparisons"][long]["screen"]),(short,"qualified"))
            with self.assertRaisesRegex(ValueError,"Seven complete"):
                discovery_freeze(dict(data,agents=arms[:-1]),protocol)
            with self.assertRaisesRegex(ValueError,"after independent"):
                discovery_freeze(dict(data,pending=[{"wave":"validation","reason":"dispatch_intent"}]),protocol)
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"selection.json"
            write_freeze(frozen,path)
            with self.assertRaises(FileExistsError):
                write_freeze({"frozen_policy":"full"},path)
            self.assertEqual(json.loads(path.read_bytes()),frozen)
        registration={"cells":[{"instance":"holdout","policy":short}],"enabled":True}
        def validation_blob(rev,path):
            if path.endswith("selection.json"):
                return json.dumps(frozen).encode()
            if path.endswith("protocol.json"):
                return json.dumps({"waves":{"validation":registration}}).encode()
            return b"source-with-LF\n" if rev=="f"*40 else b"source-with-drift"
        with patch("scripts.decision_results.git_blob",side_effect=validation_blob):
            verify_validation_source("f"*40,short,arms,registration)
            with self.assertRaisesRegex(ValueError,"changed the frozen"):
                verify_validation_source("e"*40,short,arms,registration)

    def test_no_intervention_in_complete_validation(self):
        self.assertEqual(screen(group(cost=".5",triggers=0),group(),RULES),"no_trigger")
        self.assertEqual(recommendation("execution-recovery","full"),"retain_full_after_validation")
        self.assertEqual(recommendation("execution-recovery",None),"independent_comparison_incomplete")

    def test_summary_and_raw_instance_verdict_must_agree(self):
        row={"run":1, "instance":"case", "status":"resolved","model_calls":0}
        summary={"total_instances":1,"submitted_ids":["case"],"completed_ids":["case"],"resolved_ids":["case"]}
        detail={"case":{"resolved":False,"patch_successfully_applied":True,"tests_status":{}}}
        outcome={"instance_id":"case","official_status":"resolved","has_test_output":True}
        with tempfile.TemporaryDirectory() as tmp, patch("scripts.decision_results.candidate_stats",
                return_value={"status":"resolved","candidate_audit":{}}):
            root=Path(tmp)
            with ZipFile(root/"evaluation.zip","w") as z:
                z.writestr("evidence/runtime-candidate.prediction-1-1.json",json.dumps(summary))
                z.writestr("logs/run_evaluation/prediction-1-1/runtime-candidate/case/report.json",json.dumps(detail))
                z.writestr("evidence/outcome.json",json.dumps(outcome))
            with self.assertRaisesRegex(ValueError,"raw reports differ"):
                official_candidate(root,row)

    def test_gain_uses_per_solve_and_exact_inclusive_threshold(self):
        control=group(solved=2)
        self.assertEqual(screen(group(solved=3, calls=172, cost="1.725"),control,RULES), "qualified")
        self.assertEqual(screen(group(solved=3, cost="1.725001"),control,RULES), "efficiency_regression")
        self.assertEqual(screen(group(solved=3),group(solved=0),RULES), "undefined_per_solve_control")
        self.assertEqual(screen(group(solved=3,triggers=0),control,RULES), "no_trigger")

    def test_tie_needs_measured_cost_or_model_reduction(self):
        control=group()
        self.assertEqual(screen(group(cost=".90001"),control,RULES), "no_gain")
        self.assertEqual(screen(group(calls=90,tools=115),control,RULES), "qualified")
        self.assertEqual(screen(group(calls=90,tools=116),control,RULES), "efficiency_regression")
        self.assertEqual(screen(group(tools=10),control,RULES), "no_gain")
        self.assertEqual(screen(group(solved=0,cost=".9"),group(solved=0),RULES), "qualified")

    def test_missing_registered_pair_prevents_promotion(self):
        spec={"cells":[{"instance":case,"policy":"decision-recovery"} for case in ("a","b")]}
        items,winner=comparison(spec,{("a","decision-recovery"):record("a")},{"a":record("a")},RULES)
        arm=items["decision-recovery"]
        self.assertIsNone(winner)
        self.assertEqual((arm["expected"],arm["candidate"]["n"],arm["missing"],arm["screen"]),
                         (2,1,["b"],"incomplete"))
        with self.assertRaisesRegex(ValueError,"First request"):
            paired(dict(record("a"),wires=["drift"]),record("a"))

    def test_tie_break_uses_only_shared_instances(self):
        simple,combined="execution-recovery","decision-recovery"
        groups={simple:[record("a")],combined:[record("a"),record("b")]}
        self.assertEqual(choose([combined,simple],groups),simple)
        groups[combined][0]["cny"]=".09"
        self.assertEqual(choose([simple,combined],groups),combined)


if __name__=="__main__":
    unittest.main()
