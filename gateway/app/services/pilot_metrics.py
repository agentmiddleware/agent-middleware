"""Read-only deployment totals for the bootstrap administrator.

The database projects counts and times only. No tool arguments, provider
references, wallet labels or signatures cross the reporting boundary.
"""

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import JSON, cast, func, or_, select, type_coerce
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col

from app.core.time import utc_now
from app.db.database import get_session_factory
from app.db.models import McpDispatchAttemptModel as Attempt, ReceiptModel as Receipt
from app.db.outcome_models import ReceiptOutcomeModel as Revision
from app.db.transparency_models import TransparencyCheckpoint, TransparencyHead
from app.services.mcp_dispatch_attempts import (
    DUPLICATE_DENIAL_REASON_CODE,
    MAX_UPSTREAM_CALL_TIMEOUT_SECONDS,
    MAX_UPSTREAM_CONNECT_TIMEOUT_SECONDS,
    dispatch_reconciliation_idle_seconds,
    get_mcp_dispatch_attempt_service,
)
from app.services.outcomes import OBSERVATION_WINDOW
from app.services.transparency import BATCH_SECONDS


async def _outcomes(session: AsyncSession, now: datetime) -> dict[str, int]:
    # A signed confirmation can remain queued for a stronger direct read-back.
    # Count it as open, but do not classify a known effect as unresolved.
    raw = col(Revision.signing_input)
    data = (
        cast(raw, JSON)
        if session.get_bind().dialect.name == "postgresql"
        else type_coerce(raw, JSON)
    )
    latest = (
        select(data["outcome"].as_string())
        .where(col(Revision.receipt_id) == col(Receipt.receipt_id))
        .order_by(col(Revision.sequence).desc())
        .limit(1)
        .scalar_subquery()
    )
    queued = or_(
        col(Attempt.reconcile_status).is_(None),
        col(Attempt.reconcile_status) == "observing",
    )
    review = col(Attempt.reconcile_status) == "operator_review"
    unresolved = func.coalesce(latest, "delivery_uncertain") == "delivery_uncertain"
    results = (
        (
            await session.execute(
                select(
                    func.count().filter(queued).label("open"),
                    func.count().filter(queued, unresolved).label("unresolved"),
                    func.count().filter(review).label("review_required"),
                    func.count()
                    .filter(latest == "confirmed_effect_mismatch")
                    .label("confirmed_mismatches"),
                    func.count()
                    .filter(
                        queued,
                        unresolved,
                        col(Receipt.created_at) <= now - OBSERVATION_WINDOW,
                    )
                    .label("past_observation_window"),
                )
                .select_from(Attempt)
                .join(
                    Receipt, col(Receipt.dispatch_attempt_id) == col(Attempt.attempt_id)
                )
                .where(
                    col(Attempt.outcome_contract).is_not(None),
                    col(Attempt.dispatched_at).is_not(None),
                    or_(
                        queued,
                        review,
                        col(Attempt.reconcile_status) == "confirmed_effect_mismatch",
                    ),
                )
            )
        )
        .mappings()
        .one()
    )
    return dict(results)


async def _transparency(session: AsyncSession, now: datetime) -> dict[str, int | None]:
    # Each head points to the first unsealed interval. Include elapsed empty
    # intervals, but never count an interval that is still open.
    epoch = int(now.replace(tzinfo=timezone.utc).timestamp())
    cutoff = epoch - epoch % BATCH_SECONDS
    start = col(TransparencyHead.next_period)
    seconds, oldest = (
        await session.execute(
            select(func.sum(cutoff - start), func.min(start)).where(start < cutoff)
        )
    ).one()
    latest, missing = (
        await session.execute(
            select(
                func.max(col(TransparencyCheckpoint.period)),
                func.count().filter(
                    or_(
                        col(TransparencyCheckpoint.witness_signature).is_(None),
                        col(TransparencyCheckpoint.timestamp_response).is_(None),
                    )
                ),
            )
        )
    ).one()
    return {
        "overdue_batches": int(seconds or 0) // BATCH_SECONDS,
        "oldest_unsealed_lag_seconds": max(0, epoch - oldest - BATCH_SECONDS)
        if oldest is not None
        else 0,
        "latest_checkpoint_age_seconds": max(0, epoch - latest - BATCH_SECONDS)
        if latest is not None
        else None,
        "unattested_checkpoints": missing,
    }


async def pilot_status() -> dict[str, Any]:
    """Count all persisted work, even when one pilot has since been disabled.

    Overdue uses the live dispatch reconciler's cutoffs. Duplicate refusals
    are lifetime counts of denied receipts, independent of worker restarts.
    """
    now = utc_now()
    dispatches = await get_mcp_dispatch_attempt_service().summarize(
        idle_seconds=dispatch_reconciliation_idle_seconds(
            connect_timeout_seconds=MAX_UPSTREAM_CONNECT_TIMEOUT_SECONDS,
            call_timeout_seconds=MAX_UPSTREAM_CALL_TIMEOUT_SECONDS,
        ),
        terminal_idle_seconds=300,
    )
    async with get_session_factory()() as session:
        reason = col(Receipt.reason_code)
        cross_key, intent = (
            await session.execute(
                select(
                    func.count().filter(reason == DUPLICATE_DENIAL_REASON_CODE),
                    func.count().filter(reason == "intent_already_used"),
                ).where(col(Receipt.outcome) == "denied")
            )
        ).one()
        return {
            "outcomes": await _outcomes(session, now),
            "dispatches": {
                "overdue": dispatches.reconciliation_backlog,
                "stale_active": dispatches.stale_active,
                "unfinalized_terminal": dispatches.unfinalized_terminal,
                "terminal_idempotency_incomplete": dispatches.terminal_idempotency_incomplete,
            },
            "duplicate_refusals": {
                "cross_key": cross_key,
                "intent": intent,
                "total": cross_key + intent,
            },
            "transparency": await _transparency(session, now),
        }
