"""Serialize recovery of an upstream refund against its unsigned checkpoint."""

from __future__ import annotations

import json
from typing import Any, cast

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.db.models import IdempotencyRecordModel, ReceiptModel

# Top-level key of a stored response whose failed_unrefunded receipt could not
# be signed yet. It holds the inputs a replica with a usable key needs to sign
# that receipt later (``sign_unsigned_pending``). It is never replayed to a
# caller: replay reads only named keys of the stored response.
UNSIGNED_RECEIPT_KEY = "unsigned_receipt"
UNSIGNED_RECEIPT_VERSION = 1


def _unsigned_marker(record: IdempotencyRecordModel) -> dict[str, Any] | None:
    """Return the unsigned-receipt marker of ``record``'s stored response."""
    if record.response_json is None:
        return None
    try:
        payload = json.loads(record.response_json)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(payload, dict):
        return None
    marker = payload.get(UNSIGNED_RECEIPT_KEY)
    if (
        not isinstance(marker, dict)
        or marker.get("version") != UNSIGNED_RECEIPT_VERSION
        or not isinstance(marker.get("inputs"), dict)
    ):
        return None
    return marker


class OperatorRefundOwned(RuntimeError):
    """The operator owns this refund, even after the pending receipt is signed."""


async def lock_refund_checkpoint(
    session: AsyncSession, record_id: str
) -> IdempotencyRecordModel:
    """Lock the same record as the unsigned writer for the caller's transaction."""
    if session.get_bind().dialect.name == "sqlite":
        # SQLite ignores FOR UPDATE. An identity update obtains its writer
        # lock before reading the marker, including across separate processes.
        await session.execute(
            update(IdempotencyRecordModel)
            .where(
                cast(ColumnElement[bool], IdempotencyRecordModel.record_id == record_id)
            )
            .values(response_json=IdempotencyRecordModel.response_json)
            .execution_options(synchronize_session=False)
        )
    record = await session.get(
        IdempotencyRecordModel, record_id, with_for_update=True, populate_existing=True
    )
    if record is None:
        raise RuntimeError("refund_checkpoint_missing")
    return record


async def require_dispatch_owner(
    session: AsyncSession, record_id: str, *, budget_only: bool = False
) -> None:
    """Recheck ownership in the transaction making each compensation write."""
    record = await lock_refund_checkpoint(session, record_id)
    if _unsigned_marker(record) is not None:
        raise OperatorRefundOwned("dispatch_refund_owned_by_unsigned_item")
    # Signing replaces the marker with a failed_unrefunded receipt. A stale
    # compensation must still yield to the operator. The separate budget
    # sweep can release a signed item's already-refunded reservation (#434).
    if not budget_only and record.response_reference is not None:
        receipt = await session.get(ReceiptModel, record.response_reference)
        if receipt is not None and receipt.outcome == "failed_unrefunded":
            raise OperatorRefundOwned("dispatch_refund_owned_by_signed_item")
