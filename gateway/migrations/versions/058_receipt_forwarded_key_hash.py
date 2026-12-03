"""Add receipts.forwarded_idempotency_key_hash.

Revision ID: 058_receipt_forwarded_key_hash
Revises: 057_receipt_permit_seq_unique

Adds nullable ``receipts.forwarded_idempotency_key_hash``. Existing receipts
stay NULL, and their signatures do not cover this field, so they keep
verifying. Column is added only when missing. No backfill.
"""

import sqlalchemy as sa
from alembic import op

revision: str = "058_receipt_forwarded_key_hash"
down_revision: str = "057_receipt_permit_seq_unique"
branch_labels = None
depends_on = None

COLUMN = "forwarded_idempotency_key_hash"


def upgrade() -> None:
    existing = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("receipts")}
    if COLUMN in existing:
        return
    with op.batch_alter_table("receipts") as batch_op:
        batch_op.add_column(sa.Column(COLUMN, sa.String(length=64), nullable=True))


def downgrade() -> None:
    signed = (
        op.get_bind()
        .execute(sa.text(f"SELECT COUNT(*) FROM receipts WHERE {COLUMN} IS NOT NULL"))
        .scalar_one()
    )
    if signed:
        raise RuntimeError(
            f"058 downgrade refused: {signed} receipt(s) carry signed "
            "forwarded_idempotency_key_hash values that 057 cannot store"
        )
    existing = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("receipts")}
    if COLUMN not in existing:
        return
    with op.batch_alter_table("receipts") as batch_op:
        batch_op.drop_column(COLUMN)
