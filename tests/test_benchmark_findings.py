import unittest

from scripts.benchmark_findings import audit_match, select_examples


def example(name, a, b, c):
    return {"instance": name, "outcomes":{"A":a, "B":b, "C":c, "A+":a}, "runs":{
        "A":{"delivery":{}}, "B":{"delivery":{"source":"fallback" if c != b else "active"}}}}


class FindingsReport(unittest.TestCase):
    def test_examples_use_sealed_order_and_require_observed_conversion(self):
        unknown = example("unknown","resolved","unscored","unscored")
        first = example("first","unresolved","empty_patch","resolved")
        second = example("second","unresolved","empty_patch","resolved")
        loss = example("loss","resolved","unresolved","unresolved")
        self.assertEqual([(k,c["instance"]) for k,c in select_examples([unknown,first,second,loss])],
                         [("C 同轨迹新增解决","first"),("B 主动解决回退","loss")])

    def test_pending_evidence_is_reported_and_foreign_evidence_is_rejected(self):
        results = {"cases":[{"instance":"same","runs":{"B":{"run":1}}}]}
        verified, counts = audit_match(results,{"arms":[]})
        self.assertFalse(verified)
        self.assertEqual(counts["awaiting_audit"],1)
        with self.assertRaisesRegex(ValueError,"Wrong run"):
            audit_match(results,{"arms":[{"instance":"same","arm":"B","run":2,"evidence":"verified"}]})
