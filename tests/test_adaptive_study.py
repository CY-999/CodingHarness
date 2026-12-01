from decimal import Decimal
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts import adaptive_study as study
from scripts.freeze_adaptive import compare, freeze_choice


def protocol():
    return dict(train=list("abcdef"),ablation=["b","c"],api_budget_cny="6",runner_minutes=300,max_task_cny="0.99")


class AdaptiveStudy(unittest.TestCase):
    def test_iteration_thresholds_and_uncertainty(self):
        def arm(call,fee,status="unresolved",**extra):
            return dict(model_calls=call,estimated_cny=fee,status=status,**extra)
        a = [arm(10,".10"),arm(10,".10")]
        self.assertEqual(compare(a,[arm(15,".2","resolved"),arm(15,".2")]),"promoted")
        self.assertEqual(compare(a,[arm(9,".09"),arm(9,".09")]),"promoted")
        self.assertEqual(compare(a,[arm(9,".09"),arm(10,".09")]),"retained")
        self.assertEqual(compare(a,[arm(9,".09"),arm(9,".091")]),"retained")
        for entry in (arm(0,None),arm(1,".01","unscored"),arm(1,".01",uncertain=True)):
            self.assertEqual(compare(a,[arm(1,".01","resolved"),entry]),"inconclusive")

    def test_successive_freeze_uses_registered_incumbent_and_pins_old_source(self):
        sel=study.base.read(study.SELECTION)
        if "discovery_implementation_sha256" not in sel:
            # A historical checkout with the two-policy selection is also a supported fixture.
            old=dict(sel["implementation_sha256"])
            sel=dict(sel,discovery_revision=study.DISCOVERY_REVISION,discovery_implementation_sha256=old,
                     implementation_sha256={**old,"harness/adaptive.py":"f"*64})
        sel=dict(sel,frozen_policy=None)
        p=protocol()
        p.update(discovery_candidates=list(study.CANDIDATES),iteration={"policy":study.CHALLENGER,"instances":p["ablation"]})
        rows=[]
        for wave,instances,policy in (("train",p["train"],"verified-evidence"),("ablation",p["ablation"],"stable-evidence"),
                                      ("iteration",p["ablation"],study.CHALLENGER)):
            if wave=="iteration":
                with self.assertRaisesRegex(ValueError,"Incomplete registered"):
                    freeze_choice(sel,p,rows)
                self.assertEqual(study.plan("iteration",rows,p,sel),[(i,study.CHALLENGER) for i in p["ablation"]])
            for i in instances:
                r=dict(state="finished",instance=i,policy=policy,wave=wave,run=len(rows)+1,model_calls=10,
                       sha=study.DISCOVERY_REVISION,status="unresolved",estimated_cny=".05",held_cny=".05",held_minutes=4)
                if wave=="ablation" and i=="b" or wave=="iteration":
                    r["status"]="resolved"
                if wave=="iteration":
                    r.update(sha="iteration commit",implementation_sha256=dict(sel["implementation_sha256"]))
                rows.append(r)
        result=freeze_choice(sel,p,rows)
        self.assertEqual((result["original_incumbent"],result["frozen_policy"]),("stable-evidence",study.CHALLENGER))
        self.assertEqual(result["freeze_source_runs"],{"verified-evidence":[2,3],"stable-evidence":[7,8],study.CHALLENGER:[9,10]})
        rows[-1]["uncertain"]=True
        result=freeze_choice(sel,p,rows)
        self.assertEqual((result["iteration_outcome"],result["frozen_policy"]),("inconclusive","stable-evidence"))
        with self.assertRaisesRegex(ValueError,"different registered implementation"):
            freeze_choice(sel,p,[*rows[:-1],dict(rows[-1],implementation_sha256={})])
        with self.assertRaisesRegex(ValueError,"different revision"):
            freeze_choice(sel,p,[dict(rows[0],sha="unrelated"),*rows[1:]])

    def test_parallel_holds_and_unique_tickets(self):
        rows = []
        for i in "ab":
            study.reserve(rows,"train",i,"stable-evidence","commit","contents",2)
        self.assertEqual(study.available(rows),(Decimal("4.02"),258))
        with self.assertRaisesRegex(RuntimeError,"Concurrent"):
            study.reserve(rows,"train","c","stable-evidence","commit","contents",2)
        with self.assertRaisesRegex(ValueError,"Duplicate"):
            study.reserve(rows,"train","a","stable-evidence","commit","contents",3)
        self.assertNotEqual(study.ticket("train","a","stable-evidence"),study.ticket("confirm","a","stable-evidence"))
        for row in rows:
            row.update(state="finished",held_cny="0.04",held_minutes=5)
        study.reserve(rows,"train","c","stable-evidence","report-only-change","contents",2)
        for field,value in (("uncertain",True),("uncertain_tariff",True),("held_minutes",290),("held_cny","5.8")):
            with self.subTest(field=field), self.assertRaises(RuntimeError):
                study.reserve([dict(rows[0],**{field:value}),rows[2]],"train","d","stable-evidence","sha","contents",3)
        with self.assertRaisesRegex(RuntimeError,"inputs changed"):
            study.reserve(rows,"train","d","stable-evidence","changed","new-policy",3)

    def test_tariff_reconciliation_for_known_unknown_and_missing_receipts(self):
        events = [dict(call=1,event="reserved",timestamp=100),dict(call=1,event="settled",created=101,timestamp=102,
                      usage=dict(prompt_tokens=10,prompt_cache_hit_tokens=3,prompt_cache_miss_tokens=7,
                                 completion_tokens=2,total_tokens=12),tariff="off_peak",
                      cost_upper_cny="0.00003012",cost_estimate_cny="0.00001506")]
        def result():
            return dict(estimated_cny="0.00001506",uncertain=False,held_cny="0.00003012")
        with patch.object(study,"tariff",return_value="off_peak"):
            r=result();study.reconcile_cost(r,events)
            self.assertEqual(Decimal(r["held_cny"]),Decimal(r["held_peak_cny"])/2)
            bad = dict(events[1],cost_estimate_cny="0")
            with self.assertRaisesRegex(ValueError,"Tariff"):
                study.reconcile_cost(result(),[events[0],bad])
        with patch.object(study,"tariff",side_effect=["peak","off_peak","off_peak"]):
            r=result();study.reconcile_cost(r,events)
            self.assertIsNone(r["estimated_cny"])
            self.assertTrue(r["uncertain_tariff"])
            self.assertEqual(r["held_cny"],r["held_peak_cny"])
        r=dict(uncertain=True,held_cny="0.99");study.reconcile_cost(r,[])
        self.assertEqual(r["held_cny"],"0.99")

    def test_registered_ablation_validation_and_first_discordance(self):
        p,selection=protocol(),{"discovery_policy":"stable-evidence"}
        self.assertEqual(study.registered(p,selection,"ablation"),[("b","verified-evidence"),("c","verified-evidence")])
        with self.assertRaisesRegex(ValueError,"frozen"):
            study.registered(p,selection,"validation")
        with patch.object(study.base,"read",return_value={"tasks":[{"instance_id":str(n)} for n in range(6)]}):
            cells=study.registered(p,dict(selection,frozen_policy="verified-evidence"),"validation")
        self.assertEqual(len(set(cells)),18)
        self.assertEqual(cells[:4],[("0","full"),("0","mask"),("0","verified-evidence"),("1","mask")])
        rows=[dict(wave="train",state="finished",instance=i,policy="stable-evidence",status="empty_patch",held_cny=".08",held_minutes=8)
              for i in p["train"]]
        history=[dict(instance=i,full="unresolved",mask="empty_patch") for i in p["train"]]
        self.assertEqual(study.confirmation(p["train"],"stable-evidence",rows,history),[])
        history[1]["mask"]="resolved"
        history[2]["full"]="resolved"
        chosen=[("b","mask"),("b","stable-evidence")]
        self.assertEqual(study.confirmation(p["train"],"stable-evidence",rows,history),chosen)
        history[1]["full"]="resolved"
        self.assertEqual(study.confirmation(p["train"],"stable-evidence",rows,history)[0],("b","full"))
        self.assertTrue(study.confirm_fits(rows,chosen))
        self.assertFalse(study.confirm_fits([*rows,dict(wave="ablation",held_cny="3.5",held_minutes=2)],chosen))

    def test_ambiguous_post_is_recovered_without_reissue(self):
        with tempfile.TemporaryDirectory() as name:
            folder=Path(name)
            study.base.save(folder/"p.json",protocol())
            study.base.save(folder/"s.json",dict(discovery_policy="stable-evidence"))
            def timed_out(*args,**kwargs):
                raise subprocess.TimeoutExpired("workflow run",45)
            with patch.object(study,"STORE",folder),patch.object(study,"LEDGER",folder/"ledger.json"), \
                 patch.object(study,"PROTOCOL",folder/"p.json"),patch.object(study,"SELECTION",folder/"s.json"), \
                 patch.object(study,"reviewed_revision",return_value=("sha","sig")),patch.object(study,"identify",return_value=None), \
                 patch("subprocess.run",side_effect=timed_out) as post:
                study.drive("train",parallel=2,once=True)
                study.drive("train",parallel=2,once=True)
                self.assertEqual(post.call_count,1)
                row,=study.base.read(folder/"ledger.json")
                self.assertNotIn("run",row)
                self.assertEqual(row["held_cny"],"0.99")
                with patch.object(study,"identify",return_value=12),patch.object(study,"lookup",return_value={
                        "display_title":study.run_name(row),"status":"in_progress"}):
                    study.drive(None,once=True)
                self.assertEqual(study.base.read(folder/"ledger.json")[0]["run"],12)
                self.assertEqual(post.call_count,1)

    def test_implementation_normalizes_checkout_line_endings(self):
        with tempfile.TemporaryDirectory() as name:
            root=Path(name)
            data=b"first\nsecond\n"
            hashes={}
            for f in study.IMPLEMENTATION:
                path=root/f;path.parent.mkdir(exist_ok=True)
                path.write_bytes(data.replace(b"\n",b"\r\n"))
                hashes[f]=hashlib.sha256(data).hexdigest()
            study.verify_implementation({"implementation_sha256":hashes},root)
            path.write_bytes(b"changed\n")
            with self.assertRaises(ValueError):
                study.verify_implementation({"implementation_sha256":hashes},root)
