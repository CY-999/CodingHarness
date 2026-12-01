"""Causal text-input guards. The transport separately reserves calls and peak CNY."""

from dataclasses import asdict, dataclass
import hashlib
import json


def _json(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def _digest(value) -> str:
    return hashlib.sha256(_json(value)).hexdigest()


@dataclass(frozen=True)
class Anchor:
    schema_digest: str
    prefix_digest: str
    messages: int
    wire_bytes: int
    actual: int


@dataclass(frozen=True)
class BudgetQuote:
    byte_upper: int
    prompt_upper: int
    max_output: int
    method: str
    blocked_reason: str | None
    # The checkpoint holds only digests and sizes of the settled request.
    schema_digest: str
    prefix_digest: str
    messages: int
    wire_bytes: int
    generation: int


class BudgetManager:
    """Use the last observed prompt size only for a byte-identical message prefix.

    New text keeps a byte allowance. The 2048-token framing allowance and 64
    per new message match the frozen control. No offline fitted parameters.
    These are engineering guards: the provider does not certify its framing.
    """

    def __init__(self, *, context_limit=131072, max_total_tokens=2_000_000, calibrated=True):
        if any(type(n) is not int or n <= 0 for n in (context_limit, max_total_tokens)):
            raise ValueError("Token limits must be positive integers")
        if type(calibrated) is not bool:
            raise ValueError("Invalid calibration flag")
        self.context_limit = context_limit
        self.max_total_tokens = max_total_tokens
        self.calibrated = calibrated
        self.input_tokens = self.output_tokens = self.settled_calls = 0
        self.anchor: Anchor | None = None
        self.guard_breaches = 0
        self.hard_breach = False

    def estimate(self, wire: bytes, max_tokens: int) -> BudgetQuote:
        if type(max_tokens) is not int or not 1 <= max_tokens <= 2048:
            raise ValueError("Invalid output reservation")
        payload = json.loads(wire)
        if payload["max_tokens"] != max_tokens:
            raise ValueError("Output reservation differs from request")
        messages = payload.pop("messages")
        if not isinstance(messages, list) or not messages:
            raise ValueError("Missing prompt messages")
        schema_digest = _digest(payload)
        n = len(messages)
        byte_upper = len(wire) + 2048 + 64 * n
        upper, method = byte_upper, "full_bytes"
        anchor = self.anchor
        if (self.calibrated and not self.guard_breaches and anchor
                and schema_digest == anchor.schema_digest and n >= anchor.messages
                and _digest(messages[:anchor.messages]) == anchor.prefix_digest):
            extra_bytes = len(wire) - anchor.wire_bytes
            # Require canonical serialization before subtracting byte lengths.
            if extra_bytes >= 0 and extra_bytes == sum(len(_json(m)) + 1 for m in messages[anchor.messages:]):
                upper = min(byte_upper, anchor.actual + extra_bytes + 2048 + 64 * (n - anchor.messages))
                method = "settled_prefix"
        reason = None
        if self.hard_breach or upper + max_tokens > self.context_limit:
            reason = "ContextLimit"
        elif self.input_tokens + self.output_tokens + byte_upper + max_tokens > self.max_total_tokens:
            reason = "TokenLimit"
        return BudgetQuote(byte_upper, upper, max_tokens, method, reason, schema_digest,
                           _digest(messages), n, len(wire), self.settled_calls)

    def settle(self, quote: BudgetQuote, prompt_tokens: int, completion_tokens: int):
        if quote.generation != self.settled_calls or quote.blocked_reason:
            raise ValueError("Stale or blocked request settlement")
        if any(type(n) is not int or n < 0 for n in (prompt_tokens, completion_tokens)):
            raise ValueError("Invalid provider usage")
        self.input_tokens += prompt_tokens
        self.output_tokens += completion_tokens
        self.settled_calls += 1
        self.guard_breaches += int(prompt_tokens > quote.prompt_upper)
        self.hard_breach |= (prompt_tokens + quote.max_output > self.context_limit
                             or prompt_tokens > quote.byte_upper or completion_tokens > quote.max_output)
        self.anchor = Anchor(quote.schema_digest, quote.prefix_digest, quote.messages,
                             quote.wire_bytes, prompt_tokens)

    def snapshot(self) -> dict:
        return {"version": 1, "context_limit": self.context_limit, "max_total_tokens": self.max_total_tokens,
                "calibrated": self.calibrated, "input_tokens": self.input_tokens,
                "output_tokens": self.output_tokens, "settled_calls": self.settled_calls,
                "guard_breaches": self.guard_breaches, "hard_breach": self.hard_breach,
                "anchor": asdict(self.anchor) if self.anchor else None}

    @classmethod
    def restore(cls, state: dict):
        if state["version"] != 1:
            raise ValueError("Unknown budget snapshot version")
        manager = cls(**{k: state[k] for k in ("context_limit", "max_total_tokens", "calibrated")})
        for key in ("input_tokens", "output_tokens", "settled_calls", "guard_breaches"):
            if type(state[key]) is not int or state[key] < 0:
                raise ValueError("Invalid budget counter")
            setattr(manager, key, state[key])
        if type(state["hard_breach"]) is not bool:
            raise ValueError("Invalid budget state")
        manager.hard_breach = state["hard_breach"]
        manager.anchor = Anchor(**state["anchor"]) if state["anchor"] is not None else None
        if (bool(manager.anchor) != bool(manager.settled_calls)
                or manager.guard_breaches > manager.settled_calls):
            raise ValueError("Calibration anchor and settled requests disagree")
        anchor = manager.anchor
        if anchor:
            for digest in (anchor.schema_digest, anchor.prefix_digest):
                if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
                    raise ValueError("Invalid calibration digest")
            if (any(type(n) is not int or n <= 0 for n in (anchor.messages, anchor.wire_bytes))
                    or type(anchor.actual) is not int or not 0 <= anchor.actual <= manager.input_tokens):
                raise ValueError("Invalid calibration anchor")
        return manager
