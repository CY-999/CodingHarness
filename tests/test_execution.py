import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from harness.execution import (
    EnvironmentFailure, StructuredDockerEnvironment, ToolTimeout, _decode, final_pipeline, test_evidence as evidence,
)
from minisweagent.exceptions import Submitted


def settings(image):
    return dict(image=image, executable="docker", cwd="/testbed", env={}, forward_env=[],
                interpreter=["timeout", "-k", "1s", "2s", "bash", "-c"], timeout=6, container_timeout="4m",
                run_args=["--rm", "--pull=never", "--network=none", "--read-only", "--cap-drop=ALL",
                          "--security-opt=no-new-privileges", "--pids-limit=100", "--memory=256m", "--cpus=1",
                          "--tmpfs", "/testbed:rw,exec,nosuid,nodev,size=16m", "--tmpfs", "/tmp:rw,nosuid,nodev,size=16m",
                          "--entrypoint", "/usr/bin/env"])


class FeedbackTests(unittest.TestCase):
    def test_literal_terminal_pipeline_and_heredoc_data(self):
        command = "cd /testbed && python - <<'PY'\nprint('cd xx && hello | tail')\nPY\nrm -f cache && python -m pytest tests/test_a.py -q 2>&1 | tail -10"
        plan = final_pipeline(command)
        self.assertEqual(command[plan.start:].strip(), "python -m pytest tests/test_a.py -q 2>&1 | tail -10")
        status = evidence(plan, [1, 0], "== 1 failed, 2 passed in 0.03s ==\n")
        self.assertEqual((status["state"], status["scope"], status["counts"]),
                         ("failed", ["tests/test_a.py"], {}))
        self.assertEqual(evidence(final_pipeline("pytest tests/test_a.py -q | tail -10"), [1, 0],
                                  "== 1 failed, 2 passed in 0.03s ==")["counts"], {"failed": 1, "passed": 2})
        for command in ("if false; then pytest | tail; fi", "pytest 'x|y'", "pytest $(echo x)", "# pytest | tail",
                        "cat <<'EOF'\npytest | tail", "env foo=1 pytest | head", "sh -c 'pytest | tail'"):
            with self.subTest(command=command):
                self.assertIsNone(final_pipeline(command))
        self.assertEqual(evidence(plan, None, "2 passed in 0.5s")["state"], "unknown")
        self.assertEqual(evidence(final_pipeline("pytest | printf ok"), [0, 0], "2 passed in 0.5s")["state"], "unknown")
        self.assertEqual(evidence(final_pipeline("pytest -k special"), [0], "2 passed in 0.5s")["scope"], "unknown")
        self.assertEqual(evidence(final_pipeline("pytest -q"), [2], "1 error in 0.5s")["state"], "error")

    def test_split_stream_frames_and_ambiguous_exit(self):
        chunks = [("stderr", b"E\x1eabc:pi"), ("stdout", b"out"), ("stderr", b"pe:0 1 0\x1f\x1eabc:done:0\x1f")]
        self.assertEqual(_decode(chunks, "abc"), ("Eout", "out", "E", [(b"pipe", [0, 1, 0]), (b"done", [0])]))
        for expired, rc, stderr, exception in (
            (True, -9, b"partial", ToolTimeout),
            (False, 137, b"container killed", EnvironmentFailure),
            (False, 124, b"timeout: sending signal TERM to command 'bash'", ToolTimeout),
        ):
            records = []
            with patch.object(StructuredDockerEnvironment, "_start_container"):
                env = StructuredDockerEnvironment(record=records.append, **settings("test"))
            env.container_id = "offline-fixture"
            try:
                with patch("harness.execution._collect", return_value=(rc, [("stderr", stderr)], expired)), self.assertRaises(exception):
                    env.execute({"command": "true"})
                self.assertEqual(records[0]["stderr"], stderr.decode())
                self.assertEqual(records[0]["timed_out"], exception is ToolTimeout)
                self.assertFalse(records[0]["completion_confirmed"])
                self.assertIsNone(records[0]["returncode"])
            finally:
                env.container_id = None

    def test_profile_rejected_before_launch(self):
        for changes in ({"executable": "sh"}, {"forward_env": ["GITHUB_TOKEN"]}, {"env": {"DEEPSEEK_API_KEY": "dummy"}},
                        {"run_args": settings("test")["run_args"] + ["-v", "/host:/mnt"]}):
            with self.subTest(changes=list(changes)), patch("subprocess.run") as run:
                with self.assertRaises(ValueError):
                    StructuredDockerEnvironment(record=lambda e: None, **(settings("test") | changes))
                run.assert_not_called()


@unittest.skipUnless(sys.platform.startswith("linux") and os.environ.get("GHA_DOCKER_TEST_IMAGE"),
                     "Linux Docker image not selected")
class DockerFeedbackTests(unittest.TestCase):
    def test_real_streams_pipeline_deadline_and_submission(self):
        records = []
        env = StructuredDockerEnvironment(record=records.append, **settings(os.environ["GHA_DOCKER_TEST_IMAGE"]))
        def run(command):
            return env.execute({"command": command})
        try:
            self.assertEqual(run("false | true"), {"returncode": 0, "output": "", "exception_info": ""})
            self.assertEqual(records[-1]["pipeline"]["returncodes"], [1, 0])
            self.assertEqual(records[-1]["visible_feedback"], "")
            # Test-only shim with a controlled status and an authentic-shaped line.
            # This checks transport/parser integration; it is not an official test.
            run("mkdir -p /testbed/bin; printf '#!/bin/sh\\necho 1 failed in 0.01s\\nexit 1\\n' > /testbed/bin/pytest; chmod +x /testbed/bin/pytest")
            env.config.env["PATH"] = "/testbed/bin:/usr/local/bin:/usr/bin:/bin"
            res = run("cd /testbed && pytest fixture.py -q 2>&1 | tail -5")
            self.assertEqual(res["returncode"], 0)
            self.assertEqual(records[-1]["pipeline"]["returncodes"], [1, 0])
            self.assertEqual(records[-1]["test"]["state"], "failed")
            env.visible_feedback = True
            visible = run("cd /testbed && pytest fixture.py -q 2>&1 | tail -5")
            self.assertEqual(visible["output"], res["output"] + records[-1]["visible_feedback"])
            self.assertIn('"local_test":"failed"', visible["output"])
            run("cd /absent-dir-8244 && pytest fixture.py -q | tail -5")
            self.assertIsNone(records[-1]["pipeline"])
            self.assertEqual(records[-1]["test"]["state"], "unknown")
            run('printf out; printf err >&2')
            self.assertEqual((records[-1]["stdout"], records[-1]["stderr"]), ("out", "err"))
            self.assertEqual(run("exit 124")["returncode"], 124)
            self.assertFalse(records[-1]["timed_out"])
            with self.assertRaises(ToolTimeout):
                run("sleep 10")
            self.assertTrue(records[-1]["timed_out"])
            with self.assertRaises(Submitted) as cm:
                run("printf 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT\\nfixture-patch\\n'")
            self.assertEqual(cm.exception.messages[0]["extra"]["submission"], "fixture-patch\n")
        finally:
            try:
                save = os.environ.get("HARNESS_EXECUTION_EVIDENCE")
                if save:
                    with Path(save).open("x", encoding="utf-8") as out:
                        json.dump(records, out, indent=2)
            finally:
                env.cleanup()
