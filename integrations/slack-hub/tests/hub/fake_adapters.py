"""Test-only adapters. Inject these explicitly to keep tests offline."""

from __future__ import annotations

from decimal import Decimal

from slack_hub.db import Task
from slack_hub.providers.base import ProviderResult, TurnView
from slack_hub.slack.transcript import SlackPostRejected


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


class FakeSlackTranscript:
    """Records posts in memory. Set ``fail`` to simulate Slack being down."""

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.posts: list[dict[str, str | None]] = []

    async def post(self, *, channel_id: str, thread_ts: str | None, text: str) -> str:
        if self.fail:
            raise SlackPostRejected("slack transcript unavailable")
        ts = f"1700000000.{len(self.posts):06d}"
        self.posts.append(
            {"channel_id": channel_id, "thread_ts": thread_ts, "text": text, "ts": ts}
        )
        return ts
