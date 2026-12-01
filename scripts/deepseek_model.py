"""DeepSeek transport for the upstream tool-call agent. All monetary values are CNY."""

import argparse
import hashlib
import http.client
import json
import os
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

MODEL = "deepseek-flash"
DOCUMENTED_VERSION = "DeepSeek-V4.1-Flash-1017"
PRICE_SOURCE = "https://api-docs.deepseek.com/zh-cn/quick_start/pricing/"
MODEL_KWARGS = {"temperature": 0.0, "top_p": 1.0, "thinking": {"type": "disabled"}}
OUTPUT_LIMIT = 2048
CONTEXT_LIMIT = 131072
BEIJING = timezone(timedelta(hours=8))


class ProviderError(RuntimeError):
    """The attempt must not be retried automatically."""


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def peak_cost(hit, miss, output):
    return (Decimal("0.04") * hit + 2 * miss + 8 * output) / 1_000_000


def tariff(timestamp):
    local = datetime.fromtimestamp(timestamp, tz=BEIJING)
    if local.weekday() >= 5 or not (9 <= local.hour < 12 or 14 <= local.hour < 18):
        return "off_peak"
    # The experiment was registered in December 2026, which has no statutory holidays.
    # Outside that month report an interval when the holiday calendar is unknown.
    return "peak" if (local.year, local.month) == (2026, 12) else "unknown"


def read_usage(response):
    usage = response["usage"]
    fields = ("prompt_tokens", "completion_tokens", "prompt_cache_hit_tokens",
              "prompt_cache_miss_tokens", "total_tokens")
    if any(type(usage.get(k)) is not int or usage[k] < 0 for k in fields):
        raise ProviderError("Provider omitted valid text usage or cache counters")
    if usage["prompt_tokens"] != usage["prompt_cache_hit_tokens"] + usage["prompt_cache_miss_tokens"]:
        raise ProviderError("Provider cache counters do not reconcile")
    if usage["total_tokens"] != usage["prompt_tokens"] + usage["completion_tokens"]:
        raise ProviderError("Provider total usage does not reconcile")
    return usage


def stop_before_request(reason):
    from minisweagent.exceptions import LimitsExceeded

    raise LimitsExceeded({"role": "exit", "content": reason,
                          "extra": {"exit_status": reason, "submission": ""}})


class DeepSeekModel:
    def __init__(self, *, api_key, ledger_path, max_calls, budget_cny,
                 observation_template="", format_error_template="", budget_manager=None,
                 resume_checkpoint=None, record_view=None):
        if not api_key or not api_key.strip():
            raise ProviderError("Missing DeepSeek credential")
        budget = Decimal(budget_cny)
        if not (0 < budget <= Decimal("0.99") and 1 <= max_calls <= 50):
            raise ValueError("Budget or request limit exceeds the registered task allocation")
        self._api_key = api_key
        self.path = Path(ledger_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.budget = budget
        self.max_calls = max_calls
        self.calls = 0
        self.cost_upper_cny = Decimal(0)
        self.blocked = False
        self.observation_template = observation_template
        self.format_error_template = format_error_template
        self.budget_manager = budget_manager
        self.record_view = record_view
        if resume_checkpoint is None:
            self.path.touch(exist_ok=False)  # never erase or silently restart a paid ledger
        else:
            self._restore_ledger(resume_checkpoint)

    def budget_snapshot(self):
        return {"calls": self.calls, "max_calls": self.max_calls, "budget_cny": str(self.budget),
                "cost_upper_cny": str(self.cost_upper_cny), "unsettled": self.blocked,
                "ledger_sha256": hashlib.sha256(self.path.read_bytes()).hexdigest(),
                "manager": self.budget_manager.snapshot() if self.budget_manager else None}

    def _restore_ledger(self, state):
        """Resume only at a verified between-turn checkpoint with the identical paid ledger."""
        if (state["unsettled"] or state["max_calls"] != self.max_calls
                or Decimal(state["budget_cny"]) != self.budget
                or state["ledger_sha256"] != hashlib.sha256(self.path.read_bytes()).hexdigest()):
            raise ProviderError("Ledger differs from settled checkpoint")
        events = [json.loads(line) for line in self.path.read_bytes().splitlines()]
        expected = [(n, event) for n in range(1, state["calls"] + 1) for event in ("reserved", "settled")]
        if [(e["call"], e["event"]) for e in events] != expected:
            raise ProviderError("Incomplete or ambiguous model ledger")
        total = sum((Decimal(e["cost_upper_cny"]) for e in events if e["event"] == "settled"), Decimal(0))
        if (total != Decimal(state["cost_upper_cny"]) or total > self.budget
                or not 0 <= state["calls"] <= self.max_calls
                or (self.budget_manager.snapshot() if self.budget_manager else None) != state["manager"]):
            raise ProviderError("Budget state differs from settled ledger")
        if self.budget_manager:
            settled = [e["usage"] for e in events if e["event"] == "settled"]
            current = self.budget_manager.snapshot()
            if (len(settled) != current["settled_calls"]
                    or sum(u["prompt_tokens"] for u in settled) != current["input_tokens"]
                    or sum(u["completion_tokens"] for u in settled) != current["output_tokens"]
                    or (settled and (current["anchor"] or {}).get("actual") != settled[-1]["prompt_tokens"])):
                raise ProviderError("Token totals differ from paid ledger")
        self.cost_upper_cny, self.calls = total, state["calls"]

    def record(self, event, **fields):
        row = {"event": event, "call": self.calls, "timestamp": time.time(), **fields}
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())

    def serialize(self):
        return {"info": {"config": {"model": self.get_template_vars(), "model_type": "DeepSeekModel"}}}

    def get_template_vars(self, **kwargs):
        return {"model_name": MODEL, "model_kwargs": MODEL_KWARGS,
                "max_tokens": OUTPUT_LIMIT, "context_upper_limit": CONTEXT_LIMIT,
                "model_cost_unit": "CNY (peak-rate upper bound)",
                "per_task_budget_cny": str(self.budget), "max_calls": self.max_calls}

    def format_message(self, **kwargs):
        return kwargs

    def format_observation_messages(self, message, outputs, template_vars=None):
        from minisweagent.models.utils.actions_toolcall import format_toolcall_observation_messages

        return format_toolcall_observation_messages(
            actions=message["extra"]["actions"], outputs=outputs,
            observation_template=self.observation_template, template_vars=template_vars,
        )

    def _post(self, wire):
        # HTTPSConnection sends exactly one POST: no redirects, SDK retries or alternate URL.
        conn = http.client.HTTPSConnection("api.deepseek.com", timeout=90)
        try:
            conn.request("POST", "/chat/completions", wire,
                         {"Content-Type": "application/json", "Authorization": "Bearer " + self._api_key})
            res = conn.getresponse()
            if res.status != 200:
                raise ProviderError(f"DeepSeek HTTP {res.status}")
            body = res.read()
            if self._api_key.encode() in body:
                raise ProviderError("Credential found in response; content withheld")
            return json.loads(body)
        finally:
            conn.close()

    def complete(self, messages, *, tools=None, max_tokens=OUTPUT_LIMIT, purpose="agent"):
        if purpose not in ("agent", "summary"):
            raise ValueError("Unknown request purpose")
        if self.blocked:
            raise ProviderError("Previous call has not been safely settled")
        if self.calls >= self.max_calls:
            stop_before_request("CallLimit")
        if type(max_tokens) is not int or not 1 <= max_tokens <= OUTPUT_LIMIT:
            raise ValueError("Invalid maximum output")
        clean = [{k: v for k, v in m.items() if k in ("role", "content", "tool_call_id", "tool_calls")}
                 for m in messages]
        if any(m["content"] is not None and not isinstance(m["content"], str) for m in clean):
            raise ValueError("Only text inputs are supported by the budget estimator")
        payload = {"model": MODEL, **MODEL_KWARGS, "messages": clean, "max_tokens": max_tokens,
                   "stream": False}
        if tools:
            payload["tools"] = tools
        wire = compact(payload)
        if self._api_key.encode() in wire:
            raise ProviderError("Credential detected in prompt; no request sent")
        # Byte-level upper estimate for text plus allowance for unseen tool/chat framing.
        # Reconcile it on every response, including format errors.
        prompt_upper = len(wire) + 2048 + 64 * len(clean)
        reserve = peak_cost(0, prompt_upper, max_tokens)
        quote = self.budget_manager.estimate(wire, max_tokens) if self.budget_manager else None
        if quote is not None:
            if quote.byte_upper != prompt_upper:
                raise ProviderError("Transport and budget estimator disagree on wire bound")
            if quote.blocked_reason:
                stop_before_request(quote.blocked_reason)
        elif prompt_upper + max_tokens > CONTEXT_LIMIT:
            stop_before_request("ContextLimit")
        if self.cost_upper_cny + reserve > self.budget:
            stop_before_request("BudgetLimit")
        role_bytes = Counter()
        for message in clean:
            role_bytes[message["role"]] += len(compact(message))
        if self.record_view is not None:
            self.record_view(self.calls + 1, purpose, payload)
        started = time.time()
        self.calls += 1
        self.cost_upper_cny += reserve
        self.blocked = True
        self.record("reserved", purpose=purpose, requested_model=MODEL, parameters=MODEL_KWARGS, max_tokens=max_tokens,
                    prompt_upper_tokens=prompt_upper, reserve_cny=str(reserve),
                    prompt_message_bytes_by_role=dict(role_bytes), wire_sha256=hashlib.sha256(wire).hexdigest(),
                    **({"context_prompt_upper": quote.prompt_upper} if quote is not None else {}))
        verified_breach = False
        try:
            response = self._post(wire)
            usage = read_usage(response)
            returned = response["model"]
            if returned.lower() not in (MODEL, DOCUMENTED_VERSION.lower()):
                raise ProviderError("Unexpected response model identity")
            charge = peak_cost(usage["prompt_cache_hit_tokens"], usage["prompt_cache_miss_tokens"],
                               usage["completion_tokens"])
            if usage["prompt_tokens"] > prompt_upper or usage["completion_tokens"] > max_tokens:
                # The server has already billed this response. Preserve measured usage,
                # including a possible overrun of the preflight monetary reservation.
                self.cost_upper_cny += max(reserve, charge) - reserve
                self.record("reserve_breach", usage=usage, reserve_cny=str(reserve),
                            measured_peak_cny=str(charge), retained_cny=str(max(reserve, charge)))
                verified_breach = True
                raise ProviderError("Verified provider usage exceeded full reservation")
            msg = response["choices"][0]["message"]
            if msg.get("reasoning_content") or (usage.get("completion_tokens_details") or {}).get("reasoning_tokens"):
                raise ProviderError("Unexpected reasoning output in non-thinking mode")
            completed = time.time()
            tiers = {tariff(t) for t in (started, response["created"], completed)}
            tier = tiers.pop() if len(tiers) == 1 else "unknown"
            estimated = {"peak": charge, "off_peak": charge / 2}.get(tier)
            self.record("settled", purpose=purpose, response_id=response["id"], response_model=returned,
                        documented_alias_version=DOCUMENTED_VERSION, system_fingerprint=response.get("system_fingerprint"),
                        created=response["created"], latency_seconds=round(completed-started, 3), usage=usage,
                        finish_reason=response["choices"][0]["finish_reason"], tariff=tier,
                        cost_upper_cny=str(charge), cost_estimate_cny=str(estimated) if estimated is not None else None)
        except Exception as exc:
            if verified_breach:
                raise
            # All POST attempts with incomplete evidence are charged at the reservation ceiling.
            self.record("unknown_charge", reserve_cny=str(reserve), error_type=type(exc).__name__,
                        detail=str(exc) if isinstance(exc, ProviderError) else "No complete verified response")
            raise ProviderError(str(exc) if isinstance(exc, ProviderError) else "Provider response could not be verified") from None
        self.cost_upper_cny += charge - reserve
        if quote is not None:
            self.budget_manager.settle(quote, usage["prompt_tokens"], usage["completion_tokens"])
        self.blocked = False
        return response, charge

    def query(self, messages, **kwargs):
        from minisweagent.exceptions import FormatError
        from minisweagent.models.utils.actions_toolcall import BASH_TOOL, parse_toolcall_actions

        response, cost = self.complete(messages, tools=[BASH_TOOL])
        choice = response["choices"][0]
        message = choice["message"]
        calls = [SimpleNamespace(id=t["id"], function=SimpleNamespace(**t["function"]))
                 for t in message.get("tool_calls") or []]
        metadata = {"cost": float(cost), "response": response, "timestamp": time.time()}
        try:
            actions = parse_toolcall_actions(calls, format_error_template=self.format_error_template,
                                             template_kwargs={"finish_reason": choice["finish_reason"]})
        except FormatError as exc:
            exc.messages[0]["extra"].update(metadata)
            raise
        return {**message, "extra": {**metadata, "actions": actions}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["probe"])
    parser.add_argument("--ledger", type=Path, required=True)
    args = parser.parse_args()
    client = DeepSeekModel(api_key=os.environ.pop("DEEPSEEK_API_KEY", ""),
                           ledger_path=args.ledger, max_calls=1, budget_cny="0.05")
    reply, _ = client.complete([{"role": "user", "content": "Reply with exactly OK."}], max_tokens=32)
    if reply["choices"][0]["message"]["content"].strip() != "OK":
        raise SystemExit("Probe did not return the expected acknowledgement")
