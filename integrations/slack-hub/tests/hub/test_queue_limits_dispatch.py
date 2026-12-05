"""Queue contract, fixture limiter, adapter, and dispatcher end to end."""

from __future__ import annotations

import random
import sys
import types
from datetime import timedelta
from decimal import Decimal

import pytest

from slack_hub.clock import FrozenClock
from slack_hub.db import Task, TranscriptPost
from slack_hub.dispatcher import MAX_ATTEMPTS, Dispatcher, backoff_seconds
from slack_hub.limits import (
    FixtureLimiter,
    LimitKind,
    LimitRequest,
    PerfLimiterAdapter,
    load_limiter,
)
from slack_hub.permits import FakePermitClient
from slack_hub.providers.base import ProviderResult
from slack_hub.providers.fake import FakeProvider
from slack_hub.queue import InMemoryQueue, Job, PostgresQueue
from slack_hub.slack.transcript import FakeSlackTranscript
from slack_hub.tasks import append_worker_turn, create_task
from tests.hub.conftest import NOW, hub_settings


async def _queue_cases(queue, factory, clock: FrozenClock) -> None:
    async def add_task(suffix: str) -> str:
        async with factory() as session:
            async with session.begin():
                task = Task(
                    task_id=f"task_q_{suffix}",
                    slack_team_id="T_TEST",
                    amw_tenant_id="tenant-test",
                    org_id="T_TEST",
                    channel_id="C_CONNECT",
                    thread_ts=None,
                    requester_user_id="U_REQUESTER",
                    assigned_bot_id="worker-bot",
                    title="q",
                    input_text="q",
                    state="queued",
                    requires_approval=False,
                    budget_credits=Decimal("10"),
                    spent_credits=Decimal("0"),
                    max_turns=5,
                    turn_count=0,
                    deadline_at=clock.now() + timedelta(hours=1),
                    permit_id=None,
                    last_receipt_id=None,
                    idempotency_key=f"q-{suffix}",
                    version=0,
                    created_at=clock.now(),
                    updated_at=clock.now(),
                )
                session.add(task)
        return task.task_id

    if isinstance(queue, InMemoryQueue):
        first = "task_mem_a"
        second = "task_mem_b"
    else:
        first = await add_task("a")
        second = await add_task("b")
    await queue.enqueue(first, clock.now())
    await queue.enqueue(second, clock.now() + timedelta(seconds=5))
    leased = await queue.lease("owner-a", 1, 30)
    assert len(leased) == 1
    assert leased[0].task_id == first
    assert await queue.lease("owner-b", 1, 30) == []
    await queue.complete(leased[0])
    later = await queue.lease("owner-b", 1, 30)
    assert later == []
    clock.advance(6)
    later = await queue.lease("owner-b", 1, 30)
    assert len(later) == 1
    assert later[0].task_id == second
    await queue.retry(later[0], 10, "provider_error")
    assert await queue.lease("owner-a", 1, 30) == []
    clock.advance(11)
    retried = await queue.lease("owner-a", 1, 30)
    assert len(retried) == 1
    assert retried[0].attempts_made == 1
    clock.advance(31)
    stolen = await queue.lease("owner-c", 1, 30)
    assert len(stolen) == 1
    assert stolen[0].dispatch_id == retried[0].dispatch_id
    await queue.dead(stolen[0], "gave_up")
    assert await queue.lease("owner-a", 1, 30) == []


async def test_queue_contract_memory_and_sqlite(factory) -> None:
    clock = FrozenClock(NOW)
    await _queue_cases(InMemoryQueue(clock), factory, clock)
    clock_db = FrozenClock(NOW)
    await _queue_cases(PostgresQueue(factory, clock_db), factory, clock_db)


def test_backoff_stays_inside_jitter() -> None:
    rng = random.Random(0)
    for attempt in range(1, 6):
        raw = 2.0 * (2 ** (attempt - 1))
        delay = backoff_seconds(attempt, rng)
        assert raw * 0.8 <= delay <= raw * 1.2
    assert MAX_ATTEMPTS == 5


async def test_fixture_limiter_turn_time_budget_rate() -> None:
    clock = FrozenClock(NOW)
    limiter = FixtureLimiter(
        max_turns=2,
        max_wall_seconds=10,
        rate_per_minute=30,
        default_budget=Decimal("5"),
        clock=clock,
    )

    async def consume(thread: str, cost: str = "1") -> object:
        return await limiter.check_and_consume(
            LimitRequest("T_TEST", "worker-bot", "task", thread, Decimal(cost), clock.now())
        )

    assert (await consume("turns")).allowed is True
    assert (await consume("turns")).allowed is True
    blocked = await consume("turns")
    assert blocked.allowed is False
    assert blocked.kind == LimitKind.TURN
    assert blocked.reason_code == "turn_limit_exceeded"

    wall = FixtureLimiter(max_turns=20, max_wall_seconds=10, rate_per_minute=30, clock=clock)
    assert (
        await wall.check_and_consume(LimitRequest("o", "b", "t", "wall", Decimal("1"), clock.now()))
    ).allowed
    clock.advance(11)
    timed = await wall.check_and_consume(
        LimitRequest("o", "b", "t", "wall", Decimal("1"), clock.now())
    )
    assert timed.kind == LimitKind.TIME

    budget = FixtureLimiter(
        max_turns=20, rate_per_minute=30, default_budget=Decimal("5"), clock=clock
    )
    assert (
        await budget.check_and_consume(
            LimitRequest("o", "b", "t", "bud", Decimal("3"), clock.now())
        )
    ).allowed
    over = await budget.check_and_consume(
        LimitRequest("o", "b", "t", "bud", Decimal("3"), clock.now())
    )
    assert over.reason_code == "budget_exceeded"
    assert over.kind == LimitKind.BUDGET

    rate = FixtureLimiter(
        max_turns=20, rate_per_minute=2, default_budget=Decimal("100"), clock=clock
    )
    assert (
        await rate.check_and_consume(LimitRequest("o", "b", "t", "r1", Decimal("0"), clock.now()))
    ).allowed
    assert (
        await rate.check_and_consume(LimitRequest("o", "b", "t", "r2", Decimal("0"), clock.now()))
    ).allowed
    limited = await rate.check_and_consume(
        LimitRequest("o", "b", "t", "r3", Decimal("0"), clock.now())
    )
    assert limited.kind == LimitKind.RATE
    assert limited.retry_after_seconds is not None


class CustomLimiter:
    def __init__(self, settings=None, clock=None) -> None:
        del settings, clock

    async def check_and_consume(self, req: LimitRequest):
        from slack_hub.limits import LimitDecision

        return LimitDecision(True, None, "custom", None, {"thread": req.thread_key})


def test_dotted_limiter_and_fixture_fallback() -> None:
    import structlog

    settings = hub_settings()
    settings.hub_limiter = "tests.hub.test_queue_limits_dispatch.CustomLimiter"
    loaded = load_limiter(settings)
    assert isinstance(loaded, CustomLimiter)
    settings.hub_limiter = "perf"
    sys.modules.pop("slack_hub.limiter", None)
    sys.modules.pop("slack_hub.errors", None)
    with structlog.testing.capture_logs() as logs:
        fallback = load_limiter(settings)
    assert isinstance(fallback, FixtureLimiter)
    assert any(entry.get("event") == "limiter_fallback_fixture" for entry in logs)


class _Req:
    def __init__(self, workspace_id, agent_id, thread_id, cost_credits, now=None) -> None:
        self.workspace_id = workspace_id
        self.agent_id = agent_id
        self.thread_id = thread_id
        self.cost_credits = cost_credits
        self.now = now


class _Result:
    def __init__(self) -> None:
        self.turn_count = 1
        self.rate_count = 1
        self.spent_credits = Decimal("1")
        self.max_credits = Decimal("10")
        self.chain_started_at = NOW
        self.window_start = NOW


def _install_fake_perf(mode: str) -> None:
    errors = types.ModuleType("slack_hub.errors")

    class SlackHubLimitExceeded(Exception):
        def __init__(
            self, *, detail: str, workspace_id: str, agent_id: str, thread_id: str
        ) -> None:
            super().__init__(detail)
            self.detail = detail
            self.workspace_id = workspace_id
            self.agent_id = agent_id
            self.thread_id = thread_id

    class TurnsLimitExceeded(SlackHubLimitExceeded):
        pass

    class WallTimeLimitExceeded(SlackHubLimitExceeded):
        pass

    class RateLimitExceeded(SlackHubLimitExceeded):
        pass

    class BudgetLimitExceeded(SlackHubLimitExceeded):
        pass

    errors.TurnsLimitExceeded = TurnsLimitExceeded
    errors.WallTimeLimitExceeded = WallTimeLimitExceeded
    errors.RateLimitExceeded = RateLimitExceeded
    errors.BudgetLimitExceeded = BudgetLimitExceeded
    errors.SlackHubLimitExceeded = SlackHubLimitExceeded

    limiter = types.ModuleType("slack_hub.limiter")

    class SlackHubLimiter:
        def __init__(self, *args, **kwargs) -> None:
            del args, kwargs

        async def check_and_consume(self, request):
            if mode == "turn":
                raise TurnsLimitExceeded(
                    detail="turns",
                    workspace_id=request.workspace_id,
                    agent_id=request.agent_id,
                    thread_id=request.thread_id,
                )
            if mode == "time":
                raise WallTimeLimitExceeded(
                    detail="wall",
                    workspace_id=request.workspace_id,
                    agent_id=request.agent_id,
                    thread_id=request.thread_id,
                )
            if mode == "rate":
                raise RateLimitExceeded(
                    detail="rate",
                    workspace_id=request.workspace_id,
                    agent_id=request.agent_id,
                    thread_id=request.thread_id,
                )
            if mode == "budget":
                raise BudgetLimitExceeded(
                    detail="budget",
                    workspace_id=request.workspace_id,
                    agent_id=request.agent_id,
                    thread_id=request.thread_id,
                )
            return _Result()

    limiter.SlackHubLimiter = SlackHubLimiter
    limiter.DispatchLimitRequest = _Req
    limiter.LimitCheckResult = _Result
    sys.modules["slack_hub.errors"] = errors
    sys.modules["slack_hub.limiter"] = limiter


@pytest.mark.parametrize(
    ("mode", "reason", "kind"),
    [
        ("turn", "turn_limit_exceeded", LimitKind.TURN),
        ("time", "deadline_exceeded", LimitKind.TIME),
        ("rate", "rate_limited", LimitKind.RATE),
        ("budget", "budget_exceeded", LimitKind.BUDGET),
        ("ok", None, None),
    ],
)
async def test_perf_adapter_maps_fake_module(
    mode: str, reason: str | None, kind: LimitKind | None
) -> None:
    # TODO(perf-limiter): run against real SlackHubLimiter after merge.
    _install_fake_perf(mode)
    try:
        adapter = PerfLimiterAdapter(hub_settings())
        decision = await adapter.check_and_consume(
            LimitRequest("T_TEST", "worker-bot", "task", "thread", Decimal("1"), NOW)
        )
    finally:
        sys.modules.pop("slack_hub.limiter", None)
        sys.modules.pop("slack_hub.errors", None)
    assert decision.reason_code == reason
    assert decision.kind == kind
    assert decision.allowed is (mode == "ok")


async def test_dispatcher_e2e_and_transcript_failure(factory) -> None:
    clock = FrozenClock(NOW)
    settings = hub_settings()
    queue = PostgresQueue(factory, clock)
    permits = FakePermitClient()
    receipt = "rcpt-0123456789abcdef"
    provider = FakeProvider(
        [
            ProviderResult(
                status="accepted",
                content="working",
                credits=Decimal("1"),
                receipt_id=receipt,
            )
        ]
    )
    transcript = FakeSlackTranscript()
    limiter = FixtureLimiter(clock=clock, default_budget=Decimal("100"))
    dispatcher = Dispatcher(
        settings=settings,
        session_factory=factory,
        queue=queue,
        limiter=limiter,
        provider=provider,
        transcript=transcript,
        permits=permits,
        clock=clock,
        rng=random.Random(1),
    )
    async with factory() as session:
        async with session.begin():
            outcome = await create_task(
                session,
                settings=settings,
                queue=queue,
                permits=permits,
                clock=clock,
                idempotency_key="e2e-1",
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
            task_id = outcome.task.task_id
            assert outcome.task.state == "queued"
            assert outcome.task.permit_id
    assert await dispatcher.run_once() == 1
    async with factory() as session:
        task = await session.get(Task, task_id)
        assert task is not None
        assert task.state == "awaiting_worker"
        assert task.turn_count == 1
        assert Decimal(task.spent_credits) == Decimal("1")
        assert task.last_receipt_id == receipt
        posts = (await session.scalars(select_posts(task_id))).all()
        assert posts
        assert posts[0].status == "posted"
        await append_worker_turn(
            session,
            task,
            settings=settings,
            queue=queue,
            clock=clock,
            actor_id="worker-bot",
            actor_type="bot",
            content="done: finished",
            final=True,
        )
        await session.commit()
        assert task.state == "completed"
        assert task.turn_count == 2

    failing = FakeSlackTranscript(fail=True)
    provider.calls = 0
    provider.script = [
        ProviderResult(status="accepted", content="again", credits=Decimal("1"), receipt_id=None)
    ]
    dispatcher.transcript = failing
    async with factory() as session:
        async with session.begin():
            second = await create_task(
                session,
                settings=settings,
                queue=queue,
                permits=permits,
                clock=clock,
                idempotency_key="e2e-2",
                slack_team_id="T_TEST",
                amw_tenant_id="tenant-test",
                org_id="T_TEST",
                channel_id="C_CONNECT",
                requester_user_id="U_REQUESTER",
                bot_id="worker-bot",
                title="other",
                input_text="other",
                budget_credits=Decimal("10"),
                max_turns=4,
                deadline_seconds=3600,
                requires_approval=False,
                actor_type="slack_user",
                actor_id="U_REQUESTER",
            )
            second_id = second.task.task_id
    await dispatcher.run_once()
    async with factory() as session:
        task = await session.get(Task, second_id)
        assert task is not None
        assert task.state == "awaiting_worker"
        posts = (await session.scalars(select_posts(second_id))).all()
        assert posts[0].status == "failed"


def select_posts(task_id: str):
    from sqlalchemy import select

    return select(TranscriptPost).where(TranscriptPost.task_id == task_id)


async def test_dispatcher_refuses_non_coordinator_origin(factory) -> None:
    clock = FrozenClock(NOW)
    queue = InMemoryQueue(clock)
    queue.plant(
        Job(
            dispatch_id="dsp_foreign",
            task_id="task_foreign",
            attempt=1,
            origin="worker",
            available_at=clock.now(),
            attempts_made=0,
        )
    )
    provider = FakeProvider()
    dispatcher = Dispatcher(
        settings=hub_settings(),
        session_factory=factory,
        queue=queue,
        limiter=FixtureLimiter(clock=clock),
        provider=provider,
        transcript=FakeSlackTranscript(),
        permits=FakePermitClient(),
        clock=clock,
    )
    await dispatcher.run_once()
    assert provider.calls == 0
    assert queue._jobs[0].status == "dead"
    assert queue._jobs[0].last_error_code == "worker_dispatch_forbidden"
