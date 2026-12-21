"""Store signed observation revisions separately from the authorization receipt.

Revision ID: 060_outcomes
Revises: 059_business_operations
"""

import sqlalchemy as sa
from alembic import op

revision = "060_outcomes"
down_revision = "059_business_operations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("receipt_outcomes"):
        return
    op.create_table(
        "receipt_outcomes",
        sa.Column("outcome_id", sa.String(64), primary_key=True),
        sa.Column(
            "receipt_id",
            sa.String(64),
            sa.ForeignKey("receipts.receipt_id"),
            nullable=False,
        ),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("evidence_digest", sa.String(64), nullable=False),
        sa.Column("signing_input", sa.Text(), nullable=False),
        sa.Column("signature", sa.String(86), nullable=False),
        sa.UniqueConstraint("receipt_id", "sequence", name="uq_outcome_revision"),
        sa.UniqueConstraint(
            "receipt_id", "evidence_digest", name="uq_outcome_evidence"
        ),
        sa.CheckConstraint("sequence >= 1", name="ck_outcome_sequence"),
    )


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT 1 FROM receipt_outcomes LIMIT 1")):
        raise RuntimeError("060 downgrade refused while signed outcomes exist")
    op.drop_table("receipt_outcomes")
