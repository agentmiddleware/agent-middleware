"""Unit tests for Slack hub limiter, config, costs, and idempotency."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from slack_hub.config import SlackHubLimiterConfig, load_limiter_config
from slack_hub.cost import DISPATCH_REACTION, estimate_dispatch_cost
from slack_hub.errors import (
    BudgetLimitExceeded,
    RateLimitExceeded,
    TurnsLimitExceeded,
    WallTimeLimitExceeded,
)
from slack_hub.idempotency import derive_slack_hub_idempotency_key
from slack_hub.limiter import DispatchLimitRequest
from slack_hub.upstream_status import (
    SlackHubStatusAnswer,
    SlackHubStatusQuery,
    clear_slack_hub_status_lookups,
    lookup_slack_hub_status,
    register_slack_hub_status_lookup,
)


def test_budget_parameters_bind_as_numeric() -> None:
    from sqlalchemy.dialects.postgresql import asyncpg

    from slack_hub.limiter import _budget_insert_stmt, _budget_update_stmt

    dialect = asyncpg.dialect()
    insert_sql = str(_budget_insert_stmt().compile(dialect=dialect))
    update_sql = str(_budget_update_stmt().compile(dialect=dialect))
    assert "::NUMERIC(20, 8)" in insert_sql
    assert "::NUMERIC(20, 8)" in update_sql
    assert "VARCHAR" not in insert_sql
    assert "VARCHAR" not in update_sql


def test_load_limiter_config_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "SLACK_HUB_MAX_TURNS",
        "SLACK_HUB_MAX_WALL_SECONDS",
        "SLACK_HUB_RATE_LIMIT",
        "SLACK_HUB_RATE_WINDOW_SECONDS",
        "SLACK_HUB_DEFAULT_BUDGET_CREDITS",
    ):
        monkeypatch.delenv(name, raising=False)
    config = load_limiter_config()
    assert config == SlackHubLimiterConfig(
        max_turns=20,
        max_wall_seconds=600,
        rate_limit=60,
        rate_window_seconds=60,
        default_budget_credits=1000.0,
    )


def test_load_limiter_config_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SLACK_HUB_MAX_TURNS", "7")
    monkeypatch.setenv("SLACK_HUB_MAX_WALL_SECONDS", "120")
    monkeypatch.setenv("SLACK_HUB_RATE_LIMIT", "9")
    monkeypatch.setenv("SLACK_HUB_RATE_WINDOW_SECONDS", "30")
    monkeypatch.setenv("SLACK_HUB_DEFAULT_BUDGET_CREDITS", "50.5")
    config = load_limiter_config()
    assert config.max_turns == 7
    assert config.max_wall_seconds == 120
    assert config.rate_limit == 9
    assert config.rate_window_seconds == 30
    assert config.default_budget_credits == 50.5


def test_estimate_dispatch_cost_reaction_cheaper_than_default() -> None:
    assert estimate_dispatch_cost(DISPATCH_REACTION) == Decimal("0.25")
    assert estimate_dispatch_cost("mention", token_estimate=2000) == Decimal(3)


def test_idempotency_key_stable_for_same_event() -> None:
    kwargs = {
        "workspace_id": "T1",
        "thread_id": "C1.123",
        "agent_id": "agent-a",
        "event_id": "Ev123",
        "kind": "mention",
        "payload": {"text": "hello", "timestamp": "volatile"},
    }
    with pytest.warns(UserWarning, match="unstable_field"):
        first = derive_slack_hub_idempotency_key(**kwargs)
    kwargs["payload"] = {"text": "hello"}
    second = derive_slack_hub_idempotency_key(**kwargs)
    assert first == second
    assert first.startswith("amwk1_")


@pytest.mark.asyncio
async def test_upstream_status_lookup_fixture() -> None:
    clear_slack_hub_status_lookups()
    store = {
        "d1": SlackHubStatusAnswer(
            delivered=True, receipt_id="receipt-1", result_payload={"ok": True}
        )
    }

    async def _lookup(query: SlackHubStatusQuery) -> SlackHubStatusAnswer | None:
        return store.get(query.dispatch_id)

    register_slack_hub_status_lookup("https://example.test", _lookup)
    answer = await lookup_slack_hub_status(
        SlackHubStatusQuery(
            dispatch_id="d1",
            idempotency_key="k",
            workspace_id="T",
            agent_id="A",
            thread_id="th",
            upstream_origin="https://example.test",
        )
    )
    assert answer is not None
    assert answer.receipt_id == "receipt-1"
    clear_slack_hub_status_lookups()


@pytest.mark.asyncio
async def test_turns_limit_rejects(sqlite_limiter) -> None:
    limiter, _, _ = sqlite_limiter
    now = datetime(2026, 1, 1, 12, 0, 0)
    for i in range(3):
        await limiter.check_and_consume(
            DispatchLimitRequest(
                workspace_id="W",
                agent_id="A",
                thread_id="T",
                cost_credits=Decimal(0),
                now=now + timedelta(seconds=i),
            )
        )
    with pytest.raises(TurnsLimitExceeded) as exc:
        await limiter.check_and_consume(
            DispatchLimitRequest(
                workspace_id="W",
                agent_id="A",
                thread_id="T",
                cost_credits=Decimal(0),
                now=now + timedelta(seconds=3),
            )
        )
    assert exc.value.limit == "turns"


@pytest.mark.asyncio
async def test_wall_time_limit_rejects(sqlite_limiter) -> None:
    limiter, _, _ = sqlite_limiter
    start = datetime(2026, 1, 1, 12, 0, 0)
    await limiter.check_and_consume(
        DispatchLimitRequest(
            workspace_id="W",
            agent_id="A",
            thread_id="wall",
            cost_credits=Decimal(0),
            now=start,
        )
    )
    with pytest.raises(WallTimeLimitExceeded) as exc:
        await limiter.check_and_consume(
            DispatchLimitRequest(
                workspace_id="W",
                agent_id="A",
                thread_id="wall",
                cost_credits=Decimal(0),
                now=start + timedelta(seconds=61),
            )
        )
    assert exc.value.limit == "wall_time"


@pytest.mark.asyncio
async def test_rate_limit_rejects(sqlite_limiter) -> None:
    limiter, _, _ = sqlite_limiter
    now = datetime(2026, 1, 1, 12, 0, 0)
    for i in range(5):
        await limiter.check_and_consume(
            DispatchLimitRequest(
                workspace_id="W",
                agent_id="rate-agent",
                thread_id=f"t-{i}",
                cost_credits=Decimal(0),
                now=now,
            )
        )
    with pytest.raises(RateLimitExceeded):
        await limiter.check_and_consume(
            DispatchLimitRequest(
                workspace_id="W",
                agent_id="rate-agent",
                thread_id="t-overflow",
                cost_credits=Decimal(0),
                now=now,
            )
        )


@pytest.mark.asyncio
async def test_budget_limit_rejects(sqlite_limiter) -> None:
    limiter, _, _ = sqlite_limiter
    now = datetime(2026, 1, 1, 12, 0, 0)
    await limiter.check_and_consume(
        DispatchLimitRequest(
            workspace_id="W",
            agent_id="budget-agent",
            thread_id="b1",
            cost_credits=Decimal(10),
            now=now,
        )
    )
    with pytest.raises(BudgetLimitExceeded):
        await limiter.check_and_consume(
            DispatchLimitRequest(
                workspace_id="W",
                agent_id="budget-agent",
                thread_id="b2",
                cost_credits=Decimal("0.01"),
                now=now + timedelta(seconds=1),
            )
        )


@pytest.mark.asyncio
async def test_rejected_dispatch_does_not_increment_further(sqlite_limiter) -> None:
    limiter, session_factory, _ = sqlite_limiter
    now = datetime(2026, 1, 1, 12, 0, 0)
    for i in range(3):
        await limiter.check_and_consume(
            DispatchLimitRequest(
                workspace_id="W",
                agent_id="A",
                thread_id="stable",
                cost_credits=Decimal(0),
                now=now + timedelta(seconds=i),
            )
        )
    with pytest.raises(TurnsLimitExceeded):
        await limiter.check_and_consume(
            DispatchLimitRequest(
                workspace_id="W",
                agent_id="A",
                thread_id="stable",
                cost_credits=Decimal(0),
                now=now + timedelta(seconds=3),
            )
        )
    async with session_factory() as session:
        row = (
            await session.execute(
                __import__("sqlalchemy").text(
                    "SELECT turn_count FROM slack_hub_thread_limits "
                    "WHERE workspace_id='W' AND thread_id='stable'"
                )
            )
        ).one()
    assert int(row[0]) == 3


async def test_turns_limit_has_retry_after_seconds(sqlite_limiter):
    """TurnsLimitExceeded includes retry_after_seconds for HTTP 429 response."""
    _existing_limiter, session_factory, _engine = sqlite_limiter
    from slack_hub.limiter import SlackHubLimiter

    limiter = SlackHubLimiter(
        session_factory=session_factory,
        config=SlackHubLimiterConfig(max_turns=1),
    )
    now = datetime.now()

    # First turn succeeds
    await limiter.check_and_consume(
        DispatchLimitRequest(
            workspace_id="W",
            agent_id="A",
            thread_id="thread-1",
            cost_credits=Decimal(0),
            now=now,
        )
    )

    # Second turn exceeds limit and includes retry_after_seconds
    with pytest.raises(TurnsLimitExceeded) as exc_info:
        await limiter.check_and_consume(
            DispatchLimitRequest(
                workspace_id="W",
                agent_id="A",
                thread_id="thread-1",
                cost_credits=Decimal(0),
                now=now + timedelta(seconds=1),
            )
        )

    assert exc_info.value.retry_after_seconds == 300
    assert exc_info.value.limit == "turns"


async def test_rate_limit_has_retry_after_seconds(sqlite_limiter):
    """RateLimitExceeded includes retry_after_seconds for HTTP 429 response."""
    _existing_limiter, session_factory, _engine = sqlite_limiter
    from slack_hub.limiter import SlackHubLimiter

    limiter = SlackHubLimiter(
        session_factory=session_factory,
        config=SlackHubLimiterConfig(rate_limit=1, rate_window_seconds=60),
    )
    # 11 seconds into an epoch-aligned 60 second window.
    now = datetime(1970, 1, 1, 0, 0, 10)

    # First request succeeds
    await limiter.check_and_consume(
        DispatchLimitRequest(
            workspace_id="W",
            agent_id="A",
            thread_id="thread-1",
            cost_credits=Decimal(0),
            now=now,
        )
    )

    # Second request exceeds rate limit and includes the window remainder.
    with pytest.raises(RateLimitExceeded) as exc_info:
        await limiter.check_and_consume(
            DispatchLimitRequest(
                workspace_id="W",
                agent_id="A",
                thread_id="thread-2",
                cost_credits=Decimal(0),
                now=now + timedelta(seconds=1),
            )
        )

    assert exc_info.value.retry_after_seconds == 49
    assert exc_info.value.limit == "rate"


async def test_budget_limit_has_retry_after_seconds(sqlite_limiter):
    """BudgetLimitExceeded includes retry_after_seconds for HTTP 429 response."""
    _existing_limiter, session_factory, _engine = sqlite_limiter
    from slack_hub.limiter import SlackHubLimiter

    limiter = SlackHubLimiter(
        session_factory=session_factory,
        config=SlackHubLimiterConfig(default_budget_credits=100.0),
    )
    now = datetime.now()

    # Request that would exceed budget includes retry_after_seconds
    with pytest.raises(BudgetLimitExceeded) as exc_info:
        await limiter.check_and_consume(
            DispatchLimitRequest(
                workspace_id="W",
                agent_id="A",
                thread_id="thread-1",
                cost_credits=Decimal(101),
                now=now,
            )
        )

    assert exc_info.value.retry_after_seconds == 300
    assert exc_info.value.limit == "budget"


async def test_wall_time_limit_has_retry_after_seconds(sqlite_limiter):
    """WallTimeLimitExceeded includes retry_after_seconds for HTTP 429 response."""
    _existing_limiter, session_factory, _engine = sqlite_limiter
    from slack_hub.limiter import SlackHubLimiter

    limiter = SlackHubLimiter(
        session_factory=session_factory,
        config=SlackHubLimiterConfig(max_wall_seconds=10),
    )
    now = datetime.now()

    # First request starts the timer
    await limiter.check_and_consume(
        DispatchLimitRequest(
            workspace_id="W",
            agent_id="A",
            thread_id="thread-1",
            cost_credits=Decimal(0),
            now=now,
        )
    )

    # Request after wall time limit includes retry_after_seconds
    with pytest.raises(WallTimeLimitExceeded) as exc_info:
        await limiter.check_and_consume(
            DispatchLimitRequest(
                workspace_id="W",
                agent_id="A",
                thread_id="thread-1",
                cost_credits=Decimal(0),
                now=now + timedelta(seconds=11),
            )
        )

    assert exc_info.value.retry_after_seconds == 300
    assert exc_info.value.limit == "wall_time"


async def test_agent_budget_is_scoped_and_preserves_existing_ceilings(sqlite_limiter):
    from slack_hub.limiter import SlackHubLimiter

    original, factory, _ = sqlite_limiter
    lower_default = SlackHubLimiter(factory, SlackHubLimiterConfig(default_budget_credits=1))
    first = DispatchLimitRequest("first", "bot", "thread", Decimal(4))
    assert (await original.check_and_consume(first)).spent_credits == 4
    assert (await lower_default.check_and_consume(first)).spent_credits == 8
    with pytest.raises(BudgetLimitExceeded):
        await original.check_and_consume(first)
    second = DispatchLimitRequest("second", "bot", "thread", Decimal(4))
    with pytest.raises(BudgetLimitExceeded):
        await lower_default.check_and_consume(second)
    result = await original.check_and_consume(second)
    assert (result.turn_count, result.rate_count, result.spent_credits) == (1, 1, 4)


def test_limiter_statement_cache_separates_wall_clock_dialects():
    from slack_hub.limiter import _rate_stmt, _turn_stmt

    assert _rate_stmt() is _rate_stmt()
    sqlite = _turn_stmt("sqlite")
    postgres = _turn_stmt("postgresql")
    assert sqlite is _turn_stmt("sqlite") and "strftime" in str(sqlite)
    assert postgres is _turn_stmt("postgresql") and "make_interval" in str(postgres)


def test_driver_times_normalize_to_the_same_utc_instant():
    from slack_hub.limiter import _coerce_datetime

    expected = datetime(2026, 1, 1, 10, 0, 0, 456789)
    assert _coerce_datetime("2026-01-01 10:00:00.456789") == expected
    assert _coerce_datetime("2026-01-01T12:00:00.456789+02:00") == expected
    assert _coerce_datetime(expected) == expected


@pytest.mark.parametrize("prior_write", [False, True])
@pytest.mark.parametrize("nested", [False, True])
async def test_caller_rollback_undoes_first_reservation(sqlite_limiter, prior_write, nested):
    from sqlalchemy import delete, func, select

    from slack_hub.db import SlackHubAgentBudget, SlackHubRateBucket, SlackHubThreadLimit

    limiter, factory, _ = sqlite_limiter
    request = DispatchLimitRequest(workspace_id="W", agent_id="A", thread_id="T")
    async with factory() as session:
        async with session.begin():
            if prior_write:
                # Even a no-op write starts a transaction in legacy SQLite.
                await session.execute(delete(SlackHubRateBucket).where(False))
            async with session.begin_nested() if nested else nullcontext():
                first = await limiter.check_and_consume(request, session=session)
                second = await limiter.check_and_consume(request, session=session)
                assert (first.turn_count, second.turn_count) == (1, 2)
            await session.rollback()

    async with factory() as session:
        for model in (SlackHubRateBucket, SlackHubThreadLimit, SlackHubAgentBudget):
            assert await session.scalar(select(func.count()).select_from(model)) == 0


async def test_sqlite_rejects_ambiguous_savepoint_on_reused_session(sqlite_limiter):
    from sqlalchemy import func, select

    from slack_hub.db import SlackHubRateBucket

    limiter, factory, _ = sqlite_limiter
    request = DispatchLimitRequest(workspace_id="W", agent_id="A", thread_id="T")
    async with factory() as session:
        await limiter.check_and_consume(request, session=session)
        await session.rollback()
        async with session.begin():
            async with session.begin_nested():
                await session.execute(select(1))
                with pytest.raises(RuntimeError, match="caller savepoint"):
                    await limiter.check_and_consume(request, session=session)
        assert await session.scalar(select(func.count()).select_from(SlackHubRateBucket)) == 0


async def test_sqlite_rejects_ambiguous_connection_savepoint(sqlite_limiter):
    from sqlalchemy import func, select
    from sqlalchemy.ext.asyncio import AsyncSession

    from slack_hub.db import SlackHubRateBucket

    limiter, _, engine = sqlite_limiter
    request = DispatchLimitRequest(workspace_id="W", agent_id="A", thread_id="T")
    async with engine.begin() as connection:
        async with connection.begin_nested():
            async with AsyncSession(bind=connection) as session:
                with pytest.raises(RuntimeError, match="caller savepoint"):
                    await limiter.check_and_consume(request, session=session)
        assert await connection.scalar(select(func.count()).select_from(SlackHubRateBucket)) == 0


@pytest.mark.parametrize("release", [False, True])
async def test_sqlite_caller_savepoint_owns_its_reservation(sqlite_limiter, release):
    from sqlalchemy import func, select

    from slack_hub.db import SlackHubAgentBudget, SlackHubRateBucket, SlackHubThreadLimit

    limiter, factory, _ = sqlite_limiter
    request = DispatchLimitRequest(workspace_id="W", agent_id="A", thread_id="T")
    async with factory.begin() as session:
        nested = await session.begin_nested()
        await limiter.check_and_consume(request, session=session)
        if release:
            await nested.commit()
        else:
            await nested.rollback()

    async with factory() as session:
        for model in (SlackHubRateBucket, SlackHubThreadLimit, SlackHubAgentBudget):
            assert await session.scalar(select(func.count()).select_from(model)) == int(release)
