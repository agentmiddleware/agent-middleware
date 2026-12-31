"""Run against a disposable local PostgreSQL database only. See README.md."""

from __future__ import annotations

import asyncio
import os

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.schema import CreateSchema, DropSchema

from slack_hub.audit import append_audit, verify_chain
from slack_hub.config import SlackHubLimiterConfig
from slack_hub.db import (
    AuditEvent,
    FallbackNonce,
    SlackHubAgentBudget,
    SlackHubRateBucket,
    SlackHubThreadLimit,
    make_engine,
    make_session_factory,
)
from slack_hub.errors import BudgetLimitExceeded
from slack_hub.fallback.inbound import _remember_nonce
from slack_hub.fallback.signing import new_nonce
from slack_hub.ids import new_id, new_task_id
from slack_hub.limiter import DispatchLimitRequest, SlackHubLimiter
from slack_hub.tasks import _stored_fingerprint, fingerprint_payload

from .conftest import NOW


@pytest.fixture
async def pools():
    url = os.getenv("HUB_AUDIT_TEST_DATABASE_URL")
    if not url:
        pytest.skip("set HUB_AUDIT_TEST_DATABASE_URL to opt in to disposable PostgreSQL")
    target = make_url(url)
    if not (
        os.getenv("AMW_TEST_DB_DISPOSABLE") == "1"
        and target.drivername == "postgresql+asyncpg"
        and target.host == "127.0.0.1"
        and target.port
        and target.database
        and target.database.startswith("amw_")
        and not target.query
    ):
        pytest.fail("expected a disposable local PostgreSQL test database")
    schema = new_id("hubtest")
    engines = [
        make_engine(url, ack_pool=ack).execution_options(schema_translate_map={None: schema})
        for ack in (False, True)
    ]
    try:
        async with engines[0].begin() as conn:
            await conn.execute(CreateSchema(schema))
            await conn.run_sync(AuditEvent.__table__.create)
            await conn.run_sync(FallbackNonce.__table__.create)
        try:
            yield engines
        finally:
            async with engines[0].begin() as conn:
                await conn.execute(DropSchema(schema, cascade=True))
    finally:
        for engine in engines:
            await engine.dispose()


async def _append(session, action, **kwargs):
    return await append_audit(
        session, at=NOW, actor_type="system", actor_id="hub", action=action, **kwargs
    )


async def _actions(factory):
    async with factory() as session:
        assert await verify_chain(session)
        return list(await session.scalars(select(AuditEvent.action).order_by(AuditEvent.audit_id)))


async def test_concurrent_batches_never_share_a_predecessor(pools):
    factories = [make_session_factory(engine) for engine in pools]
    barrier = asyncio.Barrier(4)

    async def writer(index):
        async with factories[index % 2].begin() as session:
            for item in range(2):
                await _append(session, f"{index}/{item}")
            # A provider can still be running at this point. Do not retain
            # a global audit lock or expose a partial batch during its call.
            assert not await session.scalar(
                text(
                    "SELECT EXISTS (SELECT FROM pg_locks WHERE pid = pg_backend_pid() "
                    "AND locktype = 'advisory' AND granted)"
                )
            )
            await barrier.wait()

    async with asyncio.timeout(15), asyncio.TaskGroup() as group:
        for index in range(4):
            group.create_task(writer(index))
    actions = await _actions(factories[0])
    assert sorted(actions[i : i + 2] for i in range(0, len(actions), 2)) == [
        [f"{index}/0", f"{index}/1"] for index in range(4)
    ]


async def test_session_reuse_savepoints_and_pending_fingerprint(pools):
    factory, observer = map(make_session_factory, pools)
    task_id = new_task_id()
    fingerprint = fingerprint_payload({"task": task_id})
    async with factory() as session:
        await _append(session, "discard")
        await session.rollback()
        async with session.begin():
            await _append(session, "first")
            nested = await session.begin_nested()
            async with session.begin_nested():
                await _append(
                    session, "task.created", task_id=task_id, details={"fingerprint": fingerprint}
                )
            assert await _stored_fingerprint(session, task_id) == fingerprint
            await nested.rollback()
            assert await _stored_fingerprint(session, task_id) is None
            async with session.begin_nested():
                await _append(session, "second")
            async with observer.begin() as other:
                assert not await other.scalar(select(func.count()).select_from(AuditEvent))
                await _append(other, "intervening")
    assert await _actions(factory) == ["intervening", "first", "second"]


async def test_audit_failure_rolls_back_business_rows(pools):
    factory, observer = map(make_session_factory, pools)
    nonce = new_nonce()
    async with factory() as session:
        with pytest.raises(IntegrityError, match="ck_audit_decision"):
            async with session.begin():
                await _remember_nonce(session, nonce, NOW, window=300)
                await _append(session, "first")
                await _append(session, "invalid", decision="invalid")
        async with session.begin():
            await _append(session, "after")
    async with observer() as other:
        assert await other.get(FallbackNonce, nonce) is None
    assert await _actions(observer) == ["after"]


@pytest.mark.parametrize("isolation", ["AUTOCOMMIT", "REPEATABLE READ"])
async def test_reject_nontransactional_or_stale_snapshots(pools, isolation):
    factory = make_session_factory(pools[0].execution_options(isolation_level=isolation))
    with pytest.raises(RuntimeError, match="READ COMMITTED"):
        async with factory.begin() as session:
            await _append(session, "unsafe")
    assert await _actions(make_session_factory(pools[1])) == []


async def test_limiter_concurrent_reservations_and_workspace_isolation(pools):
    """Competing workers can only consume the configured number of credits."""
    schema = pools[0].get_execution_options()["schema_translate_map"][None]
    async with pools[0].begin() as conn:
        for table in (SlackHubAgentBudget, SlackHubRateBucket, SlackHubThreadLimit):
            await conn.run_sync(table.__table__.create)

    async def reserve(idx: int, workspace: str) -> bool:
        factory = make_session_factory(pools[idx % len(pools)])
        limiter = SlackHubLimiter(factory, SlackHubLimiterConfig(default_budget_credits=3))
        async with factory.begin() as session:
            # The limiter uses raw SQL. Scope it to the isolated test schema.
            await session.execute(
                text("SELECT set_config('search_path', :schema, true)"), {"schema": schema}
            )
            try:
                await limiter.check_and_consume(
                    DispatchLimitRequest(workspace, "shared-agent", "thread", now=NOW),
                    session=session,
                )
            except BudgetLimitExceeded:
                return False
            return True

    assert sum(await asyncio.gather(*(reserve(i, "first") for i in range(10)))) == 3
    assert await reserve(0, "second")
    async with make_session_factory(pools[0])() as session:
        for table, counter in (
            (SlackHubAgentBudget, SlackHubAgentBudget.spent_credits),
            (SlackHubRateBucket, SlackHubRateBucket.request_count),
            (SlackHubThreadLimit, SlackHubThreadLimit.turn_count),
        ):
            rows = await session.execute(select(table.workspace_id, counter))
            assert dict(rows.all()) == {"first": 3, "second": 1}
