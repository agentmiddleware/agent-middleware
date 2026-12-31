"""Postgres-backed Slack hub coordinator limiter.

Every check uses atomic SQL (``INSERT ... ON CONFLICT DO UPDATE ... RETURNING``
or a single guarded ``UPDATE ... RETURNING``) so concurrent dispatches cannot
overspend turns, rate, or budget. Wall time is evaluated in the same
statement predicate as the turn increment.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from functools import cache
from math import ceil
from typing import Any, Protocol
from weakref import ref

from sqlalchemy import Numeric, bindparam, text
from sqlalchemy.exc import DBAPIError, MultipleResultsFound
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import TextClause

from slack_hub.config import SlackHubLimiterConfig, load_limiter_config
from slack_hub.errors import (
    BudgetLimitExceeded,
    RateLimitExceeded,
    TurnsLimitExceeded,
    WallTimeLimitExceeded,
)

_NUMERIC = Numeric(precision=20, scale=8)


@cache
def _budget_insert_stmt():
    """Charge a new or existing agent in one round trip, preserving its ceiling."""
    return text(
        """
        INSERT INTO slack_hub_agent_budgets (
            workspace_id, agent_id, spent_credits, max_credits, updated_at
        )
        VALUES (
            :workspace_id, :agent_id, :cost, :max_credits, CURRENT_TIMESTAMP
        )
        ON CONFLICT (workspace_id, agent_id) DO UPDATE SET
            spent_credits = slack_hub_agent_budgets.spent_credits + EXCLUDED.spent_credits,
            updated_at = EXCLUDED.updated_at
        WHERE slack_hub_agent_budgets.spent_credits + EXCLUDED.spent_credits
              <= slack_hub_agent_budgets.max_credits
        RETURNING spent_credits, max_credits
        """
    ).bindparams(bindparam("max_credits", type_=_NUMERIC), bindparam("cost", type_=_NUMERIC))


@cache
def _budget_update_stmt():
    """Add ``cost`` only when the row stays within its ceiling."""
    return text(
        """
        UPDATE slack_hub_agent_budgets
        SET
            spent_credits = spent_credits + :cost,
            updated_at = CURRENT_TIMESTAMP
        WHERE workspace_id = :workspace_id AND agent_id = :agent_id
          AND spent_credits + :cost <= max_credits
        RETURNING spent_credits, max_credits
        """
    ).bindparams(bindparam("cost", type_=_NUMERIC))


class SessionFactory(Protocol):
    def __call__(self) -> Any:
        """Return an async context manager yielding an ``AsyncSession``."""


@dataclass(frozen=True)
class DispatchLimitRequest:
    """Identity and cost of one proposed Slack hub dispatch."""

    workspace_id: str
    agent_id: str
    thread_id: str
    cost_credits: Decimal = Decimal(1)
    now: datetime | None = None


@dataclass(frozen=True)
class LimitCheckResult:
    """Snapshot returned after a successful atomic consume."""

    turn_count: int
    chain_started_at: datetime
    rate_count: int
    window_start: datetime
    spent_credits: Decimal
    max_credits: Decimal


def _as_utc_naive(value: datetime) -> datetime:
    """Store timestamps as naive UTC to match gateway NaiveUTCDateTime."""
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


def _coerce_datetime(value: datetime | str) -> datetime:
    """Normalize driver-returned timestamps (SQLite may yield strings)."""
    if isinstance(value, datetime):
        return _as_utc_naive(value)
    return _as_utc_naive(datetime.fromisoformat(value))


@cache
def _rate_stmt():
    return text(
        """
        INSERT INTO slack_hub_rate_buckets (
            workspace_id, agent_id, window_start, request_count, updated_at
        )
        VALUES (
            :workspace_id, :agent_id, :window_start, 1, :window_start
        )
        ON CONFLICT (workspace_id, agent_id, window_start)
        DO UPDATE SET
            request_count = slack_hub_rate_buckets.request_count + 1,
            updated_at = EXCLUDED.updated_at
        WHERE slack_hub_rate_buckets.request_count < :rate_limit
        RETURNING request_count
        """
    )


@cache
def _turn_stmt(dialect: str):
    if dialect == "postgresql":
        wall_predicate = (
            "(EXCLUDED.updated_at - slack_hub_thread_limits.chain_started_at) "
            "<= make_interval(secs => :max_wall_seconds)"
        )
    else:
        # SQLite fixture path: compare unix epochs in seconds.
        wall_predicate = (
            "(strftime('%s', EXCLUDED.updated_at) - "
            "strftime('%s', slack_hub_thread_limits.chain_started_at)) "
            "<= :max_wall_seconds"
        )
    return text(
        f"""
        INSERT INTO slack_hub_thread_limits (
            workspace_id, thread_id, turn_count, chain_started_at, updated_at
        )
        VALUES (
            :workspace_id, :thread_id, 1, :now, :now
        )
        ON CONFLICT (workspace_id, thread_id)
        DO UPDATE SET
            turn_count = slack_hub_thread_limits.turn_count + 1,
            updated_at = EXCLUDED.updated_at
        WHERE slack_hub_thread_limits.turn_count < :max_turns
          AND {wall_predicate}
        RETURNING turn_count, chain_started_at
        """
    )


class _Counters:
    """Reserve each counter on the transaction owned by the active session."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self._sqlite: AsyncConnection | None = None

    async def attach_sqlite(self) -> None:
        # Custom sessions, execution hooks and pending ORM changes must retain
        # SQLAlchemy's normal execution and flush behavior.
        session = self.session
        if session.__class__ is not AsyncSession or session.sync_session.__class__ is not Session:
            return
        if (
            session.new
            or session.dirty
            or session.deleted
            or session.sync_session.dispatch.do_orm_execute
        ):
            return
        connection = await session.connection()
        hooks = connection.sync_connection.dispatch
        dialect = connection.dialect.dispatch
        if (
            connection.engine.sync_engine.logger.isEnabledFor(logging.INFO)
            or hooks.before_cursor_execute
            or hooks.after_cursor_execute
            or hooks.before_execute
            or hooks.after_execute
            or dialect.do_execute
            or dialect.handle_error
        ):
            return
        # A cursor-compatible driver wrapper may omit aiosqlite's convenience
        # method. Select the normal path before issuing any counter statement.
        raw = await connection.get_raw_connection()
        if callable(getattr(raw.driver_connection, "execute_fetchall", None)):
            self._sqlite = connection

    async def reserve(self, statement: TextClause, params: dict[str, Any]):
        if self._sqlite is None:
            return (await self.session.execute(statement, params)).one_or_none()

        # The same UPSERTs use named binds and return at most one row. Drain
        # RETURNING on aiosqlite's worker in the same trip as execution.
        connection = self._sqlite
        raw = await connection.get_raw_connection()
        dialect = connection.dialect
        if "cost" in params:
            process = _NUMERIC.bind_processor(dialect)
            if process is not None:
                params = {
                    k: process(v) if k in ("cost", "max_credits") else v for k, v in params.items()
                }
        try:
            rows = await raw.driver_connection.execute_fetchall(statement.text, params)
        except (ValueError, dialect.dbapi.Error) as exc:
            # aiosqlite raises ValueError if its worker has already closed.
            # Translate those two driver errors as SQLAlchemy's adapter does,
            # and never return a disconnected handle to the pool.
            if isinstance(exc, ValueError):
                if str(exc).lower() not in ("no active connection", "connection closed"):
                    raise
                error = dialect.dbapi.OperationalError(str(exc))
                # Older SQLAlchemy versions only recognize "no active connection".
                disconnected = True
            else:
                error = exc
                disconnected = dialect.is_disconnect(error, raw, None)
            if disconnected:
                await connection.invalidate(error)
            raise DBAPIError.instance(
                statement.text,
                params,
                error,
                dialect.dbapi.Error,
                connection_invalidated=disconnected,
                hide_parameters=connection.engine.sync_engine.hide_parameters,
                dialect=dialect,
            ) from exc
        if len(rows) > 1:
            raise MultipleResultsFound("expected at most one counter row")
        return rows[0] if rows else None


_SQLITE_ROOT = "slack_hub_limiter_sqlite_root"


def _ensure_sqlite_root(session: Session) -> None:
    """Start SQLite's outer transaction before SQLAlchemy emits a SAVEPOINT."""
    # session.connection() would materialize the caller's pending savepoints
    # first. Ask the root transaction directly while BEGIN can still precede them.
    root = session.get_transaction()
    if root is None:
        connection = session.connection()
        root = session.get_transaction()
    else:
        connection = root.connection(None)
    if connection.in_nested_transaction():
        # SQLite reports in_transaction even for an outermost savepoint.
        # Only reuse a root we verified before that savepoint was opened.
        known = session.info.get(_SQLITE_ROOT)
        if known is None or known() is not root:
            raise RuntimeError("reserve SQLite limits before issuing SQL in a caller savepoint")
        return
    if not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql("BEGIN")
    session.info[_SQLITE_ROOT] = ref(root)


class SlackHubLimiter:
    """Enforce turns, wall time, rate, and budget before every dispatch."""

    def __init__(
        self,
        session_factory: SessionFactory,
        config: SlackHubLimiterConfig | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._config = config or load_limiter_config()

    @property
    def config(self) -> SlackHubLimiterConfig:
        return self._config

    async def check_and_consume(
        self, request: DispatchLimitRequest, *, session: AsyncSession | None = None
    ) -> LimitCheckResult:
        """Consume atomically with the caller's dispatch or in an owned transaction."""
        if session is not None:
            if session.get_bind().dialect.name == "sqlite":
                await session.run_sync(_ensure_sqlite_root)
            # The adapter turns a typed denial into a task transition. Undo
            # partial counter writes before the outer transaction continues.
            async with session.begin_nested():
                return await self._consume(session, request)

        async with self._session_factory() as owned:
            async with owned.begin():
                return await self._consume(owned, request)

    async def _consume(
        self, session: AsyncSession, request: DispatchLimitRequest
    ) -> LimitCheckResult:
        if request.cost_credits < 0:
            raise ValueError("cost_credits must be >= 0")
        now = _as_utc_naive(request.now or datetime.now(UTC))
        window_start = self._window_start(now)
        cost = Decimal(request.cost_credits)

        dialect = session.bind.dialect.name if session.bind is not None else ""
        if dialect == "postgresql":
            # Serialize concurrent consumers for the same agent/workspace
            # even when the rate row does not exist yet.
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtext(:lock_key))"),
                {"lock_key": (f"slack-hub:{request.workspace_id}:{request.agent_id}")},
            )

        counters = _Counters(session)
        if dialect == "sqlite" and session.bind.dialect.driver == "aiosqlite":
            await counters.attach_sqlite()

        rate_count = await self._consume_rate(
            counters,
            workspace_id=request.workspace_id,
            agent_id=request.agent_id,
            thread_id=request.thread_id,
            window_start=window_start,
            now=now,
        )
        turn_count, chain_started_at = await self._consume_turns_and_wall(
            counters,
            workspace_id=request.workspace_id,
            agent_id=request.agent_id,
            thread_id=request.thread_id,
            now=now,
            dialect=dialect,
        )
        spent, maximum = await self._consume_budget(
            counters,
            workspace_id=request.workspace_id,
            agent_id=request.agent_id,
            thread_id=request.thread_id,
            cost=cost,
        )

        return LimitCheckResult(
            turn_count=turn_count,
            chain_started_at=chain_started_at,
            rate_count=rate_count,
            window_start=window_start,
            spent_credits=spent,
            max_credits=maximum,
        )

    @staticmethod
    def _bind_time(session: AsyncSession, value: datetime) -> datetime | str:
        # sqlite3 deprecated its implicit datetime adapters in Python 3.12.
        if session.bind is not None and session.bind.dialect.name == "sqlite":
            return value.isoformat(" ")
        return value

    def _retry_after_seconds(self, now: datetime, window_start: datetime) -> int:
        """Seconds left in the rate window. Zero when the window has already elapsed."""
        remaining = self._config.rate_window_seconds - (now - window_start).total_seconds()
        if remaining <= 0:
            return 0
        return ceil(remaining)

    def _window_start(self, now: datetime) -> datetime:
        epoch = datetime(1970, 1, 1)
        elapsed = int((now - epoch).total_seconds())
        aligned = elapsed - (elapsed % self._config.rate_window_seconds)
        return epoch + timedelta(seconds=aligned)

    async def _consume_rate(
        self,
        counters: _Counters,
        *,
        workspace_id: str,
        agent_id: str,
        thread_id: str,
        window_start: datetime,
        now: datetime,
    ) -> int:
        row = await counters.reserve(
            _rate_stmt(),
            {
                "workspace_id": workspace_id,
                "agent_id": agent_id,
                "window_start": self._bind_time(counters.session, window_start),
                "rate_limit": self._config.rate_limit,
            },
        )
        if row is None:
            raise RateLimitExceeded(
                detail=(
                    f"rate limit {self._config.rate_limit} per "
                    f"{self._config.rate_window_seconds}s window"
                ),
                workspace_id=workspace_id,
                agent_id=agent_id,
                thread_id=thread_id,
                retry_after_seconds=self._retry_after_seconds(now, window_start),
            )
        return int(row[0])

    async def _consume_turns_and_wall(
        self,
        counters: _Counters,
        *,
        workspace_id: str,
        agent_id: str,
        thread_id: str,
        now: datetime,
        dialect: str,
    ) -> tuple[int, datetime]:
        row = await counters.reserve(
            _turn_stmt(dialect),
            {
                "workspace_id": workspace_id,
                "thread_id": thread_id,
                "now": self._bind_time(counters.session, now),
                "max_turns": self._config.max_turns,
                "max_wall_seconds": self._config.max_wall_seconds,
            },
        )
        if row is not None:
            return int(row[0]), _coerce_datetime(row[1])

        existing = (
            await counters.session.execute(
                text(
                    """
                    SELECT turn_count, chain_started_at
                    FROM slack_hub_thread_limits
                    WHERE workspace_id = :workspace_id AND thread_id = :thread_id
                    """
                ),
                {"workspace_id": workspace_id, "thread_id": thread_id},
            )
        ).one_or_none()
        if existing is None:
            # Conflict path with no row should not happen; treat as turns.
            raise TurnsLimitExceeded(
                detail=f"max turns {self._config.max_turns}",
                workspace_id=workspace_id,
                agent_id=agent_id,
                thread_id=thread_id,
            )
        turn_count = int(existing[0])
        chain_started_at = _coerce_datetime(existing[1])
        elapsed = (now - chain_started_at).total_seconds()
        if elapsed > self._config.max_wall_seconds:
            raise WallTimeLimitExceeded(
                detail=(f"wall time {elapsed:.1f}s exceeds {self._config.max_wall_seconds}s"),
                workspace_id=workspace_id,
                agent_id=agent_id,
                thread_id=thread_id,
            )
        raise TurnsLimitExceeded(
            detail=f"turn count {turn_count} at max {self._config.max_turns}",
            workspace_id=workspace_id,
            agent_id=agent_id,
            thread_id=thread_id,
        )

    async def _consume_budget(
        self,
        counters: _Counters,
        *,
        workspace_id: str,
        agent_id: str,
        thread_id: str,
        cost: Decimal,
    ) -> tuple[Decimal, Decimal]:
        default_max = Decimal(str(self._config.default_budget_credits))
        # The initial ceiling only applies to new rows. If this cost exceeds
        # today's default, an existing row might still permit it. Avoid an
        # INSERT that would fail the check constraint before ON CONFLICT.
        params = {"workspace_id": workspace_id, "agent_id": agent_id, "cost": cost}
        if cost <= default_max:
            statement = _budget_insert_stmt()
            params["max_credits"] = default_max
        else:
            statement = _budget_update_stmt()
        row = await counters.reserve(statement, params)
        if row is None:
            current = (
                await counters.session.execute(
                    text(
                        """
                        SELECT spent_credits, max_credits
                        FROM slack_hub_agent_budgets
                        WHERE workspace_id = :workspace_id AND agent_id = :agent_id
                        """
                    ),
                    {"workspace_id": workspace_id, "agent_id": agent_id},
                )
            ).one_or_none() or (0, default_max)
            raise BudgetLimitExceeded(
                detail=(f"budget spent={current[0]} max={current[1]} requested={cost}"),
                workspace_id=workspace_id,
                agent_id=agent_id,
                thread_id=thread_id,
            )
        return Decimal(str(row[0])), Decimal(str(row[1]))
