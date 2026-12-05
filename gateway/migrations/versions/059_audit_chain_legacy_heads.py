"""Give every pre-sequence audit chain a head row.

Audit rows stored before migration 017 all carry `seq = 0`, and migration 019
created `audit_chain_heads` without rows for them. A chain of only such rows
was therefore legitimate without a head. That made one deletion invisible:
remove every seq-signed event and the head row, and what is left looks exactly
like an untouched pre-sequence chain.

This migration inserts the missing head for each chain that has events, has
no head, and stores only `seq = 0` rows: `last_seq = 0` and `last_chain_hash`
set to the chain hash of the last row in the verifier's walk order
(`created_at`, then `event_id`). With that in place the application treats a
chain that has events and no head as `audit_chain_head_missing`, whatever its
sequence numbers. See `append_chained_audit_event` and `_verify_single_chain`
in `app/services/audit_chain.py`.

Chains that hold a seq-signed row and no head are left alone. That state is
already reported as `audit_chain_head_missing` and must stay reported.

Revision ID: 059_audit_chain_legacy_heads
Revises: 057_receipt_permit_seq_unique
"""

from datetime import datetime, timezone
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "059_audit_chain_legacy_heads"
down_revision: Union[str, None] = "057_receipt_permit_seq_unique"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_events = sa.table(
    "control_plane_audit_events",
    sa.column("event_id", sa.String),
    sa.column("created_at", sa.DateTime),
    sa.column("seq", sa.Integer),
    sa.column("wallet_id", sa.String),
    sa.column("chain_hash", sa.String),
)
_heads = sa.table(
    "audit_chain_heads",
    sa.column("wallet_key", sa.String),
    sa.column("last_chain_hash", sa.String),
    sa.column("last_seq", sa.Integer),
    sa.column("updated_at", sa.DateTime),
)


def backfill_legacy_heads(bind: sa.engine.Connection) -> None:
    """Insert a head for each head-less chain made only of `seq = 0` rows.

    One statement, so the rows it reads and the heads it writes share a
    snapshot. Running it again inserts nothing: every chain it touched now has
    a head.
    """
    # NULL and "" wallet ids are one chain, stored under the head key "".
    wallet_key = sa.func.coalesce(_events.c.wallet_id, "")
    ranked = sa.select(
        wallet_key.label("wallet_key"),
        _events.c.chain_hash.label("chain_hash"),
        sa.func.row_number()
        .over(
            partition_by=wallet_key,
            order_by=(_events.c.created_at.desc(), _events.c.event_id.desc()),
        )
        .label("from_end"),
        sa.func.min(_events.c.seq).over(partition_by=wallet_key).label("min_seq"),
        sa.func.max(_events.c.seq).over(partition_by=wallet_key).label("max_seq"),
    ).subquery("ranked")
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    terminal_rows = sa.select(
        ranked.c.wallet_key,
        ranked.c.chain_hash,
        sa.literal(0, sa.Integer),
        sa.literal(now, sa.DateTime),
    ).where(
        ranked.c.from_end == 1,
        ranked.c.min_seq == 0,
        ranked.c.max_seq == 0,
        ~sa.exists().where(_heads.c.wallet_key == ranked.c.wallet_key),
    )
    bind.execute(
        sa.insert(_heads).from_select(
            ["wallet_key", "last_chain_hash", "last_seq", "updated_at"],
            terminal_rows,
        )
    )


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        # Keep appends out between reading the chains and writing their heads.
        # Matches the lock posture of 027 and 057.
        op.execute(
            sa.text(
                "LOCK TABLE control_plane_audit_events, audit_chain_heads "
                "IN SHARE ROW EXCLUSIVE MODE"
            )
        )
    backfill_legacy_heads(bind)


def downgrade() -> None:
    # Nothing to undo. The inserted heads are valid for the previous code too:
    # it appends after a `last_seq = 0` head exactly as this code does. Removing
    # them would delete the anchor that proves where each chain ends.
    pass
