"""Give every pre-seq audit chain a head row.

Migration 017 stamped every audit event that existed at the time with
``seq = 0``. Those chains never received a head row, because the writer only
creates one on the first append after 017, and the verifier accepted a chain
of ``seq = 0`` rows with no head as legitimate. That left one deletion
undetected: removing every later event together with the head row left what
looked like a complete legacy chain.

This migration writes the missing head, ``last_seq = 0`` and the chain hash of
the last legacy event, for each wallet chain that has events, no head and no
event with ``seq > 0``. The writer then continues from that head exactly as it
continued from the terminal legacy event before, and a head-less chain with
events is reported as ``audit_chain_head_missing``.

A chain that already has a head, or that has a ``seq > 0`` event and no head
(a deleted head), is left as it is so that verification still reports it.

Revision ID: 058_seal_legacy_audit_chains
Revises: 057_receipt_permit_seq_unique
"""

from datetime import datetime, timezone
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "058_seal_legacy_audit_chains"
down_revision: Union[str, None] = "057_receipt_permit_seq_unique"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        # Keep a writer on the previous release from creating a head between
        # the read below and the insert. Matches the 057 lock posture.
        op.execute(sa.text("LOCK TABLE audit_chain_heads IN SHARE ROW EXCLUSIVE MODE"))

    heads = {
        row[0]
        for row in bind.execute(sa.text("SELECT wallet_key FROM audit_chain_heads"))
    }
    # A blank wallet id and NULL are one chain, keyed "" in the head table.
    modern = {
        row[0]
        for row in bind.execute(
            sa.text(
                "SELECT DISTINCT COALESCE(wallet_id, '') "
                "FROM control_plane_audit_events WHERE seq <> 0"
            )
        )
    }
    # Chain order is (seq, created_at, event_id); every candidate has seq 0,
    # so the last row per chain in this order is its terminal legacy event.
    terminal: dict[str, str | None] = {}
    for key, chain_hash in bind.execute(
        sa.text(
            "SELECT COALESCE(wallet_id, ''), chain_hash "
            "FROM control_plane_audit_events WHERE seq = 0 "
            "ORDER BY created_at, event_id"
        )
    ):
        terminal[key] = chain_hash

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    insert = sa.text(
        "INSERT INTO audit_chain_heads "
        "(wallet_key, last_chain_hash, last_seq, updated_at) "
        "VALUES (:wallet_key, :last_chain_hash, 0, :updated_at)"
    )
    for key, chain_hash in terminal.items():
        if key in heads or key in modern:
            continue
        bind.execute(
            insert,
            {"wallet_key": key, "last_chain_hash": chain_hash, "updated_at": now},
        )


def downgrade() -> None:
    # The sealed heads are indistinguishable from heads the writer created, and
    # the previous release reads them correctly. Nothing to undo.
    pass
