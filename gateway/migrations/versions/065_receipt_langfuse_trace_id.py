"""Store the Langfuse trace id on receipts as a reverse link.

Revision ID: 065_receipt_langfuse_trace_id
Revises: 064_caller_intent_id

Adds nullable langfuse_trace_id on receipts. The gateway's Langfuse
tracing (app.core.langfuse_tracing) mints one trace per governed invoke
and publishes the id through a context variable; the receipt service
now stores that id on the row so a receipt can be located from its
trace and a trace from its receipt. The column is deliberately outside
the signed receipt payload, so existing receipt signatures keep
verifying byte-for-byte. NULL on receipts written while tracing was
unconfigured and on all pre-065 receipts.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "065_receipt_langfuse_trace_id"
down_revision: Union[str, None] = "064_caller_intent_id"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = "receipts"
_COLUMN = "langfuse_trace_id"


def upgrade() -> None:
    op.add_column(
        _TABLE,
        sa.Column(_COLUMN, sa.String(length=64), nullable=True),
    )


def downgrade() -> None:
    op.drop_column(_TABLE, _COLUMN)
