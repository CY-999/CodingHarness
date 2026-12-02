"""Full-context recovery modes. Decisions use only preceding local receipts and sealed run state."""
from decimal import Decimal
import hashlib
import json
import re


RECOVERY_POLICIES = ("execution-recovery", "decision-recovery")
EMPTY_PATCH = hashlib.sha256(b"").hexdigest()


def pytest_result(test, exits, output, *, command_prefix=""):
    """A pytest-shaped command can fail before pytest itself executes."""
    if not test.get("invocation") or not exits:
        return "unattributed"
    # A prior heredoc, Python program or other operand can print an unrelated
    # traceback. Only simple directory changes before the test are attributable.
    if command_prefix.strip() and not re.fullmatch(
            r"(?:\s*cd\s+[/\w.][\w./-]*\s*&&\s*)+", command_prefix):
        return "outcome_unverified"
    code = exits[0]
    if code and re.search(r"(?m)^(?:[^\n]*python[\d.]*:\s+No module named ['\"]?pytest['\"]?|"
                          r"(?:[^\n]*:\s+)?pytest:\s+(?:command )?not found)\s*$", output):
        return "launcher_missing"
    if code and re.search(r"(?m)^(?:E\s+)?(?:ModuleNotFoundError|ImportError):", output):
        return "dependency_error"
    if code and re.search(r"(?im)(?:^_{2,} ERROR collecting |errors? during collection|"
                          r"^ERROR: (?:file or directory not found|not found):)", output):
        return "collection_error"
    if code == 5:
        return "no_tests_collected"
    if code == 1 and re.search(r"(?im)\b\d+ failed\b[^\n]*\bin [.\d]+s", output):
        return "assertion_failed" if re.search(r"(?m)^E\s+assert\b|\bAssertionError\b", output) else "test_failed"
    if code == 0 and re.search(r"(?im)\b[1-9]\d* passed\b[^\n]*\bin [.\d]+s", output):
        return "local_pass"
    return "process_error" if code else "outcome_unverified"


def decision_budget(budget, seconds):
    return {"calls_left":max(0,budget["max_calls"]-budget["calls"]), "seconds_left":max(0,int(seconds)),
            "cny_left":str(max(Decimal(0),Decimal(budget["budget_cny"])-Decimal(budget["cost_upper_cny"])))}


class RecoveryView:
    """Append at most one note per condition. The execution-only arm sends all original messages verbatim."""
    def __init__(self, name):
        if name not in RECOVERY_POLICIES:
            raise ValueError("Unknown recovery policy")
        self.name = name

    def snapshot(self):
        return {"policy":self.name, "version":1}

    def restore(self, state):
        if self.snapshot() != state:
            raise ValueError("Recovery policy differs from checkpoint")

    def select(self, messages):
        if self.name == "execution-recovery":
            return messages
        result, seen, attempts = [], set(), set()
        stamp, unchanged, repeats = None, 0, 0
        commands = {}
        for message in messages:
            if message["role"] == "assistant":
                commands = {}
                for call in message.get("tool_calls",[]):
                    try:
                        command = json.loads(call["function"]["arguments"])["command"]
                    except (KeyError, TypeError, ValueError):
                        continue
                    if isinstance(command,str):
                        commands[call["id"]] = command
            if message["role"] != "tool":
                result.append(message)
                continue
            extra = message.get("extra",{})
            current = extra.get("workspace_patch_sha256")
            if current:
                if stamp != current:
                    attempts.clear()
                    unchanged = repeats = 0
                stamp = current
                unchanged += 1
            cmd = commands.get(message["tool_call_id"],"")
            if current and cmd:
                identity = (cmd,message.get("content"),extra.get("returncode"))
                repeats += identity in attempts
                attempts.add(identity)
            kind = extra.get("pytest_result")
            limit = extra.get("decision_budget") or {}
            note = label = None
            if kind in {"launcher_missing","dependency_error","collection_error","no_tests_collected"} and "blocked_test" not in seen:
                label = "blocked_test"
                note = (f"Local test evidence: {kind}. No target assertion is verified by this receipt. "
                        "Consider a smaller executable reproduction or the project's available test runner.")
            elif current and limit and "delivery_window" not in seen and (
                    limit["calls_left"] <= 8 or limit["seconds_left"] <= 75 or Decimal(limit["cny_left"]) <= Decimal("0.05")):
                label = "delivery_window"
                candidate = "A nonempty worktree patch exists" if current != EMPTY_PATCH else "The measured worktree patch is empty"
                note = (f"{candidate}; {limit['calls_left']} calls and {limit['seconds_left']} seconds remain at this boundary. "
                        "Choose whether a focused check, an edit, or explicit submission is the best use of the remaining budget.")
            elif current and unchanged >= 5 and repeats >= 1 and "stalled" not in seen:
                label = "stalled"
                note = ("At least five completed batches share this worktree patch and a command returned the same output. "
                        "Consider a different test, source location, or decision instead of repeating this path.")
            if note:
                seen.add(label)
                message = dict(message,content=message["content"] + f"\n[Decision state {label}] " + note)
            result.append(message)
        return result
