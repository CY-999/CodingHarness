import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from scripts import decision_study as study


def digest(data):
    return hashlib.sha256(data).hexdigest()


def cell():
    return dict(instance=study.REGRADE_CASE,source_run=study.REGRADE_RUN,
                candidate_sha256=study.REGRADE_PATCH,policy="original-prediction")


class DecisionRegradeLedgerTests(unittest.TestCase):
    def test_only_the_original_case_is_eligible_once_with_zero_model_budget(self):
        wave="validation-regrade"
        spec={"waves":{wave:{"cells":[cell()]}}}
        original=dict(run=study.REGRADE_RUN,wave="validation",instance=study.REGRADE_CASE,
                      policy="execution-recovery",state="finished",sha=study.REGRADE_SOURCE_HEAD,
                      head_sha=study.REGRADE_SOURCE_HEAD,status="unscored",termination="Submitted",empty_patch=False)
        item,=study.plan(spec,wave,[original])
        self.assertEqual(item["ticket"],"dcs-69bd0e710e45d35d")
        self.assertEqual(study.workflow(item),study.REGRADE)
        self.assertEqual(study.limits(item),{"evaluation":8})
        self.assertEqual(study.reservation(item),(0,9))  # includes the active rounding allowance
        rows=[]
        study.reserve(rows,item,"fresh",1)
        with self.assertRaises(ValueError):
            study.reserve(rows,item,"fresh",2)
        for key,bad in (("source_run",13),("candidate_sha256","f"*64),("budget","0.1"),("policy","full")):
            with self.subTest(key=key),self.assertRaises(ValueError):
                study.cells({"waves":{wave:{"cells":[dict(cell(),**{key:bad})]}}},wave)
        with self.assertRaises(ValueError):
            study.plan(spec,wave,[dict(original,status="resolved")])

    def test_single_score_requires_original_jsonl_applied_bytes_and_official_per_case_report(self):
        case=study.REGRADE_CASE
        code=b"x"*948
        prediction={"instance_id":case,"model_name_or_path":"deepseek-flash","model_patch":code.decode()}
        raw=json.dumps(prediction,separators=(",",":")).encode().ljust(1068)+b"\n"
        self.assertEqual(len(raw),1069)
        with tempfile.TemporaryDirectory() as tmp, patch.object(study,"REGRADE_PATCH",digest(code)), \
                patch.object(study,"REGRADE_JSONL",digest(raw)):
            root=Path(tmp)
            source=root/str(study.REGRADE_RUN)
            source.mkdir()
            prediction_path=source/"prediction.zip"
            with ZipFile(prediction_path,"w") as z:
                z.writestr("prediction.jsonl",raw)
            manifest={"complete":True,"identity":{"repo":study.REPO,"run_id":study.REGRADE_RUN,
                      "workflow":study.AGENT,"head_sha":study.REGRADE_SOURCE_HEAD,"attempt":1},
                      "sha256":{"prediction.zip":digest(prediction_path.read_bytes())}}
            (source/"collection.json").write_text(json.dumps(manifest))
            folder=root/"19"
            folder.mkdir()
            row=dict(cell(),run=19)
            receipt={"source_run":study.REGRADE_RUN,"source_head_sha":study.REGRADE_SOURCE_HEAD,"instance_id":case,
                     "prediction_jsonl_sha256":digest(raw),"prediction_sha256":digest(code)}
            summary={"total_instances":1,"submitted_ids":[case],"completed_ids":[case],"unresolved_ids":[case],
                     "resolved_ids":[],"empty_patch_ids":[],"error_ids":[],"infra_failure_ids":[]}
            detail={case:{"patch_successfully_applied":True,"resolved":False}}
            outcome={"instance_id":case,"official_status":"unresolved","has_test_output":True}
            prefix=f"logs/run_evaluation/prediction-19-1/deepseek-flash/{case}/"
            files={"evidence/regrade-audit.json":json.dumps(receipt),"evidence/outcome.json":json.dumps(outcome),
                   "evidence/deepseek-flash.prediction-19-1.json":json.dumps(summary),
                   prefix+"patch.diff":code,prefix+"report.json":json.dumps(detail),prefix+"test_output.txt":"pytest"}
            def write(members):
                with ZipFile(folder/"evaluation.zip","w") as z:
                    for name,value in members.items():
                        z.writestr(name,value)
            write(files)
            good=study.regrade_stats(folder,row)
            self.assertEqual((good["status"],good["model_calls"],good["held_cny"]),("unresolved",0,"0"))
            self.assertTrue(good["applied_prediction_verified"])
            self.assertEqual(study.original_submission(source),code)
            for name,bad in ((prefix+"patch.diff",code+b"\n"),(prefix+"test_output.txt",""),
                             (prefix+"report.json",json.dumps({case:dict(detail[case],resolved=True)})),
                             ("evidence/regrade-audit.json",json.dumps(dict(receipt,source_run=12))),
                             ("evidence/deepseek-flash.prediction-19-1.json",
                              json.dumps(dict(summary,completed_ids=[])))):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    write(dict(files,**{name:bad}))
                    study.regrade_stats(folder,row)
            write({"evidence/regrade-audit.json":json.dumps(receipt)})
            self.assertEqual(study.regrade_stats(folder,row)["status"],"unscored")
            manifest["identity"]["head_sha"]="bad"
            (source/"collection.json").write_text(json.dumps(manifest))
            with self.assertRaises(ValueError):
                study.original_submission(source)
