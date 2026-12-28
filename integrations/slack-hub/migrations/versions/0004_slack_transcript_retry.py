"""Remember Slack's retry deadline while the task keeps transcript ownership."""

import sqlalchemy as sa
from alembic import op

revision = "0004_slack_transcript_retry"
down_revision = "0003_slack_hub_limiter_state"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "transcript_posts", sa.Column("retry_at", sa.DateTime(timezone=True), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("transcript_posts", "retry_at")
