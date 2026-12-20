"""A delayed worker must never resend an uncertain dispatch or overwrite its successor."""

from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select

from slack_hub.clock import FrozenClock
from slack_hub.db import Dispatch, Task, Turn
from slack_hub.dispatcher import Dispatcher
from slack_hub.hub_errors import HubError
from slack_hub.limits import FixtureLimiter
from slack_hub.providers.fake import FakeProvider
from slack_hub.providers.grok import GrokProvider
from slack_hub.queue import InMemoryQueue, PostgresQueue
from slack_hub.slack.transcript import FakeSlackTranscript
from slack_hub.tasks import cancel_task, create_task
from tests.hub.conftest import NOW, hub_settings
from tests.hub.permit_client import FakePermitClient


async def _queued(factory, memory=False, *, key="dispatch-ownership"):
    clock = FrozenClock(NOW)
    queue = InMemoryQueue(clock) if memory else PostgresQueue(factory, clock)
    dispatcher = Dispatcher(
        settings=hub_settings(),
        session_factory=factory,
        queue=queue,
        limiter=FixtureLimiter(clock=clock),
        provider=FakeProvider(),
        transcript=FakeSlackTranscript(),
        permits=FakePermitClient(),
        clock=clock,
    )
    async with factory.begin() as session:
        outcome = await create_task(
            session,
            settings=dispatcher.settings,
            queue=queue,
            permits=dispatcher.permits,
            clock=clock,
            idempotency_key=key,
            slack_team_id="T_TEST",
            amw_tenant_id="tenant-test",
            org_id="T_TEST",
            channel_id="C_CONNECT",
            requester_user_id="U_REQUESTER",
            bot_id="worker-bot",
            title="summarize",
            input_text="please summarize",
            budget_credits=Decimal("10"),
            max_turns=4,
            deadline_seconds=3600,
            requires_approval=False,
            actor_type="slack_user",
            actor_id="U_REQUESTER",
        )
        assert outcome.task.state == "queued"
    return dispatcher


@pytest.mark.parametrize("memory", [False, True])
@pytest.mark.parametrize("stale_first", [False, True])
async def test_released_lease_cannot_dispatch_or_overwrite_success(factory, memory, stale_first):
    worker = await _queued(factory, memory)
    queue = worker.queue
    (expired,) = await queue.lease("coordinator", 1, 30)
    worker.clock.advance(31)
    # Two workers often share the default owner name.
    (replacement,) = await queue.lease("coordinator", 1, 30)
    if stale_first:
        await worker._handle(expired)
        assert worker.provider.calls == 0
    await worker._handle(replacement)
    await worker._handle(expired)
    assert worker.provider.calls == 1
    async with factory() as session:
        job = queue._jobs[0] if memory else await session.get(Dispatch, expired.dispatch_id)
        assert job.status == "succeeded"
        assert job.last_error_code is None
        assert (await session.get(Task, job.task_id)).state == "awaiting_worker"


@pytest.mark.parametrize("memory", [False, True])
async def test_expired_and_replaced_tickets_cannot_update_queue(factory, memory):
    worker = await _queued(factory, memory)
    queue = worker.queue
    (expired,) = await queue.lease("coordinator", 1, 30)
    worker.clock.advance(30)
    await worker._handle(expired)
    assert worker.provider.calls == 0
    with pytest.raises(HubError, match="lease"):
        await queue.complete(expired)
    (replacement,) = await queue.lease("coordinator", 1, 30)
    assert expired.lease_owner != replacement.lease_owner
    with pytest.raises(HubError, match="lease"):
        await queue.retry(expired, 1, "provider_error")
    with pytest.raises(HubError, match="lease"):
        await queue.deny(expired, "not_allowlisted")
    with pytest.raises(HubError, match="lease"):
        await queue.dead(expired, "provider_error")
    await worker._handle(replacement)
    assert worker.provider.calls == 1


async def test_completion_rollback_cannot_repeat_provider_effect(factory, monkeypatch):
    worker = await _queued(factory)
    (job,) = await worker.queue.lease("coordinator", 1, 30)
    complete = worker.queue.complete

    async def fail_after_write(*args, **kwargs):
        await complete(*args, **kwargs)
        raise RuntimeError("injected failure before commit")

    with monkeypatch.context() as patch:
        patch.setattr(worker.queue, "complete", fail_after_write)
        with pytest.raises(RuntimeError, match="before commit"):
            await worker._handle(job)
    worker.clock.advance(31)
    await worker.run_once()
    assert worker.provider.calls == 1
    async with factory() as session:
        row = await session.get(Dispatch, job.dispatch_id)
        assert row.status == "leased"
        assert row.lease_expires_at is None
        assert row.last_error_code == "provider_outcome_unknown"
        assert (await session.get(Task, job.task_id)).state == "dispatched"
        assert (await session.scalar(select(Turn))) is None


async def test_provider_sees_committed_claim_and_cancellation_wins(factory, monkeypatch):
    worker = await _queued(factory)
    (job,) = await worker.queue.lease("coordinator", 1, 30)
    run = worker.provider.run

    async def slow_call(task, turns):
        worker.clock.advance(31)
        assert not await worker.queue.lease("second", 1, 30)
        async with factory.begin() as session:
            current = await session.get(Task, task.task_id)
            assert current.state == "dispatched"
            await cancel_task(
                session,
                current,
                settings=worker.settings,
                clock=worker.clock,
                actor_type="slack_user",
                actor_id=current.requester_user_id,
            )
        return await run(task, turns)

    monkeypatch.setattr(worker.provider, "run", slow_call)
    await worker._handle(job)
    async with factory() as session:
        assert (await session.get(Task, job.task_id)).state == "cancelled"
        assert await session.scalar(select(Turn)) is None
        assert (await session.get(Dispatch, job.dispatch_id)).last_error_code == (
            "provider_outcome_unknown"
        )


@pytest.mark.parametrize("failure", ["read", "server", "connect"])
async def test_only_a_definite_pre_send_failure_can_retry(factory, failure):
    worker = await _queued(factory)
    calls = []

    def respond(request):
        calls.append(request)
        if failure == "connect":
            raise httpx.ConnectError("no connection")
        if failure == "read":
            raise httpx.ReadError("lost response")
        return httpx.Response(502)

    worker.provider = GrokProvider(
        base_url="https://provider.example",
        model="test",
        api_key="TEST-ONLY",
        transport=httpx.MockTransport(respond),
    )
    await worker.run_once()
    worker.clock.advance(31)
    await worker.run_once()
    assert len(calls) == (2 if failure == "connect" else 1)
