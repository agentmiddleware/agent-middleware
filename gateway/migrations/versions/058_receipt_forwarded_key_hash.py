"""Add forwarded-key provenance for receipts and dispatch attempts.

Revision ID: 058_receipt_forwarded_key_hash
Revises: 057_receipt_permit_seq_unique

Adds nullable ``receipts.forwarded_idempotency_key_hash`` and
``mcp_dispatch_attempts.forwarded_idempotency_key``. Existing rows stay NULL.
Receipt signatures do not cover the hash when it is absent, so receipts issued
before 058 keep verifying. The attempt column stores the exact ``fwd1-`` or
``act1-`` digest claimed for the upstream send, never the raw caller key.
Columns are added only when missing. No backfill.
"""

import sqlalchemy as sa
from alembic import op

revision: str = "058_receipt_forwarded_key_hash"
down_revision: str = "057_receipt_permit_seq_unique"
branch_labels = None
depends_on = None

RECEIPT_COLUMN = "forwarded_idempotency_key_hash"
ATTEMPT_COLUMN = "forwarded_idempotency_key"


def _columns(table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}


def _add(table: str, column: str, length: int) -> None:
    if column in _columns(table):
        return
    with op.batch_alter_table(table) as batch_op:
        batch_op.add_column(sa.Column(column, sa.String(length=length), nullable=True))


def upgrade() -> None:
    _add("receipts", RECEIPT_COLUMN, 64)
    _add("mcp_dispatch_attempts", ATTEMPT_COLUMN, 69)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        # INSERT/UPDATE/DELETE take ROW EXCLUSIVE. Lock both tables before the
        # populated-column scan so a writer cannot commit provenance between
        # the count and the drop. SHARE ROW EXCLUSIVE is the same class 027
        # and 057 use; it is acquired first, as 042 locks before its evidence
        # scan.
        bind.execute(
            sa.text(
                "LOCK TABLE receipts, mcp_dispatch_attempts IN SHARE ROW EXCLUSIVE MODE"
            )
        )
    elif bind.dialect.name == "sqlite":
        # A deferred transaction holds only a shared lock during the counts, so
        # another connection can BEGIN IMMEDIATE and commit provenance before
        # the drops. Take the reserved lock first, matching 042.
        bind.execute(sa.text("BEGIN IMMEDIATE"))
    reasons: list[str] = []
    if RECEIPT_COLUMN in _columns("receipts"):
        signed = bind.execute(
            sa.text(f"SELECT COUNT(*) FROM receipts WHERE {RECEIPT_COLUMN} IS NOT NULL")
        ).scalar_one()
        if signed:
            reasons.append(
                f"{signed} receipt(s) carry signed forwarded_idempotency_key_hash"
            )
    if ATTEMPT_COLUMN in _columns("mcp_dispatch_attempts"):
        stored = bind.execute(
            sa.text(
                "SELECT COUNT(*) FROM mcp_dispatch_attempts "
                f"WHERE {ATTEMPT_COLUMN} IS NOT NULL"
            )
        ).scalar_one()
        if stored:
            reasons.append(
                f"{stored} dispatch attempt(s) store forwarded_idempotency_key"
            )
    if reasons:
        raise RuntimeError(
            "058 downgrade refused: "
            + "; ".join(reasons)
            + " values that 057 cannot store"
        )
    if RECEIPT_COLUMN in _columns("receipts"):
        with op.batch_alter_table("receipts") as batch_op:
            batch_op.drop_column(RECEIPT_COLUMN)
    if ATTEMPT_COLUMN in _columns("mcp_dispatch_attempts"):
        with op.batch_alter_table("mcp_dispatch_attempts") as batch_op:
            batch_op.drop_column(ATTEMPT_COLUMN)
