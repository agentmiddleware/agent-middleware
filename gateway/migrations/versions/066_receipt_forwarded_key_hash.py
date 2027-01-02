"""Add forwarded-key provenance for receipts and dispatch attempts.

Revision ID: 066_receipt_forwarded_key_hash
Revises: 065_receipt_langfuse_trace_id

Adds nullable ``receipts.forwarded_idempotency_key_hash``,
``mcp_dispatch_attempts.forwarded_idempotency_key``, and
``mcp_dispatch_attempts.upstream_send_started_at``. Existing rows stay NULL.
Receipt signatures do not cover the hash when it is absent, so receipts issued
before 066 keep verifying. The attempt key column stores the exact ``fwd1-`` or
``act1-`` digest claimed for the upstream send, never the raw caller key.
``upstream_send_started_at`` is set after claim and before ``session.call_tool``
so crash recovery can tell claim-only from post-send. Columns are added only
when missing. No backfill.
"""

import sqlalchemy as sa
from alembic import op

revision: str = "066_receipt_forwarded_key_hash"
down_revision: str = "065_receipt_langfuse_trace_id"
branch_labels = None
depends_on = None

RECEIPT_COLUMN = "forwarded_idempotency_key_hash"
ATTEMPT_COLUMN = "forwarded_idempotency_key"
SEND_STARTED_COLUMN = "upstream_send_started_at"
SEND_STARTED_INDEX = f"ix_mcp_dispatch_attempts_{SEND_STARTED_COLUMN}"


def _columns(table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}


def _indexes(table: str) -> set[str]:
    return {
        name
        for index in sa.inspect(op.get_bind()).get_indexes(table)
        if (name := index["name"]) is not None
    }


def _add(table: str, column: str, length: int) -> None:
    if column in _columns(table):
        return
    with op.batch_alter_table(table) as batch_op:
        batch_op.add_column(sa.Column(column, sa.String(length=length), nullable=True))


def upgrade() -> None:
    _add("receipts", RECEIPT_COLUMN, 64)
    _add("mcp_dispatch_attempts", ATTEMPT_COLUMN, 69)
    if SEND_STARTED_COLUMN not in _columns("mcp_dispatch_attempts"):
        with op.batch_alter_table("mcp_dispatch_attempts") as batch_op:
            batch_op.add_column(
                sa.Column(SEND_STARTED_COLUMN, sa.DateTime(), nullable=True)
            )
    # SQLite can retain the column if an upgrade stops before creating the index.
    if SEND_STARTED_INDEX not in _indexes("mcp_dispatch_attempts"):
        op.create_index(
            SEND_STARTED_INDEX,
            "mcp_dispatch_attempts",
            [SEND_STARTED_COLUMN],
        )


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
        if bind.connection.driver_connection.in_transaction:
            # A later revision in the same downgrade already opened the
            # transaction. A no-op write still takes the reserved lock.
            bind.execute(
                sa.text("UPDATE alembic_version SET version_num = version_num")
            )
        else:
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
    if SEND_STARTED_COLUMN in _columns("mcp_dispatch_attempts"):
        started = bind.execute(
            sa.text(
                "SELECT COUNT(*) FROM mcp_dispatch_attempts "
                f"WHERE {SEND_STARTED_COLUMN} IS NOT NULL"
            )
        ).scalar_one()
        if started:
            reasons.append(
                f"{started} dispatch attempt(s) record upstream_send_started_at"
            )
    if reasons:
        raise RuntimeError(
            "066 downgrade refused: "
            + "; ".join(reasons)
            + " values that 065 cannot store"
        )
    if RECEIPT_COLUMN in _columns("receipts"):
        with op.batch_alter_table("receipts") as batch_op:
            batch_op.drop_column(RECEIPT_COLUMN)
    if ATTEMPT_COLUMN in _columns(
        "mcp_dispatch_attempts"
    ) or SEND_STARTED_COLUMN in _columns("mcp_dispatch_attempts"):
        with op.batch_alter_table("mcp_dispatch_attempts") as batch_op:
            if SEND_STARTED_COLUMN in _columns("mcp_dispatch_attempts"):
                if SEND_STARTED_INDEX in _indexes("mcp_dispatch_attempts"):
                    batch_op.drop_index(SEND_STARTED_INDEX)
                batch_op.drop_column(SEND_STARTED_COLUMN)
            if ATTEMPT_COLUMN in _columns("mcp_dispatch_attempts"):
                batch_op.drop_column(ATTEMPT_COLUMN)
