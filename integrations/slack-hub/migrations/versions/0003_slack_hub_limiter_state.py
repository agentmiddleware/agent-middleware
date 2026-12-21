"""Slack hub limiter state on the hub database.

Revision ID: 0003_slack_hub_limiter_state
Revises: 0002_durable_persistence
Create Date: 2026-12-04

The hub uses its own DATABASE_URL. These tables match the limiter SQL in
slack_hub.limiter and are independent of the gateway schema.
Timestamps are naive UTC because the limiter strips tzinfo before write.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003_slack_hub_limiter_state"
down_revision = "0002_durable_persistence"
branch_labels = None
depends_on = None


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
        sa.CheckConstraint("request_count >= 0", name="ck_slack_hub_rate_request_count"),
    )
    op.create_index(
        "ix_slack_hub_rate_buckets_updated",
        "slack_hub_rate_buckets",
        ["updated_at"],
    )
    op.create_table(
        "slack_hub_agent_budgets",
        sa.Column("workspace_id", sa.String(length=64), nullable=False),
        sa.Column("agent_id", sa.String(length=128), nullable=False),
        sa.Column(
            "spent_credits",
            sa.Numeric(precision=20, scale=8),
            nullable=False,
            server_default="0",
        ),
        sa.Column("max_credits", sa.Numeric(precision=20, scale=8), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("workspace_id", "agent_id"),
        sa.CheckConstraint("spent_credits >= 0", name="ck_slack_hub_budget_spent_nonneg"),
        sa.CheckConstraint("max_credits >= 0", name="ck_slack_hub_budget_max_nonneg"),
        sa.CheckConstraint(
            "spent_credits <= max_credits",
            name="ck_slack_hub_budget_spent_le_max",
        ),
    )


def downgrade() -> None:
    op.drop_table("slack_hub_agent_budgets")
    op.drop_index("ix_slack_hub_rate_buckets_updated", table_name="slack_hub_rate_buckets")
    op.drop_table("slack_hub_rate_buckets")
    op.drop_index("ix_slack_hub_thread_limits_updated", table_name="slack_hub_thread_limits")
    op.drop_table("slack_hub_thread_limits")
