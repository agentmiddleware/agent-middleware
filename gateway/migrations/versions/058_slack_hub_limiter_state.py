"""Slack hub coordinator limiter state tables.

Revision ID: 058_slack_hub_limiter_state
Revises: 057_receipt_permit_seq_unique

Stores per-thread turn/wall counters, per-agent/workspace rate buckets, and
per-agent credit budgets. All mutations go through atomic SQL in the
integrations/slack-hub limiter so concurrent dispatches cannot overspend.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "058_slack_hub_limiter_state"
down_revision: Union[str, None] = "057_receipt_permit_seq_unique"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "slack_hub_thread_limits",
        sa.Column("workspace_id", sa.String(length=64), nullable=False),
        sa.Column("thread_id", sa.String(length=128), nullable=False),
        sa.Column("turn_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("chain_started_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("workspace_id", "thread_id"),
        sa.CheckConstraint("turn_count >= 0", name="ck_slack_hub_thread_turn_count"),
    )
    op.create_index(
        "ix_slack_hub_thread_limits_updated",
        "slack_hub_thread_limits",
        ["updated_at"],
    )

    op.create_table(
        "slack_hub_rate_buckets",
        sa.Column("workspace_id", sa.String(length=64), nullable=False),
        sa.Column("agent_id", sa.String(length=128), nullable=False),
        sa.Column("window_start", sa.DateTime(), nullable=False),
        sa.Column("request_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("workspace_id", "agent_id", "window_start"),
        sa.CheckConstraint(
            "request_count >= 0", name="ck_slack_hub_rate_request_count"
        ),
    )
    op.create_index(
        "ix_slack_hub_rate_buckets_updated",
        "slack_hub_rate_buckets",
        ["updated_at"],
    )

    op.create_table(
        "slack_hub_agent_budgets",
        sa.Column("agent_id", sa.String(length=128), nullable=False),
        sa.Column(
            "spent_credits",
            sa.Numeric(precision=20, scale=8),
            nullable=False,
            server_default="0",
        ),
        sa.Column(
            "max_credits",
            sa.Numeric(precision=20, scale=8),
            nullable=False,
        ),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("agent_id"),
        sa.CheckConstraint(
            "spent_credits >= 0", name="ck_slack_hub_budget_spent_nonneg"
        ),
        sa.CheckConstraint("max_credits >= 0", name="ck_slack_hub_budget_max_nonneg"),
        sa.CheckConstraint(
            "spent_credits <= max_credits",
            name="ck_slack_hub_budget_spent_le_max",
        ),
    )


def downgrade() -> None:
    op.drop_table("slack_hub_agent_budgets")
    op.drop_index(
        "ix_slack_hub_rate_buckets_updated", table_name="slack_hub_rate_buckets"
    )
    op.drop_table("slack_hub_rate_buckets")
    op.drop_index(
        "ix_slack_hub_thread_limits_updated", table_name="slack_hub_thread_limits"
    )
    op.drop_table("slack_hub_thread_limits")
