"""Async engine, sessions, and the host hub tables.

SQLite (tests) and Postgres share these models. Postgres-only queue SQL lives
in ``queue.py`` behind a dialect check. Partial unique indexes enforce one
task per Slack thread and one pending approval per task.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    event,
    text,
)
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.pool import AsyncAdaptedQueuePool

TASK_STATES = (
    "received",
    "pending_approval",
    "queued",
    "dispatched",
    "awaiting_worker",
    "completed",
    "failed",
    "denied",
    "cancelled",
    "expired",
)
TERMINAL_STATES = frozenset({"completed", "failed", "denied", "cancelled", "expired"})
TURN_ROLES = ("requester", "coordinator", "worker", "system")
DISPATCH_STATUSES = ("queued", "leased", "succeeded", "failed", "denied", "dead")
PERMIT_INTENT_STATUSES = ("pending", "issuing", "issued", "held", "cancelled", "quarantined")
APPROVAL_STATUSES = ("pending", "granted", "denied", "expired")
INBOUND_OUTCOMES = ("accepted", "ignored", "denied")
EVENT_PROCESSING_STATUSES = ("received", "processing", "processed", "denied", "failed")
INTERACTION_PROCESSING_STATUSES = ("received", "processing", "processed", "denied", "failed")
TRANSCRIPT_STATUSES = ("pending", "posted", "failed")
ACTOR_TYPES = ("slack_user", "bot", "coordinator", "partner_gateway", "system")


class Base(DeclarativeBase):
    pass


def _in_clause(column: str, values: tuple[str, ...]) -> str:
    quoted = ", ".join(f"'{item}'" for item in values)
    return f"{column} IN ({quoted})"


class Installation(Base):
    """Verified Slack workspace installations.

    Maps slack_team_id to amw_tenant_id for tenancy isolation.
    Only active installations (revoked_at IS NULL) are valid.
    """

    __tablename__ = "installations"

    slack_team_id: Mapped[str] = mapped_column(String, primary_key=True)
    amw_tenant_id: Mapped[str] = mapped_column(String, nullable=False)
    installed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ApiToken(Base):
    """API tokens for /v1/tasks endpoint.

    Each token is scoped to one amw_tenant_id. The token_sha256 is unique
    and used for constant-time lookup. Only active tokens (revoked_at IS NULL)
    are valid.
    """

    __tablename__ = "api_tokens"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    token_sha256: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    amw_tenant_id: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Task(Base):
    __tablename__ = "tasks"
    __table_args__ = (
        CheckConstraint(_in_clause("state", TASK_STATES), name="ck_tasks_state"),
        Index("ix_tasks_state", "state"),
        Index("ix_tasks_org_created", "org_id", "created_at"),
        Index("ix_tasks_tenancy", "slack_team_id", "amw_tenant_id"),
        Index(
            "uq_tasks_channel_thread",
            "channel_id",
            "thread_ts",
            unique=True,
            sqlite_where=text("thread_ts IS NOT NULL"),
            postgresql_where=text("thread_ts IS NOT NULL"),
        ),
    )

    task_id: Mapped[str] = mapped_column(String, primary_key=True)
    slack_team_id: Mapped[str] = mapped_column(String, nullable=False)
    amw_tenant_id: Mapped[str] = mapped_column(String, nullable=False)
    org_id: Mapped[str] = mapped_column(String, nullable=False)
    channel_id: Mapped[str] = mapped_column(String, nullable=False)
    thread_ts: Mapped[str | None] = mapped_column(String, nullable=True)
    requester_user_id: Mapped[str] = mapped_column(String, nullable=False)
    assigned_bot_id: Mapped[str] = mapped_column(String, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    input_text: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(String, nullable=False)
    requires_approval: Mapped[bool] = mapped_column(nullable=False, default=False)
    approved_by_user_id: Mapped[str | None] = mapped_column(String, nullable=True)
    budget_credits: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    spent_credits: Mapped[Decimal] = mapped_column(
        Numeric(18, 6), nullable=False, default=Decimal("0")
    )
    max_turns: Mapped[int] = mapped_column(Integer, nullable=False)
    turn_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    deadline_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    permit_id: Mapped[str | None] = mapped_column(String, nullable=True)
    last_receipt_id: Mapped[str | None] = mapped_column(String, nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    turns: Mapped[list[Turn]] = relationship(back_populates="task", order_by="Turn.seq")
    dispatches: Mapped[list[Dispatch]] = relationship(back_populates="task")
    approval: Mapped[Approval | None] = relationship(back_populates="task")


class Turn(Base):
    __tablename__ = "turns"
    __table_args__ = (
        CheckConstraint(_in_clause("role", TURN_ROLES), name="ck_turns_role"),
        UniqueConstraint("task_id", "seq", name="uq_turns_task_seq"),
    )

    turn_id: Mapped[str] = mapped_column(String, primary_key=True)
    task_id: Mapped[str] = mapped_column(
        ForeignKey("tasks.task_id", ondelete="RESTRICT"), nullable=False
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    role: Mapped[str] = mapped_column(String, nullable=False)
    actor_id: Mapped[str] = mapped_column(String, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    dispatch_id: Mapped[str | None] = mapped_column(String, nullable=True)
    provider: Mapped[str | None] = mapped_column(String, nullable=True)
    credits_charged: Mapped[Decimal] = mapped_column(
        Numeric(18, 6), nullable=False, default=Decimal("0")
    )
    receipt_id: Mapped[str | None] = mapped_column(String, nullable=True)
    slack_ts: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    task: Mapped[Task] = relationship(back_populates="turns")


class Dispatch(Base):
    __tablename__ = "dispatches"
    __table_args__ = (
        CheckConstraint("origin IN ('coordinator')", name="ck_dispatches_origin"),
        CheckConstraint(_in_clause("status", DISPATCH_STATUSES), name="ck_dispatches_status"),
        UniqueConstraint("task_id", "attempt", name="uq_dispatches_task_attempt"),
        Index("ix_dispatches_status_available", "status", "available_at"),
    )

    dispatch_id: Mapped[str] = mapped_column(String, primary_key=True)
    task_id: Mapped[str] = mapped_column(
        ForeignKey("tasks.task_id", ondelete="RESTRICT"), nullable=False
    )
    attempt: Mapped[int] = mapped_column(Integer, nullable=False)
    origin: Mapped[str] = mapped_column(String, nullable=False, default="coordinator")
    status: Mapped[str] = mapped_column(String, nullable=False)
    lease_owner: Mapped[str | None] = mapped_column(String, nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    attempts_made: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error_code: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    task: Mapped[Task] = relationship(back_populates="dispatches")


class PermitIntent(Base):
    """Durable, one-per-task intent; a claim never proves a permit was issued.

    The immutable application-owned request snapshot and hash bind the gateway
    operation to its authorization. Only a matching gateway response may
    supply a dispatchable permit_id. A quarantined row may retain a bounded
    unverified permit reference for reconciliation. A held or quarantined row
    is not dispatch authorization.
    An expired issuing claim must not be interpreted as proof of non-delivery.
    """

    __tablename__ = "permit_intents"
    __table_args__ = (
        CheckConstraint(
            _in_clause("status", PERMIT_INTENT_STATUSES), name="ck_permit_intents_status"
        ),
        UniqueConstraint("idempotency_key", name="uq_permit_intents_idempotency"),
        CheckConstraint("length(request_hash) = 64", name="ck_permit_intents_request_hash"),
        CheckConstraint("length(trim(idempotency_key)) > 0", name="ck_permit_intents_key"),
        CheckConstraint("task_version >= 0", name="ck_permit_intents_task_version"),
        CheckConstraint("attempts >= 0", name="ck_permit_intents_attempts"),
        CheckConstraint(
            "status <> 'issuing' OR "
            "(claim_token IS NOT NULL AND length(trim(claim_token)) > 0 "
            "AND claim_expires_at IS NOT NULL)",
            name="ck_permit_intents_claim",
        ),
        CheckConstraint(
            "status <> 'issued' OR (permit_id IS NOT NULL AND length(trim(permit_id)) > 0)",
            name="ck_permit_intents_result",
        ),
        Index("ix_permit_intents_pending", "status", "created_at"),
        Index("ix_permit_intents_expiry", "status", "claim_expires_at"),
    )

    task_id: Mapped[str] = mapped_column(
        ForeignKey("tasks.task_id", ondelete="RESTRICT"), primary_key=True
    )
    idempotency_key: Mapped[str] = mapped_column(String, nullable=False)
    request_json: Mapped[dict[str, Any]] = mapped_column(JSON(none_as_null=True), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    task_version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False)
    claim_token: Mapped[str | None] = mapped_column(String, nullable=True)
    claim_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    permit_id: Mapped[str | None] = mapped_column(String, nullable=True)
    last_error_code: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class Approval(Base):
    __tablename__ = "approvals"
    __table_args__ = (
        CheckConstraint(_in_clause("status", APPROVAL_STATUSES), name="ck_approvals_status"),
        Index(
            "uq_approvals_one_pending",
            "task_id",
            unique=True,
            sqlite_where=text("status = 'pending'"),
            postgresql_where=text("status = 'pending'"),
        ),
    )

    approval_id: Mapped[str] = mapped_column(String, primary_key=True)
    task_id: Mapped[str] = mapped_column(
        ForeignKey("tasks.task_id", ondelete="RESTRICT"), nullable=False
    )
    status: Mapped[str] = mapped_column(String, nullable=False)
    requested_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    approver_user_id: Mapped[str | None] = mapped_column(String, nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    task: Mapped[Task] = relationship(back_populates="approval")


class InboundEvent(Base):
    __tablename__ = "inbound_events"
    __table_args__ = (PrimaryKeyConstraint("team_id", "event_id", name="pk_inbound_events"),)

    team_id: Mapped[str] = mapped_column(String, nullable=False, primary_key=True)
    event_id: Mapped[str] = mapped_column(String, nullable=False, primary_key=True)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    kind: Mapped[str] = mapped_column(String, nullable=False)
    outcome: Mapped[str] = mapped_column(String, nullable=False)


class PersistentEvent(Base):
    """Durable storage for Slack events awaiting or undergoing processing.

    Status flow: received -> processed/denied/failed
    Recovery picks up events stuck in 'received' status.
    """

    __tablename__ = "persistent_events"
    __table_args__ = (
        CheckConstraint(
            _in_clause("status", EVENT_PROCESSING_STATUSES),
            name="ck_persistent_events_status",
        ),
        PrimaryKeyConstraint("team_id", "event_id", name="pk_persistent_events"),
        Index("ix_persistent_events_recovery", "status", "received_at"),
    )

    team_id: Mapped[str] = mapped_column(String, nullable=False, primary_key=True)
    event_id: Mapped[str] = mapped_column(String, nullable=False, primary_key=True)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    task_id: Mapped[str | None] = mapped_column(String, nullable=True)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")


class PersistentInteraction(Base):
    """Durable storage for Slack interactions awaiting or undergoing processing.

    Status flow: received -> processed/denied/failed
    Recovery picks up interactions stuck in 'received' status.
    Dedup key is (team_id, action_ts, user_id, action_value).
    """

    __tablename__ = "persistent_interactions"
    __table_args__ = (
        CheckConstraint(
            _in_clause("status", INTERACTION_PROCESSING_STATUSES),
            name="ck_persistent_interactions_status",
        ),
        PrimaryKeyConstraint(
            "team_id", "action_ts", "user_id", "action_value", name="pk_persistent_interactions"
        ),
        Index("ix_persistent_interactions_recovery", "status", "received_at"),
    )

    team_id: Mapped[str] = mapped_column(String, nullable=False, primary_key=True)
    action_ts: Mapped[str] = mapped_column(String, nullable=False, primary_key=True)
    user_id: Mapped[str] = mapped_column(String, nullable=False, primary_key=True)
    action_value: Mapped[str] = mapped_column(String, nullable=False, primary_key=True)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    task_id: Mapped[str | None] = mapped_column(String, nullable=True)
    action: Mapped[str | None] = mapped_column(String, nullable=True)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")


class TranscriptPost(Base):
    __tablename__ = "transcript_posts"
    __table_args__ = (
        CheckConstraint(_in_clause("status", TRANSCRIPT_STATUSES), name="ck_transcript_status"),
    )

    post_id: Mapped[str] = mapped_column(String, primary_key=True)
    task_id: Mapped[str] = mapped_column(
        ForeignKey("tasks.task_id", ondelete="RESTRICT"), nullable=False
    )
    turn_id: Mapped[str | None] = mapped_column(String, nullable=True)
    status: Mapped[str] = mapped_column(String, nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    slack_ts: Mapped[str | None] = mapped_column(String, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AuditEvent(Base):
    """Append-only hash-chain row. Application code inserts; it does not update."""

    __tablename__ = "audit_events"
    __table_args__ = (
        CheckConstraint(_in_clause("actor_type", ACTOR_TYPES), name="ck_audit_actor"),
        CheckConstraint(
            "decision IS NULL OR decision IN ('allow', 'deny')",
            name="ck_audit_decision",
        ),
        Index("ix_audit_task", "task_id"),
    )

    audit_id: Mapped[str] = mapped_column(String, primary_key=True)
    task_id: Mapped[str | None] = mapped_column(String, nullable=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    actor_type: Mapped[str] = mapped_column(String, nullable=False)
    actor_id: Mapped[str] = mapped_column(String, nullable=False)
    action: Mapped[str] = mapped_column(String, nullable=False)
    from_state: Mapped[str | None] = mapped_column(String, nullable=True)
    to_state: Mapped[str | None] = mapped_column(String, nullable=True)
    decision: Mapped[str | None] = mapped_column(String, nullable=True)
    reason_code: Mapped[str | None] = mapped_column(String, nullable=True)
    receipt_id: Mapped[str | None] = mapped_column(String, nullable=True)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    prev_hash: Mapped[str | None] = mapped_column(String, nullable=True)
    row_hash: Mapped[str] = mapped_column(String, nullable=False)


class FallbackNonce(Base):
    __tablename__ = "fallback_nonces"

    nonce: Mapped[str] = mapped_column(String, primary_key=True)
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class FallbackIdempotency(Base):
    """Stores the first fallback response for an idempotency key.

    Section 5.3 requires same-body replay to return the original response and
    a different body to conflict. The nonce table does not hold that response.
    """

    __tablename__ = "fallback_idempotency"

    idempotency_key: Mapped[str] = mapped_column(String, primary_key=True)
    body_hash: Mapped[str] = mapped_column(String, nullable=False)
    status_code: Mapped[int] = mapped_column(Integer, nullable=False)
    response_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SlackHubThreadLimit(Base):
    """Per-thread turn and wall-clock chain state. Naive UTC, matching the limiter."""

    __tablename__ = "slack_hub_thread_limits"
    __table_args__ = (
        CheckConstraint("turn_count >= 0", name="ck_slack_hub_thread_turn_count"),
        Index("ix_slack_hub_thread_limits_updated", "updated_at"),
    )

    workspace_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    thread_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    turn_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    chain_started_at: Mapped[datetime] = mapped_column(DateTime(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(), nullable=False)


class SlackHubRateBucket(Base):
    """Per-agent and workspace rate window counter."""

    __tablename__ = "slack_hub_rate_buckets"
    __table_args__ = (
        CheckConstraint("request_count >= 0", name="ck_slack_hub_rate_request_count"),
        Index("ix_slack_hub_rate_buckets_updated", "updated_at"),
    )

    workspace_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    agent_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    window_start: Mapped[datetime] = mapped_column(DateTime(), primary_key=True)
    request_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    updated_at: Mapped[datetime] = mapped_column(DateTime(), nullable=False)


class SlackHubAgentBudget(Base):
    """Per-agent credit budget. Mutations go through the limiter's atomic SQL."""

    __tablename__ = "slack_hub_agent_budgets"
    __table_args__ = (
        CheckConstraint("spent_credits >= 0", name="ck_slack_hub_budget_spent_nonneg"),
        CheckConstraint("max_credits >= 0", name="ck_slack_hub_budget_max_nonneg"),
        CheckConstraint("spent_credits <= max_credits", name="ck_slack_hub_budget_spent_le_max"),
    )

    workspace_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    agent_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    spent_credits: Mapped[Decimal] = mapped_column(
        Numeric(precision=20, scale=8), nullable=False, server_default="0"
    )
    max_credits: Mapped[Decimal] = mapped_column(Numeric(precision=20, scale=8), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(), nullable=False)


def make_engine(url: str, *, ack_pool: bool = False) -> AsyncEngine:
    """Create an async engine. In-memory SQLite uses one shared connection."""
    kwargs: dict[str, Any] = {}
    if url.startswith("sqlite"):
        target = make_url(url)
        if target.database in (None, "", ":memory:", "file::memory:") or (
            target.query.get("mode") == "memory"
        ):
            # StaticPool can hand the same connection to overlapping sessions.
            # A memory database needs one connection, exclusively leased until
            # the outer transaction returns it. Files can use separate connections.
            kwargs.update(poolclass=AsyncAdaptedQueuePool, pool_size=1, max_overflow=0)
        kwargs["connect_args"] = {"check_same_thread": False}
    elif url.startswith("postgresql"):
        if ack_pool:
            # Small pool for fast ack-path dedup inserts
            kwargs["pool_size"] = 5
            kwargs["max_overflow"] = 5
            kwargs["pool_timeout"] = 2.0
        else:
            # Main pool for background work
            kwargs["pool_size"] = 10
            kwargs["max_overflow"] = 10
            kwargs["pool_timeout"] = 30.0
        kwargs["pool_pre_ping"] = True
        kwargs["pool_recycle"] = 3600
    engine = create_async_engine(url, **kwargs)

    @event.listens_for(engine.sync_engine, "connect")
    def _enable_sqlite_fk(dbapi_connection: Any, _connection_record: Any) -> None:
        if engine.dialect.name == "sqlite":
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    return engine


def make_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


def money(value: Decimal | int | str | float) -> Decimal:
    return Decimal(str(value))


async def get_tenant_id(session: AsyncSession, slack_team_id: str) -> str:
    """Look up amw_tenant_id for a verified slack_team_id.

    Raises HubError('installation_not_found') when no active installation exists.
    """
    from sqlalchemy import select

    from slack_hub.hub_errors import HubError

    stmt = select(Installation.amw_tenant_id).where(
        Installation.slack_team_id == slack_team_id,
        Installation.revoked_at.is_(None),
    )
    result = await session.scalar(stmt)
    if result is None:
        raise HubError(
            "installation_not_found",
            detail="no active installation for this workspace",
            details={"slack_team_id": slack_team_id},
        )
    return result
