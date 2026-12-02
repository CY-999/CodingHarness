"""Observe Bash actions inside the pinned Docker backend, never on the controller."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import json
import os
import re
import secrets
import selectors
import subprocess
import time

from minisweagent.environments.docker import DockerEnvironment
from minisweagent.exceptions import Submitted
from .decision import pytest_result


class ToolTimeout(RuntimeError):
    """The container deadline or the controller's Docker transport deadline elapsed."""


class EnvironmentFailure(RuntimeError):
    """The controller could not confirm a completed execution inside the container."""


# Positive grammar for attribution. Other shell programs still run verbatim.
# A quoted heredoc body is data and can contain arbitrary Python or shell-like text.
WORD = r"[a-zA-Z0-9_./:@%+=,-]+"
HEREDOC = re.compile(rf"(?:cd {WORD} && )?(?:python(?:3)? -|cat > ?{WORD}) <<'([a-zA-Z_]\w*)'")
SAFE_STAGE = re.compile(rf"{WORD}(?:[ \t]+(?:{WORD}|2>&1))*")
PREFIX = re.compile(rf"(?:cd|rm|mkdir) +{WORD}(?: +{WORD})*")
COUNT = re.compile(r"\b(\d+) (passed|failed|errors?|skipped|xfailed|xpassed|deselected|warnings?)\b")


@dataclass(frozen=True)
class Pipeline:
    start: int
    stages: tuple[str, ...]


def final_pipeline(command: str) -> Pipeline | None:
    """Recognize a final literal pipeline; never parse nested commands heuristically."""
    lines = command.rstrip(" \t\n").split("\n")
    delimiter = None
    for line in lines[:-1]:
        if delimiter:
            if line == delimiter:
                delimiter = None
            continue
        match = HEREDOC.fullmatch(line.strip())
        if match:
            delimiter = match[1]
        elif line.strip() and not PREFIX.fullmatch(line.strip()):
            return None
    if delimiter:
        return None
    segments = lines[-1].split("&&")
    if any(not PREFIX.fullmatch(part.strip()) for part in segments[:-1]):
        return None
    tail = segments[-1]
    stages = tuple(s.strip() for s in tail.split("|"))
    if not all(SAFE_STAGE.fullmatch(s) for s in stages):
        return None
    # Shell keywords, state-changing builtins and exec would invalidate attribution.
    # Instrument literal test invocations and simple pipelines of external utilities.
    programs = [s.split()[0] for s in stages]
    if any(p not in {"python", "python3", "pytest", "head", "tail", "cat", "grep",
                     "sed", "wc", "ls", "true", "false", "printf", "sleep"} for p in programs):
        return None
    start = sum(len(line) + 1 for line in lines[:-1]) + len(lines[-1]) - len(tail)
    return Pipeline(start, stages)


def test_evidence(plan: Pipeline | None, codes: list[int] | None, output: str) -> dict:
    result = {"state": "unknown", "scope": "unknown", "source": "unknown", "counts": {}}
    if plan is None or codes is None:
        return result
    args = plan.stages[0].split()
    if args[:1] == ["pytest"]:
        args = args[1:]
    elif args[:3] in (["python", "-m", "pytest"], ["python3", "-m", "pytest"]):
        args = args[3:]
    else:
        return result
    # Attribute stdout counts only for transparent head/tail filters; shell exit
    # information remains available separately for every recognized stage.
    if any(not re.fullmatch(r"(?:head|tail)(?: -(?:n )?\d+)?", s) for s in plan.stages[1:]):
        return result
    result["source"] = "pytest process exit; optional observed summary"
    result["invocation"] = plan.stages[0]
    args = [arg for arg in args if arg != "2>&1"]
    if all(not arg.startswith("-") or arg in {"-q", "-v", "-s", "-x", "--disable-warnings"} for arg in args):
        targets = [arg for arg in args if not arg.startswith("-")]
        result["scope"] = targets or "pytest discovery; collected scope unknown"
    # Earlier compound-command operands or a heredoc program can print their own
    # summaries. The first stage's PIPESTATUS is attributed even in that case.
    for line in reversed(output.splitlines() if plan.start == 0 else []):
        counts = COUNT.findall(line)
        # Only report pytest's timed terminal summary, not echoed diagnostics or source.
        if counts and re.fullmatch(r"\s*=?[= ]*\d+ [\w ,.-]+ in [\d.]+s(?: \([\d:]+\))?[= ]*", line):
            result["counts"] = {label.rstrip("s") if label.startswith("error") else label: int(n)
                                for n, label in counts}
            break
    counts = result["counts"]
    if counts.get("error"):
        result["state"] = "error" if codes[0] else "unknown"
    elif codes[0] == 1:
        result["state"] = "failed"
    elif codes[0] == 0 and counts.get("passed") and not counts.get("failed"):
        result["state"] = "passed"
    return result


def _program(command: str, plan: Pipeline | None, token: str) -> str:
    if plan is None:
        return command
    # Both expansions must happen in the same simple command before Bash
    # overwrites PIPESTATUS. Group only the last && operand, so skipped tests
    # cannot acquire the exit status of an earlier failed prerequisite.
    tail = command[plan.start:].rstrip()
    return (command[:plan.start] + " { " + tail + "\n"
            + 'set -- "$?" "${PIPESTATUS[@]}"\n'
            + f'builtin printf "\\036{token}:pipe:%s\\037" "$*" >&2\n'
            + 'builtin exit "$1"\n}')


def _collect(argv: list[str], timeout: float) -> tuple[int, list[tuple[str, bytes]], bool]:
    """Drain both CLI pipes on Linux in arrival order. Retain partial timeout output."""
    if os.name != "posix":
        raise EnvironmentFailure("Docker action collection requires the Linux controller")
    chunks = []
    size = 0
    deadline = time.monotonic() + timeout
    timed_out = False
    with subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        try:
            with selectors.DefaultSelector() as streams:
                streams.register(proc.stdout, selectors.EVENT_READ, "stdout")
                streams.register(proc.stderr, selectors.EVENT_READ, "stderr")
                while streams.get_map():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        timed_out = True
                        break
                    for key, _ in streams.select(remaining):
                        chunk = os.read(key.fd, 65536)
                        if not chunk:
                            streams.unregister(key.fileobj)
                            continue
                        size += len(chunk)
                        if size > 16 * 1024 * 1024:
                            raise EnvironmentFailure("Tool output exceeded 16 MiB evidence limit")
                        chunks.append((key.data, chunk))
            if not timed_out:
                try:
                    proc.wait(timeout=max(0, deadline - time.monotonic()))
                except subprocess.TimeoutExpired:
                    timed_out = True
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
    return proc.returncode, chunks, timed_out


def _decode(chunks, token):
    """Remove protocol frames only from stderr, even across OS read boundaries."""
    raw_err = b"".join(data for name, data in chunks if name == "stderr")
    frames = list(re.finditer(rb"\x1e" + token.encode() + rb":(pipe|done):([0-9 ]+)\x1f", raw_err))
    offset = 0
    cleaned = []
    for name, data in chunks:
        if name == "stderr":
            end = offset + len(data)
            pieces = []
            pos = offset
            for frame in frames:
                if frame.end() <= pos or frame.start() >= end:
                    continue
                pieces.append(raw_err[pos:max(pos, frame.start())])
                pos = min(end, frame.end())
            pieces.append(raw_err[pos:end])
            data = b"".join(pieces)
            offset = end
        cleaned.append((name, data))
    def stream(name=None):
        return b"".join(data for key, data in cleaned if name is None or name == key).decode("utf-8", "replace")
    return stream(), stream("stdout"), stream("stderr"), [(f[1], list(map(int, f[2].split()))) for f in frames]


class StructuredDockerEnvironment(DockerEnvironment):
    def __init__(self, *, record: Callable[[dict], None], visible_feedback: bool = False, recovery_mode=False, **kwargs):
        self.record = record
        self.visible_feedback = visible_feedback
        self.tool_calls = 0
        self.last_event = None
        self.recovery_mode = recovery_mode
        self.recover_timeout = None
        self.uncertain_workspace = False
        super().__init__(**kwargs)

    def _start_container(self):
        conf = self.config
        flags = {"--rm", "--pull=never", "--network=none", "--read-only", "--cap-drop=ALL",
                 "--security-opt=no-new-privileges"}
        args = iter(conf.run_args)
        seen = set()
        for flag in args:
            if flag in flags:
                seen.add(flag)
            elif flag == "--tmpfs":
                if not re.fullmatch(r"/(?:tmp|root|home|testbed):[a-z0-9=,]+", next(args, "")):
                    raise ValueError("Unexpected tmpfs mount")
            elif flag == "--entrypoint" and next(args, "") == "/usr/bin/env":
                continue
            elif not re.fullmatch(r"--(?:cpus|memory|memory-swap|pids-limit)=[0-9.]+[kmg]?", flag):
                raise ValueError("Unexpected Docker run option")
        if flags != seen or conf.executable != "docker" or conf.forward_env:
            raise ValueError("Unsafe Docker execution profile")
        if set(conf.env) - {"PATH", "HOME", "CONDA_DEFAULT_ENV", "CONDA_PREFIX", "PAGER", "MANPAGER", "LESS",
                            "PIP_PROGRESS_BAR", "TQDM_DISABLE", "LANG", "LC_ALL"}:
            raise ValueError("Environment variable outside the container allowlist")
        if not re.fullmatch(r"timeout -k [1-9]\d*s [1-9]\d*s bash -c", " ".join(conf.interpreter)):
            raise ValueError("Expected the time-limited Bash interpreter")
        super()._start_container()
        try:
            state = json.loads(subprocess.check_output(["docker", "inspect", self.container_id], timeout=10))[0]
            hc = state["HostConfig"]
            if (hc["NetworkMode"] != "none" or hc["Privileged"] or not hc["ReadonlyRootfs"] or hc["Binds"]
                    or "ALL" not in hc["CapDrop"] or any(m["Type"] != "tmpfs" for m in state["Mounts"])):
                raise EnvironmentFailure("Live Docker container failed isolation checks")
        except BaseException:
            self.cleanup()
            raise

    def cleanup(self):
        container_id = getattr(self, "container_id", None)
        if container_id:
            subprocess.run(["docker", "rm", "-f", container_id], check=True, capture_output=True, timeout=30)
            self.container_id = None

    def execute(self, action: dict, cwd: str = "", *, timeout: int | None = None) -> dict:
        if not isinstance(action, dict) or not isinstance(action.get("command"), str):
            raise ValueError("Expected one Bash command")
        command = action["command"]
        if not command.strip() or "\x00" in command:
            raise ValueError("Invalid Bash command")
        self.tool_calls += 1
        started = time.monotonic()
        event = {"index": self.tool_calls, "command": command, "cwd": cwd or self.config.cwd,
                 "time_unix": time.time(), "status": "environment_failure", "returncode": None,
                 "stdout": "", "stderr": "", "timed_out": False, "timeout_source": None,
                 "completion_confirmed": False, "docker_returncode": None, "pipeline": None,
                 "test": test_evidence(None, None, ""), "visible_feedback": ""}
        try:
            if not self.container_id:
                raise EnvironmentFailure("Docker container is unavailable")
            token = secrets.token_hex(16)
            plan = final_pipeline(command)
            program = _program(command, plan, token)
            # This outer shell is inside the same time-limited Docker exec.
            # The frame distinguishes a command that exits 124 from a deadline.
            outer = f'"$@"\nr=$?\nbuiltin printf "\\036{token}:done:%s\\037" "$r" >&2\nexit "$r"'
            args = ["docker", "exec", "-w", event["cwd"]]
            for key, value in self.config.env.items():
                args.extend(["-e", f"{key}={value}"])
            args.extend([self.container_id, "timeout", "--verbose", *self.config.interpreter[1:],
                         outer, "harness", "bash", "-c", program])
            rc, chunks, expired = _collect(args, timeout if timeout is not None else self.config.timeout)
            output, stdout, stderr, frames = _decode(chunks, token)
            done = [codes for kind, codes in frames if kind == b"done"]
            event.update(stdout=stdout, stderr=stderr, docker_returncode=rc)
            if expired or (not done and rc in (124, 137) and re.search(r"(?m)^timeout: sending signal ", stderr)):
                event.update(status="tool_timeout", timed_out=True,
                             timeout_source="controller_transport" if expired else "container_deadline")
                if self.recovery_mode:
                    self.uncertain_workspace = True
                if self.recovery_mode and self.recover_timeout:
                    try:
                        recovery = self.recover_timeout(event)
                    except ToolTimeout:
                        raise
                    except Exception as error:
                        event["recovery_failure_type"] = type(error).__name__
                        raise ToolTimeout("Could not verify a clean replacement workspace") from error
                    self.uncertain_workspace = False
                    event.update(status="timeout_recovered", recovery=recovery, returncode=124)
                    note = ("\n[harness timeout] The command did not finish. The old task container and its processes "
                            "were removed; a fresh isolated container now matches the last complete source checkpoint. "
                            "Temporary files, ignored build outputs and changes from this interrupted command were discarded. "
                            "Choose a narrower validation or another next action within the original limits.")
                    event["visible_feedback"] = note
                    return {"output":output+note,"returncode":124,"exception_info":"RecoveredToolTimeout",
                            "extra":{"recovered_timeout":True}}
                raise ToolTimeout("Docker transport deadline" if expired else "Container command deadline")
            if done != [[rc]]:
                raise EnvironmentFailure("Docker exec ended without a matching completion frame")
            event.update(completion_confirmed=True, returncode=rc)
            stages = [codes for kind, codes in frames if kind == b"pipe"]
            codes = None
            if plan and len(stages) == 1 and stages[0][:1] == [rc] and len(stages[0]) == len(plan.stages) + 1:
                codes = stages[0][1:]
                event["pipeline"] = {"stages": list(plan.stages), "returncodes": codes}
            event.update(status="completed", test=test_evidence(plan, codes, output))
            result = {"output": output, "returncode": rc, "exception_info": ""}
            local_state = event["test"]["state"]
            if self.recovery_mode:
                classification = pytest_result(event["test"],codes,output,
                                               command_prefix=command[:plan.start] if plan else "")
                # Preserve the Full control's observation. The more specific receipt is
                # controller metadata; only RecoveryView may add a decision intervention.
                event["pytest_result"] = classification
                result["extra"] = {"pytest_result":classification}
            self._check_finished(result)
            if self.visible_feedback:
                note = json.dumps({"pipeline_exit": codes, "local_test": local_state}, separators=(",", ":"))
                event["visible_feedback"] = "\n[harness] " + note
                result["output"] += event["visible_feedback"]
            return result
        except Submitted:
            event["status"] = "submitted"
            raise
        except (OSError, subprocess.SubprocessError) as error:
            raise EnvironmentFailure(type(error).__name__) from error
        finally:
            event["elapsed_seconds"] = round(time.monotonic() - started, 4)
            self.last_event = event
            self.record(event)
