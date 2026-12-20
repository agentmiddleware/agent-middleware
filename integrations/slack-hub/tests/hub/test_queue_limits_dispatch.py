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
from slack_hub.providers.base import ProviderResult
from slack_hub.queue import InMemoryQueue, Job, PostgresQueue
from slack_hub.tasks import append_worker_turn, create_task
from tests.hub.conftest import NOW, hub_settings
from tests.hub.fake_adapters import FakeProvider, FakeSlackTranscript
from tests.hub.permit_client import FakePermitClient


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


def test_dotted_limiter_and_missing_module_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    import structlog

    settings = hub_settings()
    settings.hub_limiter = "tests.hub.test_queue_limits_dispatch.CustomLimiter"
    loaded = load_limiter(settings)
    assert isinstance(loaded, CustomLimiter)

    def missing(name: str):
        if name in {"slack_hub.limiter", "slack_hub.errors"}:
            raise ModuleNotFoundError(name)
        return original_import(name)

    from slack_hub import limits as limits_mod

    original_import = limits_mod._import_module
    monkeypatch.setattr(limits_mod, "_import_module", missing)
    settings.hub_limiter = "perf"
    with structlog.testing.capture_logs() as logs:
        fallback = load_limiter(settings, session_factory=object())
    assert isinstance(fallback, FixtureLimiter)
    assert any(entry.get("event") == "limiter_fallback_fixture" for entry in logs)


def test_perf_adapter_requires_session_factory() -> None:
    with pytest.raises(TypeError, match="session_factory is required"):
        PerfLimiterAdapter(hub_settings(), None)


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


def _install_fake_perf(monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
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
        retry_after_seconds = 17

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
    monkeypatch.setitem(sys.modules, "slack_hub.errors", errors)
    monkeypatch.setitem(sys.modules, "slack_hub.limiter", limiter)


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
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    reason: str | None,
    kind: LimitKind | None,
) -> None:
    _install_fake_perf(monkeypatch, mode)
    adapter = PerfLimiterAdapter(hub_settings(), object())
    decision = await adapter.check_and_consume(
        LimitRequest("T_TEST", "worker-bot", "task", "thread", Decimal("1"), NOW)
    )
    assert decision.reason_code == reason
    assert decision.kind == kind
    assert decision.allowed is (mode == "ok")
    if mode == "rate":
        assert decision.retry_after_seconds == 17


async def test_dispatcher_real_limiter_on_sqlite(factory) -> None:
    """The worker path consumes through SlackHubLimiter, not a missing session."""
    from sqlalchemy import text

    clock = FrozenClock(NOW)
    settings = hub_settings()
    settings.hub_limiter = "perf"
    settings.hub_default_budget_credits = Decimal("10")
    settings.hub_default_max_turns = 4
    settings.hub_rate_per_minute = 30
    limiter = load_limiter(settings, clock=clock, session_factory=factory)
    assert isinstance(limiter, PerfLimiterAdapter)
    dispatcher = Dispatcher(
        settings=settings,
        session_factory=factory,
        queue=PostgresQueue(factory, clock),
        limiter=limiter,
        provider=FakeProvider(
            [
                ProviderResult(
                    status="accepted",
                    content="working",
                    credits=Decimal("1"),
                    receipt_id="rcpt-0123456789abcdef",
                )
            ]
        ),
        transcript=FakeSlackTranscript(),
        permits=FakePermitClient(),
        clock=clock,
        rng=random.Random(1),
    )
    async with factory() as session:
        async with session.begin():
            outcome = await create_task(
                session,
                settings=settings,
                queue=dispatcher.queue,
                permits=dispatcher.permits,
                clock=clock,
                idempotency_key="limiter-sqlite-1",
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
    assert await dispatcher.run_once() == 1
    async with factory() as session:
        task = await session.get(Task, task_id)
        assert task is not None
        assert task.state == "awaiting_worker"
        spent = (
            await session.execute(
                text(
                    "SELECT spent_credits FROM slack_hub_agent_budgets WHERE agent_id = :agent_id"
                ),
                {"agent_id": "worker-bot"},
            )
        ).one()
    assert Decimal(str(spent[0])) == Decimal("1")


async def test_build_deps_passes_session_factory() -> None:
    from slack_hub.app import build_deps
    from slack_hub.providers.grok import GrokProvider
    from slack_hub.slack.transcript import HttpSlackTranscript

    settings = hub_settings()
    settings.hub_limiter = "perf"
    settings.hub_provider = "grok"
    settings.grok_api_base = "https://provider.example"
    settings.grok_model = "test"
    settings.grok_api_key = "unused"
    settings.slack_bot_token = "unused"
    deps = build_deps(settings)
    try:
        assert isinstance(deps.provider, GrokProvider)
        assert isinstance(deps.transcript, HttpSlackTranscript)
        assert isinstance(deps.limiter, PerfLimiterAdapter)
        assert deps.limiter._impl._session_factory is deps.session_factory
        assert deps.limiter._impl.config.max_turns == settings.hub_default_max_turns
        assert deps.limiter._impl.config.rate_limit == settings.hub_rate_per_minute
    finally:
        await deps.session_factory.kw["bind"].dispose()
        await deps.ack_session_factory.kw["bind"].dispose()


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
            # A direct caller can commit without running the post-commit hook.
            assert outcome.task.permit_id is None
            assert permits.created == []
    assert await dispatcher.run_once() == 1
    async with factory() as session:
        task = await session.get(Task, task_id)
        assert task is not None
        assert task.permit_id and permits.created == [task.permit_id]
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
