"""Durable send-in-flight marker for settlement fence.

Revision ID: 066_wire_send_started_at
Revises: 065_resolution_probe_count

Adds nullable ``wire_send_started_at`` on ``mcp_dispatch_attempts``. The
pre-``call_tool`` fence sets this under a row lock after confirming
send authority so ``confirmed_not_delivered`` settlement cannot refund
while a worker is about to deliver. Cleared when the attempt reaches a
terminal state (including ``delivery_uncertain``).
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "066_wire_send_started_at"
down_revision: Union[str, None] = "065_resolution_probe_count"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = "mcp_dispatch_attempts"
_COLUMN = "wire_send_started_at"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    columns = {c["name"] for c in inspector.get_columns(_TABLE)}
    if _COLUMN in columns:
        return
    with op.batch_alter_table(_TABLE) as batch_op:
        batch_op.add_column(
            sa.Column(
                _COLUMN,
                sa.DateTime(),
                nullable=True,
            )
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    columns = {c["name"] for c in inspector.get_columns(_TABLE)}
    if _COLUMN not in columns:
        return
    with op.batch_alter_table(_TABLE) as batch_op:
        batch_op.drop_column(_COLUMN)
