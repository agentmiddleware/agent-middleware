"""SQLite limiter transport must retain transaction and binding semantics."""

import asyncio
import logging
import sqlite3
from datetime import datetime
from decimal import Decimal

import aiosqlite
import pytest
from sqlalchemy import event, func, select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from slack_hub.db import Base, SlackHubAgentBudget, SlackHubRateBucket, SlackHubThreadLimit
from slack_hub.errors import BudgetLimitExceeded
from slack_hub.limiter import DispatchLimitRequest, SlackHubLimiter

REQUEST = DispatchLimitRequest(
    "tenant", "agent", "thread", Decimal("2.12500001"), datetime(2026, 1, 1)
)


async def test_sqlite_drains_three_returning_rows_in_three_worker_calls(
    sqlite_limiter, monkeypatch
):
    limiter, _, _ = sqlite_limiter
    calls = []
    original = aiosqlite.Connection.execute_fetchall

    async def fetch(connection, sql, params):
        calls.append(sql)
        return await original(connection, sql, params)

    monkeypatch.setattr(aiosqlite.Connection, "execute_fetchall", fetch)
    result = await limiter.check_and_consume(REQUEST)
    assert len(calls) == 3
    assert all("RETURNING" in stmt for stmt in calls)
    assert (result.rate_count, result.turn_count, result.spent_credits) == (
        1,
        1,
        REQUEST.cost_credits,
    )


@pytest.mark.parametrize("echo", [True, False], ids=["engine-echo", "engine-logger"])
async def test_sqlite_sql_logging_includes_counter_writes(sqlite_limiter, caplog, echo):
    limiter, factory, engine = sqlite_limiter
    if echo:
        engine.echo = True
    else:
        caplog.set_level(logging.INFO, logger="sqlalchemy.engine")

    async with factory.begin() as session:
        result = await limiter.check_and_consume(REQUEST, session=session)
    assert result.spent_credits == REQUEST.cost_credits
    assert sum("RETURNING" in line for line in caplog.messages) == 3


@pytest.mark.parametrize("missing", [True, False], ids=["missing-method", "not-callable"])
async def test_sqlite_cursor_only_driver_keeps_caller_rollback(
    sqlite_limiter, monkeypatch, missing
):
    limiter, factory, _ = sqlite_limiter
    # The SQLAlchemy cursor API does not require the optional driver shortcut.
    if missing:
        monkeypatch.delattr(aiosqlite.Connection, "execute_fetchall")
    else:
        monkeypatch.setattr(aiosqlite.Connection, "execute_fetchall", None)

    async with factory() as session:
        async with session.begin_nested():
            result = await limiter.check_and_consume(REQUEST, session=session)
        await session.rollback()

    assert result.spent_credits == REQUEST.cost_credits
    assert await limiter.check_and_consume(REQUEST) == result


@pytest.mark.parametrize("caller_owned", [False, True])
@pytest.mark.parametrize("failure", ["integrity", "cancel"])
async def test_failed_turn_rolls_back_existing_rate_charge(
    sqlite_limiter, monkeypatch, caller_owned, failure
):
    limiter, factory, _ = sqlite_limiter
    original = aiosqlite.Connection.execute_fetchall

    async def fetch(connection, sql, params):
        result = await original(connection, sql, params)
        if "slack_hub_thread_limits" in sql:
            if failure == "integrity":
                raise sqlite3.IntegrityError("simulated driver failure")
            raise asyncio.CancelledError
        return result

    expected = IntegrityError if failure == "integrity" else asyncio.CancelledError
    with monkeypatch.context() as patch:
        patch.setattr(aiosqlite.Connection, "execute_fetchall", fetch)
        if caller_owned:
            async with factory.begin() as session:
                with pytest.raises(expected):
                    await limiter.check_and_consume(REQUEST, session=session)
        else:
            with pytest.raises(expected):
                await limiter.check_and_consume(REQUEST)

    async with factory() as session:
        for model in (SlackHubThreadLimit, SlackHubRateBucket, SlackHubAgentBudget):
            assert await session.scalar(select(func.count()).select_from(model)) == 0
    assert (await limiter.check_and_consume(REQUEST)).spent_credits == REQUEST.cost_credits


async def test_sqlite_hooks_and_normal_driver_agree_on_fractional_credits(sqlite_limiter):
    limiter, _, engine = sqlite_limiter
    first = await limiter.check_and_consume(REQUEST)
    queries = []

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def record(conn, cursor, statement, parameters, context, executemany):
        queries.append(statement)

    try:
        other = DispatchLimitRequest("other", "agent", "thread", REQUEST.cost_credits, REQUEST.now)
        assert await limiter.check_and_consume(other) == first
        assert sum("RETURNING" in sql for sql in queries) == 3
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", record)

    over = DispatchLimitRequest("tenant", "agent", "thread", Decimal("7.875"), REQUEST.now)
    with pytest.raises(BudgetLimitExceeded):
        await limiter.check_and_consume(over)
    second = await limiter.check_and_consume(REQUEST)
    assert (second.rate_count, second.turn_count, second.spent_credits) == (
        2,
        2,
        2 * REQUEST.cost_credits,
    )


@pytest.mark.parametrize("caller_owned", [False, True])
@pytest.mark.parametrize("closed", [None, "Connection closed", "no active connection"])
async def test_disconnected_driver_invalidates_and_retry_starts_clean(
    tmp_path, monkeypatch, caller_owned, closed
):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'limiter.db'}")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    limiter = SlackHubLimiter(factory)
    invalidations = []

    @event.listens_for(engine.sync_engine, "invalidate")
    def invalidated(*_):
        invalidations.append(1)

    original = aiosqlite.Connection.execute_fetchall

    async def disconnect(connection, sql, params):
        if "slack_hub_thread_limits" in sql:
            if closed:
                raise ValueError(closed)
            await connection.close()
        return await original(connection, sql, params)

    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            await conn.execute(text("CREATE TABLE caller (id INTEGER PRIMARY KEY)"))

        with monkeypatch.context() as patch:
            patch.setattr(aiosqlite.Connection, "execute_fetchall", disconnect)
            with pytest.raises(OperationalError) as error:
                if caller_owned:
                    async with factory.begin() as session:
                        await session.execute(text("INSERT INTO caller VALUES (1)"))
                        await limiter.check_and_consume(REQUEST, session=session)
                else:
                    await limiter.check_and_consume(REQUEST)
        assert error.value.connection_invalidated
        assert len(invalidations) == 1

        async with factory() as session:
            assert await session.scalar(text("SELECT count(*) FROM caller")) == 0
        retry = await limiter.check_and_consume(REQUEST)
        assert (retry.rate_count, retry.turn_count, retry.spent_credits) == (
            1,
            1,
            REQUEST.cost_credits,
        )
    finally:
        await engine.dispose()
