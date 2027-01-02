"""Add a durable handoff for gateway permit issuance.

Revision ID: 0005_slack_permit_intents
Revises: 0004_slack_transcript_retry

No existing task is modified or implicitly authorized by this migration.
Stop old writers before upgrade; downgrade requires a quiescent hub and an
empty intent table. Dropping durable issuance history could enable replay.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import context, op
from alembic.util import CommandError

revision = "0005_slack_permit_intents"
down_revision = "0004_slack_transcript_retry"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "permit_intents",
        sa.Column("task_id", sa.String(), nullable=False),
        sa.Column("idempotency_key", sa.String(), nullable=False),
        sa.Column("request_json", sa.JSON(none_as_null=True), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("task_version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("claim_token", sa.String(), nullable=True),
        sa.Column("claim_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("permit_id", sa.String(), nullable=True),
        sa.Column("last_error_code", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("task_id"),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.task_id"], ondelete="RESTRICT"),
        sa.UniqueConstraint("idempotency_key", name="uq_permit_intents_idempotency"),
        sa.CheckConstraint(
            "status IN ('pending', 'issuing', 'issued', 'held', 'cancelled', 'quarantined')",
            name="ck_permit_intents_status",
        ),
        sa.CheckConstraint("length(request_hash) = 64", name="ck_permit_intents_request_hash"),
        sa.CheckConstraint("length(trim(idempotency_key)) > 0", name="ck_permit_intents_key"),
        sa.CheckConstraint("task_version >= 0", name="ck_permit_intents_task_version"),
        sa.CheckConstraint("attempts >= 0", name="ck_permit_intents_attempts"),
        sa.CheckConstraint(
            "status <> 'issuing' OR "
            "(claim_token IS NOT NULL AND length(trim(claim_token)) > 0 "
            "AND claim_expires_at IS NOT NULL)",
            name="ck_permit_intents_claim",
        ),
        sa.CheckConstraint(
            "status <> 'issued' OR (permit_id IS NOT NULL AND length(trim(permit_id)) > 0)",
            name="ck_permit_intents_result",
        ),
    )
    op.create_index("ix_permit_intents_pending", "permit_intents", ["status", "created_at"])
    op.create_index("ix_permit_intents_expiry", "permit_intents", ["status", "claim_expires_at"])


def downgrade() -> None:
    if context.is_offline_mode():
        raise CommandError("Permit intent downgrade requires checking a live, quiescent hub")
    connection = op.get_bind()
    if connection.dialect.name == "postgresql":
        connection.execute(sa.text("LOCK TABLE permit_intents IN ACCESS EXCLUSIVE MODE"))
    if connection.execute(sa.text("SELECT 1 FROM permit_intents LIMIT 1")).first() is not None:
        raise CommandError(
            "Cannot downgrade a hub with permit issuance history. "
            "Preserve the database and reconcile outstanding permits."
        )
    op.drop_index("ix_permit_intents_expiry", table_name="permit_intents")
    op.drop_index("ix_permit_intents_pending", table_name="permit_intents")
    op.drop_table("permit_intents")
