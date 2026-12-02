import unittest

from scripts.decision_results import choose, comparison, paired, screen


RULES = {"minimum_observed_trigger": 1, "min_cost_or_calls_reduction": "0.10",
         "max_other_increase": "0.15"}


def group(n=4, solved=2, calls=100, tools=100, cost="1", triggers=1):
    return dict(n=n, solved=solved, model_calls=calls, tool_calls=tools, cny=cost, triggers=triggers)


def record(case, solved=True, cost="0.1"):
    return dict(instance=case, status="resolved" if solved else "empty_patch", empty=not solved,
                model_calls=5, tool_calls=5, cny=cost, rounded_minutes=1, fixed_offpeak_cny=cost,
                seconds=45, recovered=0, triggers=1, usage={}, timeouts=[], peak_prompt=100,
                contract={"base_commit":"abc"}, models=["flash"], wires=["initial"], actions=["first"],
                fingerprints=["fp"])


class DecisionResults(unittest.TestCase):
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
