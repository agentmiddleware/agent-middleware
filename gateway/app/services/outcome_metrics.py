"""Read-only projections shared by pilot status and dispatch alerts."""

from sqlalchemy import JSON, cast, exists, select, type_coerce
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.selectable import ScalarSelect
from sqlmodel import col

from app.db.models import McpDispatchAttemptModel as Attempt, ReceiptModel as Receipt
from app.db.outcome_models import ReceiptOutcomeModel as Revision


def latest_outcome(session: AsyncSession) -> ScalarSelect[str]:
    """Project the last revision for the enclosing receipt, without its payload."""
    raw = col(Revision.signing_input)
    data = (
        cast(raw, JSON)
        if session.get_bind().dialect.name == "postgresql"
        else type_coerce(raw, JSON)
    )
    return (
        select(data["outcome"].as_string())
        .where(col(Revision.receipt_id) == col(Receipt.receipt_id))
        .order_by(col(Revision.sequence).desc())
        .limit(1)
        .scalar_subquery()
    )


def unresolved_delivery(session: AsyncSession) -> ColumnElement[bool]:
    """Count original uncertain dispatches unless a pilot confirmed the effect."""
    # A trusted statement can coexist with an outstanding provider read. A
    # confirmed mismatch requires separate attention in pilot status. Missing
    # receipts, non-pilot attempts and operator reviews must still alert.
    confirmed = ("confirmed_success", "confirmed_effect_mismatch")
    known = exists(
        select(col(Receipt.receipt_id)).where(
            col(Receipt.dispatch_attempt_id) == col(Attempt.attempt_id),
            latest_outcome(session).in_(confirmed),
        )
    )
    return (col(Attempt.state) == "delivery_uncertain") & ~(
        col(Attempt.outcome_contract).is_not(None)
        & col(Attempt.reconcile_status).is_not(None)
        & col(Attempt.reconcile_status).in_((*confirmed, "observing"))
        & known
    )
