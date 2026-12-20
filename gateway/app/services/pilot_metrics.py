"""Read-only deployment totals for the bootstrap administrator.

The status endpoint projects counts and times only. No tool arguments, provider
references, wallet labels or signatures cross the reporting boundary.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from typing import Any

from sqlalchemy import JSON, Select, case, cast, func, or_, select, text, type_coerce
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.sql.elements import ColumnElement
from sqlmodel import col

from app.core.db_urls import as_sqlalchemy_url
from app.core.time import to_naive_utc, utc_now
from app.db.database import get_session_factory
from app.db.models import McpDispatchAttemptModel as Attempt, ReceiptModel as Receipt
from app.db.outcome_models import ReceiptOutcomeModel as Revision
from app.db.transparency_models import TransparencyCheckpoint, TransparencyHead
from app.services.mcp_dispatch_attempts import (
    DISPATCH_TERMINAL_IDLE_SECONDS,
    DUPLICATE_DENIAL_REASON_CODE,
    MAX_UPSTREAM_CALL_TIMEOUT_SECONDS,
    MAX_UPSTREAM_CONNECT_TIMEOUT_SECONDS,
    dispatch_reconciliation_idle_seconds,
    get_mcp_dispatch_attempt_service,
)
from app.services.outcome_adapters import CALENDAR_ASSERTIONS, STRIPE_ASSERTIONS
from app.services.outcome_metrics import outcome_counts
from app.services.outcomes import OBSERVATION_WINDOW
from app.services.transparency import BATCH_SECONDS


def _revision_json(session: AsyncSession):
    raw = col(Revision.signing_input)
    return (
        cast(raw, JSON)
        if session.get_bind().dialect.name == "postgresql"
        else type_coerce(raw, JSON)
    )


async def _outcomes(session: AsyncSession, now: datetime) -> dict[str, int]:
    # A confirmed effect may be queued for a direct read or a later recheck.
    # Count it as open, but do not classify a known effect as unresolved.
    queued = or_(
        col(Attempt.reconcile_status).is_(None),
        col(Attempt.reconcile_status).in_(("observing", "rechecking")),
    )
    review = col(Attempt.reconcile_status) == "operator_review"

    def query(latest: ColumnElement[str]) -> Select[int, int, int, int, int]:
        unresolved = latest.is_(None)
        return (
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
            .join(Receipt, col(Receipt.dispatch_attempt_id) == col(Attempt.attempt_id))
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

    results = (await outcome_counts(session, query)).mappings().one()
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
        terminal_idle_seconds=DISPATCH_TERMINAL_IDLE_SECONDS,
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
                "active_idle_seconds": dispatches.active_idle_seconds,
                "terminal_idle_seconds": dispatches.terminal_idle_seconds,
                "stale_active": dispatches.stale_active,
                "releasable_budget": dispatches.releasable_budget,
                "budget_only": dispatches.budget_only,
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


async def recovery_metrics(session: AsyncSession) -> dict[str, int | None]:
    """Measure recorded confirmations per dispatched, outcome-bound receipt.

    Count each receipt once even when a later revision contradicts an earlier
    confirmation. Keep the earliest confirmation time and any direct evidence
    of a duplicate. No receipt ID or evidence reference leaves the database.
    """
    data = _revision_json(session)
    trust_kind = data["observation_trust"].as_string()
    decision = data["outcome"].as_string()
    position = func.row_number().over(
        partition_by=col(Receipt.receipt_id), order_by=col(Revision.sequence)
    )
    query = (
        select(
            position,
            col(Receipt.created_at),
            data["created_at"].as_string(),
            trust_kind,
            decision,
            # Only direct adapters supply assertion IDs to this report.
            case(
                (
                    (trust_kind == "provider_readback")
                    & (decision == "confirmed_effect_mismatch"),
                    data["assertion_results"],
                )
            ),
        )
        .select_from(Receipt)
        .join(Attempt, col(Receipt.dispatch_attempt_id) == col(Attempt.attempt_id))
        .outerjoin(Revision, col(Receipt.receipt_id) == col(Revision.receipt_id))
        .where(
            col(Attempt.outcome_contract).is_not(None),
            col(Attempt.dispatched_at).is_not(None),
        )
        .order_by(col(Receipt.receipt_id), col(Revision.sequence))
        .execution_options(yield_per=500)
    )
    receipts = confirmed = mismatches = duplicates = 0
    elapsed = 0.0
    resolved = mismatch = duplicate = False
    uniqueness = {STRIPE_ASSERTIONS[-1], CALENDAR_ASSERTIONS[-1]}
    async for (
        index,
        issued,
        recorded,
        trust,
        outcome,
        assertions,
    ) in await session.stream(query):
        if index == 1:
            receipts += 1
            resolved = mismatch = duplicate = False
        if trust not in ("provider_signed", "provider_readback") or outcome not in (
            "confirmed_success",
            "confirmed_effect_mismatch",
        ):
            continue
        if not resolved:
            duration = to_naive_utc(datetime.fromisoformat(recorded)) - issued
            if duration.total_seconds() < 0:
                raise ValueError("invalid_receipt_chronology")
            elapsed += duration.total_seconds()
            confirmed += 1
            resolved = True
        if outcome == "confirmed_effect_mismatch":
            if not mismatch:
                mismatches += 1
                mismatch = True
            if (
                not duplicate
                and trust == "provider_readback"
                and any(
                    a["assertion_id"] in uniqueness and a["result"] == "contradicted"
                    for a in assertions
                )
            ):
                duplicates += 1
                duplicate = True
    return {
        "receipts": receipts,
        "confirmed": confirmed,
        "unresolved": receipts - confirmed,
        "mean_first_confirmation_ms": round(elapsed * 1000 / confirmed)
        if confirmed
        else None,
        "ever_mismatched": mismatches,
        "duplicate_readbacks": duplicates,
    }


async def _read_only_report() -> dict[str, int | None]:
    """Use a separate read-only connection. Never bootstrap a database."""
    url = make_url(as_sqlalchemy_url(os.environ["DATABASE_URL"]))
    if url.get_backend_name() == "sqlite" and url.database:
        path = Path(url.database).resolve(strict=True)
        url = URL.create(
            "sqlite+aiosqlite",
            database=path.as_uri(),
            query={"mode": "ro", "uri": "true"},
        )
    elif url.drivername != "postgresql+asyncpg":
        raise ValueError("unsupported_reporting_database")
    engine = create_async_engine(url, hide_parameters=True)
    try:
        async with AsyncSession(engine) as session, session.begin():
            if url.drivername == "postgresql+asyncpg":
                await session.execute(text("SET TRANSACTION READ ONLY"))
            return await recovery_metrics(session)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    try:
        print(json.dumps(asyncio.run(_read_only_report()), sort_keys=True))
    except Exception:
        # Driver errors can include connection details or row values.
        raise SystemExit(
            "Recovery metrics unavailable. Check database configuration and schema."
        ) from None
