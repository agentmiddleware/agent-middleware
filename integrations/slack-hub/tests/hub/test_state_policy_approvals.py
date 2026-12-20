"""State machine, policy, approvals, and the one-thread invariant."""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select, update

from slack_hub.approvals import expire_due
from slack_hub.audit import append_audit, verify_chain
from slack_hub.db import TASK_STATES, TERMINAL_STATES, AuditEvent, Task
from slack_hub.hub_errors import HubError
from slack_hub.permits import permit_transaction
from slack_hub.policy import PolicyInput, check
from slack_hub.state_machine import legal_pairs, transition
from slack_hub.tasks import approve_task, bind_thread, cancel_task, create_task, deny_task
from tests.hub.conftest import NOW, hub_settings

REASONS = {
    "org": "org_not_allowed",
    "channel": "channel_not_allowed",
    "requester": "requester_not_allowed",
    "bot": "bot_not_allowed",
    "task": "task_not_dispatchable",
    "budget": "budget_exceeded",
}


def _input(**overrides: object) -> PolicyInput:
    base = PolicyInput(
        org_id="T_TEST",
        channel_id="C_CONNECT",
        requester_user_id="U_REQUESTER",
        bot_id="worker-bot",
        task_id="task_policy",
        task_state="queued",
        action="dispatch",
        actor_type="coordinator",
        actor_id="coordinator",
        estimated_credits=Decimal("1"),
        spent_credits=Decimal("0"),
        budget_credits=Decimal("10"),
        is_slack_connect_channel=True,
    )
    return replace(base, **overrides)


def test_policy_checks_fail_independently_and_allow() -> None:
    settings = hub_settings()
    cases = {
        "org": {"org_id": "T_OTHER"},
        "channel": {"channel_id": "C_OTHER"},
        "requester": {"requester_user_id": "U_OTHER"},
        "bot": {"bot_id": "other-bot"},
        "task": {"task_state": "completed"},
        "budget": {"estimated_credits": Decimal("11")},
    }
    for name, overrides in cases.items():
        decision = check(_input(**overrides), settings)
        assert decision.allowed is False
        assert decision.reason_code == REASONS[name]
        assert decision.checks[name] == "fail"
        assert decision.decision_id.startswith("pol-")
        assert len(decision.decision_id) == 4 + 16
    allowed = check(_input(), settings)
    assert allowed.allowed is True
    assert allowed.reason_code == "allowed"
    assert set(allowed.checks.values()) == {"pass"}
    connect = check(_input(is_slack_connect_channel=False), settings)
    assert connect.reason_code == "channel_not_allowed"
    worker = check(_input(action="create", task_state="received", actor_type="bot"), settings)
    assert worker.reason_code == "worker_dispatch_forbidden"
    assert worker.allowed is False


async def _seed(factory, state: str = "received") -> str:
    now = NOW
    token = uuid.uuid4().hex
    async with factory() as session:
        async with session.begin():
            task = Task(
                task_id=f"task_{token}",
                slack_team_id="T_TEST",
                amw_tenant_id="tenant-test",
                org_id="T_TEST",
                channel_id="C_CONNECT",
                thread_ts=None,
                requester_user_id="U_REQUESTER",
                assigned_bot_id="worker-bot",
                title="title",
                input_text="input",
                state="received",
                requires_approval=False,
                budget_credits=Decimal("10"),
                spent_credits=Decimal("0"),
                max_turns=5,
                turn_count=0,
                deadline_at=now + timedelta(hours=1),
                permit_id=None,
                last_receipt_id=None,
                idempotency_key=f"key-{token}",
                version=0,
                created_at=now,
                updated_at=now,
            )
            session.add(task)
            await session.flush()
            if state != "received":
                task.state = state
            task_id = task.task_id
    return task_id


async def test_every_transition_and_audit_row(factory) -> None:
    legal = {(src, dst): reason for src, dst, reason in legal_pairs()}
    for src in TASK_STATES:
        for dst in TASK_STATES:
            task_id = await _seed(factory, "received")
            async with factory() as session:
                async with session.begin():
                    task = await session.get(Task, task_id)
                    assert task is not None
                    if src != "received":
                        task.state = src
                        await session.flush()
                    before = await session.scalar(
                        select(func.count())
                        .select_from(AuditEvent)
                        .where(AuditEvent.task_id == task_id)
                    )
                    reason = legal.get((src, dst))
                    if (src, dst) not in legal:
                        with pytest.raises(HubError) as caught:
                            await transition(
                                session,
                                task,
                                dst,
                                at=NOW,
                                actor_type="coordinator",
                                actor_id="test",
                                reason_code="nope",
                            )
                        assert caught.value.code == "invalid_transition"
                        continue
                    await transition(
                        session,
                        task,
                        dst,
                        at=NOW,
                        actor_type="coordinator",
                        actor_id="test",
                        reason_code=reason,
                    )
                    after = await session.scalar(
                        select(func.count())
                        .select_from(AuditEvent)
                        .where(AuditEvent.task_id == task_id)
                    )
                    assert after == before + 1
                    assert task.state == dst


async def test_failed_requires_turn_limit_reason_outside_the_explicit_pair(factory) -> None:
    task_id = await _seed(factory)
    async with factory() as session:
        async with session.begin():
            task = await session.get(Task, task_id)
            assert task is not None
            with pytest.raises(HubError) as caught:
                await transition(
                    session,
                    task,
                    "failed",
                    at=NOW,
                    actor_type="coordinator",
                    actor_id="test",
                    reason_code="provider_error",
                )
            assert caught.value.code == "invalid_transition"


async def test_optimistic_lock(factory) -> None:
    task_id = await _seed(factory)
    async with factory() as session:
        async with session.begin():
            task = await session.get(Task, task_id)
            assert task is not None
            await transition(
                session,
                task,
                "queued",
                at=NOW,
                actor_type="coordinator",
                actor_id="test",
                reason_code="queued",
            )
            await session.execute(
                update(Task)
                .where(Task.task_id == task_id)
                .values(version=50)
                .execution_options(synchronize_session=False)
            )
            with pytest.raises(HubError) as caught:
                await transition(
                    session,
                    task,
                    "dispatched",
                    at=NOW,
                    actor_type="coordinator",
                    actor_id="test",
                    reason_code="leased",
                )
            assert caught.value.code == "state_conflict"
    assert "completed" in TERMINAL_STATES


async def test_thread_unique(factory) -> None:
    first = await _seed(factory)
    second = await _seed(factory)
    async with factory() as session:
        async with session.begin():
            task_a = await session.get(Task, first)
            task_b = await session.get(Task, second)
            assert task_a is not None and task_b is not None
            await bind_thread(session, task_a, "1700000000.000100")
            with pytest.raises(HubError) as caught:
                await bind_thread(session, task_b, "1700000000.000100")
            assert caught.value.code == "thread_already_bound"


async def test_approvals_grant_deny_requester_and_expiry(factory, monkeypatch) -> None:
    monkeypatch.setenv("HUB_WORKER_TOKEN_WORKER_BOT", "TEST-ONLY-worker-token")
    settings = hub_settings()
    settings.hub_worker_bots["worker-bot"].requires_approval = True
    from slack_hub.clock import FrozenClock
    from slack_hub.queue import PostgresQueue
    from tests.hub.permit_client import FakePermitClient

    clock = FrozenClock(NOW)
    queue = PostgresQueue(factory, clock)
    permits = FakePermitClient()

    async def _create(key: str, requester: str = "U_REQUESTER"):
        async with factory() as session:
            async with session.begin():
                outcome = await create_task(
                    session,
                    settings=settings,
                    queue=queue,
                    permits=permits,
                    clock=clock,
                    idempotency_key=key,
                    slack_team_id="T_TEST",
                    amw_tenant_id="tenant-test",
                    org_id="T_TEST",
                    channel_id="C_CONNECT",
                    requester_user_id=requester,
                    bot_id="worker-bot",
                    title="needs approval",
                    input_text="please",
                    budget_credits=Decimal("5"),
                    max_turns=3,
                    deadline_seconds=3600,
                    requires_approval=None,
                    actor_type="slack_user",
                    actor_id=requester,
                )
                return outcome.task.task_id, outcome.task.state

    granted_id, state = await _create("apr-grant")
    assert state == "pending_approval"
    async with factory() as session:
        async with session.begin():
            task = await session.get(Task, granted_id)
            assert task is not None
            with pytest.raises(HubError) as caught:
                await approve_task(
                    session,
                    task,
                    approver_user_id="U_REQUESTER",
                    settings=settings,
                    queue=queue,
                    permits=permits,
                    clock=clock,
                )
            assert caught.value.code == "approver_is_requester"
    async with factory() as session:
        async with permit_transaction(session, factory, clock):
            task = await session.get(Task, granted_id)
            assert task is not None
            await approve_task(
                session,
                task,
                approver_user_id="U_APPROVER",
                settings=settings,
                queue=queue,
                permits=permits,
                clock=clock,
            )
            assert task.state == "queued"
            assert task.permit_id is None
        await session.refresh(task)
        assert task.permit_id and permits.created == [task.permit_id]

    denied_id, _ = await _create("apr-deny", requester="U_REQUESTER")
    async with factory() as session:
        async with session.begin():
            task = await session.get(Task, denied_id)
            assert task is not None
            await deny_task(
                session,
                task,
                approver_user_id="U_APPROVER",
                settings=settings,
                clock=clock,
            )
            assert task.state == "denied"

    expired_id, _ = await _create("apr-expire")
    clock.advance(settings.hub_approval_ttl_seconds + 5)
    async with factory() as session:
        async with session.begin():
            expired = await expire_due(session, at=clock.now())
            assert expired_id in expired
            task = await session.get(Task, expired_id)
            assert task is not None
            assert task.state == "expired"

    async with factory() as session:
        async with session.begin():
            task = await session.get(Task, granted_id)
            assert task is not None
            await cancel_task(
                session,
                task,
                settings=settings,
                clock=clock,
                actor_type="slack_user",
                actor_id="U_REQUESTER",
            )
            assert task.state == "cancelled"


async def test_audit_chain_detects_a_mutated_row(factory) -> None:
    async with factory() as session:
        async with session.begin():
            await append_audit(
                session,
                at=NOW,
                actor_type="system",
                actor_id="hub",
                action="task.created",
                decision="allow",
            )
            await append_audit(
                session,
                at=NOW,
                actor_type="system",
                actor_id="hub",
                action="task.transition",
                decision="allow",
            )
        assert await verify_chain(session) is True
        rows = (await session.scalars(select(AuditEvent).order_by(AuditEvent.audit_id.asc()))).all()
        row = rows[0]
        assert row is not None
        await session.execute(
            update(AuditEvent).where(AuditEvent.audit_id == row.audit_id).values(action="tampered")
        )
        await session.commit()
        session.expire_all()
        assert await verify_chain(session) is False
