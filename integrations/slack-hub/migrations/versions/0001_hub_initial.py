"""Initial host hub tables.

Revision ID: 0001_hub_initial
Revises:
Create Date: 2026-12-03
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0001_hub_initial"
down_revision = None
branch_labels = None
depends_on = None

_TASK_STATES = (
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


def _in(column: str, values: tuple[str, ...]) -> str:
    inner = ", ".join(f"'{item}'" for item in values)
    return f"{column} IN ({inner})"


def upgrade() -> None:
    op.create_table(
        "installations",
        sa.Column("slack_team_id", sa.String(), primary_key=True),
        sa.Column("amw_tenant_id", sa.String(), nullable=False),
        sa.Column("installed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
    )

    op.create_table(
        "api_tokens",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("token_sha256", sa.String(), nullable=False, unique=True),
        sa.Column("amw_tenant_id", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
    )

    op.create_table(
        "tasks",
        sa.Column("task_id", sa.String(), primary_key=True),
        sa.Column("slack_team_id", sa.String(), nullable=False),
        sa.Column("amw_tenant_id", sa.String(), nullable=False),
        sa.Column("org_id", sa.String(), nullable=False),
        sa.Column("channel_id", sa.String(), nullable=False),
        sa.Column("thread_ts", sa.String(), nullable=True),
        sa.Column("requester_user_id", sa.String(), nullable=False),
        sa.Column("assigned_bot_id", sa.String(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("input_text", sa.Text(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("requires_approval", sa.Boolean(), nullable=False),
        sa.Column("approved_by_user_id", sa.String(), nullable=True),
        sa.Column("budget_credits", sa.Numeric(18, 6), nullable=False),
        sa.Column("spent_credits", sa.Numeric(18, 6), nullable=False),
        sa.Column("max_turns", sa.Integer(), nullable=False),
        sa.Column("turn_count", sa.Integer(), nullable=False),
        sa.Column("deadline_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("permit_id", sa.String(), nullable=True),
        sa.Column("last_receipt_id", sa.String(), nullable=True),
        sa.Column("idempotency_key", sa.String(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(_in("state", _TASK_STATES), name="ck_tasks_state"),
        sa.UniqueConstraint("idempotency_key", name="uq_tasks_idempotency_key"),
    )
    op.create_index("ix_tasks_state", "tasks", ["state"])
    op.create_index("ix_tasks_org_created", "tasks", ["org_id", "created_at"])
    op.create_index("ix_tasks_tenancy", "tasks", ["slack_team_id", "amw_tenant_id"])
    op.create_index(
        "uq_tasks_channel_thread",
        "tasks",
        ["channel_id", "thread_ts"],
        unique=True,
        sqlite_where=sa.text("thread_ts IS NOT NULL"),
        postgresql_where=sa.text("thread_ts IS NOT NULL"),
    )
    op.create_table(
        "turns",
        sa.Column("turn_id", sa.String(), primary_key=True),
        sa.Column(
            "task_id",
            sa.String(),
            sa.ForeignKey("tasks.task_id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("role", sa.String(), nullable=False),
        sa.Column("actor_id", sa.String(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("dispatch_id", sa.String(), nullable=True),
        sa.Column("provider", sa.String(), nullable=True),
        sa.Column("credits_charged", sa.Numeric(18, 6), nullable=False),
        sa.Column("receipt_id", sa.String(), nullable=True),
        sa.Column("slack_ts", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "role IN ('requester', 'coordinator', 'worker', 'system')", name="ck_turns_role"
        ),
        sa.UniqueConstraint("task_id", "seq", name="uq_turns_task_seq"),
    )
    op.create_table(
        "dispatches",
        sa.Column("dispatch_id", sa.String(), primary_key=True),
        sa.Column(
            "task_id",
            sa.String(),
            sa.ForeignKey("tasks.task_id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("origin", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("lease_owner", sa.String(), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempts_made", sa.Integer(), nullable=False),
        sa.Column("last_error_code", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("origin IN ('coordinator')", name="ck_dispatches_origin"),
        sa.CheckConstraint(
            "status IN ('queued', 'leased', 'succeeded', 'failed', 'denied', 'dead')",
            name="ck_dispatches_status",
        ),
        sa.UniqueConstraint("task_id", "attempt", name="uq_dispatches_task_attempt"),
    )
    op.create_index("ix_dispatches_status_available", "dispatches", ["status", "available_at"])
    op.create_table(
        "approvals",
        sa.Column("approval_id", sa.String(), primary_key=True),
        sa.Column(
            "task_id",
            sa.String(),
            sa.ForeignKey("tasks.task_id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("requested_reason", sa.Text(), nullable=True),
        sa.Column("approver_user_id", sa.String(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('pending', 'granted', 'denied', 'expired')",
            name="ck_approvals_status",
        ),
    )
    op.create_index(
        "uq_approvals_one_pending",
        "approvals",
        ["task_id"],
        unique=True,
        sqlite_where=sa.text("status = 'pending'"),
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.create_table(
        "inbound_events",
        sa.Column("team_id", sa.String(), nullable=False),
        sa.Column("event_id", sa.String(), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("outcome", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("team_id", "event_id", name="pk_inbound_events"),
    )
    op.create_table(
        "transcript_posts",
        sa.Column("post_id", sa.String(), primary_key=True),
        sa.Column(
            "task_id",
            sa.String(),
            sa.ForeignKey("tasks.task_id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("turn_id", sa.String(), nullable=True),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("slack_ts", sa.String(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('pending', 'posted', 'failed')", name="ck_transcript_status"
        ),
    )
    op.create_table(
        "audit_events",
        sa.Column("audit_id", sa.String(), primary_key=True),
        sa.Column("task_id", sa.String(), nullable=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor_type", sa.String(), nullable=False),
        sa.Column("actor_id", sa.String(), nullable=False),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("from_state", sa.String(), nullable=True),
        sa.Column("to_state", sa.String(), nullable=True),
        sa.Column("decision", sa.String(), nullable=True),
        sa.Column("reason_code", sa.String(), nullable=True),
        sa.Column("receipt_id", sa.String(), nullable=True),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.Column("prev_hash", sa.String(), nullable=True),
        sa.Column("row_hash", sa.String(), nullable=False),
        sa.CheckConstraint(
            "actor_type IN ('slack_user', 'bot', 'coordinator', 'partner_gateway', 'system')",
            name="ck_audit_actor",
        ),
        sa.CheckConstraint(
            "decision IS NULL OR decision IN ('allow', 'deny')",
            name="ck_audit_decision",
        ),
    )
    op.create_index("ix_audit_task", "audit_events", ["task_id"])
    op.create_table(
        "fallback_nonces",
        sa.Column("nonce", sa.String(), primary_key=True),
        sa.Column("seen_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "fallback_idempotency",
        sa.Column("idempotency_key", sa.String(), primary_key=True),
        sa.Column("body_hash", sa.String(), nullable=False),
        sa.Column("status_code", sa.Integer(), nullable=False),
        sa.Column("response_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("fallback_idempotency")
    op.drop_table("fallback_nonces")
    op.drop_index("ix_audit_task", table_name="audit_events")
    op.drop_table("audit_events")
    op.drop_table("transcript_posts")
    op.drop_table("inbound_events")
    op.drop_index("uq_approvals_one_pending", table_name="approvals")
    op.drop_table("approvals")
    op.drop_index("ix_dispatches_status_available", table_name="dispatches")
    op.drop_table("dispatches")
    op.drop_table("turns")
    op.drop_index("uq_tasks_channel_thread", table_name="tasks")
    op.drop_index("ix_tasks_org_created", table_name="tasks")
    op.drop_index("ix_tasks_state", table_name="tasks")
    op.drop_table("tasks")
    op.drop_table("api_tokens")
    op.drop_table("installations")
