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


async def _create(hub, *, approval=False):
    return await hub.client.post(
        "/v1/tasks",
        headers={**auth_headers(), "Idempotency-Key": "permit-after-commit"},
        json={
            "channel_id": "C_CONNECT",
            "requester_user_id": "U_REQUESTER",
            "bot_id": "worker-bot",
            "title": "summarize",
            "input_text": "please summarize",
            "budget_credits": "10",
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
    worker = Dispatcher(
        settings=hub.settings,
        session_factory=hub.factory,
        queue=hub.deps.queue,
        provider=hub.provider,
        limiter=hub.limiter,
        transcript=hub.transcript,
        permits=hub.deps.permits,
        clock=hub.clock,
    )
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
