"""Real database contenders for a single tenant-scoped task key."""

import asyncio
from decimal import Decimal

import pytest
from sqlalchemy import func, select, text

from slack_hub.clock import FrozenClock
from slack_hub.db import AuditEvent, Base, Dispatch, Installation, Task, make_session_factory
from slack_hub.hub_errors import HubError
from slack_hub.permits import permit_transaction
from slack_hub.queue import PostgresQueue
from slack_hub.tasks import create_task

from .conftest import NOW, hub_settings
from .permit_client import FakePermitClient
from .test_audit_postgres import pools as pools


async def _create(session, factory, permits, body):
    clock = FrozenClock(NOW)
    return await create_task(
        session,
        settings=hub_settings(),
        queue=PostgresQueue(factory, clock),
        permits=permits,
        clock=clock,
        idempotency_key="same-key-concurrent-create",
        slack_team_id="T_TEST",
        amw_tenant_id="tenant-test",
        org_id="T_TEST",
        channel_id="C_CONNECT",
        requester_user_id="U_REQUESTER",
        bot_id="worker-bot",
        title="summarize",
        input_text=body,
        budget_credits=Decimal("10"),
        max_turns=4,
        deadline_seconds=3600,
        requires_approval=False,
        actor_type="slack_user",
        actor_id="U_REQUESTER",
    )


@pytest.mark.parametrize("changed", [False, True])
async def test_postgres_idempotent_create_waits_for_winner(pools, changed):
    async with pools[0].begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    first, second = map(make_session_factory, pools)
    async with first.begin() as session:
        session.add(
            Installation(slack_team_id="T_TEST", amw_tenant_id="tenant-test", installed_at=NOW)
        )
    permits = FakePermitClient()
    entering = asyncio.get_running_loop().create_future()

    async def retry():
        async with second.begin() as session:
            entering.set_result(await session.scalar(text("SELECT pg_backend_pid()")))
            try:
                return await _create(session, second, permits, "different" if changed else "same")
            except HubError as error:
                # A mismatched retry must leave the caller's transaction usable.
                assert await session.scalar(select(Task.task_id)) == winner.task.task_id
                return error

    async with asyncio.timeout(10), asyncio.TaskGroup() as group:
        async with first() as session, permit_transaction(session, first, FrozenClock(NOW)):
            winner = await _create(session, first, permits, "same")
            other = group.create_task(retry())
            # Commit only once the second connection is actually waiting on our insert.
            pid = await entering
            while not await session.scalar(
                text("SELECT pg_backend_pid() = ANY(pg_blocking_pids(:pid))"), {"pid": pid}
            ):
                await asyncio.sleep(0.01)

    assert winner.created
    result = other.result()
    if changed:
        assert isinstance(result, HubError)
        assert result.code == "idempotency_conflict"
        assert result.http_status == 409
    else:
        assert not isinstance(result, HubError)
        assert not result.created and result.task.task_id == winner.task.task_id
        assert result.task.state == winner.task.state == "queued"
    assert len(permits.created) == 1
    async with second() as session:
        assert await session.scalar(select(func.count()).select_from(Task)) == 1
        assert await session.scalar(select(func.count()).select_from(Dispatch)) == 1
        assert (
            await session.scalar(
                select(func.count())
                .select_from(AuditEvent)
                .where(AuditEvent.action == "task.created")
            )
            == 1
        )


async def test_create_rollback_does_not_leave_a_claim_or_job(factory):
    permits = FakePermitClient()
    async with factory() as session:
        await _create(session, factory, permits, "first")
        await session.rollback()
    async with factory.begin() as session:
        assert await session.scalar(select(Task)) is None
        assert await session.scalar(select(Dispatch)) is None
        assert (await _create(session, factory, permits, "second")).created
