"""Deterministic transport for the no-secret Docker integration workflow."""

import json
import time

from scripts.deepseek_model import DeepSeekModel, MODEL


class ScriptedTransport(DeepSeekModel):
    """A synthetic response, followed by the real request-count guard on the next turn."""

    def _post(self, wire):
        calls = []
        for i, command in enumerate((
            "printf 'checkpoint integration fixture\\n' > runtime-checkpoint-fixture.txt",
            "false | tail -n 1",
        )):
            calls.append({"id": f"fixture-{i}", "type": "function", "function": {
                "name": "bash", "arguments": json.dumps({"command": command})}})
        return {"model": MODEL, "id": "deterministic-response", "created": int(time.time()),
                "choices": [{"message": {"role": "assistant", "content": None, "tool_calls": calls},
                             "finish_reason": "tool_calls"}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 32, "total_tokens": 132,
                          "prompt_cache_hit_tokens": 0, "prompt_cache_miss_tokens": 100}}
