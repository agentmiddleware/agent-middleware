"""Coordinator dispatcher.

Workers never dispatch workers. This loop is the only place that leases a job
and calls a provider. A job whose origin is not ``coordinator`` is refused.
"""

from __future__ import annotations

import asyncio
import random
from decimal import Decimal
from typing import TYPE_CHECKING

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from slack_hub.limits import Limiter
    from slack_hub.permits import PermitPort

from slack_hub.approvals import expire_due
from slack_hub.audit import append_audit
from slack_hub.clock import Clock, SystemClock
from slack_hub.db import Task, TranscriptPost, Turn
from slack_hub.hub_errors import HubError
from slack_hub.ids import is_receipt_id
from slack_hub.limits import FixtureLimiter, LimitKind, LimitRequest
from slack_hub.policy import PolicyInput, check
from slack_hub.providers.base import Provider, ProviderResult, TurnView
from slack_hub.queue import DurableQueue, Job
from slack_hub.settings import HubSettings
from slack_hub.slack.transcript import SlackTranscript
from slack_hub.state_machine import transition
from slack_hub.tasks import (
    add_turn,
    expire_deadlines,
    queue_transcript,
    record_policy,
)

log = structlog.get_logger(__name__)

MAX_ATTEMPTS = 5
DISPATCH_COST = Decimal("1")


def backoff_seconds(
    attempt: int,
    rng: random.Random,
    *,
    base: float = 2.0,
    factor: float = 2.0,
    jitter: float = 0.2,
) -> float:
    """Exponential backoff. ``attempt`` is 1-based. Jitter is plus or minus 20 percent."""
    raw = base * (factor ** (attempt - 1))
    spread = raw * jitter
    return max(0.0, raw + rng.uniform(-spread, spread))


class Dispatcher:
    def __init__(
        self,
        *,
        settings: HubSettings,
        session_factory: AnySessionFactory,
        queue: DurableQueue,
        limiter: AnyLimiter,
        provider: Provider,
        transcript: SlackTranscript,
        permits: AnyPermit,
        clock: Clock | None = None,
        rng: random.Random | None = None,
        owner: str = "coordinator",
        lease_seconds: int = 30,
        batch: int = 8,
    ) -> None:
        self.settings = settings
        self.session_factory = session_factory
        self.queue = queue
        self.limiter = limiter
        self.provider = provider
        self.transcript = transcript
        self.permits = permits
        self.clock: Clock = clock or SystemClock()
        self.rng = rng or random.Random()
        self.owner = owner
        self.lease_seconds = lease_seconds
        self.batch = batch

    async def run_once(self) -> int:
        async with self.session_factory() as session:
            async with session.begin():
                await expire_deadlines(session, clock=self.clock)
                await expire_due(session, at=self.clock.now())
        jobs = await self.queue.lease(self.owner, self.batch, self.lease_seconds)
        handled = 0
        for job in jobs:
            await self._handle(job)
            handled += 1
        await self.flush_transcripts()
        return handled

    async def _handle(self, ticket: Job) -> None:
        async with self.session_factory() as session:
            async with session.begin():
                job = await self.queue.claim(ticket, session=session)
                if job is None:
                    return
                if job.origin != "coordinator":
                    await append_audit(
                        session,
                        at=self.clock.now(),
                        actor_type="coordinator",
                        actor_id=self.owner,
                        action="dispatch.refused",
                        task_id=job.task_id,
                        decision="deny",
                        reason_code="worker_dispatch_forbidden",
                        details={"dispatch_id": job.dispatch_id, "origin": job.origin},
                    )
                    await self.queue.dead(job, "worker_dispatch_forbidden", session=session)
                    return
                task = await session.get(Task, job.task_id, with_for_update=True)
                if task is None:
                    await self.queue.dead(job, "task_not_found", session=session)
                    return
                if task.state != "queued":
                    await self.queue.dead(job, "task_not_dispatchable", session=session)
                    return
                views = await self._prepare(session, task, job)
                if views is None:
                    return
                version = task.version
                session.expunge(task)

        # Commit both the exclusive claim and the dispatched task *before* I/O.
        # A crash, transport ambiguity or failed result commit leaves a durable
        # hold for reconciliation. Never repeat a possibly successful call.
        try:
            result = await self.provider.run(task, views)
        except HubError as exc:
            log.warning("dispatch_outcome_unknown", dispatch_id=job.dispatch_id, code=exc.code)
            return
        if result.status in {"timeout", "uncertain"}:
            log.warning(
                "dispatch_outcome_unknown", dispatch_id=job.dispatch_id, code=result.error_code
            )
            return

        async with self.session_factory() as session:
            async with session.begin():
                current = await session.get(Task, job.task_id, with_for_update=True)
                if current is None or current.state != "dispatched" or current.version != version:
                    # Cancellation, deadline expiry or a worker response won.
                    log.warning("dispatch_task_changed", dispatch_id=job.dispatch_id)
                    return
                await self._finish(session, current, job, result)

    async def _prepare(self, session: AsyncSession, task: Task, job: Job) -> list[TurnView] | None:
        now = self.clock.now()
        channel = self.settings.hub_allowed_channels.get(task.channel_id)
        decision = check(
            PolicyInput(
                org_id=task.org_id,
                channel_id=task.channel_id,
                requester_user_id=task.requester_user_id,
                bot_id=task.assigned_bot_id,
                task_id=task.task_id,
                task_state=task.state,
                action="dispatch",
                actor_type="coordinator",
                actor_id=self.owner,
                estimated_credits=DISPATCH_COST,
                spent_credits=Decimal(task.spent_credits),
                budget_credits=Decimal(task.budget_credits),
                is_slack_connect_channel=bool(channel and channel.slack_connect),
            ),
            self.settings,
        )
        await record_policy(
            session,
            decision,
            at=now,
            task_id=task.task_id,
            actor_type="coordinator",
            actor_id=self.owner,
        )
        if not decision.allowed:
            await self.queue.deny(job, decision.reason_code, session=session)
            await transition(
                session,
                task,
                "denied",
                at=now,
                actor_type="coordinator",
                actor_id=self.owner,
                reason_code=decision.reason_code,
                details={"decision_id": decision.decision_id},
                decision="deny",
            )
            return None

        if isinstance(self.limiter, FixtureLimiter):
            self.limiter.set_task_ceiling(
                task.task_id,
                budget=Decimal(task.budget_credits),
                max_turns=task.max_turns,
                deadline_at=task.deadline_at,
            )
        limit = await self.limiter.check_and_consume(
            LimitRequest(
                org_id=task.org_id,
                bot_id=task.assigned_bot_id,
                task_id=task.task_id,
                thread_key=f"{task.channel_id}:{task.thread_ts or task.task_id}",
                cost_credits=DISPATCH_COST,
                now=now,
            )
        )
        await append_audit(
            session,
            at=now,
            actor_type="coordinator",
            actor_id=self.owner,
            action="limit.decision",
            task_id=task.task_id,
            decision="allow" if limit.allowed else "deny",
            reason_code=limit.reason_code,
            details={
                "snapshot": limit.snapshot,
                "kind": None if limit.kind is None else limit.kind.value,
            },
        )
        if not limit.allowed:
            await self._limit_denied(
                session, task, job, limit.kind, limit.reason_code, limit.retry_after_seconds
            )
            return None

        await transition(
            session,
            task,
            "dispatched",
            at=now,
            actor_type="coordinator",
            actor_id=self.owner,
            reason_code="leased",
            details={"dispatch_id": job.dispatch_id},
        )
        turns = (
            await session.scalars(
                select(Turn).where(Turn.task_id == task.task_id).order_by(Turn.seq)
            )
        ).all()
        return [
            TurnView(seq=row.seq, role=row.role, actor_id=row.actor_id, content=row.content)
            for row in turns
        ]

    async def _finish(
        self, session: AsyncSession, task: Task, job: Job, result: ProviderResult
    ) -> None:
        now = self.clock.now()
        receipt = result.receipt_id if is_receipt_id(result.receipt_id) else None
        if result.status == "transient":
            await self._provider_failure(session, task, job, result.error_code or "provider_error")
            return
        if result.status == "permanent":
            await self.queue.dead(job, result.error_code or "provider_error", session=session)
            await transition(
                session,
                task,
                "failed",
                at=now,
                actor_type="coordinator",
                actor_id=self.owner,
                reason_code=result.error_code or "provider_error",
            )
            return

        turn = await add_turn(
            session,
            task,
            at=now,
            role="coordinator",
            actor_id=self.owner,
            content=result.content,
            dispatch_id=job.dispatch_id,
            provider=self.provider.name,
            credits=Decimal(result.credits),
            receipt_id=receipt,
        )
        await queue_transcript(session, task_id=task.task_id, turn_id=turn.turn_id, at=now)
        if result.status == "final":
            await self.queue.complete(job, session=session)
            await transition(
                session,
                task,
                "completed",
                at=now,
                actor_type="coordinator",
                actor_id=self.owner,
                reason_code="provider_final",
                receipt_id=receipt,
            )
            return
        await self.queue.complete(job, session=session)
        await transition(
            session,
            task,
            "awaiting_worker",
            at=now,
            actor_type="coordinator",
            actor_id=self.owner,
            reason_code="provider_accepted",
            receipt_id=receipt,
        )

    async def _limit_denied(
        self,
        session: AsyncSession,
        task: Task,
        job: Job,
        kind: LimitKind | None,
        reason: str | None,
        retry_after: float | None,
    ) -> None:
        now = self.clock.now()
        code = reason or "rate_limited"
        if kind == LimitKind.RATE:
            delay = retry_after if retry_after is not None else 1.0
            await self.queue.retry(job, delay, code, session=session)
            await transition(
                session,
                task,
                "queued",
                at=now,
                actor_type="coordinator",
                actor_id=self.owner,
                reason_code="rate_limited",
                details={"retry_after_seconds": delay},
                decision="deny",
            )
            return
        await self.queue.dead(job, code, session=session)
        if kind == LimitKind.TIME:
            await transition(
                session,
                task,
                "expired",
                at=now,
                actor_type="coordinator",
                actor_id=self.owner,
                reason_code="deadline_exceeded",
                decision="deny",
            )
            return
        if kind == LimitKind.BUDGET:
            await transition(
                session,
                task,
                "denied",
                at=now,
                actor_type="coordinator",
                actor_id=self.owner,
                reason_code="budget_exceeded",
                decision="deny",
            )
            return
        await transition(
            session,
            task,
            "failed",
            at=now,
            actor_type="coordinator",
            actor_id=self.owner,
            reason_code="turn_limit_exceeded",
            decision="deny",
        )

    async def _provider_failure(
        self,
        session: AsyncSession,
        task: Task,
        job: Job,
        code: str,
    ) -> None:
        now = self.clock.now()
        next_attempt = job.attempts_made + 1
        if next_attempt < MAX_ATTEMPTS:
            delay = backoff_seconds(next_attempt, self.rng)
            await self.queue.retry(job, delay, code, session=session)
            await transition(
                session,
                task,
                "queued",
                at=now,
                actor_type="coordinator",
                actor_id=self.owner,
                reason_code=code,
                details={"retry_in": delay, "attempts_made": next_attempt},
            )
            return
        await self.queue.dead(job, code, session=session)
        await transition(
            session,
            task,
            "failed",
            at=now,
            actor_type="coordinator",
            actor_id=self.owner,
            reason_code=code,
        )

    async def flush_transcripts(self) -> None:
        """Post pending transcript rows. Failures do not change task state."""
        async with self.session_factory() as session:
            async with session.begin():
                rows = (
                    await session.scalars(
                        select(TranscriptPost).where(
                            TranscriptPost.status.in_(("pending", "failed"))
                        )
                    )
                ).all()
                now = self.clock.now()
                for row in rows:
                    if row.attempts >= MAX_ATTEMPTS and row.status == "failed":
                        continue
                    task = await session.get(Task, row.task_id)
                    if task is None:
                        continue
                    text = task.input_text
                    if row.turn_id:
                        turn = await session.get(Turn, row.turn_id)
                        if turn is not None:
                            text = turn.content
                    try:
                        ts = await self.transcript.post(
                            channel_id=task.channel_id,
                            thread_ts=task.thread_ts,
                            text=text,
                        )
                    except Exception as exc:
                        row.status = "failed"
                        row.attempts = int(row.attempts or 0) + 1
                        row.last_error = str(exc)[:400]
                        row.updated_at = now
                        continue
                    row.status = "posted"
                    row.slack_ts = ts
                    row.attempts = int(row.attempts or 0) + 1
                    row.updated_at = now
                    if row.turn_id:
                        turn = await session.get(Turn, row.turn_id)
                        if turn is not None:
                            turn.slack_ts = ts
                    if task.thread_ts is None:
                        task.thread_ts = ts


if TYPE_CHECKING:
    AnySessionFactory = async_sessionmaker  # type: ignore[misc]
    AnyLimiter = Limiter
    AnyPermit = PermitPort
else:
    AnySessionFactory = object
    AnyLimiter = object
    AnyPermit = object


async def _loop(dispatcher: Dispatcher, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            await dispatcher.run_once()
        except Exception:
            log.exception("dispatcher_iteration_failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=1.0)
        except TimeoutError:
            continue


def main() -> None:
    """Process entry for a separate worker: ``python -m slack_hub.dispatcher``."""
    from slack_hub.app import build_deps
    from slack_hub.settings import HubSettings

    settings = HubSettings()
    deps = build_deps(settings)
    dispatcher = Dispatcher(
        settings=settings,
        session_factory=deps.session_factory,
        queue=deps.queue,
        limiter=deps.limiter,
        provider=deps.provider,
        transcript=deps.transcript,
        permits=deps.permits,
        clock=deps.clock,
        rng=deps.rng,
    )
    asyncio.run(_serve(dispatcher))


async def _serve(dispatcher: Dispatcher) -> None:
    stop = asyncio.Event()
    await _loop(dispatcher, stop)


if __name__ == "__main__":
    main()
