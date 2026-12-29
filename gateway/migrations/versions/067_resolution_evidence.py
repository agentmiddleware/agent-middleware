"""Evidence bound to append-only receipt resolutions.

Revision ID: 067_resolution_evidence
Revises: 066_receipt_forwarded_key_hash
"""

from alembic import op
import sqlalchemy as sa

revision = "067_resolution_evidence"
down_revision = "066_receipt_forwarded_key_hash"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "receipt_resolutions", sa.Column("evidence", sa.Text(), nullable=True)
    )
    op.add_column(
        "receipt_resolutions", sa.Column("evidence_hash", sa.String(64), nullable=True)
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute(
            sa.text("LOCK TABLE receipt_resolutions IN SHARE ROW EXCLUSIVE MODE")
        )
    elif bind.dialect.name == "sqlite":
        # Hold the reserved lock across the evidence check and the drops so a
        # concurrent resolution cannot commit in between.
        if bind.connection.driver_connection.in_transaction:
            bind.exec_driver_sql("UPDATE alembic_version SET version_num = version_num")
        else:
            bind.exec_driver_sql("BEGIN IMMEDIATE")
    if bind.scalar(
        sa.text(
            "SELECT COUNT(*) FROM receipt_resolutions WHERE evidence_hash IS NOT NULL OR evidence IS NOT NULL"
        )
    ):
        raise RuntimeError(
            "cannot drop signed resolution evidence; restore a pre-v0.2 backup instead"
        )
    op.drop_column("receipt_resolutions", "evidence_hash")
    op.drop_column("receipt_resolutions", "evidence")
