"""Read-only projections shared by pilot status and dispatch alerts."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVarTuple

from sqlalchemy import (
    JSON,
    Result,
    Select,
    String,
    and_,
    case,
    cast,
    exists,
    func,
    null,
    select,
    type_coerce,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.selectable import ScalarSelect
from sqlmodel import col

from app.db.models import (
    McpDispatchAttemptModel as Attempt,
    ReceiptModel as Receipt,
    ReceiptResolutionModel as Resolution,
    SigningKeyModel,
)
from app.db.outcome_models import ReceiptOutcomeModel as Revision

_Fields = TypeVarTuple("_Fields")
_CONFIRMED = ("confirmed_success", "confirmed_effect_mismatch")


def _latest_confirmation(data: ColumnElement[Any]) -> ScalarSelect[str]:
    """Project a corroborated label, never falling back to an older revision.

    Health checks are aggregate reads. Keep full signature verification on
    authenticated outcome reads and writes. Here a missing key, broken binding
    or incomplete record must not silence a delivery warning.
    """
    # Select the newest revision before checking its contents. In particular,
    # parse a single JSONB document per receipt on PostgreSQL.
    latest = (
        select(
            col(Revision.outcome_id),
            col(Revision.receipt_id),
            col(Revision.sequence),
            col(Revision.evidence_digest),
            col(Revision.signature),
            data.label("document"),
        )
        .where(col(Revision.receipt_id) == col(Receipt.receipt_id))
        .correlate(Receipt)
        .order_by(col(Revision.sequence).desc())
        .limit(1)
        .subquery()
    )
    row = latest.c
    doc = row.document
    outcome = doc["outcome"].as_string()
    trust = doc["observation_trust"].as_string()
    eligible = and_(
        doc["outcome_id"].as_string() == row.outcome_id,
        doc["receipt_id"].as_string() == row.receipt_id,
        doc["sequence"].as_string() == cast(row.sequence, String),
        doc["evidence_digest"].as_string() == row.evidence_digest,
        trust.in_(("provider_signed", "provider_readback")),
        outcome.in_(_CONFIRMED),
        func.length(row.signature) == 86,
        col(SigningKeyModel.status).in_(("active", "retired")),
    )
    return (
        select(outcome)
        .select_from(latest)
        .join(SigningKeyModel, col(SigningKeyModel.key_id) == doc["kid"].as_string())
        .where(eligible)
        .scalar_subquery()
    )


async def outcome_counts(
    session: AsyncSession,
    query: Callable[[ColumnElement[str]], Select[*_Fields]],
) -> Result[*_Fields]:
    """Keep a malformed TEXT revision from breaking an entire metrics query."""
    raw = col(Revision.signing_input)
    document: ColumnElement[Any]
    dialect = (await session.connection()).dialect
    if dialect.name != "postgresql":
        document = type_coerce(case((func.json_valid(raw), raw)), JSON)
    elif (dialect.server_version_info or ()) >= (16,):
        document = cast(case((func.pg_input_is_valid(raw, "jsonb"), raw)), JSONB)
    else:
        # Older Postgres has no safe JSON cast. Isolate the aggregate so a
        # data error cannot poison the caller's transaction. Conservatively
        # keep every uncertain dispatch open if the projection is unreadable.
        try:
            async with session.begin_nested():
                return await session.execute(
                    query(_latest_confirmation(cast(raw, JSONB)))
                )
        except DBAPIError as exc:
            if not str(getattr(exc.orig, "sqlstate", "")).startswith("22"):
                raise
            return await session.execute(query(cast(null(), String)))
    return await session.execute(query(_latest_confirmation(document)))


def dispatch_state_counts(latest: ColumnElement[str]) -> Select[str, int, int]:
    """Count original uncertain dispatches unless a resolution confirmed them.

    Historical ``state_counts`` still include ``delivery_uncertain`` rows after
    a signed settlement or pilot confirmation. The unresolved filter clears
    both the outcomes pilot path and operator/status-lookup
    ``receipt_resolutions`` so resolved non-pilot calls stop triggering
    ``mcp_dispatch_operator_alert``. Incomplete settlements (refund or release
    still pending) are counted separately in dispatch metrics backlog.
    """
    # A trusted statement can coexist with an outstanding provider read. A
    # confirmed mismatch requires separate attention in pilot status. Missing
    # receipts, non-pilot attempts and operator reviews must still alert.
    known = exists(
        select(col(Receipt.receipt_id)).where(
            col(Receipt.dispatch_attempt_id) == col(Attempt.attempt_id),
            latest.is_not(None),
        )
    )
    settlement_resolved = exists(
        select(col(Resolution.resolution_id))
        .select_from(Receipt)
        .join(
            Resolution,
            col(Resolution.receipt_id) == col(Receipt.receipt_id),
        )
        .where(
            col(Receipt.dispatch_attempt_id) == col(Attempt.attempt_id),
            col(Resolution.outcome).in_(
                ("confirmed_success", "confirmed_not_delivered")
            ),
        )
    )
    unresolved = (col(Attempt.state) == "delivery_uncertain") & ~(
        (
            col(Attempt.outcome_contract).is_not(None)
            & col(Attempt.reconcile_status).is_not(None)
            & col(Attempt.reconcile_status).in_((*_CONFIRMED, "observing"))
            & known
        )
        | settlement_resolved
    )
    return select(
        col(Attempt.state), func.count(), func.count().filter(unresolved)
    ).group_by(col(Attempt.state))
