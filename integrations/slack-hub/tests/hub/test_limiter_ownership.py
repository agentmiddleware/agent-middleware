"""The dispatcher reserves counters in the same transaction as the send claim."""

from decimal import Decimal

import httpx
import pytest
from sqlalchemy import func, select

from slack_hub import dispatcher
from slack_hub.db import (
    Dispatch,
    SlackHubAgentBudget,
    SlackHubRateBucket,
    SlackHubThreadLimit,
    Task,
)
from slack_hub.idempotency import compute_idempotency_hmac
from slack_hub.limits import PerfLimiterAdapter
from slack_hub.providers.grok import GrokProvider
from tests.hub.test_dispatch_ownership import _queued


async def _perf(factory):
    worker = await _queued(factory)
    worker.limiter = PerfLimiterAdapter(worker.settings, factory)
    return worker


async def _balances(factory):
    async with factory() as session:
        return tuple(
            [
                await session.scalar(select(func.coalesce(func.sum(column), 0)))
                for column in (
                    SlackHubThreadLimit.turn_count,
                    SlackHubRateBucket.request_count,
                    SlackHubAgentBudget.spent_credits,
                )
            ]
        )


async def test_many_tasks_share_agent_limit_independently_of_task_default(factory):
    worker = await _perf(factory)
    worker.settings.hub_default_budget_credits = Decimal("3")
    worker.limiter = PerfLimiterAdapter(worker.settings, factory)
    count = int(worker.settings.hub_default_budget_credits) + 1
    for i in range(1, count):
        await _queued(factory, key=f"another-task-{i}")
    worker.batch = count
    worker.clock.advance(1)
    await worker.run_once()
    assert worker.provider.calls == count
    assert count > 1
    assert await _balances(factory) == (count, count, count)
    async with factory() as session:
        budget = await session.scalar(select(SlackHubAgentBudget))
        assert budget.max_credits == Decimal("1000")


async def test_explicit_shared_ceiling_and_denial_rollback(factory, monkeypatch):
    monkeypatch.setenv("SLACK_HUB_DEFAULT_BUDGET_CREDITS", "1")
    monkeypatch.setenv("SLACK_HUB_RATE_LIMIT", "7")
    monkeypatch.setenv("SLACK_HUB_RATE_WINDOW_SECONDS", "120")
    monkeypatch.setenv("SLACK_HUB_MAX_TURNS", "3")
    monkeypatch.setenv("SLACK_HUB_MAX_WALL_SECONDS", "240")
    worker = await _perf(factory)
    await worker.run_once()
    await _queued(factory, key="second-task")
    config = worker.limiter._impl.config
    assert (config.rate_limit, config.rate_window_seconds) == (7, 120)
    assert (config.max_turns, config.max_wall_seconds) == (3, 240)
    # A new default must not expand the ceiling on a preexisting agent.
    monkeypatch.setenv("SLACK_HUB_DEFAULT_BUDGET_CREDITS", "100")
    worker.limiter = PerfLimiterAdapter(worker.settings, factory)
    await worker.run_once()
    assert worker.provider.calls == 1
    assert await _balances(factory) == (1, 1, 1)
    async with factory() as session:
        key = compute_idempotency_hmac(
            tenant_id="tenant-test",
            raw_key="second-task",
            secret=worker.settings.hub_idempotency_hmac_key,
        )
        denied = await session.scalar(select(Task).where(Task.idempotency_key == key))
        assert denied.state == "denied"


async def test_rollback_before_send_undoes_all_limiter_writes(factory, monkeypatch):
    worker = await _perf(factory)
    transition = dispatcher.transition

    async def fail_dispatch(*args, **kwargs):
        await transition(*args, **kwargs)
        raise RuntimeError("dispatch commit failed")

    with monkeypatch.context() as patch:
        patch.setattr(dispatcher, "transition", fail_dispatch)
        with pytest.raises(RuntimeError, match="commit failed"):
            await worker.run_once()
    assert worker.provider.calls == 0
    assert await _balances(factory) == (0, 0, 0)
    worker.clock.advance(31)
    await worker.run_once()
    assert worker.provider.calls == 1
    assert await _balances(factory) == (1, 1, 1)


@pytest.mark.parametrize("payload", [b"invalid json", b'{"choices": []}'])
async def test_malformed_response_is_held_after_a_single_dispatch(factory, payload):
    worker = await _perf(factory)
    calls = []

    def malformed(request):
        calls.append(request)
        return httpx.Response(200, content=payload)

    worker.provider = GrokProvider(
        base_url="https://provider.example",
        model="test",
        api_key="TEST-ONLY",
        transport=httpx.MockTransport(malformed),
    )
    await worker.run_once()
    worker.clock.advance(31)
    assert await worker.run_once() == 0
    assert len(calls) == 1
    assert await _balances(factory) == (1, 1, 1)
    async with factory() as session:
        row = await session.scalar(select(Dispatch))
        assert row.last_error_code == "provider_outcome_unknown"
        assert row.attempts_made == 1


@pytest.mark.parametrize("expired", [False, True])
async def test_task_limits_checked_after_leasing_before_reservation(factory, expired):
    worker = await _perf(factory)
    (job,) = await worker.queue.lease("coordinator", 1, 30)
    async with factory.begin() as session:
        task = await session.get(Task, job.task_id)
        if expired:
            task.deadline_at = worker.clock.now()
        else:
            task.turn_count = task.max_turns
    await worker._handle(job)
    assert worker.provider.calls == 0
    assert await _balances(factory) == (0, 0, 0)
    async with factory() as session:
        task = await session.get(Task, job.task_id)
        assert task.state == ("expired" if expired else "failed")
