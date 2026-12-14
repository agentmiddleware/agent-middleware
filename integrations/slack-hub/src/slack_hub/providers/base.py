"""Provider protocol. A provider returns text; it does not change task state."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, Protocol

from slack_hub.db import Task

# Only "transient" guarantees the request did not execute and may be retried.
ProviderStatus = Literal["accepted", "final", "transient", "permanent", "timeout", "uncertain"]


@dataclass(frozen=True)
class TurnView:
    seq: int
    role: str
    actor_id: str
    content: str


@dataclass(frozen=True)
class ProviderResult:
    status: ProviderStatus
    content: str
    credits: Decimal
    receipt_id: str | None = None
    error_code: str | None = None


class Provider(Protocol):
    name: str

    async def run(self, task: Task, turns: list[TurnView]) -> ProviderResult:
        """Run one coordinator turn. Must not touch the task row."""
