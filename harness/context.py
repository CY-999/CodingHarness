"""A request-time view of the trajectory. The canonical history stays with the agent."""

from typing import Protocol


class ContextPolicy(Protocol):
    def select(self, messages: list[dict]) -> list[dict]: ...


class FullHistory:
    def select(self, messages: list[dict]) -> list[dict]:
        return messages
