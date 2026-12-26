"""Receipt linkage and refund intent shared by resolution settlement paths."""

from __future__ import annotations

import json

from sqlalchemy import and_, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement
from sqlmodel import col

from app.db.models import McpDispatchAttemptModel, ReceiptModel, ReceiptResolutionModel


def is_operator_resolution(resolution: ReceiptResolutionModel) -> bool:
    return resolution.evidence is not None or resolution.evidence_hash is not None


def operator_refund_intent(
    resolution: ReceiptResolutionModel, receipt: ReceiptModel
) -> bool:
    """Whether signed operator evidence authorizes refunding this receipt."""
    try:
        evidence = json.loads(resolution.evidence or "{}")
    except (ValueError, TypeError):
        return False
    return (
        isinstance(evidence, dict)
        and bool(resolution.evidence_hash)
        and receipt.ledger_entry_id is not None
        and evidence.get("refund_entry_id") == f"refund-{receipt.ledger_entry_id}"
    )


def settlement_allowed(
    resolution: ReceiptResolutionModel, receipt: ReceiptModel
) -> bool:
    """v0.1 non-delivery refunds; v0.2 refunds only with signed refund intent."""
    if resolution.outcome != "confirmed_not_delivered":
        return False
    if is_operator_resolution(resolution):
        return operator_refund_intent(resolution, receipt)
    return True


def settlement_receipt_link() -> ColumnElement[bool]:
    """Prefer a direct dispatch link; historical receipts use the idempotency record."""
    direct = aliased(ReceiptModel)
    has_direct = exists(
        select(col(direct.receipt_id)).where(
            col(direct.dispatch_attempt_id) == col(McpDispatchAttemptModel.attempt_id)
        )
    )
    return or_(
        col(ReceiptModel.dispatch_attempt_id)
        == col(McpDispatchAttemptModel.attempt_id),
        and_(
            col(ReceiptModel.dispatch_attempt_id).is_(None),
            col(ReceiptModel.idempotency_record_id)
            == col(McpDispatchAttemptModel.idempotency_record_id),
            ~has_direct,
        ),
    )


def settlement_resolution_link() -> ColumnElement[bool]:
    """Only operator resolutions settle historical receipts without a direct link."""
    return or_(
        col(ReceiptModel.dispatch_attempt_id).is_not(None),
        col(ReceiptResolutionModel.evidence_hash).is_not(None),
    )


async def settlement_resolution(
    session: AsyncSession, attempt: McpDispatchAttemptModel
) -> tuple[ReceiptModel | None, ReceiptResolutionModel | None]:
    receipt = (
        await session.execute(
            select(ReceiptModel).where(
                col(ReceiptModel.dispatch_attempt_id) == attempt.attempt_id
            )
        )
    ).scalar_one_or_none()
    historical = False
    if receipt is None:
        receipt = (
            await session.execute(
                select(ReceiptModel).where(
                    col(ReceiptModel.dispatch_attempt_id).is_(None),
                    col(ReceiptModel.idempotency_record_id)
                    == attempt.idempotency_record_id,
                )
            )
        ).scalar_one_or_none()
        historical = True
    if receipt is None:
        return None, None
    resolution = (
        await session.execute(
            select(ReceiptResolutionModel).where(
                col(ReceiptResolutionModel.receipt_id) == receipt.receipt_id
            )
        )
    ).scalar_one_or_none()
    if resolution is None:
        return receipt, None
    if historical and not is_operator_resolution(resolution):
        return receipt, None
    return receipt, resolution
