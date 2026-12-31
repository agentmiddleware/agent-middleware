"""The hub leases each SQLite connection to only one transaction at a time."""

import asyncio
from decimal import Decimal

import pytest
from sqlalchemy import event, select, text

from slack_hub.config import SlackHubLimiterConfig
from slack_hub.db import (
    Base,
    SlackHubAgentBudget,
    SlackHubRateBucket,
    SlackHubThreadLimit,
    make_engine,
    make_session_factory,
)
from slack_hub.errors import BudgetLimitExceeded
from slack_hub.limiter import DispatchLimitRequest, SlackHubLimiter

MEMORY = "sqlite+aiosqlite:///:memory:"
ALLOWED = DispatchLimitRequest("allowed", "agent", "thread")
DENIED = DispatchLimitRequest("denied", "agent", "thread", Decimal(2))


@pytest.mark.parametrize("caller_owned", [False, True])
async def test_concurrent_denial_cannot_leak_into_another_commit(caller_owned):
    engine = make_engine(MEMORY)
    factory = make_session_factory(engine)
    limiter = SlackHubLimiter(factory, SlackHubLimiterConfig(default_budget_credits=1))

    async def reserve(request):
        if caller_owned:
            async with factory.begin() as session:
                return await limiter.check_and_consume(request, session=session)
        return await limiter.check_and_consume(request)

    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        accepted, rejected = await asyncio.gather(
            reserve(ALLOWED), reserve(DENIED), return_exceptions=True
        )
        assert isinstance(rejected, BudgetLimitExceeded), rejected
        assert accepted.spent_credits == ALLOWED.cost_credits
        async with factory() as session:
            for table in (SlackHubRateBucket, SlackHubThreadLimit, SlackHubAgentBudget):
                assert list(await session.scalars(select(table.workspace_id))) == [
                    ALLOWED.workspace_id
                ]
    finally:
        await engine.dispose()


@pytest.mark.parametrize(
    "url",
    [
        MEMORY,
        "sqlite+aiosqlite://",
        "sqlite+aiosqlite:///file:hub?mode=memory&cache=shared&uri=true",
    ],
)
async def test_waiter_cancellation_does_not_release_the_callers_transaction(url):
    engine = make_engine(url)
    factory = make_session_factory(engine)
    limiter = SlackHubLimiter(factory)
    checkouts = []
    started = asyncio.Event()

    @event.listens_for(engine.sync_engine, "checkout")
    def checkout(*_):
        checkouts.append(1)

    async def wait_for_connection():
        started.set()
        await limiter.check_and_consume(ALLOWED)

    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with factory() as owner:
            async with owner.begin_nested():
                await limiter.check_and_consume(ALLOWED, session=owner)
            checkouts.clear()
            waiter = asyncio.create_task(wait_for_connection())
            await started.wait()
            waiter.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiter
            assert not checkouts
            await owner.rollback()
        async with asyncio.timeout(3):
            result = await limiter.check_and_consume(ALLOWED)
        assert (result.rate_count, result.turn_count, result.spent_credits) == (1, 1, 1)
    finally:
        await engine.dispose()


async def test_file_connections_are_independent_and_enforce_foreign_keys(tmp_path):
    engine = make_engine(f"sqlite+aiosqlite:///{tmp_path / 'hub.db'}")
    try:
        async with engine.begin() as conn:
            await conn.execute(text("CREATE TABLE visibility (num INTEGER)"))
        async with engine.begin() as writer:
            await writer.execute(text("INSERT INTO visibility VALUES (1)"))
            async with asyncio.timeout(3), engine.connect() as reader:
                assert await reader.scalar(text("PRAGMA foreign_keys")) == 1
                assert await reader.scalar(text("SELECT count(*) FROM visibility")) == 0
        async with engine.connect() as reader:
            assert await reader.scalar(text("SELECT count(*) FROM visibility")) == 1
    finally:
        await engine.dispose()
