"""Independently replay the formal, sealed model ledger and final prediction handoff locally."""
from collections import Counter, defaultdict
from decimal import Decimal
import gzip
import hashlib
import json
from zipfile import ZipFile

from harness.budget import BudgetManager
from harness.checkpoint import _json
from harness.delivery import BUDGET_EXITS, checkpoint_candidate, completed_actions
from harness.replay import bash_schema, wire_messages
from scripts.benchmark_study import BUDGET, STORE, recorded_grade
from scripts.context_study import read, save
from scripts.decision_results import lines, verify_files
from scripts.deepseek_model import CONTEXT_LIMIT, DOCUMENTED_VERSION, MODEL, MODEL_KWARGS, OUTPUT_LIMIT, compact, peak_cost, read_usage, tariff
from scripts.study_tasks import lookup


FIELDS = ("prompt_tokens", "completion_tokens", "prompt_cache_hit_tokens", "prompt_cache_miss_tokens", "total_tokens")


class Discrepancy(ValueError):
    """Only constant local reason codes may cross the raw archive boundary."""


def require(ok, code):
    if not ok:
        raise Discrepancy(code)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def contract(cfg, status, task, arm):
    model, agent, env = (cfg[k] for k in ("model", "agent", "environment"))
    require(model["model_name"] == MODEL and model["model_kwargs"] == MODEL_KWARGS
            and model["max_tokens"] == OUTPUT_LIMIT and model["max_calls"] == 50
            and model["context_upper_limit"] == CONTEXT_LIMIT and Decimal(model["per_task_budget_cny"]) == BUDGET,
            "model_contract")
    require((agent["step_limit"], agent["wall_time_limit_seconds"], agent["cost_limit"]) == (50, 480, 0),
            "agent_contract")
    image = task["image"] + "@" + task["image_digest"]
    require(status["image"] == env["image"] == image and status["base_commit"] == task["base_commit"], "image_or_revision")
    docker_args = ["--rm", "--pull=never", "--network=none", "--read-only", "--cap-drop=ALL",
                   "--security-opt=no-new-privileges", "--pids-limit=256", "--cpus=2", "--memory=4g", "--memory-swap=4g",
                   "--tmpfs", "/testbed:rw,exec,nosuid,nodev,size=1g", "--tmpfs", "/tmp:rw,exec,nosuid,nodev,size=256m",
                   "--tmpfs", "/root:rw,nosuid,nodev,size=64m", "--tmpfs", "/home:rw,nosuid,nodev,size=16m",
                   "--entrypoint", "/usr/bin/env"]
    require(env["run_args"] == docker_args and env["forward_env"] == [] and env["cwd"] == "/testbed"
            and env["interpreter"] == ["timeout", "-k", "2s", "45s", "bash", "-c"] and env["timeout"] == 50,
            "tool_contract")
    opts = status.get("runtime_options")
    require((arm == "A" and opts is None and cfg["agent_type"].endswith("RecordedAgent")
             and cfg["environment_type"].endswith("RecordedDocker"))
            or (arm == "B" and opts == dict(calibrated_budget=True, checkpoints=True, structured_tools=True,
                                             visible_feedback=True) and cfg["agent_type"].endswith("RuntimeAgent")
                and cfg["environment_type"].endswith("StructuredDockerEnvironment")), "arm_contract")
    return {"model": MODEL, "parameters": MODEL_KWARGS, "max_output_tokens": OUTPUT_LIMIT, "max_calls": 50,
            "context_limit": CONTEXT_LIMIT, "total_token_limit": 2_000_000, "task_peak_cny_cap": str(BUDGET),
            "image": image, "base_commit": task["base_commit"], "policy": "full", "calibrated": arm == "B"}


def paid_calls(arm, messages, views, events):
    reservations = [r for r in events if r["event"] == "reserved"]
    settlements = [r for r in events if r["event"] == "settled"]
    answers = [(i, m) for i, m in enumerate(messages) if "response" in m.get("extra", {})]
    require(len(reservations) <= 50, "call_limit")
    if any(r["event"] in {"unknown_charge", "reserve_breach"} for r in events):
        return {"evidence": "unknown_charge", "reservations": len(reservations), "settlements": len(settlements)}
    require([(r["call"], r["event"]) for r in events] ==
            [(n, kind) for n in range(1, len(reservations)+1) for kind in ("reserved", "settled")], "unpaired_ledger")
    require(len(views) == len(reservations) == len(settlements) == len(answers), "incomplete_request_evidence")
    manager = BudgetManager(calibrated=(arm == "B"))
    schema = bash_schema()
    usage, tiers = Counter(), Counter()
    peak = actual = Decimal(0)
    prompts, requests, decisions, replies, fingerprints, models = [], [], [], [], [], set()
    for n, ((i, msg), view, res, rec) in enumerate(zip(answers, views, reservations, settlements), 1):
        raw = msg["extra"]["response"]
        payload = view["payload"]
        wire = compact(payload)
        digest = sha(wire)
        require(view["call"] == res["call"] == rec["call"] == n and view["purpose"] == res["purpose"] == rec["purpose"] == "agent"
                and digest == res["wire_sha256"] and res["parameters"] == MODEL_KWARGS and res["requested_model"] == MODEL
                and res["max_tokens"] == OUTPUT_LIMIT, "request_ledger")
        require(payload == {"model": MODEL, **MODEL_KWARGS, "messages": wire_messages(messages[:i]),
                            "max_tokens": OUTPUT_LIMIT, "stream": False, "tools": [schema]}, "request_contract_or_history")
        q = manager.estimate(wire, OUTPUT_LIMIT)
        reserve = peak_cost(0, q.byte_upper, OUTPUT_LIMIT)
        require(q.blocked_reason is None and (q.byte_upper, q.prompt_upper) ==
                (res["prompt_upper_tokens"], res["context_prompt_upper"]) and Decimal(res["reserve_cny"]) == reserve
                and peak + reserve <= BUDGET, "request_budget")
        returned = raw["model"]
        require((raw["id"], returned, raw.get("system_fingerprint"), raw["created"], raw["usage"],
                 raw["choices"][0]["finish_reason"]) == (rec["response_id"], rec["response_model"],
                 rec["system_fingerprint"], rec["created"], rec["usage"], rec["finish_reason"])
                and returned.lower() in {MODEL, DOCUMENTED_VERSION.lower()}
                and rec["documented_alias_version"] == DOCUMENTED_VERSION
                and not raw["choices"][0]["message"].get("reasoning_content")
                and not (raw["usage"].get("completion_tokens_details") or {}).get("reasoning_tokens"), "provider_receipt")
        u = read_usage(raw)
        require(u["completion_tokens"] <= OUTPUT_LIMIT and u["prompt_tokens"] <= q.byte_upper, "provider_overrun")
        manager.settle(q, u["prompt_tokens"], u["completion_tokens"])
        usage.update({k: u[k] for k in FIELDS})
        charge = peak_cost(u["prompt_cache_hit_tokens"], u["prompt_cache_miss_tokens"], u["completion_tokens"])
        require(charge == Decimal(rec["cost_upper_cny"]), "fixed_rate_cost")
        observed_tiers = {tariff(t) for t in (res["timestamp"], rec["created"], rec["timestamp"])}
        tier = rec["tariff"] if observed_tiers == {rec["tariff"]} and rec["tariff"] in {"peak", "off_peak"} else "unknown"
        tiers[tier] += 1
        peak += charge
        if tier != "unknown":
            amount = charge if tier == "peak" else charge / 2
            require(amount == Decimal(rec["cost_estimate_cny"]), "tariff_cost")
            actual += amount
        requests.append(digest)
        reply = raw["choices"][0]["message"]
        calls = reply.get("tool_calls") or []
        actions = msg["extra"].get("actions", [])
        if msg["role"] == "assistant":
            require(bool(actions) and actions == [{"command": json.loads(c["function"]["arguments"])["command"],
                                                    "tool_call_id": c["id"]} for c in calls]
                    and all(c["function"]["name"] == "bash" for c in calls), "parser_receipt")
        else:
            require(not actions and msg["extra"].get("interrupt_type") == "FormatError", "format_error_receipt")
        decisions.append(sha(compact([a["command"] for a in actions])))
        # Exclude provider-assigned random tool-call IDs, keep returned text and function/argument bytes.
        replies.append(sha(compact([reply.get("content"), [c["function"] for c in calls]])))
        fingerprints.append(sha(compact(rec["system_fingerprint"])) if rec["system_fingerprint"] is not None else None)
        models.add(returned)
        prompts.append(u["prompt_tokens"])
    return dict(evidence="verified", calls=len(views), usage={k: usage[k] for k in FIELDS}, peak_prompt=max(prompts, default=None),
                tariff_counts=dict(tiers), uniform_peak_cny=str(peak), estimated_cny=None if tiers["unknown"] else str(actual),
                calibrated_guard_breaches=manager.guard_breaches, hard_breach=manager.hard_breach,
                response_models=sorted(models), requests=requests, decisions=decisions, responses=replies, fingerprints=fingerprints)


def delivery_audit(folder, row, status, trajectory, tools, receipt, checkpoint, ledger_digest):
    arm, case, run = row["arm"], row["instance"], str(row["run"]) + "-1"
    source, end = receipt["source"], receipt["termination"]
    require((receipt["arm"], receipt["instance_id"], receipt["run_id"], end) ==
            (arm, case, run, status["exit_status"]), "delivery_identity")
    require(source in {"active", "none", "fallback"} and (source == "active") == (end == "Submitted"), "delivery_source")
    with ZipFile(folder / "prediction.zip") as z:
        additional = "fallback/prediction.jsonl" in z.namelist()
        require(additional == (source == "fallback"), "additional_prediction")
        def patch(name):
            pred = json.loads(z.read(name))
            require(set(pred) == {"instance_id", "model_patch", "model_name_or_path"} and
                    (pred["instance_id"], pred["model_name_or_path"]) == (case, MODEL), "prediction_fields")
            return pred["model_patch"].encode()
        original = patch("prediction.jsonl")
        delivered = patch("fallback/prediction.jsonl") if additional else original
    require((len(original), sha(original), len(delivered), sha(delivered)) ==
            (receipt["active_bytes"], receipt["active_patch_sha256"], receipt["delivered_bytes"], receipt["delivered_patch_sha256"])
            and (source == "active" or not original), "prediction_digest")
    if source == "active":
        end_msg = trajectory["messages"][-1]["extra"]
        require(receipt["reason"] == "active_submission" and end_msg["exit_status"] == "Submitted"
                and end_msg["submission"].encode() == original,
                "active_changed")
    if additional:
        require(end in BUDGET_EXITS and receipt["reason"] == "eligible_budget_exit" and delivered and
                completed_actions(arm, trajectory, tools, status["tool_calls"]) and
                trajectory["messages"][-1]["extra"].get("exit_status") == end, "fallback_event")
        budget = receipt["budget"]
        require(budget["calls"] == status["model_calls"] and Decimal(budget["cost_upper_cny"]) == Decimal(status["cost_upper_cny"])
                and budget["ledger_sha256"] == ledger_digest, "fallback_ledger")
        stamp = receipt["workspace_stamp"]
        require(stamp["head"] == status["base_commit"] and stamp["patch_sha256"] == sha(delivered), "fallback_workspace")
        if arm == "B":
            state = checkpoint["state"]
            require(sha(_json(state)) == checkpoint["sha256"], "checkpoint_checksum")
            identity = dict(run_id=run, instance_id=case, base_commit=status["base_commit"], workspace_id=state["identity"]["workspace_id"])
            snap = checkpoint_candidate(state, identity, end, tools)
            require(snap.stamp == stamp and snap.patch.encode() == delivered, "checkpoint_candidate")
    grade, error = recorded_grade(folder, row)
    extra_grade, extra_error = recorded_grade(folder, row, fallback=True) if additional else (None, None)
    require((grade, extra_grade) == (row["status"], row.get("fallback_status")), "official_grade_mismatch")
    return dict(source=source, reason=receipt["reason"], active_bytes=len(original), delivered_bytes=len(delivered),
                active_sha256=sha(original), delivered_sha256=sha(delivered), grade=grade, additional_grade=extra_grade,
                grade_verification_error=error or extra_error, additional_model_calls=0, elapsed_seconds=receipt["elapsed_seconds"])


def audit_row(folder, row):
    verify_files(folder, row)
    task = lookup(row["instance"], formal=True)
    jobs = read(folder / "github-jobs.json")["jobs"]
    require(len(jobs) == 1 and jobs[0]["name"] == "study", "unexpected_job")
    steps = {s["name"]: s["conclusion"] for s in jobs[0].get("steps", [])}
    progress = {"prepare": steps.get("Prepare registered instance"),
                "terminal_fixture": steps.get("Validate both delivery paths in Docker before the first pair"),
                "inference": steps.get("Run context agent"), "grade": steps.get("Official grading in clean environment")}
    if not (folder / "inference-evidence.zip").is_file():
        skipped = progress["inference"] == "skipped" or (jobs[0]["conclusion"] == "skipped" and not jobs[0]["runner_id"])
        return dict(evidence="skipped_before_inference" if skipped else "no_inference_archive", steps=progress,
                    verified_model_calls=0 if skipped else None)
    with ZipFile(folder / "inference-evidence.zip") as z:
        required = {"trajectory.json", "status.json", "delivery.json", "model_calls.jsonl"}
        if not required.issubset(z.namelist()):
            return {"evidence": "incomplete_inference_archive", "steps": progress}
        raw = z.read("trajectory.json")
        trajectory = json.loads(raw)
        status, receipt = (json.loads(z.read(n)) for n in ("status.json", "delivery.json"))
        tools, events = (lines(z, n) for n in ("tools.jsonl", "model_calls.jsonl"))
        cp = json.loads(z.read("checkpoint.json")) if "checkpoint.json" in z.namelist() else None
        views = ([json.loads(line) for line in gzip.decompress(z.read("request_views.jsonl.gz")).splitlines()]
                 if "request_views.jsonl.gz" in z.namelist() else [])
        ledger_digest = sha(z.read("model_calls.jsonl"))
    arm = row["arm"]
    require((status["instance_id"], status["formal_arm"], status["study_policy"], status["exit_status"]) ==
            (row["instance"], arm, "full", row["termination"]), "status_identity")
    cfg = contract(trajectory["info"]["config"], status, task, arm)
    calls = paid_calls(arm, trajectory["messages"], views, events)
    if calls["evidence"] != "verified":
        return dict(evidence=calls["evidence"], model=calls, steps=progress)
    require(calls["calls"] == row["model_calls"] == status["model_calls"] and
            all(calls["usage"][k] == v for k,v in row["usage"].items()) and calls["peak_prompt"] == row["peak_prompt"]
            and Decimal(calls["uniform_peak_cny"]) == Decimal(row["uniform_peak_cny"]) == Decimal(status["cost_upper_cny"])
            and ((calls["estimated_cny"] is None and row["estimated_cny"] is None) or
                 (calls["estimated_cny"] is not None and row["estimated_cny"] is not None and
                  Decimal(calls["estimated_cny"]) == Decimal(row["estimated_cny"]))), "accounting_total")
    commands = [t["command"] for t in tools]
    requested = [a["command"] for m in trajectory["messages"] if m["role"] == "assistant" for a in m.get("extra", {}).get("actions", [])]
    require(commands == requested[:len(commands)] and [t["index"] for t in tools] == list(range(1,len(tools)+1))
            and len(tools) == row["tool_calls"] == status["tool_calls"], "tool_receipts")
    delivery = delivery_audit(folder, row, status, trajectory, tools, receipt, cp, ledger_digest)
    require((delivery["source"], delivery["reason"]) == (row["source"], row["delivery_reason"]), "delivery_ledger")
    return dict(evidence="verified", contract=cfg, model=calls, steps=progress, tools=len(tools), unexecuted_actions=len(requested)-len(tools),
                exact_repeat_commands=len(commands)-len(set(commands)), terminal=status["exit_status"],
                timed_out_tools=sum(t.get("timed_out") is True or t.get("returncode") in {124,137} for t in tools),
                trajectory_sha256=sha(raw), ledger_sha256=ledger_digest, delivery=delivery)


def paired(a, b):
    if a.get("evidence") != "verified" or b.get("evidence") != "verified":
        return {"evidence": "incomplete_pair"}
    def first_change(left, right):
        return next((i for i,(x,y) in enumerate(zip(left,right), 1) if x != y), None)
    aa, bb = a["model"], b["model"]
    left, right = aa["requests"], bb["requests"]
    fingerprints = [m["fingerprints"][0] if m["fingerprints"] else None for m in (aa,bb)]
    comparable = bool(left and right)
    return dict(evidence="verified", compared_calls=min(len(left),len(right)), first_request_equal=left[0]==right[0] if comparable else None,
                first_distinct_request=first_change(left,right), first_distinct_action=first_change(aa["decisions"],bb["decisions"]),
                first_distinct_response=first_change(aa["responses"],bb["responses"]),
                first_response_backend_equal=fingerprints[0]==fingerprints[1] if all(fingerprints) else None,
                same_image=a["contract"]["image"] == b["contract"]["image"], c_source_run=b["run"],
                c_source_trajectory_sha256=b["trajectory_sha256"], c_extra_model_calls=b["delivery"]["additional_model_calls"])


def main():
    rows, groups = [], defaultdict(dict)
    for row in read(STORE / "ledger.json"):
        item = {k:row.get(k) for k in ("arm","instance","run","state")}
        if row["state"] != "finished":
            item["evidence"] = "pending"
        else:
            try:
                item.update(audit_row(STORE / str(row["run"]), row))
            except Discrepancy as exc:
                item.update(evidence="inconsistent", reason=str(exc))
            except Exception as exc:
                item.update(evidence="unverified", error_type=type(exc).__name__)
        rows.append(item)
        groups[row["instance"]][row["arm"]] = item
    comparisons = {k: paired(v.get("A", {}), v.get("B", {})) for k,v in groups.items()}
    counts = dict(Counter(item["evidence"] for item in rows))
    save(STORE / "audit.json", dict(arms=rows, pairs=comparisons, counts=counts))
    print(json.dumps(counts, sort_keys=True))
    return int(bool(set(counts) & {"inconsistent","unverified","unknown_charge"}))


if __name__ == "__main__":
    raise SystemExit(main())
