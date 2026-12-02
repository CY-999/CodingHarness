"""Run the pinned mini-SWE-agent loop on one predeclared, issue-only input."""

import argparse
from decimal import Decimal
import gzip
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tarfile
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "inference-evidence"
PREDICTION = ROOT / "prediction" / "prediction.jsonl"
FALLBACK = ROOT / "fallback-prediction" / "prediction.jsonl"


def write_json(path, record, *, secret):
    # Also used for predictions: one JSON object per line is valid JSONL.
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(record, ensure_ascii=False, default=str)
    temp = path.with_suffix(".tmp")
    temp.write_text((text.replace(secret, "[REDACTED]") if secret else text) + "\n", encoding="utf-8")
    temp.replace(path)


def git_snapshot(task, directory):
    """Fetch just the public base commit. No working-tree code runs on the runner."""
    repo = task["repo"]
    commit = task["base_commit"]
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo) or not re.fullmatch(r"[a-f0-9]{40}", commit):
        raise ValueError("Invalid public source coordinates")
    git = ["git", "--git-dir", str(directory)]
    subprocess.run(["git", "init", "--bare", "--quiet", str(directory)], check=True)
    subprocess.run(git + ["fetch", "--quiet", "--depth=1", "--no-tags", "--no-recurse-submodules",
                           f"https://github.com/{repo}.git", commit], check=True, timeout=120)
    subprocess.run(git + ["update-ref", "refs/heads/base", commit], check=True)
    subprocess.run(git + ["symbolic-ref", "HEAD", "refs/heads/base"], check=True)
    if subprocess.check_output(git + ["rev-list", "--count", "--all"], text=True).strip() != "1":
        raise RuntimeError("Source snapshot has extra history")
    (directory / "FETCH_HEAD").unlink()
    subprocess.run(git + ["config", "core.bare", "false"], check=True)


def install_base(container, archive, base, time_left):
    """Restore only the controller's frozen public Git tree into the isolated task container."""
    with archive.open("rb") as stream:
        subprocess.run(["docker","exec","-i",container,"tar","--no-same-owner","-xf","-","-C","/testbed"],
                       stdin=stream,check=True,timeout=time_left())
    subprocess.run(["docker","exec",container,"git","reset","--hard","--quiet","HEAD"],check=True,timeout=time_left())
    head = subprocess.check_output(["docker","exec",container,"git","rev-parse","HEAD"],text=True,timeout=time_left())
    if head.strip() != base:
        raise RuntimeError("Container HEAD differs from the frozen base")


def restore_source(env, archive, base, candidate, seconds):
    from harness.checkpoint import DockerWorkspace
    from harness.execution import EnvironmentFailure
    deadline = time.monotonic() + seconds
    def remaining():
        left = deadline - time.monotonic()
        if left < 1:
            raise EnvironmentFailure("Source restoration deadline reached")
        return min(30,int(left))
    old = env.container_id
    if not re.fullmatch(r"[0-9a-f]{64}",old or ""):
        raise EnvironmentFailure("Missing immutable container ID")
    env.cleanup()
    existing = subprocess.check_output(["docker","ps","-aq","--no-trunc","--filter","id="+old],timeout=remaining())
    if existing.strip():
        raise EnvironmentFailure("Old container destruction is unconfirmed")
    pull_timeout = env.config.pull_timeout
    try:
        env.config.pull_timeout = remaining()
        env._start_container()  # uses the same pinned image and independently verifies live isolation.
    finally:
        env.config.pull_timeout = pull_timeout
    new = env.container_id
    if old == new or not re.fullmatch(r"[0-9a-f]{64}",new or ""):
        raise EnvironmentFailure("Replacement container identity is invalid")
    install_base(new,archive,base,remaining)
    if candidate["patch"]:
        subprocess.run(["docker","exec","-i","-w","/testbed",new,"git","apply","--binary","--whitespace=nowarn","-"],
                       input=candidate["patch"].encode(),check=True,timeout=remaining(),capture_output=True)
    remaining()
    stamp = DockerWorkspace(new,base).capture().stamp
    remaining()
    if stamp != candidate["workspace_stamp"]:
        raise EnvironmentFailure("Rebuilt HEAD, index or worktree patch differs from checkpoint")
    return stamp


def run_task(task, key, directory, *, options=None, run_id=None, fixture=False, study_policy=None, budget="0.99",
             formal_arm=None):
    import yaml
    from minisweagent import __version__, package_dir
    from minisweagent.agents.default import DefaultAgent
    from minisweagent.environments.docker import DockerEnvironment
    from minisweagent.exceptions import Submitted
    from scripts.deepseek_model import DeepSeekModel, MODEL
    from harness.decision import RECOVERY_POLICIES
    recovery = study_policy in RECOVERY_POLICIES

    if __version__ != "2.4.6":
        raise RuntimeError("Unexpected mini-SWE-agent version")
    config = yaml.safe_load((package_dir / "config/benchmarks/swebench.yaml").read_text())
    if config["environment"]["environment_class"] != "docker":
        raise RuntimeError("Upstream benchmark environment changed")
    image = f'{task["image"]}@{task["image_digest"]}'
    source = directory / "snapshot.git"
    git_snapshot(task, source)
    image_config = json.loads(subprocess.check_output(["docker", "image", "inspect", image]))[0]
    if image_config["Os"] != "linux" or image_config["Architecture"] != "amd64" or image_config["Config"].get("Volumes"):
        raise RuntimeError("Image platform or declared volumes violate the execution policy")

    class RecordedDocker(DockerEnvironment):
        tool_calls = 0

        def execute(self, action, cwd="", *, timeout=None):
            self.tool_calls += 1
            event = {"index": self.tool_calls, "command": action["command"], "time_unix": time.time()}
            start = time.monotonic()
            try:
                result = super().execute(action, cwd, timeout=timeout)
                event.update(returncode=result["returncode"], exception=result["exception_info"],
                             output_characters=len(result["output"]))
                return result
            except Submitted as submitted:
                event.update(returncode=0, submitted=True,
                             output_characters=len(submitted.messages[0].get("content", "")))
                raise
            finally:
                event["elapsed_seconds"] = round(time.monotonic() - start, 3)
                with (EVIDENCE / "tools.jsonl").open("a", encoding="utf-8") as out:
                    encoded = json.dumps(event, ensure_ascii=False)
                    out.write((encoded.replace(key, "[REDACTED]") if key else encoded) + "\n")

    class RecordedAgent(DefaultAgent):
        # Keep upstream step/query/execute/termination intact. Checkpoint at
        # every upstream save, including format errors and interrupted runs.
        def save(self, path=None, *extra_dicts):
            data = self.serialize(*extra_dicts)
            write_json(EVIDENCE / "trajectory.json", data, secret=key)
            return data

    def append_event(filename, event):
        text = json.dumps(event, ensure_ascii=False)
        with (EVIDENCE / filename).open("a", encoding="utf-8") as out:
            out.write((text.replace(key, "[REDACTED]") if key else text) + "\n")

    manager, environment, extra_env = None, RecordedDocker, {}
    transport = DeepSeekModel
    if formal_arm == "A":
        # Its original full-wire byte estimator is retained. Both arms have the
        # same cumulative service-token ceiling, including the next reservation.
        from harness.budget import BudgetManager
        manager = BudgetManager(calibrated=False)
    if options:
        from harness.budget import BudgetManager
        manager = BudgetManager(calibrated=options.calibrated_budget)
        if options.structured_tools:
            from harness.execution import StructuredDockerEnvironment
            environment = StructuredDockerEnvironment
            extra_env = {"record": lambda event: append_event("tools.jsonl", event),
                         "visible_feedback": options.visible_feedback, "recovery_mode":recovery}
    if fixture:
        from harness.fixture import ScriptedTransport
        if key or not options or not options.checkpoints:
            raise ValueError("Integration fixture requires checkpoints and a credential-free process")
        transport = ScriptedTransport
    def record_view(number, purpose, payload):
        with gzip.open(EVIDENCE / "request_views.jsonl.gz", "at", encoding="utf-8", compresslevel=3) as out:
            out.write(json.dumps({"call": number, "purpose": purpose, "payload": payload},
                                 ensure_ascii=False, separators=(",", ":")) + "\n")

    model = transport(api_key=key or "offline-fixture-credential",
                      ledger_path=EVIDENCE / ("synthetic_calls.jsonl" if fixture else "model_calls.jsonl"),
                      max_calls=1 if fixture else (49 if task["role"] == "smoke" else 50),
                      budget_cny=budget, budget_manager=manager, record_view=record_view if study_policy else None,
                          observation_template=config["model"]["observation_template"],
                          format_error_template=config["model"]["format_error_template"])
    # The original image may contain Git history and root-owned setup scripts.
    # Overlay an empty testbed and home. Only the isolated base Git tree is copied in.
    env_vars = {k: v for k, v in config["environment"]["env"].items() if k != "BASH_ENV"}
    env_vars.update(HOME="/root", CONDA_DEFAULT_ENV="testbed", CONDA_PREFIX="/opt/miniconda3/envs/testbed",
                    PATH="/opt/miniconda3/envs/testbed/bin:/opt/miniconda3/bin:/usr/local/bin:/usr/bin:/bin")
    env = environment(**extra_env, image=image, cwd="/testbed", executable="docker", env=env_vars, forward_env=[],
                         interpreter=["timeout", "-k", "2s", "45s", "bash", "-c"], timeout=50,
                         container_timeout="12m", run_args=[
                             "--rm", "--pull=never", "--network=none", "--read-only",
                             "--cap-drop=ALL", "--security-opt=no-new-privileges", "--pids-limit=256",
                             "--cpus=2", "--memory=4g", "--memory-swap=4g",
                             "--tmpfs", "/testbed:rw,exec,nosuid,nodev,size=1g",
                             "--tmpfs", "/tmp:rw,exec,nosuid,nodev,size=256m",
                             "--tmpfs", "/root:rw,nosuid,nodev,size=64m",
                             "--tmpfs", "/home:rw,nosuid,nodev,size=16m",
                             "--entrypoint", "/usr/bin/env",
                         ])
    container = env.container_id
    start = time.monotonic()
    status = {"instance_id": task["instance_id"], "base_commit": task["base_commit"], "image": image}
    if formal_arm:
        status.update(formal_arm=formal_arm, study_policy="full")
    result = ""
    try:
        inspect = json.loads(subprocess.check_output(["docker", "inspect", container]))[0]
        host = inspect["HostConfig"]
        if host["Privileged"] or host["NetworkMode"] != "none" or host["Binds"] or any(
            mount["Type"] != "tmpfs" for mount in inspect["Mounts"]
        ):
            raise RuntimeError("Container isolation check failed")
        archive = directory / "snapshot.tar"
        with tarfile.open(archive, "w") as stream:
            stream.add(source, arcname=".git")
        install_base(container,archive,task["base_commit"],lambda:90)
        agent_config = config["agent"] | {
            "step_limit": 50, "cost_limit": 0, "wall_time_limit_seconds": 480,
        }
        if options:
            from harness.runtime import RuntimeAgent
            from harness.checkpoint import CheckpointManager, DockerWorkspace
            checkpoint = (CheckpointManager.create(EVIDENCE / "checkpoint.json", run_id=run_id,
                          instance_id=task["instance_id"], base_commit=task["base_commit"],
                          workspace_id=container, redact=(key,) if key else ()) if options.checkpoints else None)
            capture = DockerWorkspace(container, task["base_commit"]).capture if checkpoint else None
            if recovery:
                capture = lambda: DockerWorkspace(env.container_id,task["base_commit"]).capture()
                env.restore_source = lambda candidate,seconds: restore_source(env,archive,task["base_commit"],candidate,seconds)
            context = None
            if study_policy:
                status["study_policy"] = study_policy
                if study_policy != "full":
                    from harness.context import make_policy
                    context = make_policy(study_policy, model, lambda e: append_event("context.jsonl", e))
            agent = RuntimeAgent(model, env, checkpoint=checkpoint, capture=capture, context=context,
                                 record=lambda e: append_event("events.jsonl", e),
                                 trajectory=lambda data: write_json(EVIDENCE / "trajectory.json", data, secret=key),
                                 **agent_config)
            status["runtime_options"] = vars(options)
        else:
            agent = RecordedAgent(model, env, **agent_config)
        try:
            info = agent.run(task["problem_statement"])
        finally:
            if options:
                status["termination"] = agent.outcome
        if fixture:
            if info.get("exit_status") != "CallLimit" or info.get("submission"):
                raise RuntimeError("Unexpected integration termination")
            # Explicit scoring input, kept separate from the model's empty submission.
            checkpoint.export_candidate(ROOT / "candidate-prediction" / "prediction.jsonl")
        result = info.get("submission") or ""
        status["exit_status"] = info.get("exit_status")
    except Exception as exc:
        status.update(exit_status=type(exc).__name__, error=str(exc)[:600])
        raise
    finally:
        try:
            status.update(tool_calls=env.tool_calls, model_calls=0 if fixture else model.calls,
                          cost_upper_cny="0" if fixture else str(model.cost_upper_cny),
                          elapsed_seconds=round(time.monotonic()-start, 3))
            if fixture:
                status.update(experiment="deterministic_fault_injection", synthetic_responses=model.calls)
            write_json(EVIDENCE / "status.json", status, secret=key)
            write_json(PREDICTION, {"instance_id": task["instance_id"], "model_name_or_path": MODEL,
                                    "model_patch": result}, secret=key)
            if formal_arm:
                from harness.checkpoint import DockerWorkspace
                from harness.delivery import deliver, idle_container
                delivery_started = time.monotonic()
                identity = dict(run_id=run_id, instance_id=task["instance_id"], base_commit=task["base_commit"],
                                workspace_id=container)
                delivery = deliver(arm=formal_arm, identity=identity, status=status, budget=model.budget_snapshot,
                                   prediction=json.loads(PREDICTION.read_bytes()), evidence=EVIDENCE, fallback=FALLBACK,
                                   capture=DockerWorkspace(container, task["base_commit"]).capture,
                                   idle=lambda: idle_container(container), secret=key)
                delivery["elapsed_seconds"] = round(time.monotonic() - delivery_started, 3)
                write_json(EVIDENCE / "delivery.json", delivery, secret=key)
        finally:
            if env.container_id:
                subprocess.run(["docker", "rm", "-f", env.container_id], check=True, stdout=subprocess.DEVNULL, timeout=30)
                env.container_id = None


def main():
    sys.path.insert(0, str(ROOT))
    from harness.adaptive import EVIDENCE_POLICIES
    from harness.decision import RECOVERY_POLICIES
    parser = argparse.ArgumentParser()
    parser.add_argument("instance_id")
    parser.add_argument("--runtime", action="store_true")
    parser.add_argument("--fixture", action="store_true", help="Offline synthetic model on the real isolated backend")
    parser.add_argument("--uncalibrated", action="store_true")
    parser.add_argument("--no-checkpoints", action="store_true")
    parser.add_argument("--plain-tools", action="store_true")
    parser.add_argument("--visible-feedback", action="store_true")
    parser.add_argument("--study-policy", choices=["full", "mask", "summary", "summary-2048", *EVIDENCE_POLICIES,
                                                  *RECOVERY_POLICIES])
    parser.add_argument("--budget", default="0.99")
    parser.add_argument("--formal-arm", choices=["A", "B"], help="Frozen baseline or Reliable Runtime with Full Context")
    args = parser.parse_args()
    task_id = args.instance_id
    if args.formal_arm:
        if (any((args.runtime,args.fixture,args.study_policy,args.uncalibrated,args.no_checkpoints,args.plain_tools,
                 args.visible_feedback)) or not Decimal("0.05") <= Decimal(args.budget) <= Decimal("0.99")):
            parser.error("Formal arms use frozen settings and a registered budget")
        args.runtime = args.formal_arm == "B"
        args.visible_feedback = args.runtime
        args.study_policy = "full"
    elif args.study_policy:
        if args.study_policy in RECOVERY_POLICIES and (args.plain_tools or args.no_checkpoints):
            parser.error("Recovery requires structured Docker and checkpoints")
        if not args.runtime or args.fixture or not Decimal("0.05") <= Decimal(args.budget) <= Decimal("0.99"):
            parser.error("Invalid study profile or task budget")
    elif args.budget != "0.99":
        parser.error("Budget allocation requires a study profile")
    if not args.runtime and any((args.fixture, args.uncalibrated, args.no_checkpoints,
                                 args.plain_tools, args.visible_feedback)):
        parser.error("Optional runtime controls require --runtime")
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("RUNNER_OS") != "Linux":
        raise SystemExit("Inference is restricted to the Ubuntu Actions job")
    key = os.environ.pop("DEEPSEEK_API_KEY", "")
    if key and args.fixture:
        raise SystemExit("The fixture requires a credential-free process")
    if not key and not args.fixture:
        raise SystemExit("DEEPSEEK_API_KEY is missing")
    run_id = f'{os.environ["GITHUB_RUN_ID"]}-{os.environ["GITHUB_RUN_ATTEMPT"]}'
    options = None
    start = time.monotonic()
    from scripts.study_tasks import lookup
    task = lookup(task_id, formal=True) if args.formal_arm else lookup(task_id, study=bool(args.study_policy))
    EVIDENCE.mkdir(exist_ok=True)
    if PREDICTION.exists() or (args.formal_arm and FALLBACK.exists()) or any(
            p.name not in {"resources.csv","probe.jsonl"} for p in EVIDENCE.iterdir()):
        raise SystemExit("Refusing to replace a previous task run")
    with tempfile.TemporaryDirectory(prefix="mini-control-") as temporary:
        # Remove CI credentials before any imports or subprocess. Docker and
        # Git use a fresh home with no credential helpers configured by checkout.
        path = os.environ["PATH"]
        os.environ.clear()
        os.environ.update(PATH=path, HOME=temporary, LANG="C.UTF-8", GIT_TERMINAL_PROMPT="0",
                          GIT_CONFIG_NOSYSTEM="1", MSWEA_SILENT_STARTUP="1",
                          MSWEA_GLOBAL_CONFIG_DIR=str(Path(temporary) / "mini-config"))
        def interrupted(_signum, _frame):
            raise InterruptedError("Controller was terminated")
        signal.signal(signal.SIGTERM, interrupted)
        try:
            if args.runtime:
                from harness.runtime import RuntimeOptions
                options = RuntimeOptions(not args.uncalibrated, not args.no_checkpoints,
                                         not args.plain_tools, args.visible_feedback)
            run_task(task, key, Path(temporary), options=options, run_id=run_id, fixture=args.fixture,
                     study_policy=args.study_policy, budget=args.budget, formal_arm=args.formal_arm)
        except Exception as exc:
            if not (EVIDENCE / "status.json").exists():
                write_json(EVIDENCE / "status.json", {"instance_id": task_id, "exit_status": type(exc).__name__,
                           "error": str(exc)[:600], "elapsed_seconds": round(time.monotonic()-start, 3)}, secret=key)
            # Error bodies can include request echoes. No traceback in the Actions console.
            raise SystemExit(f"Isolated inference failed ({type(exc).__name__}); see private evidence") from None


if __name__ == "__main__":
    main()
