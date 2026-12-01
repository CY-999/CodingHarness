"""Summarize private baseline runs offline. Never open patches or evaluation logs."""

import argparse
import csv
from collections import Counter
from datetime import datetime
from decimal import Decimal
import hashlib
from importlib.metadata import distribution
import json
from pathlib import Path
import re
import posixpath
import shlex

from tokenizers import Tokenizer


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def read_lines(path):
    if not path.is_file():
        return []
    return [json.loads(row) for row in path.read_text(encoding="utf-8").splitlines() if row.strip()]


def prompt_prefixes(messages, tokenizer):
    """Match sent prefixes from measured UTF-8 wire bytes without including trace extras."""
    sizes, tokens, prefixes = Counter(), Counter(), {}
    for msg in messages:
        if msg["role"] == "exit":
            break
        wire_msg = {k: v for k, v in msg.items() if k in {"role", "content", "tool_call_id", "tool_calls"}}
        wire = json.dumps(wire_msg, ensure_ascii=False, separators=(",", ":"))
        role = msg["role"]
        sizes[role] += len(wire.encode())
        tokens[role] += len(tokenizer.encode(wire, add_special_tokens=False).ids)
        prefixes[tuple(sorted(sizes.items()))] = dict(tokens)
    return prefixes


def ledger(path, prefixes):
    events = read_lines(path)
    reserved = {r["call"]: r for r in events if r["event"] == "reserved"}
    settled = {r["call"]: r for r in events if r["event"] == "settled"}
    unknown = [n for n in reserved if n not in settled]
    metered = Counter()
    steps = []
    total_proxy = Counter()
    unknown_upper = sum((Decimal(reserved[n]["reserve_cny"]) for n in unknown), Decimal(0))
    known_upper = Decimal(0)
    lower = Decimal(0)
    upper = Decimal(0)
    for n, result in sorted(settled.items()):
        usage = result["usage"]
        for k in ("prompt_tokens", "completion_tokens", "prompt_cache_hit_tokens", "prompt_cache_miss_tokens"):
            metered[k] += usage[k]
        cap = Decimal(result["cost_upper_cny"])
        known_upper += cap
        estimate = result.get("cost_estimate_cny")
        lower += Decimal(estimate) if estimate is not None else cap / 2
        upper += Decimal(estimate) if estimate is not None else cap
        row = {"call": n, "returned_model": result.get("response_model"), "finish": result.get("finish_reason"),
               "input": usage["prompt_tokens"], "output": usage["completion_tokens"]}
        proxy = prefixes.get(tuple(sorted(reserved[n]["prompt_message_bytes_by_role"].items())))
        if proxy is not None:
            total_proxy.update(proxy)
            row["proxy_message_tokens_by_role"] = proxy
            row["proxy_minus_billed_input"] = sum(proxy.values()) - row["input"]
        steps.append(row)
    return {
        "ledger_present": path.is_file(), "reserved_attempts": len(reserved), "settled_calls": len(settled),
        "unsettled_call_numbers": unknown, "unsettled_reserve_cny": str(unknown_upper),
        "unsettled_details": [{k: r.get(k) for k in ("call", "error_type", "detail")}
                              for r in events if r["event"] == "unknown_charge"],
        "verified_usage": dict(metered), "estimated_cny_range": [str(lower), str(upper + unknown_upper)],
        "budget_upper_cny": str(known_upper + unknown_upper),
        "peak_billed_input_tokens": max((s["input"] for s in steps), default=None),
        "proxy_prompt_coverage": sum("proxy_message_tokens_by_role" in s for s in steps),
        "cumulative_estimated_role_share": {r: round(v / total_proxy.total(), 4) for r, v in total_proxy.items()},
        "steps": steps,
    }


def repeated(groups):
    return {k: indices for k, indices in groups.items() if len(indices) > 1}


def simple_segments(command):
    """Split only unquoted && and pipes. Skip substitutions, control flow and heredocs."""
    if "<<" in command or "$" in command or "`" in command:
        return []
    parts = []
    quote = ""
    start = i = 0
    command = command.strip()
    while i < len(command):
        char = command[i]
        if char == "\\" and quote != "'":
            i += 2
            continue
        if quote:
            if char == quote:
                quote = ""
        elif char in "\"'":
            quote = char
        elif command.startswith(">&", i):
            i += 2  # e.g. 2>&1, not a job-control ampersand
            continue
        elif command.startswith("&&", i) or char == "|":
            if command.startswith("||", i) or command.startswith("|&", i):
                return []
            op = "&&" if char == "&" else "|"
            parts.append((command[start:i].strip(), op))
            i += len(op)
            start = i
            continue
        elif char in "\n;&()#":
            return []
        i += 1
    if quote:
        return []
    parts.append((command[start:].strip(), ""))
    cwd = "/testbed"
    result = []
    for n, (segment, op) in enumerate(parts):
        # Strip common trailing log redirects only; do not interpret arbitrary shell grammar.
        simple = re.sub(r"(?:\s+(?:[12]?>/dev/null|2>&1))+$", "", segment)
        try:
            words = shlex.split(simple)
        except ValueError:
            return []
        if not words or words[0] in {"if", "for", "while", "until", "case", "{", "function"}:
            return []
        if words[0] == "cd":
            if n or op != "&&" or len(words) != 2 or not re.fullmatch(r"[\w./-]+", words[1]):
                break
            cwd = posixpath.normpath(posixpath.join(cwd, words[1]))
        else:
            result.append((cwd, segment, words, op))
    return result


def explicit_read_paths(cwd, words):
    reader, *args = words
    if any("<" in word or ">" in word for word in args):
        return []  # e.g. cat source.py > dest.py; dest is never a read target
    if reader not in {"cat", "head", "tail", "nl", "sed", "grep", "rg"}:
        return []
    if reader == "sed" and any(w.startswith(("-i", "--in-place")) for w in args):
        return []
    # Whitelist common flag-only switches and consume recognized flag arguments.
    args = iter(args)
    operands = []
    pattern_given = False
    for word in args:
        if word == "--":
            operands.extend(args)
            break
        if word in {"-n", "-c"} and reader in {"head", "tail"}:
            next(args, None)
        elif word == "-e" and reader in {"grep", "rg", "sed"}:
            pattern_given = True
            next(args, None)
        elif word in {"-g", "--glob", "-A", "-B", "-C", "-m"} and reader in {"rg", "grep"}:
            next(args, None)
        elif word.startswith("-"):
            if not re.fullmatch(r"-(?:[rnwiIHFlEvcbN]+|\d+|[ncABCm]\d+)", word):
                return []
        else:
            operands.append(word)
    if reader in {"grep", "rg", "sed"} and not pattern_given:
        operands = operands[1:]
    paths = []
    for operand in operands:
        if re.fullmatch(r"[\w./-]+\.(?:py|rst|toml|cfg|ini|txt|md|yaml|yml|json)", operand):
            path = posixpath.normpath(posixpath.join(cwd, operand))
            if path.startswith("/testbed/"):
                paths.append(path[len("/testbed/"):])
    return paths


def tool_analysis(tools, messages):
    commands, reads, tests, duplicate_observations = {}, {}, {}, {}
    failures, test_evidence, unparsed = [], [], []
    observations = {}
    for idx, msg in enumerate((m for m in messages if m.get("role") == "tool"), 1):
        observations[msg.get("tool_call_id")] = msg.get("content") or ""
        key = hashlib.sha256((msg.get("content") or "").encode()).hexdigest()[:16]
        duplicate_observations.setdefault(key, []).append(idx)
    actions = []
    for step, msg in enumerate((m for m in messages if m["role"] == "assistant"), 1):
        for a in msg.get("extra", {}).get("actions", []):
            actions.append((step, a["command"], a.get("tool_call_id")))
    read_evidence = {}
    for e in tools:
        i, command = e["index"], e["command"]
        sig = hashlib.sha256(command.strip().encode()).hexdigest()[:16]
        commands.setdefault(sig, []).append(i)
        if e.get("returncode") not in (0, None) or e.get("exception"):
            failures.append(i)
        evidence = {"tool_index": i, "whole_command_returncode": e.get("returncode")}
        observed = ""
        if 1 <= i <= len(actions) and actions[i-1][1] == command:
            step, _, call_id = actions[i-1]
            observed = observations.get(call_id, "")
            evidence["assistant_turn"] = step
            if observed:
                evidence["observation_sha256_prefix"] = hashlib.sha256(observed.encode()).hexdigest()[:16]
                evidence["rendered_chars"] = len(observed)
        segments = simple_segments(command)
        if not segments:
            unparsed.append(i)
        for cwd, segment, words, op in segments:
            for path in set(explicit_read_paths(cwd, words)):
                if i not in reads.setdefault(path, []):
                    reads[path].append(i)
                read_evidence.setdefault(path, []).append({
                    **evidence, "reader": words[0],
                    "read_segment_sha256_prefix": hashlib.sha256(segment.encode()).hexdigest()[:16],
                })
            python = re.fullmatch(r"python(?:[23](?:\.\d+)?)?", words[0])
            if (words[0] in {"pytest", "py.test", "tox", "./bin/test"}
                or (python and words[1:3] in (["-m", "pytest"], ["-m", "unittest"], ["manage.py", "test"]))):
                # Compare complete lexical invocations in the same working directory.
                key = hashlib.sha256((cwd+"\n"+segment).encode()).hexdigest()[:16]
                tests.setdefault(key, []).append(i)
                summaries = re.findall(r"\b\d+ (?:failed|passed|errors?|deselected|skipped|xfailed|xpassed)\b",
                                       observed, flags=re.IGNORECASE)
                test_evidence.append({**evidence, "invocation_sha256_prefix": key, "piped": op == "|",
                                      "summary_markers_in_observation": list(dict.fromkeys(summaries))})
    return {"count": len(tools), "nonzero_or_exception_tool_indices": failures,
            "repeated_exact_command_indices": repeated(commands), "repeated_file_read_candidates": repeated(reads),
            "repeated_read_evidence": {p: read_evidence[p] for p in repeated(reads)},
            "recognized_test_invocations": test_evidence, "unparsed_complex_commands": unparsed,
            "repeated_exact_test_command_indices": repeated(tests),
            "repeated_identical_tool_message_indices": repeated(duplicate_observations)}


def resources(path, disk_field, mem_field):
    if not path.is_file():
        return None
    with path.open(encoding="utf-8", newline="") as f:
        samples = list(csv.DictReader(f))
    if not samples:
        return None
    disk = [int(row[disk_field]) for row in samples]
    memory = [int(row[mem_field]) for row in samples]
    return {"sample_count": len(samples), "start_disk_free_bytes": disk[0],
            "min_disk_free_bytes": min(disk), "peak_disk_growth_bytes": disk[0] - min(disk),
            "min_mem_available_kib": min(memory)}


def elapsed(start, end):
    return (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds()


def summarize(folder, tokenizer):
    inf = folder / "inference-evidence"
    if not inf.is_dir() and not (folder / "evaluation").is_dir():
        meta = read_json(folder / "github-run.json")
        if not any(j["name"] == "inference" for j in meta.get("jobs", [])):
            raise ValueError(f"Not a baseline run: {folder}")
    ev = folder / "evaluation" / "evidence"
    status = read_json(inf / "status.json")
    github = read_json(folder / "github-run.json")
    messages = read_json(inf / "trajectory.json").get("messages", [])
    model = ledger(inf / "model_calls.jsonl", prompt_prefixes(messages, tokenizer))
    probe = ledger(inf / "probe.jsonl", {})
    jobs = []
    for job in github.get("jobs", []):
        start, end = job.get("started_at") or job.get("startedAt"), job.get("completed_at") or job.get("completedAt")
        jobs.append({"name": job["name"], "conclusion": job.get("conclusion"),
                     "seconds": elapsed(start, end) if start and end else None})
    official = read_json(ev / "outcome.json")
    start, end = github.get("created_at"), github.get("updated_at")
    return {"run": folder.name, "instance_id": status.get("instance_id") or official.get("instance_id"),
            "jobs": jobs, "workflow_seconds": elapsed(start, end) if start and end else None,
            "exit_status": status.get("exit_status"), "controller_error": status.get("error"),
            "inference_seconds": status.get("elapsed_seconds"), "official": official,
            "model": model, "probe": probe, "tools": tool_analysis(read_lines(inf / "tools.jsonl"), messages),
            "resources": {"inference": resources(inf / "resources.csv", "free_bytes", "mem_available_kib"),
                          "evaluation": resources(ev / "resources.csv", "docker_fs_free_bytes", "host_mem_available_kib")}}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("runs", type=Path, nargs="+")
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    if len(set(d.resolve() for d in args.runs)) != len(args.runs):
        p.error("Duplicate run folder")
    vocab = distribution("litellm").locate_file("litellm/litellm_core_utils/tokenizers/anthropic_tokenizer.json")
    tokenizer = Tokenizer.from_file(str(vocab))
    runs = [summarize(d, tokenizer) for d in args.runs]
    logs = [r[stage] for r in runs for stage in ("model", "probe")]
    totals = Counter()
    for log in logs:
        totals.update(log["verified_usage"])
    result = {
        "method": {"usage": "Provider-reported counters on settled requests only; probe included in totals.",
                   "role_share": "Local Anthropic proxy tokenizer on each transmitted message's compact JSON. Cumulative message-token shares over matched request histories; includes assistant tool arguments and tool outputs. Omits provider framing and tool schema. Compare proxy_minus_billed_input for total discrepancies. Per-role DeepSeek counts are unavailable and total discrepancy does not bound role-specific error.",
                   "tokenizer_sha256": hashlib.sha256(Path(vocab).read_bytes()).hexdigest(),
                   "repetition": "Literal file operands in recognized read commands after an optional cd and within top-level && or pipes. Directories, globs, heredocs and dynamic shell code are not expanded. Same path does not imply same lines or redundant evidence. Test repetition matches verbatim invocation plus working directory. Return codes and summary text belong to the whole tool action, including any pipe. Tool and assistant-message indices are 1-based in their own streams."},
        "totals": {"usage": dict(totals), "reserved_attempts": sum(l["reserved_attempts"] for l in logs),
                   "unsettled_attempts": sum(len(l["unsettled_call_numbers"]) for l in logs),
                   "estimated_cny_range": [str(sum(Decimal(l["estimated_cny_range"][i]) for l in logs)) for i in (0, 1)],
                   "budget_upper_cny": str(sum(Decimal(l["budget_upper_cny"]) for l in logs))}, "runs": runs}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
