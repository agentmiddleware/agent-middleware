"""Coordinator dispatcher.

Workers never dispatch workers. This loop is the only place that leases a job
and calls a provider. A job whose origin is not ``coordinator`` is refused.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import random
from dataclasses import replace
from datetime import UTC
from decimal import Decimal

import structlog
from sqlalchemy import and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from slack_hub.approvals import expire_due
from slack_hub.audit import append_audit
from slack_hub.clock import Clock, SystemClock
from slack_hub.db import Installation, Task, TranscriptPost, Turn
from slack_hub.hub_errors import HubError
from slack_hub.ids import is_receipt_id, new_id
from slack_hub.limits import FixtureLimiter, Limiter, LimitKind, LimitRequest, PerfLimiterAdapter
from slack_hub.permit_workflow import dispatch_permit_error, process_pending_permits
from slack_hub.permits import NullPermitClient, PermitPort, issue_queued_permit
from slack_hub.policy import PolicyInput, check
from slack_hub.providers.base import Provider, ProviderResult, TurnView
from slack_hub.queue import DurableQueue, Job
from slack_hub.settings import HubSettings
from slack_hub.slack.allowlist import channel_allowed, team_allowed
from slack_hub.slack.transcript import SlackPostRejected, SlackRateLimited, SlackTranscript
from slack_hub.state_machine import transition
from slack_hub.tasks import (
    STATUS_POST_PREFIX,
    add_turn,
    expire_deadlines,
    queue_transcript,
    record_policy,
    status_post_scope,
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
        session_factory: async_sessionmaker[AsyncSession],
        queue: DurableQueue,
        limiter: Limiter,
        provider: Provider,
        transcript: SlackTranscript,
        permits: PermitPort,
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

    async def run_permits_once(self) -> None:
        await process_pending_permits(
            self.session_factory,
            settings=self.settings,
            permits=self.permits,
            queue=self.queue,
            clock=self.clock,
            lease_seconds=self.lease_seconds,
            limit=self.batch,
        )

    async def run_once(self, *, process_permits: bool = True) -> int:
        async with self.session_factory() as session:
            async with session.begin():
                await expire_deadlines(session, clock=self.clock)
        # Separate deterministic sweeps avoid carrying task locks between
        # deadline and approval expiration.
        async with self.session_factory.begin() as session:
            await expire_due(session, at=self.clock.now())
        if self.settings.hub_env == "production" and process_permits:
            await self.run_permits_once()
        jobs = await self.queue.lease(self.owner, self.batch, self.lease_seconds)
        # Run independent permit requests concurrently. Serial gateway
        # timeouts could otherwise consume the leases of healthy jobs.
        ready = (
            [True] * len(jobs)
            if self.settings.hub_env == "production"
            else await asyncio.gather(*(self._permit_ready(ticket) for ticket in jobs))
        )
        for ticket, permitted in zip(jobs, ready, strict=True):
            if permitted:
                await self._handle(ticket, permit_ready=True)
        await self.flush_transcripts()
        return len(jobs)

    async def _permit_ready(self, ticket: Job) -> bool:
        if self.settings.hub_env == "production":
            # Production uses only the dedicated intent worker; this helper
            # must never accidentally issue a queued task's missing permit.
            return True
        expires = ticket.lease_expires_at
        if expires is None:
            return False
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=UTC)
        if self.clock.now() >= expires:
            return False
        # An issuance failure leaves an expiring lease, never a permanent
        # provider claim. No connection is held while awaiting the gateway.
        return ticket.origin != "coordinator" or await issue_queued_permit(
            self.session_factory, self.clock, ticket.task_id, self.permits
        )

    async def _handle(self, ticket: Job, *, permit_ready: bool = False) -> None:
        if (
            self.settings.hub_env != "production"
            and not permit_ready
            and not await self._permit_ready(ticket)
        ):
            return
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
        except Exception as exc:
            # Once sent, an invalid response cannot prove non-delivery.
            code = exc.code if isinstance(exc, HubError) else type(exc).__name__
            log.warning("dispatch_outcome_unknown", dispatch_id=job.dispatch_id, code=code)
            return
        # A provider response is untrusted at runtime despite the Literal type.
        # Only explicit acceptance may unlock worker and fallback replies.
        if not isinstance(result, ProviderResult) or result.status not in (
            "accepted",
            "final",
            "transient",
            "permanent",
        ):
            log.warning(
                "dispatch_outcome_unknown",
                dispatch_id=job.dispatch_id,
                code=result.error_code if isinstance(result, ProviderResult) else "invalid_result",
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
        if decision.allowed:
            permit_error = await dispatch_permit_error(session, task, self.settings, now)
            if permit_error is not None:
                decision = replace(
                    decision,
                    allowed=False,
                    requires_approval=False,
                    reason_code=permit_error,
                    checks={**decision.checks, "permit": "fail"},
                )
        if decision.allowed:
            # A lease may predate revocation or reassignment. Hold the matching
            # installation through the claim commit, never across provider I/O.
            workspace = await session.scalar(
                select(Installation.slack_team_id)
                .where(
                    Installation.slack_team_id == task.slack_team_id,
                    Installation.amw_tenant_id == task.amw_tenant_id,
                    Installation.revoked_at.is_(None),
                )
                .with_for_update(read=True)
            )
            if workspace is None:
                decision = replace(
                    decision,
                    allowed=False,
                    requires_approval=False,
                    reason_code="installation_not_found",
                    checks={**decision.checks, "installation": "fail"},
                )
        now = self.clock.now()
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

        # Per-task limits count worker turns as well as coordinator turns.
        # Check again under the task lock after all authorization row waits,
        # before charging the limiter or scheduling provider I/O.
        now = self.clock.now()
        deadline = task.deadline_at
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=UTC)
        if now >= deadline:
            await self._limit_denied(session, task, job, LimitKind.TIME, "deadline_exceeded", None)
            return None
        if task.turn_count >= task.max_turns:
            await self._limit_denied(
                session, task, job, LimitKind.TURN, "turn_limit_exceeded", None
            )
            return None

        if (
            self.settings.hub_env != "production"
            and not task.permit_id
            and not isinstance(self.permits, NullPermitClient)
        ):
            # The issuance snapshot became stale. No quota or provider call.
            await self.queue.retry(job, 2.0, "permit_pending", session=session)
            return None

        if isinstance(self.limiter, FixtureLimiter):
            self.limiter.set_task_ceiling(
                task.task_id,
                budget=Decimal(task.budget_credits),
                max_turns=task.max_turns,
                deadline_at=task.deadline_at,
            )
        request = LimitRequest(
            # A Slack Connect channel can span tenants. A newly created task
            # also has no thread_ts until its first transcript is posted.
            org_id=hashlib.sha256(
                json.dumps([task.amw_tenant_id, task.org_id]).encode()
            ).hexdigest(),
            bot_id=task.assigned_bot_id,
            task_id=task.task_id,
            thread_key=task.task_id,
            cost_credits=DISPATCH_COST,
            now=now,
        )
        if isinstance(self.limiter, PerfLimiterAdapter):
            limit = await self.limiter.check_and_consume(request, session=session)
        else:
            limit = await self.limiter.check_and_consume(request)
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
        next_attempt = job.attempts_made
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
        """Claim one post per task at a time, including initial thread creation."""
        post = TranscriptPost
        eligible = or_(
            and_(post.status == "pending", post.last_error.is_(None)),
            and_(
                post.status == "failed",
                post.attempts < MAX_ATTEMPTS,
                or_(post.retry_at.is_(None), post.retry_at <= self.clock.now()),
            ),
        )
        async with self.session_factory() as session:
            candidates = (
                await session.execute(
                    select(post.post_id, post.task_id)
                    .where(eligible)
                    .order_by(post.created_at, post.post_id)
                )
            ).all()
        for post_id, task_id in candidates:
            # A delayed, exhausted or uncertain root still owns the thread.
            # Eligibility decides when to retry it, never whether to skip it.
            first = (
                select(post.post_id)
                .where(
                    post.task_id == task_id,
                    post.status != "posted",
                )
                .order_by(post.created_at, post.post_id)
                .limit(1)
                .scalar_subquery()
            )
            token = new_id("posting")
            async with self.session_factory.begin() as session:
                row = await session.scalar(
                    update(post)
                    .where(post.post_id == post_id, post.post_id == first, eligible)
                    .values(
                        status="pending",
                        attempts=post.attempts + 1,
                        last_error=token,
                        retry_at=None,
                        updated_at=self.clock.now(),
                    )
                    .returning(post)
                    .execution_options(synchronize_session=False)
                )
                if row is None:
                    continue
                task = await session.get(Task, task_id)
                if task is None:
                    continue
                turn_id = row.turn_id
                if post_id.startswith(STATUS_POST_PREFIX):
                    # Recheck on each attempt, including after worker handoff.
                    installation = await session.get(Installation, task.slack_team_id)
                    if (
                        not task.thread_ts
                        or not post_id.startswith(status_post_scope(task) + "_")
                        or installation is None
                        or installation.revoked_at is not None
                        or installation.amw_tenant_id != task.amw_tenant_id
                        or not team_allowed(self.settings, task.slack_team_id)
                        or not channel_allowed(self.settings, task.channel_id, task.slack_team_id)
                    ):
                        row.status = "failed"
                        row.last_error = "status_thread_unavailable"
                        continue
                    text = f"Task {task.task_id}: {task.state}"
                else:
                    turn = await session.get(Turn, turn_id) if turn_id else None
                    text = turn.content if turn else task.input_text
                channel_id, thread_ts = task.channel_id, task.thread_ts

            # A rolled-back completion must never authorize a second post.
            finish = update(post).where(
                post.post_id == post_id, post.status == "pending", post.last_error == token
            )
            try:
                ts = await self.transcript.post(
                    channel_id=channel_id, thread_ts=thread_ts, text=text
                )
            except SlackPostRejected as exc:
                now = self.clock.now()
                retry_at = exc.deadline(now) if isinstance(exc, SlackRateLimited) else None
                async with self.session_factory.begin() as session:
                    await session.execute(
                        finish.values(
                            status="failed",
                            last_error="rate_limited" if retry_at else "post_rejected",
                            retry_at=retry_at,
                            updated_at=now,
                        )
                    )
                continue
            except Exception:
                log.warning("transcript_outcome_unknown", post_id=post_id)
                continue

            async with self.session_factory.begin() as session:
                saved = await session.scalar(
                    finish.values(
                        status="posted", slack_ts=ts, last_error=None, updated_at=self.clock.now()
                    ).returning(post.post_id)
                )
                if saved is None:
                    continue
                if turn_id:
                    await session.execute(
                        update(Turn)
                        .where(Turn.turn_id == turn_id, Turn.task_id == task_id)
                        .values(slack_ts=ts)
                    )
                if thread_ts is None:
                    await session.execute(
                        update(Task)
                        .where(Task.task_id == task_id, Task.thread_ts.is_(None))
                        .values(thread_ts=ts)
                    )


async def _loop(dispatcher: Dispatcher, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            await dispatcher.run_once(process_permits=False)
        except Exception:
            log.exception("dispatcher_iteration_failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=1.0)
        except TimeoutError:
            continue


async def _permit_loop(dispatcher: Dispatcher, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            await dispatcher.run_permits_once()
        except Exception:
            log.exception("permit_iteration_failed")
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
    async with asyncio.TaskGroup() as group:
        group.create_task(_loop(dispatcher, stop))
        if dispatcher.settings.hub_env == "production":
            group.create_task(_permit_loop(dispatcher, stop))


if __name__ == "__main__":
    main()
