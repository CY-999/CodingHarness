import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from harness.checkpoint import CheckpointError, CheckpointManager, DockerWorkspace, WorkspaceSnapshot
from harness.context import make_policy
from harness.decision import EMPTY_PATCH, pytest_result
from harness.execution import StructuredDockerEnvironment, ToolTimeout
from harness.runtime import RuntimeAgent
from scripts.deepseek_model import DeepSeekModel
from test_execution import settings
from test_runtime import reply


class Decisions(unittest.TestCase):
    def test_test_startup_collection_and_assertion_have_distinct_receipts(self):
        invocation = {"invocation":"python -m pytest test_x.py"}
        cases = [
            ([1,0],"/opt/venv/bin/python: No module named pytest","launcher_missing"),
            ([127],"bash: line 1: pytest: command not found","launcher_missing"),
            ([2],"E   ModuleNotFoundError: No module named 'lib'","dependency_error"),
            ([2],"__________ ERROR collecting tests/foo.py __________","collection_error"),
            ([5],"no tests ran in 0.00s","no_tests_collected"),
            ([1],"E       assert 1 == 2\n1 failed in 0.18s","assertion_failed"),
            ([1],"1 failed, 3 passed in 0.10s","test_failed"),
            ([1],"usage: something","process_error"),([0],"1 passed in 0.1s","local_pass")]
        for exits,output,expected in cases:
            self.assertEqual(pytest_result(invocation,exits,output),expected)
            self.assertEqual(pytest_result({},exits,output),"unattributed")
        self.assertEqual(pytest_result(invocation,[1],"E   ModuleNotFoundError: bad",
                                       command_prefix="python - <<'PY'\nprint('other')\nPY\n"),"outcome_unverified")

    def test_missing_version_stamp_never_creates_delivery_or_stall(self):
        view = make_policy("decision-recovery")
        history = [{"role":"assistant","tool_calls":[{"id":"bad","function":{"arguments":"{"}}]}]
        for i in range(8):
            history.extend([{"role":"assistant","tool_calls":[{"id":str(i),"function":{
                              "arguments":json.dumps({"command":"same"})}}]},
                            {"role":"tool","tool_call_id":str(i),"content":"same","extra":{
                              "returncode":0,"decision_budget":{"calls_left":1,"seconds_left":1,"cny_left":"0"}}}])
        self.assertEqual(view.select(history),history)

    def test_decisions_are_sparse_append_only_and_execution_arm_is_full(self):
        history = [{"role":"user","content":"issue"}]
        views = [make_policy(name) for name in ("execution-recovery","decision-recovery")]
        prior = []
        for i in range(10):
            call = {"id":str(i),"function":{"name":"bash","arguments":json.dumps({"command":"read x"})}}
            change = "c"*64 if i>=7 else EMPTY_PATCH
            kind = "launcher_missing" if i==0 else "unattributed"
            history += [{"role":"assistant","tool_calls":[call],"content":None},
                        {"role":"tool","tool_call_id":str(i),"content":"same",
                         "extra":{"returncode":0,"workspace_patch_sha256":change,"pytest_result":kind,
                                  "decision_budget":{"calls_left":50 if i<7 else 5,"seconds_left":150,"cny_left":"0.2"}}}]
            self.assertIs(views[0].select(history),history)
            current = views[1].select(history)
            self.assertEqual(current[:len(prior)],prior)
            for a,b in zip(history,current):
                if a!=b:
                    self.assertEqual(dict(b,content=a["content"]),a)
                    self.assertTrue(b["content"].startswith(a["content"]))
            prior = current
        self.assertEqual([m["content"].split("[Decision state ")[1].split("]")[0] for m in prior
                          if "[Decision state " in (m.get("content") or "")],
                         ["blocked_test","stalled","delivery_window"])


class RecoveryFlow(unittest.TestCase):
    def test_replaced_but_unacknowledged_action_cannot_resume_on_either_container(self):
        old, new, base = "a"*64,"b"*64,"c"*40
        snap = WorkspaceSnapshot(base,"d"*64,"saved")
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)/"state"
            identity = dict(run_id="run",instance_id="task",base_commit=base)
            cp = CheckpointManager.create(path,workspace_id=old,**identity)
            cp.seal_workspace(lambda:snap)
            cp.begin_action("pending",{"command":"fixture"})
            cp.replace_workspace(old,new,snap.stamp)
            for workspace_id in (old,new):
                with self.assertRaises(CheckpointError):
                    CheckpointManager.restore(path,workspace_id=workspace_id,capture=lambda:snap,**identity)
            with self.assertRaises(CheckpointError):
                cp.replace_workspace(new,"e"*64,snap.stamp)
            saved = CheckpointManager.inspect(path)
            self.assertEqual(saved["candidate"]["patch"],"saved")
            self.assertEqual(saved["pending_action"],"pending")

    def test_execution_only_pytest_feedback_matches_full_byte_for_byte(self):
        data = []
        for recovery in (False,True):
            rows = []
            with patch.object(StructuredDockerEnvironment,"_start_container"):
                env = StructuredDockerEnvironment(record=rows.append,recovery_mode=recovery,
                                                  visible_feedback=True,**settings("fixture"))
            env.container_id = "a"*64
            def failed_pytest(args,timeout):
                token = args[-5].split(r"\036")[1].split(":done")[0].encode()
                frames = b"\x1e"+token+b":pipe:1 1\x1f\x1e"+token+b":done:1\x1f"
                return (1,[("stderr",b"/usr/bin/python: No module named pytest\n"+frames)],False)
            try:
                with patch("harness.execution._collect",side_effect=failed_pytest):
                    result = env.execute({"command":"python -m pytest test_x.py"})
                data.append((result,rows[0]))
            finally:
                env.container_id = None
        (full,old),(recovered,new) = data
        self.assertEqual(full["output"],recovered["output"])
        self.assertEqual(old["test"],new["test"])
        self.assertEqual(recovered["extra"]["pytest_result"],"launcher_missing")

    def run_fixture(self, root, *, commands, bad_stamp=False):
        clone, old, new = "a"*40, "a"*64, "b"*64
        snap = WorkspaceSnapshot(clone,"c"*64,"fixture patch")
        records, traces, notes = [], [], []
        with patch.object(StructuredDockerEnvironment,"_start_container"):
            env = StructuredDockerEnvironment(record=records.append,recovery_mode=True,visible_feedback=True,**settings("fixture"))
        env.container_id = old
        model = DeepSeekModel(api_key="local-fixture",ledger_path=root/"ledger",max_calls=8,budget_cny="0.99",
                              observation_template="{{ output.output }}",format_error_template="{{ error }}")
        cp = CheckpointManager.create(root/"state",run_id="run",instance_id="task",base_commit=clone,workspace_id=old)
        def restore(candidate,seconds):
            self.assertLessEqual(seconds,60)
            self.assertEqual(candidate["patch"],snap.patch)
            env.container_id = new
            return snap.stamp if not bad_stamp else dict(snap.stamp,patch_sha256="c"*64)
        env.restore_source = restore
        agent = RuntimeAgent(model,env,checkpoint=cp,capture=lambda:snap,context=make_policy("execution-recovery"),
                             system_template="system",instance_template="{{ task }}",record=notes.append,
                             trajectory=traces.append,cost_limit=0,wall_time_limit_seconds=480)
        expected = [reply(c) for c in commands]
        def collect(args,timeout):
            command = args[-1]
            self.assertEqual(args[0],"docker")
            if command == "simulated-timeout":
                return (-9,[("stdout",b"partial output")],True)
            # Non-instrumented fixture commands get only the outer completion frame.
            token = args[-5].split(r"\036")[1].split(":done")[0]
            return (0,[("stdout",b"fixture output\n"),("stderr",b"\x1e"+token.encode()+b":done:0\x1f")],False)
        with patch.object(model,"_post",side_effect=expected),patch("harness.execution._collect",side_effect=collect):
            try:
                agent.run("issue")
            except ToolTimeout:
                pass
            finally:
                env.container_id = None
        return cp.state,records,traces

    def test_one_rolled_back_timeout_then_independent_second_timeout_stops(self):
        with tempfile.TemporaryDirectory() as root:
            cp,records,traces = self.run_fixture(Path(root),commands=["fixture command","simulated-timeout","simulated-timeout"])
        self.assertEqual([e["status"] for e in records],["completed","timeout_recovered","tool_timeout"])
        self.assertEqual(records[1]["timeout_source"],"controller_transport")
        self.assertFalse(records[1]["completion_confirmed"])
        self.assertEqual(records[1]["recovery"]["workspace_stamp"]["patch_sha256"],
                         hashlib.sha256(b"fixture patch").hexdigest())
        self.assertEqual(cp["identity"]["workspace_id"],"b"*64)
        self.assertEqual(cp["termination"]["reason"],"ToolTimeout")
        self.assertEqual(cp["candidate"]["patch"],"fixture patch")
        text = [m["content"] for m in traces[-1]["messages"] if m["role"]=="tool"]
        self.assertTrue(any("partial output" in t and "discarded" in t for t in text))

    def test_bad_stamp_or_first_action_timeout_cannot_continue(self):
        for commands,bad in [(["fixture command","simulated-timeout"],True),(["simulated-timeout"],False)]:
            with self.subTest(commands=commands),tempfile.TemporaryDirectory() as root:
                cp,records,traces = self.run_fixture(Path(root),commands=commands,bad_stamp=bad)
                self.assertEqual(records[-1]["status"],"tool_timeout")
                self.assertNotIn("workspace_recovery",cp)
                self.assertTrue(cp["pending_action"])


@unittest.skipUnless(sys.platform.startswith("linux") and os.environ.get("GHA_RECOVERY_TEST_IMAGE"),
                     "requires an already-pulled SWE Linux image with Docker and the trusted capture interpreter")
class DockerRecoveryIntegration(unittest.TestCase):
    def test_timeout_replaces_container_and_restores_exact_source(self):
        from scripts.infer import install_base, restore_source
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            repo = root/"repo"
            subprocess.run(["git","init","-q",str(repo)],check=True)
            (repo/"source.txt").write_bytes(b"base\n")
            subprocess.run(["git","-C",str(repo),"add","source.txt"],check=True)
            subprocess.run(["git","-C",str(repo),"-c","user.name=fixture","-c","user.email=fixture@localhost",
                            "-c","commit.gpgsign=false","commit","-qm","base"],check=True)
            base = subprocess.check_output(["git","-C",str(repo),"rev-parse","HEAD"],text=True).strip()
            archive = root/"source.tar"
            with tarfile.open(archive,"w") as tar:
                tar.add(repo/".git",arcname=".git")
            records = []
            env = StructuredDockerEnvironment(record=records.append,recovery_mode=True,
                                             **settings(os.environ["GHA_RECOVERY_TEST_IMAGE"]))
            try:
                old = env.container_id
                install_base(old,archive,base,lambda:20)
                self.assertEqual(env.execute({"command":"printf 'checkpoint\\n' > source.txt"})["returncode"],0)
                snap = DockerWorkspace(old,base).capture()
                self.assertIn("+checkpoint",snap.patch)
                candidate = {"workspace_stamp":snap.stamp,"patch":snap.patch}
                env.recover_timeout = lambda event: {"workspace_stamp":restore_source(env,archive,base,candidate,55)}
                partial = env.execute({"command":"printf 'partial\\n' > source.txt; touch /tmp/marker; sleep 8"})
                self.assertEqual(partial["exception_info"],"RecoveredToolTimeout")
                self.assertEqual(records[-1]["timeout_source"],"container_deadline")
                self.assertFalse(records[-1]["completion_confirmed"])
                self.assertNotEqual(old,env.container_id)
                self.assertEqual(DockerWorkspace(env.container_id,base).capture().stamp,snap.stamp)
                check = env.execute({"command":"test ! -e /tmp/marker && cat source.txt"})
                self.assertEqual((check["returncode"],check["output"]),(0,"checkpoint\n"))
                self.assertEqual(env.tool_calls,3)
            finally:
                env.cleanup()
