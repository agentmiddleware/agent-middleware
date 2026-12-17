"""Caller-supplied intent_id for cross-key at-most-once binding.

Revision ID: 064_caller_intent_id
Revises: 062_intents

Adds nullable intent_id on mcp_dispatch_attempts with a partial unique index
on (wallet_id, permit_id, intent_id) WHERE intent_id IS NOT NULL. Absent
intent_id leaves today's behavior unchanged. This is distinct from the
schema-062 signed intent pilot (intent_bindings / intent_ref).

Revision id is 064 so it does not collide with 063_tool_capability_snapshot
(PR #565). After that migration lands on main, retarget down_revision to
063_tool_capability_snapshot before merge if alembic reports two heads.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "064_caller_intent_id"
down_revision: Union[str, None] = "062_intents"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_INDEX_NAME = "uq_dispatch_wallet_permit_intent_id"
_TABLE = "mcp_dispatch_attempts"


def upgrade() -> None:
    op.add_column(
        _TABLE,
        sa.Column("intent_id", sa.String(length=128), nullable=True),
    )

    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute(
            sa.text(f"LOCK TABLE {_TABLE} IN SHARE ROW EXCLUSIVE MODE")
        )

    ambiguous_groups = bind.scalar(
        sa.text(
            f"""
            SELECT COUNT(*)
            FROM (
                SELECT wallet_id, permit_id, intent_id
                FROM {_TABLE}
                WHERE intent_id IS NOT NULL
                GROUP BY wallet_id, permit_id, intent_id
                HAVING COUNT(*) > 1
            ) AS duplicate_intent_bindings
            """
        )
    )
    if int(ambiguous_groups or 0):
        raise RuntimeError(
            "cannot install caller intent_id uniqueness: "
            f"{int(ambiguous_groups)} duplicate "
            "(wallet_id, permit_id, intent_id) group(s); "
            "adjudicate before re-running"
        )

    if bind.dialect.name == "postgresql":
        existing = bind.execute(
            sa.text(
                "SELECT 1 FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE c.relkind = 'i' AND c.relname = :name "
                "AND n.nspname = current_schema()"
            ),
            {"name": _INDEX_NAME},
        ).fetchone()
        if existing is None:
            op.execute(
                sa.text(
                    f"CREATE UNIQUE INDEX {_INDEX_NAME} "
                    f"ON {_TABLE} (wallet_id, permit_id, intent_id) "
                    "WHERE intent_id IS NOT NULL"
                )
            )
    else:
        op.execute(
            sa.text(
                f"CREATE UNIQUE INDEX IF NOT EXISTS {_INDEX_NAME} "
                f"ON {_TABLE} (wallet_id, permit_id, intent_id) "
                "WHERE intent_id IS NOT NULL"
            )
        )


def downgrade() -> None:
    op.drop_index(_INDEX_NAME, table_name=_TABLE)
    op.drop_column(_TABLE, "intent_id")
