"""Approval writers arbitrate under a common Task-first row lock.

PostgreSQL cases deliberately observe a real lock wait before releasing the
winner. SQLite has no row-level FOR UPDATE, so its cases verify both serial
orders and separately inject a stale approval snapshot.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select, text

from slack_hub import tasks
from slack_hub.approvals import expire_due
from slack_hub.audit import verify_chain
from slack_hub.clock import FrozenClock
from slack_hub.db import Approval, AuditEvent, Dispatch, Installation, PermitIntent, Task
from slack_hub.hub_errors import HubError
from slack_hub.queue import PostgresQueue
from slack_hub.tasks import approve_task, create_task, deny_task

from .conftest import NOW, hub_settings
from .permit_db_fixture import race_db as race_db


class _NoRemotePermit:
    async def create_for_task(self, task):
        raise AssertionError("approval must not issue a permit inline")

    async def issue_intent(self, request_json):
        raise AssertionError("this test does not run the permit worker")


async def _seed(factory):
    settings = hub_settings().model_copy(
        update={
            "hub_env": "production",
            "amw_gateway_url": "https://gateway.example.invalid",
            "amw_issuer_wallet_id": "wal_test_issuer",
            "amw_subject_wallet_id": "wal_test_subject",
        }
    )
    clock = FrozenClock(NOW)
    queue = PostgresQueue(factory, clock)
    async with factory.begin() as session:
        session.add(
            Installation(slack_team_id="T_TEST", amw_tenant_id="tenant-test", installed_at=NOW)
        )
        outcome = await create_task(
            session,
            settings=settings,
            queue=queue,
            permits=_NoRemotePermit(),
            clock=clock,
            idempotency_key="approval-race",
            slack_team_id="T_TEST",
            amw_tenant_id="tenant-test",
            org_id="T_TEST",
            channel_id="C_CONNECT",
            requester_user_id="U_REQUESTER",
            bot_id="worker-bot",
            title="approval race fixture",
            input_text="test",
            budget_credits=Decimal("5"),
            max_turns=3,
            deadline_seconds=24 * 3600,
            requires_approval=True,
            actor_type="slack_user",
            actor_id="U_REQUESTER",
        )
        assert outcome.task.state == "pending_approval"
        return outcome.task.task_id, settings, queue, clock


async def _wait_for_pg_block(factory, pid):
    # A real server lock wait is stronger than a timing-based sleep or merely
    # starting the competing coroutine. The caller bounds the entire race.
    async with factory() as session:
        while not await session.scalar(
            text("SELECT cardinality(pg_blocking_pids(:pid)) > 0"), {"pid": pid}
        ):
            await asyncio.sleep(0.01)


async def _assert_winner(factory, task_id, winner):
    async with factory() as session:
        task = await session.get(Task, task_id)
        approval = await session.scalar(select(Approval).where(Approval.task_id == task_id))
        intent = await session.get(PermitIntent, task_id)
        actions = list(
            await session.scalars(select(AuditEvent.action).where(AuditEvent.task_id == task_id))
        )
        assert task.permit_id is None
        assert (
            await session.scalar(
                select(func.count()).select_from(Dispatch).where(Dispatch.task_id == task_id)
            )
            == 0
        )
        assert actions.count("approval.requested") == 1
        if winner == "approve":
            assert task.state == "pending_approval"
            assert task.approved_by_user_id == "U_APPROVER"
            assert approval.status == "granted"
            assert intent is not None and intent.status == "pending" and intent.attempts == 0
            assert intent.task_version == task.version
            assert actions.count("approval.granted") == 1
            assert actions.count("permit.intent") == 1
            assert "approval.denied" not in actions and "approval.expired" not in actions
        else:
            expected = "expired" if winner == "expiry" else "denied"
            assert task.state == expected and approval.status == expected
            assert intent is None
            assert actions.count(f"approval.{expected}") == 1
            assert "approval.granted" not in actions and "permit.intent" not in actions
        assert await verify_chain(session)


@pytest.mark.parametrize("rival", ["deny", "expiry"])
@pytest.mark.parametrize("winner", ["approve", "rival"])
async def test_approval_writers_cannot_invert_locks_or_duplicate_intents(
    race_db, monkeypatch, rival, winner
):
    engine, factory = race_db
    task_id, settings, queue, clock = await _seed(factory)
    expires = NOW + timedelta(seconds=settings.hub_approval_ttl_seconds + 1)
    entered, release = asyncio.Event(), asyncio.Event()
    concurrent = engine.dialect.name == "postgresql"

    async def pause():
        entered.set()
        await release.wait()

    async def approve(pid_future=None):
        try:
            async with factory.begin() as session:
                if pid_future is not None:
                    pid_future.set_result(await session.scalar(text("SELECT pg_backend_pid()")))
                task = await session.get(Task, task_id)
                await approve_task(
                    session,
                    task,
                    approver_user_id="U_APPROVER",
                    settings=settings,
                    queue=queue,
                    permits=_NoRemotePermit(),
                    clock=clock,
                )
            return "approved"
        except HubError as error:
            return error.code

    async def other(pid_future=None):
        try:
            async with factory.begin() as session:
                if pid_future is not None:
                    pid_future.set_result(await session.scalar(text("SELECT pg_backend_pid()")))
                if rival == "deny":
                    task = await session.get(Task, task_id)
                    await deny_task(
                        session,
                        task,
                        approver_user_id="U_APPROVER",
                        settings=settings,
                        clock=clock,
                    )
                    return "denied"
                if concurrent and winner == "rival":
                    refresh = session.refresh

                    async def paused_refresh(instance, *args, **kwargs):
                        # Expiry reaches here only after acquiring Task's
                        # lock and before reading/updating Approval again.
                        if isinstance(instance, Approval):
                            await pause()
                        return await refresh(instance, *args, **kwargs)

                    monkeypatch.setattr(session, "refresh", paused_refresh)
                return await expire_due(session, at=expires)
        except HubError as error:
            return error.code

    if concurrent:
        if winner == "approve":
            original = tasks.grant_approval

            async def paused_grant(*args, **kwargs):
                # approve_task already holds Task here; it has not
                # obtained a write lock on Approval yet.
                await pause()
                return await original(*args, **kwargs)

            monkeypatch.setattr(tasks, "grant_approval", paused_grant)
        elif rival == "deny":
            original = tasks.deny_approval

            async def paused_deny(*args, **kwargs):
                await pause()
                return await original(*args, **kwargs)

            monkeypatch.setattr(tasks, "deny_approval", paused_deny)

        first, second = (approve, other) if winner == "approve" else (other, approve)
        pid_future = asyncio.get_running_loop().create_future()
        try:
            async with asyncio.timeout(15), asyncio.TaskGroup() as group:
                lead = group.create_task(first())
                await entered.wait()
                follower = group.create_task(second(pid_future))
                pid = await pid_future
                await _wait_for_pg_block(factory, pid)
                assert not follower.done()
                release.set()
        finally:
            release.set()
        first_result, second_result = lead.result(), follower.result()
    else:
        # SQLite spec: both serial orders produce the same winner semantics.
        first, second = (approve, other) if winner == "approve" else (other, approve)
        async with asyncio.timeout(15):
            first_result = await first()
            second_result = await second()

    if winner == "approve":
        assert first_result == "approved"
        assert second_result == ([] if rival == "expiry" else "invalid_transition")
        await _assert_winner(factory, task_id, "approve")
    else:
        assert first_result == ([task_id] if rival == "expiry" else "denied")
        assert second_result == "task_not_dispatchable"
        await _assert_winner(factory, task_id, rival)


async def test_expiry_rechecks_its_stale_pending_snapshot_after_grant(race_db, monkeypatch):
    _, factory = race_db
    task_id, settings, queue, clock = await _seed(factory)
    expires = NOW + timedelta(seconds=settings.hub_approval_ttl_seconds + 1)
    snapshot, release = asyncio.Event(), asyncio.Event()

    async def expire():
        async with factory.begin() as session:
            get = session.get

            async def paused_get(entity, *args, **kwargs):
                if entity is Task:
                    # expire_due has already selected an expired pending
                    # approval. Force grant to commit before Task is locked.
                    snapshot.set()
                    await release.wait()
                return await get(entity, *args, **kwargs)

            monkeypatch.setattr(session, "get", paused_get)
            return await expire_due(session, at=expires)

    try:
        async with asyncio.timeout(15), asyncio.TaskGroup() as group:
            expiry = group.create_task(expire())
            await snapshot.wait()
            async with factory.begin() as session:
                task = await session.get(Task, task_id)
                await approve_task(
                    session,
                    task,
                    approver_user_id="U_APPROVER",
                    settings=settings,
                    queue=queue,
                    permits=_NoRemotePermit(),
                    clock=clock,
                )
            release.set()
    finally:
        release.set()
    assert expiry.result() == []
    await _assert_winner(factory, task_id, "approve")
