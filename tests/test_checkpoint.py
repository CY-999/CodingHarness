"""Protocol and crash-window tests. Host Git only sees a synthetic temp fixture."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from harness import git_capture
from harness.checkpoint import CheckpointError, CheckpointManager, WorkspaceSnapshot, export_candidate


class CheckpointProtocol(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "run" / "checkpoint.json"
        self.identity = dict(run_id="run-123", instance_id="fixture", workspace_id="box-a", base_commit="a" * 40)
        self.manager = CheckpointManager.create(self.path, **self.identity, redact=["secret-value"])
        self.work = WorkspaceSnapshot("a" * 40, "b" * 64, "fake fixture patch\n")

    def restore(self, **kwargs):
        return CheckpointManager.restore(self.path, **(self.identity | kwargs),
                                         capture=lambda: self.work, redact=["secret-value"])

    def test_recovery_matches_run_container_head_index_and_worktree(self):
        self.manager.seal_workspace(lambda: self.work, messages=[{"role": "tool", "content": "secret-value"}],
                                    budget={"calls": 2}, runtime={"next_turn": 3})
        restored = self.restore()
        self.assertEqual(restored.state["runtime"], {"next_turn": 3})
        self.assertEqual(restored.state["budget"]["calls"], 2)
        self.assertNotIn(b"secret-value", self.path.read_bytes())
        for name, change in (("run_id", "reused"), ("workspace_id", "box-b"), ("base_commit", "f" * 40)):
            with self.subTest(name=name), self.assertRaises(CheckpointError):
                self.restore(**{name: change})
        original = self.work
        for modified in (WorkspaceSnapshot("d" * 40, original.index_sha256, original.patch),
                         WorkspaceSnapshot(original.head, "e" * 64, original.patch),
                         WorkspaceSnapshot(original.head, original.index_sha256, "changed")):
            self.work = modified
            with self.assertRaises(CheckpointError):
                self.restore()
        restored.begin_action("turn3/tool1", {"command": "opaque fixture"})
        with self.assertRaises(CheckpointError):  # previous controller cannot also execute it
            self.manager.begin_action("turn3/tool1", {"command": "opaque fixture"})

    def test_pending_and_incomplete_turns_fail_closed(self):
        m = self.manager
        action = {"command": "same opaque action"}
        m.seal_workspace(lambda: self.work)
        m.begin_action("turn1/tool1", action)
        with self.assertRaises(CheckpointError):
            self.restore()
        with self.assertRaises(CheckpointError):
            m.begin_action("turn1/tool2", action)
        with self.assertRaises(CheckpointError):
            m.seal_workspace(lambda: self.work)
        m.finish_action("turn1/tool1", {"returncode": 0})
        with self.assertRaises(CheckpointError):  # result present; observations not yet sealed
            self.restore()
        m.seal_workspace(lambda: self.work)
        m = self.restore()
        with self.assertRaises(CheckpointError):
            m.begin_action("turn1/tool1", action)
        m.begin_action("turn2/tool1", action)
        m.finalize("controller_error", capture=lambda: self.work, evidence=["partial turn"])
        self.assertEqual(m.state["pending_action"], "turn2/tool1")
        self.assertIsNone(m.state["submission"])
        self.assertEqual(m.state["candidate"]["evidence"], ["partial turn"])
        incomplete = self.path.parent / "pending.jsonl"
        self.assertFalse(export_candidate(self.path, incomplete, if_available=True))
        with self.assertRaises(CheckpointError):
            m.export_candidate(incomplete)
        self.assertFalse(incomplete.exists())
        with self.assertRaises(CheckpointError):
            self.restore()

    def test_lost_container_preserves_previous_candidate_and_failure_provenance(self):
        self.manager.seal_workspace(lambda: self.work)
        def unavailable():
            raise TimeoutError("fixture")
        self.manager.finalize("environment_failure", capture=unavailable)
        state = CheckpointManager.inspect(self.path)
        self.assertEqual(state["candidate"]["reason"], "completed_boundary")
        self.assertEqual(state["termination"]["capture"], "unavailable")
        self.assertEqual(state["termination"]["capture_error"], "TimeoutError")
        with self.assertRaises(CheckpointError):
            self.manager.export_candidate(self.path.parent / "stale.jsonl")
        self.assertFalse(export_candidate(self.path, self.path.parent / "stale.jsonl", if_available=True))

    def test_archived_candidate_cli_optional_and_no_overwrite(self):
        output = self.path.parent / "candidate" / "prediction.jsonl"
        cli = [sys.executable, "-m", "harness.checkpoint", str(self.path), str(output), "--if-available"]
        self.assertIn(b"No eligible candidate", subprocess.check_output(cli))
        self.assertFalse(output.exists())
        self.manager.finalize("budget_limit", capture=lambda: self.work)
        prior = self.path.read_bytes()
        self.assertIn(b"Candidate exported", subprocess.check_output(cli))
        self.assertEqual(json.loads(output.read_bytes()), {"model_name_or_path": "runtime-candidate",
                         "instance_id": "fixture", "model_patch": self.work.patch})
        self.assertEqual(self.path.read_bytes(), prior)
        output.write_bytes(b"existing prediction\n")
        self.assertNotEqual(subprocess.run(cli, capture_output=True).returncode, 0)
        self.assertEqual(output.read_bytes(), b"existing prediction\n")
        output.unlink()
        self.path.write_bytes(b"truncated")
        self.assertNotEqual(subprocess.run(cli, capture_output=True).returncode, 0)
        self.assertFalse(output.exists())

    def test_sensitive_candidate_is_suppressed(self):
        self.manager.finalize("stopped", capture=lambda: WorkspaceSnapshot("a"*40, "b"*64, "secret-value"))
        self.assertIsNone(self.manager.state["candidate"])
        self.assertNotIn(b"secret-value", self.path.read_bytes())

    def test_atomic_write_failure_and_integrity_detection(self):
        before = self.path.read_bytes()
        with patch("harness.checkpoint.os.replace", side_effect=OSError("injected disk fault")):
            with self.assertRaises(OSError):
                self.manager.snapshot([], {"calls": 1})
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.manager.state["budget"], {})
        self.assertFalse(list(self.path.parent.glob(".checkpoint.json*")))
        with self.assertRaises(CheckpointError):
            CheckpointManager.create(self.path, **self.identity)
        corrupt = json.loads(before)
        corrupt["state"]["budget"]["calls"] = 0
        self.path.write_text(json.dumps(corrupt), encoding="utf-8")
        with self.assertRaises(CheckpointError):
            CheckpointManager.inspect(self.path)
        with self.assertRaises(CheckpointError):
            self.manager.begin_action("turn1/tool1", {})


class GitWorkspace(unittest.TestCase):
    @patch.dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_COUNT="0")
    def test_candidate_covers_index_worktree_and_new_files_without_touching_task_index(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            repo = root / "repo"
            repo.mkdir()
            def git(*args):
                result = subprocess.run(["git", "-c", "user.name=fixture", "-c", "user.email=f@example.invalid",
                                         "-c", "core.autocrlf=false", *args], cwd=repo, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
                return result.stdout
            git("init", "--quiet")
            (repo/"a.txt").write_bytes(b"base\n")
            (repo/"removed").write_bytes(b"gone\n")
            (repo/".gitignore").write_bytes(b"ignored.txt\n")
            git("add", ".")
            git("commit", "--quiet", "-m", "fixture")
            base = git("rev-parse", "HEAD").decode().strip()
            (repo/"a.txt").write_bytes(b"staged\n")
            git("add", "a.txt")
            (repo/"a.txt").write_bytes(b"latest\n")
            (repo/"removed").unlink()
            (repo/"new file").write_bytes(b"new\n")
            (repo/"ignored.txt").write_bytes(b"ignored evidence\n")
            index_path = repo/".git/index"
            index = index_path.read_bytes()
            objects = set((repo/".git/objects").rglob("*"))
            def capture():
                return WorkspaceSnapshot(**git_capture.capture(repo, base))
            m = CheckpointManager.create(root/"checkpoint", run_id="synthetic", instance_id="fixture",
                                         base_commit=base, workspace_id="fixture-box")
            m.finalize("budget_exhausted", capture=capture, evidence=[{"scope": "unknown"}],
                       submitted_patch=None)
            entry = m.state["candidate"]
            self.assertIsNotNone(entry, m.state["termination"])
            self.assertEqual(m.state["termination"]["capture"], "current")
            self.assertIsNone(m.state["submission"])
            self.assertEqual(index_path.read_bytes(), index)
            self.assertEqual(set((repo/".git/objects").rglob("*")), objects)
            path = root / "candidate.jsonl"
            m.export_candidate(path)
            record = json.loads(path.read_bytes())
            self.assertEqual(record["model_name_or_path"], "runtime-candidate")
            diff = record["model_patch"]
            self.assertIn("+latest", diff)
            self.assertNotIn("staged", diff)
            self.assertNotIn("ignored evidence", diff)
            self.assertIn("deleted file mode", diff)
            self.assertIn("+new", diff)
            self.assertEqual(hashlib.sha256(diff.encode()).hexdigest(), entry["sha256"])
            with self.assertRaises(CheckpointError):
                m.export_candidate(path)
            # Candidate really applies to the original commit, including the untracked addition.
            clean = root / "clean"
            git("clone", "--quiet", "--no-hardlinks", str(repo), str(clean))
            subprocess.run(["git", "apply", "-"], cwd=clean, input=diff.encode(), check=True)
            self.assertEqual((clean/"new file").read_bytes().strip(), b"new")
            self.assertEqual((clean/"a.txt").read_bytes().strip(), b"latest")
            self.assertFalse((clean/"removed").exists())
            git("update-index", "--assume-unchanged", "a.txt")
            with self.assertRaisesRegex(ValueError, "index flags"):
                capture()


if __name__ == "__main__":
    unittest.main()
