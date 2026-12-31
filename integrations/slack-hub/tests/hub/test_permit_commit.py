"""Permits run after commit. The dispatcher recovers an interrupted request."""

import asyncio
from types import SimpleNamespace

import amw
import pytest
from sqlalchemy import inspect, select

from slack_hub.db import Approval, Dispatch, Task
from slack_hub.dispatcher import Dispatcher
from slack_hub.permits import SdkPermitClient
from tests.hub.conftest import auth_headers


async def _create(hub, *, approval=False, key="permit-after-commit", budget="10"):
    return await hub.client.post(
        "/v1/tasks",
        headers={**auth_headers(), "Idempotency-Key": key},
        json={
            "channel_id": "C_CONNECT",
            "requester_user_id": "U_REQUESTER",
            "bot_id": "worker-bot",
            "title": "summarize",
            "input_text": "please summarize",
            "budget_credits": budget,
            "deadline_seconds": 3600,
            "requires_approval": approval,
        },
    )


@pytest.mark.parametrize("approval", [False, True], ids=["create", "approve"])
@pytest.mark.parametrize("cancel", [False, True], ids=["bind", "cancel"])
async def test_permit_wait_does_not_hold_transaction(hub, monkeypatch, approval, cancel):
    started = asyncio.Event()
    release = asyncio.Event()
    snapshots = []
    issue = hub.permits.create_for_task

    async def blocked(task):
        snapshots.append((task.task_id, inspect(task).detached))
        started.set()
        await release.wait()
        return await issue(task)

    monkeypatch.setattr(hub.permits, "create_for_task", blocked)
    if approval:
        pending = await _create(hub, approval=True)
        assert pending.status_code == 201
        assert pending.json()["state"] == "pending_approval"
        assert not snapshots
        request = hub.client.post(
            f"/v1/tasks/{pending.json()['task_id']}/approve",
            headers=auth_headers(),
            json={"approver_user_id": "U_APPROVER"},
        )
    else:
        request = _create(hub)

    response = asyncio.create_task(request)
    try:
        # The fixture has a single SQLite connection. An open transaction
        # during the gateway call would prevent either read or cancellation.
        async with asyncio.timeout(3):
            await started.wait()
            ((task_id, detached),) = snapshots
            assert detached
            async with hub.factory() as session:
                task = await session.get(Task, task_id)
                assert task.state == "queued" and task.permit_id is None
                job = await session.scalar(select(Dispatch).where(Dispatch.task_id == task_id))
                assert job.status == "queued"
                if approval:
                    grant = await session.scalar(
                        select(Approval).where(Approval.task_id == task_id)
                    )
                    assert grant.status == "granted" and grant.approver_user_id == "U_APPROVER"
            if cancel:
                cancelled = await hub.client.post(
                    f"/v1/tasks/{task_id}/cancel", headers=auth_headers()
                )
                assert cancelled.status_code == 200
                assert cancelled.json()["state"] == "cancelled"
    finally:
        release.set()
        result = await response

    assert result.status_code == (200 if approval else 201)
    (issued,) = hub.permits.created
    assert result.json()["permit_id"] == (None if cancel else issued)
    async with hub.factory() as session:
        stored = await session.get(Task, task_id)
        assert stored.state == ("cancelled" if cancel else "queued")
        assert stored.permit_id == (None if cancel else issued)


async def test_timeout_retries_same_sdk_request_after_lease_without_premature_dispatch(
    hub, monkeypatch
):
    attempts = []

    class OfflineGateway:
        def __init__(self, **kwargs):
            pass

        async def create_permit(self, request, *, idempotency_key):
            attempts.append((idempotency_key, request.to_payload()))
            if len(attempts) <= 2:
                raise TimeoutError
            async with hub.factory() as session:
                task = await session.get(Task, idempotency_key.removeprefix("hub-task-"))
            return SimpleNamespace(permit_id=await hub.permits.create_for_task(task))

        async def close(self):
            pass

    monkeypatch.setattr(amw, "AgentMiddlewareClient", OfflineGateway)
    hub.deps.permits = SdkPermitClient(hub.settings)
    worker = _worker(hub)
    created = await _create(hub)
    assert created.status_code == 201
    task_id = created.json()["task_id"]
    assert created.json()["state"] == "queued" and created.json()["permit_id"] is None
    (initial,) = attempts
    assert initial[0] == f"hub-task-{task_id}"
    assert await worker.run_once() == 1
    assert attempts == [initial, initial]
    assert hub.provider.calls == 0
    async with hub.factory() as session:
        task = await session.get(Task, task_id)
        assert task.state == "queued" and task.permit_id is None
        job = await session.scalar(select(Dispatch).where(Dispatch.task_id == task_id))
        assert job.status == "leased" and job.lease_expires_at is not None

    hub.clock.advance(worker.lease_seconds - 1)
    assert await worker.run_once() == 0
    assert hub.provider.calls == 0 and len(attempts) == 2
    hub.clock.advance(2)
    assert await worker.run_once() == 1
    assert attempts == [initial] * 3
    assert hub.provider.calls == 1
    (issued,) = hub.permits.created
    async with hub.factory() as session:
        task = await session.get(Task, task_id)
        assert task.state == "awaiting_worker" and task.permit_id == issued


def _worker(hub):
    return Dispatcher(
        settings=hub.settings,
        session_factory=hub.factory,
        queue=hub.deps.queue,
        provider=hub.provider,
        limiter=hub.limiter,
        transcript=hub.transcript,
        permits=hub.deps.permits,
        clock=hub.clock,
    )


async def test_zero_budget_reaches_policy_without_permit_retry(hub):
    result = await _create(hub, budget="0")
    assert result.status_code == 201
    assert not hub.permits.created
    assert await _worker(hub).run_once() == 1
    async with hub.factory() as session:
        task = await session.get(Task, result.json()["task_id"])
        assert task.state == "denied"
    assert not hub.permits.created and hub.provider.calls == 0


async def test_slow_permits_do_not_starve_ready_job(hub, monkeypatch):
    issue = hub.permits.create_for_task
    calls = 0
    overlap = asyncio.Event()

    async def delay(task):
        nonlocal calls
        calls += 1
        if calls == 5:
            return await issue(task)
        if calls > 5:
            if calls == 9:
                hub.clock.advance(8)
                overlap.set()
            await overlap.wait()
        raise TimeoutError

    monkeypatch.setattr(hub.permits, "create_for_task", delay)
    for i in range(5):
        response = await _create(hub, key=f"permit-slow-batch-{i}")
        assert response.status_code == 201
        hub.clock.advance(1)
    ready = response.json()
    assert ready["permit_id"]
    async with asyncio.timeout(3):
        assert await _worker(hub).run_once() == 5
    assert calls == 9 and hub.provider.calls == 1
    async with hub.factory() as session:
        assert (await session.get(Task, ready["task_id"])).state == "awaiting_worker"
