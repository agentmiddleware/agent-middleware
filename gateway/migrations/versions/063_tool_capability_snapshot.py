"""Snapshot upstream tool capability onto attempts and receipts.

Revision ID: 063_tool_capability_snapshot
Revises: 062_intents

Adds nullable contract columns on ``mcp_dispatch_attempts`` (declared at
prepare) and additive optional receipt fields signed only when known.
Existing rows stay NULL so older receipts keep verifying. Columns are
added only when missing. See Linear SEL-863.
"""

import sqlalchemy as sa
from alembic import op

revision: str = "063_tool_capability_snapshot"
down_revision: str = "062_intents"
branch_labels = None
depends_on = None

_ATTEMPT_COLUMNS = (
    ("honors_idempotency_key", sa.Boolean()),
    ("status_endpoint", sa.String(length=512)),
)
_RECEIPT_COLUMNS = (
    ("upstream_honors_idempotency_key", sa.Boolean()),
    ("upstream_status_check_supported", sa.Boolean()),
)


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    attempt_existing = {
        c["name"] for c in inspector.get_columns("mcp_dispatch_attempts")
    }
    receipt_existing = {c["name"] for c in inspector.get_columns("receipts")}
    missing_attempts = [
        (name, column)
        for name, column in _ATTEMPT_COLUMNS
        if name not in attempt_existing
    ]
    missing_receipts = [
        (name, column)
        for name, column in _RECEIPT_COLUMNS
        if name not in receipt_existing
    ]
    if missing_attempts:
        with op.batch_alter_table("mcp_dispatch_attempts") as batch_op:
            for name, column in missing_attempts:
                batch_op.add_column(sa.Column(name, column, nullable=True))
    if missing_receipts:
        with op.batch_alter_table("receipts") as batch_op:
            for name, column in missing_receipts:
                batch_op.add_column(sa.Column(name, column, nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    signed = bind.execute(
        sa.text(
            "SELECT COUNT(*) FROM receipts WHERE "
            "upstream_honors_idempotency_key IS NOT NULL OR "
            "upstream_status_check_supported IS NOT NULL"
        )
    ).scalar_one()
    if signed:
        raise RuntimeError(
            f"063 downgrade refused: {signed} receipt(s) carry signed "
            "upstream capability fields that 062 cannot store"
        )
    attempt_existing = {
        c["name"] for c in sa.inspect(bind).get_columns("mcp_dispatch_attempts")
    }
    receipt_existing = {c["name"] for c in sa.inspect(bind).get_columns("receipts")}
    with op.batch_alter_table("mcp_dispatch_attempts") as batch_op:
        for name, _ in _ATTEMPT_COLUMNS:
            if name in attempt_existing:
                batch_op.drop_column(name)
    with op.batch_alter_table("receipts") as batch_op:
        for name, _ in _RECEIPT_COLUMNS:
            if name in receipt_existing:
                batch_op.drop_column(name)
