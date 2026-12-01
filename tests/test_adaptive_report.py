import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from harness.replay import wire_messages
from scripts.adaptive_report import comparison, fixed_offpeak_cost, measure, prediction_audit, pytest_execution, sampled_resources, view_metrics


def answer(key, command):
    action = {"tool_call_id":key,"command":command}
    return {"role":"assistant","content":"","extra":{"response":{"id":key},"actions":[action]},
            "tool_calls":[{"id":key,"type":"function","function":{"name":"bash","arguments":json.dumps({"command":command})}}]}


class AdaptiveReportTests(unittest.TestCase):
    def test_common_tariff_keeps_cache_composition_and_requires_complete_usage(self):
        usage=dict(prompt_tokens=1_000_000,completion_tokens=100_000,prompt_cache_hit_tokens=600_000,prompt_cache_miss_tokens=400_000)
        self.assertEqual(fixed_offpeak_cost(usage,True),0.812)
        self.assertIsNone(fixed_offpeak_cost(usage,False))
        self.assertIsNone(fixed_offpeak_cost({},True))
        with self.assertRaisesRegex(ValueError,"cache"):
            fixed_offpeak_cost(dict(usage,prompt_tokens=999_999),True)
        rows=[dict(instance="case",wave="validation",policy=p,status="unresolved",cny=cost,fixed_offpeak_cny=0.812)
              for p,cost in [("full",1.624),("stable-evidence",0.812)]]
        summary=comparison(rows,"validation",["case"],"stable-evidence","full")["summary"]
        self.assertEqual(summary["cny"]["total"],-0.812)
        self.assertEqual(summary["fixed_offpeak_cny"]["total"],0)

    def test_applied_and_empty_patches_require_official_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            case="r__r-1"
            run="prediction-123-1"
            prefix=f"logs/run_evaluation/{run}/agent/{case}/"
            for text,status,official_patch,expected in [("++ ejemplo\r\n","unresolved",b"++ ejemplo\r\n","verified_applied"),
                    ("++ ejemplo\r\n","unresolved",b"++ ejemplo\n","patch_or_status_mismatch"),
                    ("","empty_patch",None,"verified_official_empty"),("x","empty_patch",None,"empty_status_mismatch")]:
                with ZipFile(folder/"prediction.zip","w") as z:
                    z.writestr("prediction.jsonl",json.dumps({"instance_id":case,"model_name_or_path":"agent","model_patch":text}))
                with ZipFile(folder/"evaluation.zip","w") as z:
                    z.writestr(f"evidence/agent.{run}.json",json.dumps({"total_instances":1,"submitted_ids":[case],
                               "empty_patch_ids":[case] if status=="empty_patch" else [],"unresolved_ids":[case]}))
                    if official_patch is not None:
                        z.writestr(prefix+"patch.diff",official_patch)
                        z.writestr(prefix+"report.json",json.dumps({case:{"resolved":False,"patch_successfully_applied":True}}))
                audit=prediction_audit(folder,{"status":status,"instance":case,"run":123})
                self.assertEqual(audit["state"],expected)
                self.assertEqual(audit["verified"],expected.startswith("verified"))
            result=prediction_audit(folder,{"status":"unscored","instance":case,"run":123})
            self.assertIsNone(result["verified"])

    def test_sampler_uses_separate_roots_and_initial_free_disk_baselines(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            with ZipFile(folder/"inference-evidence.zip","w") as z:
                z.writestr("resources.csv","free_bytes,mem_available_kib\n1000,200\n800,230\n900,180\n")
            stats=sampled_resources(folder)
            self.assertIsNone(stats["evaluation"])
            self.assertEqual(stats["inference"]["peak_disk_growth_bytes"],200)
            self.assertEqual(stats["inference"]["min_mem_available_kib"],180)

    def test_settled_format_feedback_consumes_a_view_without_adding_a_tool_action(self):
        messages = [{"role":"user","content":"issue"},
                    {"role":"user","content":"Output limit before tool call",
                     "extra":{"interrupt_type":"FormatError","response":{"id":"truncated"}}},
                    {"role":"assistant","content":"","extra":{"response":{"id":"after-retry"},"actions":[]}}]
        views = [{"payload":{"messages":wire_messages(messages[:i])}} for i in (1,2)]
        audit = view_metrics(messages,[],views)
        self.assertEqual(audit["requests"],2)
        self.assertEqual(audit["prefix"]["selected_prefix_kept"],1)
        self.assertEqual(audit["visible_tools"],0)

    def test_readiness_and_verification_coexist_and_subsequent_test_matches_patch(self):
        stamp="a"*64
        repro="python repro.py"
        test="python -m pytest tests/test_feature.py"
        messages=[{"role":"user","content":"example"},answer("a",repro),
                  {"role":"tool","tool_call_id":"a","content":"failed probe","extra":{"returncode":1,"workspace_patch_sha256":stamp}},
                  answer("b",test),{"role":"tool","tool_call_id":"b","content":"passed","extra":{"returncode":0,"workspace_patch_sha256":stamp}},
                  {"role":"assistant","content":"","extra":{"response":{"id":"done"},"actions":[]}}]
        tools=[dict(index=1,command=repro,returncode=1),dict(index=2,command=test,returncode=0,stdout="1 passed in 0.02s",
               test=dict(state="passed",invocation=test,scope=["tests/test_feature.py"]))]
        views=[{"payload":{"messages":wire_messages(messages[:i])}} for i in (1,3,5)]
        for v in views[1:]:
            v["payload"]["messages"][2]["content"] += ("\n[Verification probe exit=1]"
                "\n[Readiness patch aaaaaaaaaaaa; no repository pytest result has been linked to this patch by the runtime.]")
        audit=view_metrics(messages,tools,views)
        self.assertEqual((len(audit["readiness"]),len(audit["signals"]),audit["failed_body_ever_changed"]),(1,1,0))
        self.assertEqual(audit["readiness"][0]["next_repo_test_with_same_sealed_patch"],2)
        tools[1].update(stdout="/opt/miniconda3/envs/testbed/bin/python: No module named pytest\n",
                        pipeline={"returncodes":[1,0]})
        tools[1]["test"]["state"]="failed"
        unavailable=view_metrics(messages,tools,views)
        self.assertEqual(unavailable["pytest_receipts"][0]["runtime_state"],"failed")
        self.assertEqual(unavailable["readiness"][0]["next_runtime_receipt_call"],2)
        self.assertEqual(unavailable["readiness"][0]["next_launcher_unavailable_call"],2)
        self.assertIsNone(unavailable["readiness"][0]["next_repo_test_with_same_sealed_patch"])
        self.assertIsNone(unavailable["readiness"][0]["next_test_call"])
        tools[1].update(stdout="1 passed in 0.02s",pipeline={"returncodes":[0,0]})
        tools[1]["test"]["state"]="passed"
        messages[4]["extra"]["workspace_patch_sha256"]="b"*64
        separate=view_metrics(messages,tools,views)["readiness"][0]
        self.assertEqual(separate["next_test_call"],2)
        self.assertIsNone(separate["next_repo_test_with_same_sealed_patch"])
        messages[2]["extra"]["workspace_patch_sha256"]="b"*64
        with self.assertRaisesRegex(ValueError,"sealed source"):
            view_metrics(messages,tools,views)

    def test_pytest_startup_collection_and_execution_have_distinct_evidence(self):
        missing="/opt/env/bin/python: No module named pytest"
        self.assertEqual(pytest_execution(dict(stdout=missing,returncode=1)),"launcher_unavailable")
        self.assertEqual(pytest_execution(dict(stdout=missing,returncode=0)),"execution_unconfirmed")
        self.assertEqual(pytest_execution(dict(stdout="collected 0 items\n1 error in 0.09s",returncode=2)),
                         "execution_unconfirmed")
        self.assertEqual(pytest_execution(dict(stdout=missing+"\n1 failed, 2 passed in 0.5s",returncode=1)),
                         "test_result_observed")

    def test_iteration_pair_uses_correct_incumbent_wave(self):
        case="s"
        rows=[{"wave":w,"instance":case,"policy":p,"status":s,"model_calls":n} for w,p,s,n in [
            ("train","verified-evidence","resolved",30),("ablation","stable-evidence","empty_patch",20),
            ("iteration","readiness-evidence","unresolved",10)]]
        pair=comparison(rows,"iteration",[case],"readiness-evidence","stable-evidence","ablation")
        self.assertEqual(pair["control_group"],"ablation")
        self.assertEqual(pair["summary"]["solved"]["total"],0)
        self.assertEqual(pair["summary"]["model_calls"]["total"],-10)

    def test_actual_prefix_and_receipt_chronology(self):
        cmd = "python -m pytest t.py"
        messages = [{"role":"user","content":"example"}, answer("a",cmd),
                    {"role":"tool","tool_call_id":"a","content":"original trace","extra":{"returncode":1}},
                    answer("b",cmd),{"role":"tool","tool_call_id":"b","content":"passed","extra":{"returncode":0}},
                    {"role":"assistant","content":"","extra":{"response":{"id":"last"},"actions":[]}}]
        tools = [dict(index=i,command=cmd,returncode=rc,test=dict(scope=["t.py"],state=state))
                 for i,rc,state in [(1,1,"failed"),(2,0,"passed")]]
        views = [{"payload":{"messages":wire_messages(messages[:i])}} for i in (1,3,5)]
        for v in views[1:]:
            v["payload"]["messages"][2]["content"] += "\n[Verification local pytest failed]"
        audit = view_metrics(messages,tools,views)
        self.assertEqual(audit["prefix"]["raw_prefix_kept"],2)
        self.assertEqual(audit["prefix"]["selected_prefix_kept"],2)
        self.assertEqual(audit["prefix"]["affected_transitions"],2)
        self.assertEqual(audit["failed_body_ever_changed"],0)
        self.assertEqual(audit["signals"][0]["next_same_scope_call"],2)
        self.assertEqual(audit["visible_tools"],2)
        views[-1]["payload"]["messages"][2]["content"]="masked"
        audit = view_metrics(messages,tools,views)
        self.assertEqual(audit["prefix"]["affected_prefix_kept"],1)
        self.assertEqual(audit["failed_body_ever_changed"],1)
        views[-1]["payload"]["messages"][0]["content"]="mutated issue"
        with self.assertRaisesRegex(ValueError,"protocol"):
            view_metrics(messages,tools,views)

    def test_failed_missing_usage_and_partial_evidence_do_not_become_zero(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            (folder/"job-logs.zip").touch()
            row = dict(instance="x",status="unscored",usage={"prompt_tokens":0,"completion_tokens":0},
                       model_calls=None,settled_calls=0,uncertain=True,estimated_cny=None)
            with patch("scripts.adaptive_report.evidence",return_value={"integrity":"no inference archive"}):
                missing = measure(row,folder,None)
                self.assertIsNone(missing["input"])
                self.assertIsNone(missing["cny"])
                self.assertEqual(missing["failure_archives"],["job-logs.zip"])
                known = measure(dict(row,model_calls=0,uncertain=False,estimated_cny="0"),folder,None)
                self.assertEqual(known["input"],0)
                self.assertEqual(known["cny"],0)
                partial = measure(dict(row,model_calls=2,settled_calls=1,usage={"prompt_tokens":135}),folder,None)
                self.assertIsNone(partial["input"])
                self.assertEqual(partial["settled_usage"],{"prompt_tokens":135})
