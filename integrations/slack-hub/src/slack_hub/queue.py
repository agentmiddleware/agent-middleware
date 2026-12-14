"""Durable dispatch queue.

Postgres leases with ``FOR UPDATE SKIP LOCKED``. SQLite uses the same table
without that clause. ``InMemoryQueue`` covers unit tests that do not need a
database. Both honor lease expiry and ``available_at``.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Protocol

from sqlalchemy import and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from slack_hub.clock import Clock, SystemClock
from slack_hub.db import Dispatch
from slack_hub.hub_errors import HubError
from slack_hub.ids import new_id

# The existing nullable expiry lets a committed provider claim survive a crash.
# Only an expiring, unclaimed lease is eligible for automatic takeover.
UNKNOWN_OUTCOME = "provider_outcome_unknown"


def _lost_lease() -> HubError:
    return HubError("state_conflict", detail="dispatch lease expired or was replaced")


@dataclass
class Job:
    dispatch_id: str
    task_id: str
    attempt: int
    origin: str
    available_at: datetime
    attempts_made: int
    status: str = "queued"
    lease_owner: str | None = None
    lease_expires_at: datetime | None = None
    last_error_code: str | None = None


class DurableQueue(Protocol):
    async def enqueue(
        self,
        task_id: str,
        available_at: datetime,
        *,
        session: AsyncSession | None = None,
    ) -> Job: ...

    async def lease(self, owner: str, n: int, lease_seconds: int) -> list[Job]: ...

    async def claim(self, job: Job, *, session: AsyncSession) -> Job | None:
        """Exchange one valid lease for the exclusive right to call the provider."""
        ...

    async def complete(self, job: Job, *, session: AsyncSession | None = None) -> None: ...

    async def retry(
        self,
        job: Job,
        delay: float,
        error_code: str,
        *,
        session: AsyncSession | None = None,
    ) -> None: ...

    async def dead(
        self,
        job: Job,
        error_code: str,
        *,
        session: AsyncSession | None = None,
    ) -> None: ...

    async def deny(
        self,
        job: Job,
        error_code: str,
        *,
        session: AsyncSession | None = None,
    ) -> None: ...


def _job_from_row(row: Dispatch) -> Job:
    return Job(
        dispatch_id=row.dispatch_id,
        task_id=row.task_id,
        attempt=row.attempt,
        origin=row.origin,
        available_at=row.available_at,
        attempts_made=row.attempts_made,
        status=row.status,
        lease_owner=row.lease_owner,
        lease_expires_at=row.lease_expires_at,
        last_error_code=row.last_error_code,
    )


class InMemoryQueue:
    """Process-local queue with the same lease rules as the table queue."""

    def __init__(self, clock: Clock | None = None) -> None:
        self.clock = clock or SystemClock()
        self._jobs: list[Job] = []
        self._attempt: dict[str, int] = {}

    def plant(self, job: Job) -> None:
        """Test helper: insert a job that did not come from the coordinator."""
        self._jobs.append(replace(job))

    async def enqueue(
        self,
        task_id: str,
        available_at: datetime,
        *,
        session: AsyncSession | None = None,
        origin: str = "coordinator",
    ) -> Job:
        del session
        if origin != "coordinator":
            raise HubError("worker_dispatch_forbidden", detail="only the coordinator enqueues")
        attempt = self._attempt.get(task_id, 0) + 1
        self._attempt[task_id] = attempt
        job = Job(
            dispatch_id=new_id("dsp"),
            task_id=task_id,
            attempt=attempt,
            origin="coordinator",
            available_at=available_at,
            attempts_made=0,
        )
        self._jobs.append(replace(job))
        return job

    def _due(self, now: datetime) -> list[Job]:
        due: list[Job] = []
        for job in self._jobs:
            if job.status == "queued" and job.available_at <= now:
                due.append(job)
            elif (
                job.status == "leased"
                and job.lease_expires_at is not None
                and job.lease_expires_at <= now
            ):
                due.append(job)
        due.sort(key=lambda item: item.available_at)
        return due

    async def lease(self, owner: str, n: int, lease_seconds: int) -> list[Job]:
        now = self.clock.now()
        chosen = self._due(now)[:n]
        expires = now + timedelta(seconds=lease_seconds)
        for job in chosen:
            job.status = "leased"
            job.lease_owner = f"{owner}:{new_id('lease')}"
            job.lease_expires_at = expires
        # A future lease must not silently change an earlier worker's ticket.
        return [replace(job) for job in chosen]

    def _owned(self, job: Job) -> Job:
        for current in self._jobs:
            if (
                current.dispatch_id == job.dispatch_id
                and current.task_id == job.task_id
                and current.status == "leased"
                and current.lease_owner is not None
                and current.lease_owner == job.lease_owner
                and current.lease_expires_at == job.lease_expires_at
                and (
                    current.lease_expires_at is None or current.lease_expires_at > self.clock.now()
                )
            ):
                return current
        raise _lost_lease()

    async def claim(self, job: Job, *, session: AsyncSession) -> Job | None:
        del session
        if job.lease_expires_at is None:
            return None
        try:
            current = self._owned(job)
        except HubError:
            return None
        current.lease_owner = new_id("claim")
        current.lease_expires_at = None
        current.last_error_code = UNKNOWN_OUTCOME
        current.attempts_made += 1
        return replace(current)

    async def complete(self, job: Job, *, session: AsyncSession | None = None) -> None:
        del session
        job = self._owned(job)
        job.status = "succeeded"
        job.last_error_code = None
        job.lease_owner = None
        job.lease_expires_at = None

    async def retry(
        self,
        job: Job,
        delay: float,
        error_code: str,
        *,
        session: AsyncSession | None = None,
    ) -> None:
        del session
        job = self._owned(job)
        job.status = "queued"
        job.available_at = self.clock.now() + timedelta(seconds=delay)
        if job.lease_expires_at is not None:
            job.attempts_made += 1
        job.last_error_code = error_code
        job.lease_owner = None
        job.lease_expires_at = None

    async def dead(
        self,
        job: Job,
        error_code: str,
        *,
        session: AsyncSession | None = None,
    ) -> None:
        del session
        job = self._owned(job)
        job.status = "dead"
        if job.lease_expires_at is not None:
            job.attempts_made += 1
        job.last_error_code = error_code
        job.lease_owner = None
        job.lease_expires_at = None

    async def deny(self, job: Job, error_code: str, *, session: AsyncSession | None = None) -> None:
        del session
        job = self._owned(job)
        job.status = "denied"
        job.last_error_code = error_code
        job.lease_owner = None
        job.lease_expires_at = None


class PostgresQueue:
    """Table-backed queue. ``SKIP LOCKED`` is used only on PostgreSQL."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        clock: Clock | None = None,
    ) -> None:
        self._factory = session_factory
        self.clock = clock or SystemClock()

    async def _session(self, session: AsyncSession | None) -> tuple[AsyncSession, bool]:
        if session is not None:
            return session, False
        opened = self._factory()
        return opened, True

    async def enqueue(
        self,
        task_id: str,
        available_at: datetime,
        *,
        session: AsyncSession | None = None,
        origin: str = "coordinator",
    ) -> Job:
        if origin != "coordinator":
            raise HubError("worker_dispatch_forbidden", detail="only the coordinator enqueues")
        owned = session is None
        if owned:
            async with self._factory() as owned_session:
                async with owned_session.begin():
                    return await self._enqueue(owned_session, task_id, available_at)
        assert session is not None
        return await self._enqueue(session, task_id, available_at)

    async def _enqueue(self, session: AsyncSession, task_id: str, available_at: datetime) -> Job:
        attempt = await self._next_attempt(session, task_id)
        now = self.clock.now()
        row = Dispatch(
            dispatch_id=new_id("dsp"),
            task_id=task_id,
            attempt=attempt,
            origin="coordinator",
            status="queued",
            lease_owner=None,
            lease_expires_at=None,
            available_at=available_at,
            attempts_made=0,
            last_error_code=None,
            created_at=now,
            updated_at=now,
        )
        session.add(row)
        await session.flush()
        return _job_from_row(row)

    async def _next_attempt(self, session: AsyncSession, task_id: str) -> int:
        current = await session.scalar(
            select(Dispatch.attempt)
            .where(Dispatch.task_id == task_id)
            .order_by(Dispatch.attempt.desc())
            .limit(1)
        )
        return int(current or 0) + 1

    async def lease(self, owner: str, n: int, lease_seconds: int) -> list[Job]:
        async with self._factory() as session:
            async with session.begin():
                now = self.clock.now()
                due = or_(
                    and_(Dispatch.status == "queued", Dispatch.available_at <= now),
                    and_(
                        Dispatch.status == "leased",
                        Dispatch.lease_expires_at.is_not(None),
                        Dispatch.lease_expires_at <= now,
                    ),
                )
                stmt = (
                    select(Dispatch.dispatch_id).where(due).order_by(Dispatch.available_at).limit(n)
                )
                bind = session.bind
                if bind is not None and bind.dialect.name == "postgresql":
                    stmt = stmt.with_for_update(skip_locked=True)
                ids = (await session.scalars(stmt)).all()
                expires = now + timedelta(seconds=lease_seconds)
                jobs: list[Job] = []
                for dispatch_id in ids:
                    # SQLite lacks SKIP LOCKED. Repeat the predicate in the write
                    # so competing selections cannot return the same lease.
                    row = await session.scalar(
                        update(Dispatch)
                        .where(Dispatch.dispatch_id == dispatch_id, due)
                        .values(
                            status="leased",
                            lease_owner=f"{owner}:{new_id('lease')}",
                            lease_expires_at=expires,
                            updated_at=now,
                        )
                        .returning(Dispatch)
                        .execution_options(synchronize_session=False)
                    )
                    if row is not None:
                        jobs.append(_job_from_row(row))
                return jobs

    def _owned(self, job: Job):
        valid = (
            Dispatch.lease_expires_at.is_(None)
            if job.lease_expires_at is None
            else Dispatch.lease_expires_at > self.clock.now()
        )
        return and_(
            Dispatch.dispatch_id == job.dispatch_id,
            Dispatch.task_id == job.task_id,
            Dispatch.status == "leased",
            Dispatch.lease_owner.is_not(None),
            Dispatch.lease_owner == job.lease_owner,
            valid,
        )

    async def claim(self, job: Job, *, session: AsyncSession) -> Job | None:
        if job.lease_expires_at is None:
            return None
        # Rotate the token again so even two copies of the same leased ticket
        # cannot both send. The caller commits this row with the task transition.
        row = await session.scalar(
            update(Dispatch)
            .where(self._owned(job))
            .values(
                lease_owner=new_id("claim"),
                lease_expires_at=None,
                last_error_code=UNKNOWN_OUTCOME,
                attempts_made=Dispatch.attempts_made + 1,
                updated_at=self.clock.now(),
            )
            .returning(Dispatch)
            .execution_options(synchronize_session=False, populate_existing=True)
        )
        return _job_from_row(row) if row is not None else None

    async def complete(self, job: Job, *, session: AsyncSession | None = None) -> None:
        await self._mutate(job, session, status="succeeded", increment=False, error_code=None)

    async def retry(
        self,
        job: Job,
        delay: float,
        error_code: str,
        *,
        session: AsyncSession | None = None,
    ) -> None:
        when = self.clock.now() + timedelta(seconds=delay)
        await self._mutate(
            job,
            session,
            status="queued",
            increment=True,
            error_code=error_code,
            available_at=when,
        )

    async def dead(
        self,
        job: Job,
        error_code: str,
        *,
        session: AsyncSession | None = None,
    ) -> None:
        await self._mutate(job, session, status="dead", increment=True, error_code=error_code)

    async def deny(self, job: Job, error_code: str, *, session: AsyncSession | None = None) -> None:
        await self._mutate(job, session, status="denied", increment=False, error_code=error_code)

    async def _mutate(
        self,
        job: Job,
        session: AsyncSession | None,
        *,
        status: str,
        increment: bool,
        error_code: str | None,
        available_at: datetime | None = None,
    ) -> None:
        async def apply(target: AsyncSession) -> None:
            statement = (
                update(Dispatch)
                .where(self._owned(job))
                .values(
                    status=status,
                    lease_owner=None,
                    lease_expires_at=None,
                    updated_at=self.clock.now(),
                    last_error_code=error_code,
                )
                .execution_options(synchronize_session=False)
            )
            # Claimed jobs have already counted this attempt before provider I/O.
            if increment and job.lease_expires_at is not None:
                statement = statement.values(attempts_made=Dispatch.attempts_made + 1)
            if available_at is not None:
                statement = statement.values(available_at=available_at)
            if await target.scalar(statement.returning(Dispatch.dispatch_id)) is None:
                raise _lost_lease()

        if session is not None:
            await apply(session)
            return
        async with self._factory() as owned:
            async with owned.begin():
                await apply(owned)
