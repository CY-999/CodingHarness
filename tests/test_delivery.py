import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock

from harness.checkpoint import CheckpointManager, WorkspaceSnapshot
from harness.delivery import completed_actions, deliver, idle_container
from harness.git_capture import capture as git_capture


class TerminalDelivery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.identity = dict(run_id="fixture-1",instance_id="fixture",base_commit="a"*40,workspace_id="b"*64)
        self.action = {"command":"fixed fixture action", "tool_call_id":"tool-1"}
        self.trajectory = {"messages":[{"role":"assistant","extra":{"actions":[self.action]}},
                                       {"role":"exit","extra":{"exit_status":"BudgetLimit"}}]}
        self.status = dict(exit_status="BudgetLimit",tool_calls=1,model_calls=2)
        self.pred = dict(instance_id="fixture",model_name_or_path="deepseek-flash",model_patch="")
        self.snap = WorkspaceSnapshot("a"*40, "c"*64, "fixed sample diff\n")
        self.tool = dict(index=1,command=self.action["command"],returncode=0,status="completed",timed_out=False,
                         exception="",completion_confirmed=True)

    def deliver(self,arm,**changes):
        (self.root/"trajectory.json").write_text(json.dumps(self.trajectory))
        (self.root/"tools.jsonl").write_text(json.dumps(self.tool)+"\n")
        kwargs = dict(arm=arm,identity=self.identity,status=self.status,prediction=self.pred,evidence=self.root,
                      fallback=self.root/"fallback/prediction.jsonl",capture=lambda:self.snap,idle=lambda:True,
                      budget=lambda:dict(calls=2,max_calls=50,budget_cny=".99",cost_upper_cny=".05",
                                         unsettled=False,ledger_sha256="f"*64))
        return deliver(**(kwargs | changes))

    def checkpoint(self, *, pending=False, stale=False):
        manager = CheckpointManager.create(self.root/"checkpoint.json",**self.identity)
        manager.begin_action("2/1",self.action)
        if not pending:
            manager.finish_action("2/1",{"returncode":0,"status":"returned","execution_index":1})
            manager.seal_workspace(lambda:self.snap)
        manager.finalize("BudgetLimit",capture=None if stale else lambda:self.snap)

    def test_active_empty_and_nonempty_are_never_replaced(self):
        self.status["exit_status"]="Submitted"
        for patch in ("", "original\n"):
            self.pred["model_patch"]=patch
            spy=Mock(side_effect=AssertionError)
            row=self.deliver("A",idle=spy,capture=spy,budget=spy)
            self.assertEqual((row["source"],row["active_bytes"],row["delivered_bytes"]),("active",len(patch),len(patch)))
            spy.assert_not_called()
            self.assertFalse((self.root/"fallback").exists())

    def test_synthetic_git_worktree_same_terminal_patch_across_arms(self):
        # Fixed fixture data. No command from a trajectory is executed on the host.
        repo=self.root/"synthetic"
        repo.mkdir()
        # This disposable repository has no remotes, credentials or user-defined hooks.
        git_env=dict(os.environ,GIT_CONFIG_COUNT="0",GIT_CONFIG_GLOBAL=os.devnull,GIT_CONFIG_NOSYSTEM="1")
        def git(*args):
            return subprocess.check_output(["git","-C",str(repo),"-c","user.name=fixture","-c",
                                            "user.email=fixture@localhost","-c","commit.gpgsign=false",*args],env=git_env)
        git("init","-q")
        (repo/"sample.txt").write_bytes(b"base\n")
        git("add","sample.txt")
        git("commit","-qm","synthetic fixture")
        self.identity["base_commit"]=git("rev-parse","HEAD").decode().strip()
        (repo/"sample.txt").write_bytes(b"changed\n")
        def live():
            return WorkspaceSnapshot(**git_capture(repo,self.identity["base_commit"]))
        self.snap=live()
        self.checkpoint()
        for arm in ("A","B"):
            out=self.root/arm/"prediction.jsonl"
            row=self.deliver(arm,fallback=out,capture=live)
            self.assertEqual(row["source"],"fallback")
            self.assertEqual(row["workspace_stamp"],self.snap.stamp)
            self.assertEqual(json.loads(out.read_bytes()),dict(self.pred,model_patch=self.snap.patch))
        self.assertEqual((self.root/"A/prediction.jsonl").read_bytes(),(self.root/"B/prediction.jsonl").read_bytes())
        self.assertEqual(self.pred["model_patch"],"")

    def test_pending_or_failed_terminal_capture_rejected(self):
        for pending,stale in ((True,False),(False,True)):
            with self.subTest(pending=pending,stale=stale):
                self.checkpoint(pending=pending,stale=stale)
                self.assertEqual(self.deliver("B")["reason"],"checkpoint_rejected")
                (self.root/"checkpoint.json").unlink()

    def test_live_state_attribution_and_budget_are_required(self):
        self.checkpoint()
        self.assertEqual(self.deliver("A",idle=lambda:False)["reason"],"workspace_busy")
        self.assertEqual(self.deliver("B",capture=lambda:WorkspaceSnapshot("d"*40,"c"*64,self.snap.patch))["reason"],
                         "workspace_changed")
        self.assertEqual(self.deliver("B",budget=lambda:{"unsettled":True})["reason"],"unsettled_model_call")
        self.assertEqual(self.deliver("B",secret="sample diff")["reason"],"empty_or_sensitive_candidate")
        self.assertEqual(self.deliver("B",identity=dict(self.identity,run_id="different"))["reason"],"checkpoint_rejected")
        self.assertFalse((self.root/"fallback").exists())

    def test_unconfirmed_or_ambiguous_actions_are_rejected(self):
        for arm,event in (("A",dict(self.tool,returncode=124)),("A",dict(self.tool,exception="timeout")),
                          ("B",dict(self.tool,completion_confirmed=False)),("A",dict(self.tool,command="other"))):
            self.assertFalse(completed_actions(arm,self.trajectory,[event],1))
        self.status["exit_status"]="ToolTimeout"
        self.assertEqual(self.deliver("A")["reason"],"termination_ineligible")

    def test_idle_check_requires_single_launch_pid(self):
        from unittest.mock import patch
        for output,expected in (("PID\n1234\n",True),("PID\n1234\n1235\n",False),("PID\n4321\n",False)):
            with patch("harness.delivery.subprocess.check_output",side_effect=["1234\n",output]):
                self.assertEqual(idle_container(self.identity["workspace_id"]),expected)

    def test_frozen_agent_loops_export_same_candidate_without_an_extra_request(self):
        from minisweagent.agents.default import DefaultAgent
        from harness.budget import BudgetManager
        from harness.fixture import ScriptedTransport
        from harness.runtime import RuntimeAgent
        from test_runtime import Backend

        class RecordingFixture(Backend):
            def execute(backend, action):
                result=super().execute(action)
                backend.last_event=dict(self.tool, index=backend.tool_calls, command=action["command"])
                with (directory/"tools.jsonl").open("a",encoding="utf-8") as stream:
                    stream.write(json.dumps(backend.last_event)+"\n")
                return result

        for arm in ("A","B"):
            directory=self.root/arm
            directory.mkdir()
            model=ScriptedTransport(api_key="offline-fixture",ledger_path=directory/"synthetic-calls.jsonl",
                                    max_calls=1,budget_cny="0.99",budget_manager=BudgetManager(calibrated=arm=="B"))
            backend=RecordingFixture()
            config=dict(system_template="system",instance_template="{{ task }}",cost_limit=0)
            if arm=="A":
                agent=DefaultAgent(model,backend,**config)
            else:
                manager=CheckpointManager.create(directory/"checkpoint.json",**self.identity)
                agent=RuntimeAgent(model,backend,checkpoint=manager,capture=lambda:self.snap,record=lambda e:None,
                                   trajectory=lambda data:None,**config)
            result=agent.run("Synthetic Git edit")
            self.assertEqual((result["exit_status"],result["submission"]),("CallLimit",""))
            (directory/"trajectory.json").write_text(json.dumps(agent.serialize()))
            status=dict(exit_status=result["exit_status"],model_calls=model.calls,tool_calls=backend.tool_calls)
            out=directory/"fallback"/"prediction.jsonl"
            delivered=deliver(arm=arm,identity=self.identity,status=status,prediction=self.pred,evidence=directory,
                              fallback=out,capture=lambda:self.snap,idle=lambda:True,budget=model.budget_snapshot)
            self.assertEqual((model.calls,backend.tool_calls,delivered["source"]),(1,2,"fallback"))
            self.assertEqual(json.loads(out.read_bytes())["model_patch"],self.snap.patch)

    @unittest.skipUnless(sys.platform.startswith("linux") and os.environ.get("FORMAL_FIXTURE_IMAGE"),
                         "needs an already-pulled pinned Linux image and Docker")
    def test_offline_docker_terminal_capture(self):
        from harness.checkpoint import DockerWorkspace
        from harness.execution import StructuredDockerEnvironment
        from minisweagent.environments.docker import DockerEnvironment
        from test_execution import settings

        image=os.environ["FORMAL_FIXTURE_IMAGE"]
        self.assertRegex(image,r"@sha256:[0-9a-f]{64}$")
        records=[]
        env=StructuredDockerEnvironment(record=records.append,**settings(image))
        cid=env.container_id
        try:
            command=["docker","exec","-w","/testbed",cid]
            def inside(*args):
                return subprocess.check_output([*command,*args],timeout=8)
            inside("git","init","-q")
            inside("bash","-c","printf 'base\\n' > sample.txt")
            inside("git","add","sample.txt")
            inside("git","-c","user.name=fixture","-c","user.email=fixture@localhost",
                   "-c","commit.gpgsign=false","commit","-qm","synthetic fixture")
            base=inside("git","rev-parse","HEAD").decode().strip()
            self.identity.update(base_commit=base,workspace_id=cid)
            capture=DockerWorkspace(cid,base).capture
            self.action["command"]="printf 'changed\\n' > sample.txt"
            for arm in ("A","B"):
                inside("git","checkout","-q","--","sample.txt")
                if arm=="A":
                    result=DockerEnvironment.execute(env,self.action)
                    self.tool=dict(index=1,command=self.action["command"],returncode=result["returncode"],
                                   exception=result["exception_info"])
                else:
                    result=env.execute(self.action)
                    self.tool,=records
                    self.snap=capture()
                    self.checkpoint()
                self.assertEqual(result["returncode"],0)
                target=self.root/arm/"prediction.jsonl"
                receipt=self.deliver(arm,fallback=target,capture=capture,idle=lambda:idle_container(cid))
                self.assertEqual(receipt["source"],"fallback",receipt["reason"])
                self.assertIn("+changed",json.loads(target.read_bytes())["model_patch"])
            self.assertEqual((self.root/"A/prediction.jsonl").read_bytes(),(self.root/"B/prediction.jsonl").read_bytes())
        finally:
            env.cleanup()
        self.assertFalse(subprocess.check_output(["docker","ps","-aq","--no-trunc","--filter","id="+cid],timeout=5).strip())
