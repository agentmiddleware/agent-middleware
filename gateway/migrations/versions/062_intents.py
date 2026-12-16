"""Fence authorized business operations across wallet and permit boundaries."""

from alembic import op
import sqlalchemy as sa

revision = "062_intents"
down_revision = "061_transparency"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "intent_bindings",
        sa.Column("intent_hash", sa.String(64), primary_key=True),
        sa.Column(
            "attempt_id",
            sa.String(64),
            sa.ForeignKey("mcp_dispatch_attempts.attempt_id"),
            nullable=False,
            unique=True,
        ),
        sa.Column("authorization_hash", sa.String(64), nullable=False),
        sa.Column("policy_fingerprint", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("reserved_at", sa.DateTime(), nullable=False),
        sa.Column("consumed_at", sa.DateTime(), nullable=True),
    )


def downgrade() -> None:
    # Removing consumed bindings would silently allow a second authorization.
    if op.get_bind().scalar(sa.text("SELECT COUNT(*) FROM intent_bindings")):
        raise RuntimeError("Cannot drop a non-empty intent registry")
    op.drop_table("intent_bindings")
