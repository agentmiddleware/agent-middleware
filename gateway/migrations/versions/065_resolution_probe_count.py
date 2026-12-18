"""Separate resolution-queue rotation from provider-outcome backoff.

Revision ID: 065_resolution_probe_count
Revises: 064_caller_intent_id

Adds ``resolution_probe_count`` on ``mcp_dispatch_attempts``. Uncertain
receipt resolution sweeps rotate on this counter so they do not advance
``reconcile_probe_count``, which the outcomes pilot uses for read-back
backoff. Additive and defaulted; existing rows keep probe count 0.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "065_resolution_probe_count"
down_revision: Union[str, None] = "064_caller_intent_id"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = "mcp_dispatch_attempts"
_COLUMN = "resolution_probe_count"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    columns = {c["name"] for c in inspector.get_columns(_TABLE)}
    if _COLUMN in columns:
        return
    with op.batch_alter_table(_TABLE) as batch_op:
        batch_op.add_column(
            sa.Column(
                _COLUMN,
                sa.Integer(),
                nullable=False,
                server_default="0",
            )
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    columns = {c["name"] for c in inspector.get_columns(_TABLE)}
    if _COLUMN not in columns:
        return
    with op.batch_alter_table(_TABLE) as batch_op:
        batch_op.drop_column(_COLUMN)
