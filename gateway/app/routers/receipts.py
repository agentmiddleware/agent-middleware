from __future__ import annotations

import logging
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query

from app.core.auth import AuthContext, get_auth_context
from app.core.config import receipt_issuer
from app.core.wallet_resolution import resolve_wallet_id
from app.schemas.resolutions import (
    ResolutionCreateRequest,
    ResolutionListResponse,
    ResolutionRequest,
    ResolutionResponse,
    resolution_to_response,
)
from app.schemas.trust import (
    PortableReceiptResponse,
    ReceiptEvidenceResponse,
    ReceiptListResponse,
    ReceiptResponse,
    RefundReconciliationListResponse,
    RefundReconciliationRetryResponse,
    ReceiptVerifyRequest,
    ReceiptVerifyResponse,
)
from app.trust import (
    RECEIPT_CANONICALIZATION,
    RefundReconciliationError,
    get_permit_service,
    get_receipt_service,
    get_refund_reconciliation_service,
    record_audit_event,
)
from app.trust.evidence import authorize_receipt_access, build_receipt_evidence
from app.services.receipt_resolutions import (
    ReceiptResolutionError,
    get_resolution,
    list_wallet_resolutions,
    resolve_and_settle,
)

router = APIRouter(prefix="/v1/receipts", tags=["Trust Receipts"])
logger = logging.getLogger(__name__)


@router.get("/resolutions/wallet/{wallet_id}", response_model=ResolutionListResponse)
async def get_wallet_resolution_chain(
    wallet_id: str,
    limit: int = Query(100, ge=1, le=200),
    offset: int = Query(0, ge=0),
    auth: AuthContext = Depends(get_auth_context),
) -> ResolutionListResponse:
    """List a wallet's resolution chain for readers with receipt access."""
    await _authorize_receipt_list(auth=auth, wallet_id=wallet_id, permit_id=None)
    try:
        models, total = await list_wallet_resolutions(
            wallet_id, limit=limit, offset=offset
        )
    except ReceiptResolutionError as exc:
        raise HTTPException(status_code=409, detail=exc.reason) from exc
    next_offset = offset + len(models) if offset + len(models) < total else None
    return ResolutionListResponse(
        records=[resolution_to_response(model) for model in models],
        total=total,
        limit=limit,
        offset=offset,
        has_more=next_offset is not None,
        next_offset=next_offset,
    )


@router.get("/{receipt_id}/resolution", response_model=ResolutionResponse)
async def get_receipt_resolution(
    receipt_id: str,
    auth: AuthContext = Depends(get_auth_context),
) -> ResolutionResponse:
    """Return a receipt's resolution to a reader with receipt access."""
    receipt = await get_receipt_service().get_receipt(receipt_id)
    if not receipt:
        raise HTTPException(status_code=404, detail="receipt_not_found")
    await authorize_receipt_access(auth=auth, receipt=receipt)
    try:
        model = await get_resolution(receipt_id)
    except ReceiptResolutionError as exc:
        raise HTTPException(status_code=409, detail=exc.reason) from exc
    if model is None:
        raise HTTPException(status_code=404, detail="resolution_not_found")
    return resolution_to_response(model)


@router.post(
    "/{receipt_id}/resolution",
    response_model=ResolutionResponse,
    responses={
        403: {"description": "Bootstrap administrator access required"},
        404: {"description": "Receipt not found"},
        409: {
            "description": (
                "Conflicting outcome, receipt not delivery_uncertain, "
                "settlement unsupported for this receipt, dispatch send "
                "still in flight, or abandon requested before park"
            )
        },
    },
)
async def create_receipt_resolution(
    receipt_id: str,
    body: ResolutionCreateRequest,
    auth: AuthContext = Depends(get_auth_context),
) -> ResolutionResponse:
    """Resolve a delivery_uncertain receipt and settle its debit.

    Bootstrap admin only. Appends a signed resolution-v0.1 record. On
    confirmed_not_delivered, refunds the linked debit and releases the
    reserved permit budget. Same-outcome replays are idempotent. Set
    ``abandon_in_flight_send`` with ``confirmed_not_delivered`` to clear a
    stranded send stamp after the attempt is parked as delivery_uncertain
    (dead worker); stamp age alone never unlocks.
    """
    auth.require_bootstrap_admin()
    receipt = await get_receipt_service().get_receipt(receipt_id)
    if not receipt:
        raise HTTPException(status_code=404, detail="receipt_not_found")
    # Allocate the settled-audit id before settlement so a signing outage after
    # commit still attributes the operation to this operator on replay.
    settled_audit_event_id = f"audit-{uuid.uuid4().hex[:16]}"
    try:
        existing = await get_resolution(receipt_id)
        model = await resolve_and_settle(
            receipt_id,
            body.outcome,
            abandon_in_flight_send=body.abandon_in_flight_send,
        )
        replayed = (
            existing is not None and existing.resolution_id == model.resolution_id
        )
    except ReceiptResolutionError as exc:
        try:
            await record_audit_event(
                event="mcp.receipt_resolution.failed",
                wallet_id=receipt.wallet_id,
                endpoint=f"/v1/receipts/{receipt_id}/resolution",
                auth_source=auth.source,
                key_id=auth.key_id,
                ok=False,
                error=exc.reason,
                metadata={
                    "receipt_id": receipt_id,
                    "outcome": body.outcome,
                    "permit_id": receipt.permit_id,
                    "abandon_in_flight_send": body.abandon_in_flight_send,
                },
            )
        except Exception:
            logger.exception(
                "Failed to audit rejected receipt resolution for %s", receipt_id
            )
        status = 404 if exc.reason == "receipt_not_found" else 409
        raise HTTPException(status_code=status, detail=exc.reason) from exc
    except Exception as exc:
        try:
            await record_audit_event(
                event="mcp.receipt_resolution.failed",
                wallet_id=receipt.wallet_id,
                endpoint=f"/v1/receipts/{receipt_id}/resolution",
                auth_source=auth.source,
                key_id=auth.key_id,
                ok=False,
                error="receipt_resolution_failed",
                metadata={
                    "receipt_id": receipt_id,
                    "outcome": body.outcome,
                    "permit_id": receipt.permit_id,
                    "abandon_in_flight_send": body.abandon_in_flight_send,
                },
            )
        except Exception:
            logger.exception(
                "Failed to audit errored receipt resolution for %s", receipt_id
            )
        logger.exception("Receipt resolution settlement failed for %s", receipt_id)
        raise HTTPException(
            status_code=503,
            detail="receipt_resolution_failed",
        ) from exc
    await record_audit_event(
        event="mcp.receipt_resolution.settled",
        event_id=settled_audit_event_id,
        wallet_id=receipt.wallet_id,
        endpoint=f"/v1/receipts/{receipt_id}/resolution",
        auth_source=auth.source,
        key_id=auth.key_id,
        ok=True,
        metadata={
            "receipt_id": receipt_id,
            "resolution_id": model.resolution_id,
            "outcome": model.outcome,
            "permit_id": receipt.permit_id,
            "ledger_entry_id": receipt.ledger_entry_id,
            "replayed": replayed,
            "abandon_in_flight_send": body.abandon_in_flight_send,
        },
    )
    return resolution_to_response(model)


async def _authorize_receipt_list(
    *,
    auth: AuthContext,
    wallet_id: str | None,
    permit_id: str | None,
) -> None:
    if permit_id:
        permit = await get_permit_service().get_permit(permit_id)
        if not permit:
            raise HTTPException(status_code=404, detail="permit_not_found")
        if wallet_id and wallet_id not in {
            permit.issuer_wallet_id,
            permit.subject_wallet_id,
        }:
            auth.require_bootstrap_admin()
            return
        if auth.is_bootstrap_admin:
            return
        if auth.wallet_id in {permit.issuer_wallet_id, permit.subject_wallet_id}:
            return
    if wallet_id:
        auth.require_wallet_access(wallet_id)
        return
    auth.require_bootstrap_admin()


@router.get("", response_model=ReceiptListResponse)
async def list_receipts(
    permit_id: str | None = Query(None),
    wallet_id: str | None = Query(None),
    tool: str | None = Query(None),
    outcome: str | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    auth: AuthContext = Depends(get_auth_context),
) -> ReceiptListResponse:
    if permit_id is None:
        wallet_id = resolve_wallet_id(wallet_id, auth)
    await _authorize_receipt_list(auth=auth, wallet_id=wallet_id, permit_id=permit_id)
    receipts, total = await get_receipt_service().list_receipts(
        permit_id=permit_id,
        wallet_id=wallet_id,
        tool=tool,
        outcome=outcome,
        limit=limit,
        offset=offset,
    )
    next_offset = offset + len(receipts) if offset + len(receipts) < total else None
    return ReceiptListResponse(
        receipts=receipts,
        total=total,
        limit=limit,
        offset=offset,
        has_more=next_offset is not None,
        next_offset=next_offset,
    )


@router.get("/permit/{permit_id}", response_model=ReceiptListResponse)
async def list_receipts_for_permit(
    permit_id: str,
    wallet_id: str | None = Query(None),
    tool: str | None = Query(None),
    outcome: str | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    auth: AuthContext = Depends(get_auth_context),
) -> ReceiptListResponse:
    await _authorize_receipt_list(auth=auth, wallet_id=wallet_id, permit_id=permit_id)
    receipts, total = await get_receipt_service().list_receipts(
        permit_id=permit_id,
        wallet_id=wallet_id,
        tool=tool,
        outcome=outcome,
        limit=limit,
        offset=offset,
    )
    next_offset = offset + len(receipts) if offset + len(receipts) < total else None
    return ReceiptListResponse(
        receipts=receipts,
        total=total,
        limit=limit,
        offset=offset,
        has_more=next_offset is not None,
        next_offset=next_offset,
    )


@router.get(
    "/reconciliation/refunds",
    response_model=RefundReconciliationListResponse,
)
async def list_refund_reconciliations(
    status: Literal["pending", "resolved"] | None = Query("pending"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    auth: AuthContext = Depends(get_auth_context),
) -> RefundReconciliationListResponse:
    # Money owed back to a wallet is that wallet's business. Operators still
    # get the cross-tenant queue; a wallet key sees only its own items. The
    # retry below stays operator-only — it moves money, and this move is about
    # reads.
    wallet_id = None
    if not auth.is_bootstrap_admin:
        if not auth.wallet_id:
            auth.require_bootstrap_admin()
        wallet_id = auth.wallet_id
    try:
        items, total = await get_refund_reconciliation_service().list_items(
            status=status,
            wallet_id=wallet_id,
            limit=limit,
            offset=offset,
        )
    except RefundReconciliationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.reason) from exc
    next_offset = offset + len(items) if offset + len(items) < total else None
    return RefundReconciliationListResponse(
        items=items,
        total=total,
        limit=limit,
        offset=offset,
        has_more=next_offset is not None,
        next_offset=next_offset,
    )


@router.post(
    "/reconciliation/refunds/{receipt_id}/retry",
    response_model=RefundReconciliationRetryResponse,
)
async def retry_refund_reconciliation(
    receipt_id: str,
    auth: AuthContext = Depends(get_auth_context),
) -> RefundReconciliationRetryResponse:
    auth.require_bootstrap_admin()
    service = get_refund_reconciliation_service()
    item = None
    try:
        item = await service.get_item(receipt_id)
        resolved, replayed = await service.retry(receipt_id)
    except RefundReconciliationError as exc:
        try:
            await record_audit_event(
                event="mcp.refund_reconciliation.failed",
                wallet_id=item.wallet_id if item else None,
                endpoint=f"/v1/receipts/reconciliation/refunds/{receipt_id}/retry",
                auth_source=auth.source,
                key_id=auth.key_id,
                ok=False,
                error=exc.reason,
                metadata={
                    "receipt_id": receipt_id,
                    "ledger_entry_id": item.ledger_entry_id if item else None,
                    "permit_id": item.permit_id if item else None,
                    "status": item.status if item else "invalid",
                },
            )
        except Exception:
            logger.exception(
                "Failed to audit rejected refund reconciliation for %s",
                receipt_id,
            )
        raise HTTPException(status_code=exc.status_code, detail=exc.reason) from exc
    except Exception as exc:
        try:
            await record_audit_event(
                event="mcp.refund_reconciliation.failed",
                wallet_id=item.wallet_id if item else None,
                endpoint=f"/v1/receipts/reconciliation/refunds/{receipt_id}/retry",
                auth_source=auth.source,
                key_id=auth.key_id,
                ok=False,
                error="refund_reconciliation_failed",
                metadata={
                    "receipt_id": receipt_id,
                    "ledger_entry_id": item.ledger_entry_id if item else None,
                    "permit_id": item.permit_id if item else None,
                    "status": item.status if item else "unknown",
                },
            )
        except Exception:
            logger.exception(
                "Failed to audit errored refund reconciliation for %s",
                receipt_id,
            )
        logger.exception("Refund reconciliation failed for %s", receipt_id)
        raise HTTPException(
            status_code=503,
            detail="refund_reconciliation_failed",
        ) from exc

    await record_audit_event(
        event="mcp.refund_reconciliation.resolved",
        wallet_id=resolved.wallet_id,
        endpoint=f"/v1/receipts/reconciliation/refunds/{receipt_id}/retry",
        auth_source=auth.source,
        key_id=auth.key_id,
        ok=True,
        metadata={
            "receipt_id": resolved.receipt_id,
            "ledger_entry_id": resolved.ledger_entry_id,
            "refund_entry_id": resolved.refund_entry_id,
            "permit_id": resolved.permit_id,
            "credits": str(resolved.credits),
            "status": resolved.status,
            "replayed": replayed,
        },
    )
    return RefundReconciliationRetryResponse(item=resolved, replayed=replayed)


@router.get("/{receipt_id}", response_model=ReceiptResponse)
async def get_receipt(
    receipt_id: str,
    auth: AuthContext = Depends(get_auth_context),
) -> ReceiptResponse:
    receipt = await get_receipt_service().get_receipt(receipt_id)
    if not receipt:
        raise HTTPException(status_code=404, detail="receipt_not_found")
    await authorize_receipt_access(auth=auth, receipt=receipt)
    return receipt


@router.get(
    "/{receipt_id}/evidence",
    response_model=ReceiptEvidenceResponse,
    description=(
        "Detailed evidence checks for a receipt. The `audit_chain` check "
        "verifies the receipt's own audit event (payload hash, signature, "
        "chain hash) and its link to the immediate predecessor; its details "
        "report `scope=receipt_event_link` and `chain_walk=not_run`. The "
        "wallet's whole chain is not walked here: the check reads one event and "
        "at most one predecessor. Use `POST /v1/audit/verify-chain` to walk the "
        "chain in bounded pages."
    ),
)
async def get_receipt_evidence(
    receipt_id: str,
    auth: AuthContext = Depends(get_auth_context),
) -> ReceiptEvidenceResponse:
    receipt = await get_receipt_service().get_receipt(receipt_id)
    if not receipt:
        raise HTTPException(status_code=404, detail="receipt_not_found")
    await authorize_receipt_access(auth=auth, receipt=receipt)
    return await build_receipt_evidence(receipt=receipt, auth=auth)


@router.get("/{receipt_id}/portable", response_model=PortableReceiptResponse)
async def get_portable_receipt(
    receipt_id: str,
    auth: AuthContext = Depends(get_auth_context),
) -> PortableReceiptResponse:
    """Export a receipt as evidence that survives leaving this plane.

    Reading a receipt requires receipt access. After export, a downstream
    agent, auditor, or operator can verify the bundle offline using only
    trusted public keys.
    """
    receipt = await get_receipt_service().get_receipt(receipt_id)
    if not receipt:
        raise HTTPException(status_code=404, detail="receipt_not_found")
    await authorize_receipt_access(auth=auth, receipt=receipt)

    signing_input = await get_receipt_service().signing_input(receipt_id)
    if signing_input is None:
        # The stored signature does not verify. Refuse rather than hand back a
        # bundle that would fail in the holder's verifier and read as tampering
        # by whoever presented it.
        raise HTTPException(status_code=409, detail="receipt_signature_invalid")

    return PortableReceiptResponse(
        receipt_id=receipt.receipt_id,
        issuer=receipt_issuer(),
        kid=receipt.signature_key_id,
        canonicalization=RECEIPT_CANONICALIZATION,
        signing_input=signing_input,
        signature=receipt.signature,
        keys_url="/.well-known/trust-keys.json",
    )


@router.post("/verify", response_model=ReceiptVerifyResponse)
async def verify_receipt(
    request: ReceiptVerifyRequest,
    auth: AuthContext = Depends(get_auth_context),
) -> ReceiptVerifyResponse:
    valid, reason, receipt = await get_receipt_service().verify_receipt(
        request.receipt_id
    )
    if receipt:
        await authorize_receipt_access(auth=auth, receipt=receipt)
    else:
        auth.require_bootstrap_admin()
    return ReceiptVerifyResponse(valid=valid, reason=reason, receipt=receipt)


admin_router = APIRouter(prefix="/v1/admin/receipts", tags=["Operator Receipts"])


@admin_router.post("/{receipt_id}/resolution", response_model=ResolutionResponse)
async def resolve_uncertain_receipt(
    receipt_id: str,
    request: ResolutionRequest,
    auth: AuthContext = Depends(get_auth_context),
) -> ResolutionResponse:
    from app.services.operator_resolution import resolve_receipt
    from app.trust import sha256_hex

    error = None
    try:
        auth.require_bootstrap_admin()
        model = await resolve_receipt(receipt_id, request)
        return resolution_to_response(model)
    except ReceiptResolutionError as exc:
        error = exc.reason
        raise HTTPException(
            status_code=404 if error == "receipt_not_found" else 409, detail=error
        ) from exc
    except HTTPException:
        error = "admin_access_denied"
        raise
    except Exception:
        error = "resolution_failed"
        raise HTTPException(status_code=503, detail=error) from None
    finally:
        try:
            await record_audit_event(
                event="receipt.resolution.attempt",
                endpoint=f"/v1/admin/receipts/{receipt_id}/resolution",
                auth_source=auth.source,
                key_id=auth.key_id,
                ok=error is None,
                error=error,
                metadata={
                    "receipt_id": receipt_id,
                    "outcome": request.outcome,
                    "operator_id": auth.key_id
                    or sha256_hex(auth.raw_key.encode("utf-8")),
                    "refund_credits": request.refund_credits,
                },
            )
        except Exception:
            logger.exception(
                "Failed to audit operator receipt resolution for %s", receipt_id
            )
