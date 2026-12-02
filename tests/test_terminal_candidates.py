import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

from scripts import terminal_candidates as tc


class TerminalCandidateTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.content="diff --git a/example b/example\n"
        self.sha=tc.digest(self.content.encode())

    def make_archive(self, *,pending=False,prior=None):
        case="mwaskom__seaborn-2848" if pending else "sympy__sympy-13146"
        rid=46672588787 if pending else 46673601905
        head=tc.lookup(case,study=True)["base_commit"]
        reason="ToolTimeout" if pending else "LimitsExceeded"
        state={"version":1,"revision":5,"identity":{"instance_id":case,"run_id":f"{rid}-1","base_commit":head},
               "submission":None,"termination":{"capture":"current","reason":reason},
               "candidate":{"patch":self.content,"source":"runtime_worktree","sha256":self.sha,"reason":reason,
                            "workspace_stamp":{"head":head,"patch_sha256":self.sha}},
               "pending_action":"1/1" if pending else None,"actions":{"1/1":{"status":"pending","action":{"command":"pytest"}}},
               "messages":[{"role":"tool","extra":{"workspace_patch_sha256":prior or self.sha}}]}
        canonical=json.dumps(state,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()
        path=self.root/"source.zip"
        with ZipFile(path,"w") as z:
            z.writestr("checkpoint.json",json.dumps({"state":state,"sha256":hashlib.sha256(canonical).hexdigest()}))
            z.writestr("tools.jsonl",json.dumps({"status":"tool_timeout","timed_out":True,"command":"pytest",
                        "completion_confirmed":False,"timeout_source":"container_deadline","docker_returncode":124}))
        row={"source_run":rid,"instance_id":case,"candidate_bytes":len(self.content.encode()),"candidate_sha256":self.sha,
             "pending_timeout":pending,"termination":reason,"artifact_sha256":tc.digest(path.read_bytes())}
        return path,row

    def test_export_and_timeout_capture_do_not_resume_or_normalize(self):
        for pending in (False,True):
            path,row=self.make_archive(pending=pending)
            self.assertEqual(tc.preserved_prediction(path,row)["model_patch"],self.content)
            with self.assertRaisesRegex(ValueError,"archive checksum"):
                tc.preserved_prediction(path,dict(row,artifact_sha256="0"*64))
        path,row=self.make_archive(pending=True,prior="b"*64)
        with self.assertRaisesRegex(ValueError,"corroborate"):
            tc.preserved_prediction(path,row)

    def test_independent_grade_requires_applied_bytes_and_official_population(self):
        _,row=self.make_archive()
        case=row["instance_id"]
        row.update(source_head_sha="a"*40)
        missing=tc.verify_grade(row,self.root,123)
        self.assertIsNone(missing["applied_prediction_verified"])
        tc.write_new(self.root/"evidence/runtime-candidate.prediction-123-1.json",{
            "total_instances":1,"submitted_ids":[case],"unresolved_ids":[case]})
        dest=self.root/"logs/run_evaluation/prediction-123-1/runtime-candidate"/case
        tc.write_new(dest/"report.json",{case:{"resolved":False,"patch_successfully_applied":True}})
        patch=dest/"patch.diff"; patch.write_bytes(self.content.encode())
        ok=tc.verify_grade(row,self.root,123)
        self.assertTrue(ok["applied_prediction_verified"])
        self.assertEqual(ok["original_status"],"empty_patch")
        self.assertEqual(ok["candidate_official_status"],"unresolved")
        patch.write_bytes(self.content.replace("\n","\r\n").encode())
        self.assertFalse(tc.verify_grade(row,self.root,123)["applied_prediction_verified"])

    def test_frozen_registry_has_only_nonempty_unique_development_candidates(self):
        m=tc.read(tc.MANIFEST)
        self.assertEqual(m["original_runs"],30)
        self.assertEqual(len(m["cells"]),10)
        self.assertEqual(sum(m["exclusions"].values())+len(m["cells"]),30)
        self.assertEqual(len({(e["instance_id"],e["candidate_sha256"]) for e in m["cells"]}),10)
        self.assertEqual({e["source_run"] for e in m["cells"] if e["pending_timeout"]},tc.PENDING_TIMEOUTS)
        for e in m["cells"]:
            self.assertGreater(e["candidate_bytes"],0)
            self.assertEqual(tc.registered(e["source_run"],e["instance_id"],e["candidate_sha256"]),e)
        with self.assertRaisesRegex(ValueError,"Unregistered"):
            tc.registered(m["cells"][0]["source_run"],m["cells"][0]["instance_id"],"0"*64)

    def test_origin_rejects_fork_changed_head_expired_or_replaced_artifact(self):
        row=tc.read(tc.MANIFEST)["cells"][0]
        repo={"id":tc.REPO_ID,"full_name":tc.REPO}
        run={"id":row["source_run"],"run_attempt":1,"event":"workflow_dispatch","path":tc.SOURCE_WORKFLOW,
             "head_branch":"main","head_sha":row["source_head_sha"],"status":"completed","actor":{"login":"CY-999"},
             "repository":repo,"head_repository":repo,
             "display_title":f'adaptive/{row["source_ticket"]}/{row["policy"]}/{row["instance_id"]}'}
        art={"id":row["artifact_id"],"name":"inference-evidence","digest":"sha256:"+row["artifact_sha256"],
             "expired":False,"workflow_run":{"id":row["source_run"],"head_sha":row["source_head_sha"],"head_branch":"main",
                                             "repository_id":tc.REPO_ID,"head_repository_id":tc.REPO_ID}}
        tc.origin(run,art,row)
        for altered_run,altered_art in [(dict(run,head_repository=dict(repo,id=55)),art),(dict(run,head_sha="0"*40),art),
                     (run,dict(art,expired=True)),(run,dict(art,digest="sha256:"+"0"*64))]:
            with self.assertRaises(ValueError):
                tc.origin(altered_run,altered_art,row)
