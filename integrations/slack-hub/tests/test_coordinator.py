"""Coordinator wiring: every dispatch path goes through the limiter."""

from __future__ import annotations

from datetime import datetime

import pytest

from slack_hub.config import SlackHubLimiterConfig
from slack_hub.coordinator import SlackHubCoordinator
from slack_hub.errors import SlackHubLimitExceeded, TurnsLimitExceeded
from slack_hub.limiter import SlackHubLimiter

DISPATCH_METHODS = (
    "dispatch_mention",
    "dispatch_thread_reply",
    "dispatch_slash_command",
    "dispatch_reaction",
    "dispatch_app_home",
)


@pytest.mark.asyncio
async def test_all_dispatch_paths_execute_when_under_limit(sqlite_limiter) -> None:
    _, session_factory, _ = sqlite_limiter
    limiter = SlackHubLimiter(
        session_factory,
        config=SlackHubLimiterConfig(
            max_turns=50,
            max_wall_seconds=600,
            rate_limit=50,
            rate_window_seconds=60,
            default_budget_credits=1000.0,
        ),
    )
    executed: list[str] = []

    async def handler(event: dict) -> dict:
        executed.append(event["kind"])
        return {"ok": True, "kind": event["kind"]}

    coordinator = SlackHubCoordinator(limiter, handler=handler)
    now = datetime(2026, 2, 1, 10, 0, 0)
    common = {
        "workspace_id": "W1",
        "agent_id": "agent-1",
        "thread_id": "thread-1",
        "now": now,
    }

    await coordinator.dispatch_mention(event_id="e1", text="hi", **common)
    await coordinator.dispatch_thread_reply(event_id="e2", text="follow", **common)
    await coordinator.dispatch_slash_command(event_id="e3", command="/ask", text="q", **common)
    await coordinator.dispatch_reaction(event_id="e4", reaction="thumbsup", **common)
    await coordinator.dispatch_app_home(event_id="e5", user_id="U1", **common)

    assert executed == [
        "mention",
        "thread_reply",
        "slash_command",
        "reaction",
        "app_home",
    ]
    assert len(DISPATCH_METHODS) == 5


@pytest.mark.asyncio
async def test_over_limit_does_not_execute_handler(sqlite_limiter) -> None:
    _, session_factory, _ = sqlite_limiter
    limiter = SlackHubLimiter(
        session_factory,
        config=SlackHubLimiterConfig(
            max_turns=1,
            max_wall_seconds=600,
            rate_limit=50,
            rate_window_seconds=60,
            default_budget_credits=1000.0,
        ),
    )
    calls: list[str] = []

    async def handler(event: dict) -> dict:
        calls.append(event["event_id"])
        return {"ok": True}

    coordinator = SlackHubCoordinator(limiter, handler=handler)
    now = datetime(2026, 2, 1, 10, 0, 0)
    await coordinator.dispatch_mention(
        workspace_id="W",
        agent_id="A",
        thread_id="T",
        event_id="ok",
        text="one",
        now=now,
    )
    with pytest.raises(TurnsLimitExceeded):
        await coordinator.dispatch_mention(
            workspace_id="W",
            agent_id="A",
            thread_id="T",
            event_id="blocked",
            text="two",
            now=now,
        )
    assert calls == ["ok"]
    assert coordinator.executed_kinds == ("mention",)


@pytest.mark.asyncio
async def test_limit_error_is_typed(sqlite_limiter) -> None:
    _, session_factory, _ = sqlite_limiter
    limiter = SlackHubLimiter(
        session_factory,
        config=SlackHubLimiterConfig(
            max_turns=1,
            max_wall_seconds=600,
            rate_limit=50,
            rate_window_seconds=60,
            default_budget_credits=1000.0,
        ),
    )
    coordinator = SlackHubCoordinator(limiter)
    now = datetime(2026, 2, 1, 10, 0, 0)
    await coordinator.dispatch_reaction(
        workspace_id="W",
        agent_id="A",
        thread_id="T",
        event_id="r1",
        reaction="+1",
        now=now,
    )
    with pytest.raises(SlackHubLimitExceeded) as exc:
        await coordinator.dispatch_reaction(
            workspace_id="W",
            agent_id="A",
            thread_id="T",
            event_id="r2",
            reaction="+1",
            now=now,
        )
    assert isinstance(exc.value, TurnsLimitExceeded)
