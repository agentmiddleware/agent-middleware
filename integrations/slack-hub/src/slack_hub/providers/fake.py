"""Deterministic provider for fixtures. No network."""

from __future__ import annotations

from decimal import Decimal

from slack_hub.db import Task
from slack_hub.providers.base import ProviderResult, TurnView


class FakeProvider:
    name = "fake"

    def __init__(self, script: list[ProviderResult] | None = None) -> None:
        self.script = script or [
            ProviderResult(
                status="accepted",
                content="accepted",
                credits=Decimal("1"),
                receipt_id=None,
            )
        ]
        self.calls = 0

    async def run(self, task: Task, turns: list[TurnView]) -> ProviderResult:
        del task, turns
        result = self.script[min(self.calls, len(self.script) - 1)]
        self.calls += 1
        return result
