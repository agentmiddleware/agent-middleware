from __future__ import annotations

import logging
from datetime import datetime
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status

from app.core.auth import AuthContext, get_auth_context
from app.core.config import get_settings
from app.core.wallet_resolution import (
    require_governing_wallet_access,
    resolve_wallet_id,
)
from app.schemas.trust import (
    ActionPermitFields,
    ActionPermitCreateRequest,
    PermitCreateRequest,
    PermitListResponse,
    PermitRenewRequest,
    PermitResponse,
    PermitVerifyRequest,
    PermitVerifyResponse,
    ReceiptListResponse,
)
from app.routers.http_idempotency import resolve_idempotency_key_lines
from app.services.ownership import CallerIdentity
from app.services.demo_tenant_boundary import (
    DemoPermitDenied,
    KeyAllowlistDenied,
    enforce_permit_bounds,
)
from app.trust import (
    AgentMoney,
    IdempotencyConflictError,
    IdempotencyCreationDisabledError,
    IdempotencyInProgressError,
    PermitAccessDeniedError,
    PermitCreationRejectedError,
    PermitError,
    PermitRenewalRejectedError,
    SigningKeyError,
    SigningKeyUnavailableError,
    get_agent_money,
    get_idempotency_service,
    get_permit_service,
    get_receipt_service,
    get_signing_key_service,
    permit_model_to_response,
)

action_router = APIRouter(prefix="/v1/action-permits", tags=["Trust Permits"])

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/permits", tags=["Trust Permits"])


async def _require_signing_key_ready() -> None:
    """Refuse issuance, typed, while this replica's signing key cannot sign.

    A permit is signed before it is stored. With the configured key retired,
    disabled or bound to other key material, signing raised a bare
    ``SigningKeyError`` that left the route as a 500, and the idempotency
    record it had begun stayed in progress, so the same key was refused with
    409 after the key could sign again (issue #486). Checked before the
    idempotency record is begun, as the billing charge route does: nothing is
    written, and the caller may retry the same key on a replica whose key can
    sign. The underlying reason is logged by ``assert_ready_to_sign``.
    """

    try:
        await get_signing_key_service().assert_ready_to_sign()
    except SigningKeyUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"error": exc.reason},
        ) from exc


def _signing_key_lost_after_begin(
    exc: SigningKeyError, released: bool
) -> HTTPException:
    """The typed answer when signing fails after the idempotency record began.

    ``_require_signing_key_ready`` and the signing inside permit creation read
    the key separately, so a key retired, disabled or swapped between the two
    still raises a bare ``SigningKeyError`` from signing. A permit is signed
    before it is stored, so no permit exists; the caller releases the record
    it began and passes whether that release committed. Released, the same key
    can be retried and the answer is the same 503 as the check gives. Not
    released means the record moved on to another request, which is the 409
    the other refusals on these routes give.
    """

    logger.warning("permit_signing_key_lost_after_begin reason=%s", exc)
    if not released:
        return HTTPException(status_code=409, detail="idempotency_in_progress")
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail={"error": SigningKeyUnavailableError.reason},
    )


def _authorize_permit_inspection(
    *,
    auth: AuthContext,
    issuer_wallet_id: str,
    subject_wallet_id: str,
) -> None:
    if auth.is_bootstrap_admin:
        return
    if auth.wallet_id in {issuer_wallet_id, subject_wallet_id}:
        return
    auth.require_bootstrap_admin()


@router.get("", response_model=PermitListResponse)
async def list_permits(
    wallet_id: str | None = Query(None),
    status: str | None = Query(None),
    subject_key_id: str | None = Query(None),
    created_after: datetime | None = Query(None),
    created_before: datetime | None = Query(None),
    expires_after: datetime | None = Query(None),
    expires_before: datetime | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    auth: AuthContext = Depends(get_auth_context),
    money: AgentMoney = Depends(get_agent_money),
) -> PermitListResponse:
    if wallet_id:
        # A strict ancestor may list a descendant's permits.
        await require_governing_wallet_access(auth, wallet_id, money)
    elif auth.wallet_id:
        # An unscoped list is an operator view. A wallet key asking for it means
        # "my permits", so scope it to the caller rather than refusing: the
        # data was already readable at /v1/me/permits, and needing an admin key
        # to see your own permits by issuer/expiry filters was the gate in the
        # wrong place.
        wallet_id = auth.wallet_id
    else:
        auth.require_bootstrap_admin()

    permits, total = await get_permit_service().list_permits(
        wallet_id=wallet_id,
        status=status,
        subject_key_id=subject_key_id,
        created_after=created_after,
        created_before=created_before,
        expires_after=expires_after,
        expires_before=expires_before,
        limit=limit,
        offset=offset,
    )
    next_offset = offset + len(permits) if offset + len(permits) < total else None
    return PermitListResponse(
        permits=permits,
        total=total,
        limit=limit,
        offset=offset,
        has_more=next_offset is not None,
        next_offset=next_offset,
    )


@router.post("", response_model=PermitResponse, status_code=status.HTTP_201_CREATED)
async def create_permit(
    request: PermitCreateRequest,
    idempotency_key_lines: list[str] = Header(..., alias="Idempotency-Key"),
    auth: AuthContext = Depends(get_auth_context),
    money: AgentMoney = Depends(get_agent_money),
) -> PermitResponse:
    try:
        await enforce_permit_bounds(request, auth)
    except (KeyAllowlistDenied, DemoPermitDenied) as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"error": exc.error, "message": exc.message},
        ) from exc
    if request.action_contract_version is not None:
        raise HTTPException(
            status_code=400, detail="action_permit_requires_trusted_issuance"
        )
    auth.require_wallet_access(request.issuer_wallet_id)
    # Authorizing only the issuer let any wallet holder mint a signed permit
    # against an arbitrary victim wallet (charged when used, listed in the
    # victim's own permits) and probe foreign balances via the creation error.
    # The subject is the wallet the permit encumbers, so the issuer must have
    # authority over it: itself or a wallet it funds in the sponsor -> agent ->
    # child hierarchy. Bootstrap admins are unrestricted.
    if not auth.is_bootstrap_admin and not await money.is_wallet_or_descendant(
        request.subject_wallet_id, request.issuer_wallet_id
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "error": "subject_wallet_access_denied",
                "message": (
                    "The permit subject wallet must be the issuer wallet or a "
                    "wallet it funds."
                ),
            },
        )
    idempotency_key = resolve_idempotency_key_lines(
        idempotency_key_lines, required=True
    )
    await _require_signing_key_ready()
    idem = get_idempotency_service()
    # Nullable action fields must not change historical envelope issuance hashes.
    request_payload = request.model_dump(
        mode="json", exclude=set(ActionPermitFields.model_fields)
    )
    compatible_request_payload = None
    if request.repeat_window_seconds is None:
        # Revision 040 also wrote this optional field as null into request hashes.
        compatible_request_payload = dict(request_payload)
        # Preserve hashes written before repeat-window support was introduced.
        request_payload.pop("repeat_window_seconds")
    try:
        begun = await idem.begin_with_compatible_record(
            wallet_id=request.issuer_wallet_id,
            endpoint="/v1/permits",
            idempotency_key=idempotency_key,
            request_payload=request_payload,
            compatible_request_payload=compatible_request_payload,
            allow_new_record=(
                request.repeat_window_seconds is None
                or get_settings().ENABLE_PERMIT_REPEAT_WINDOW_ISSUANCE
            ),
        )
    except IdempotencyCreationDisabledError:
        raise HTTPException(status_code=400, detail="repeat_window_issuance_disabled")
    except (IdempotencyConflictError, IdempotencyInProgressError) as exc:
        raise HTTPException(status_code=409, detail=exc.args[0])
    if begun.replay and begun.replay.response_json:
        return PermitResponse(**begun.replay.response_json)

    try:
        permit = await get_permit_service().create_permit(
            request, subject_key_id=auth.key_id, auth=auth
        )
    except PermitCreationRejectedError as exc:
        if not await idem.abandon(
            wallet_id=request.issuer_wallet_id,
            endpoint="/v1/permits",
            idempotency_key=idempotency_key,
            expected_record_id=begun.record_id,
        ):
            raise HTTPException(status_code=409, detail="idempotency_in_progress")
        raise HTTPException(status_code=400, detail=exc.reason)
    except PermitError as exc:
        raise HTTPException(status_code=400, detail=exc.reason)
    except SigningKeyError as exc:
        released = await idem.abandon(
            wallet_id=request.issuer_wallet_id,
            endpoint="/v1/permits",
            idempotency_key=idempotency_key,
            expected_record_id=begun.record_id,
        )
        raise _signing_key_lost_after_begin(exc, released) from exc
    await idem.complete(
        wallet_id=request.issuer_wallet_id,
        endpoint="/v1/permits",
        idempotency_key=idempotency_key,
        response_reference=permit.permit_id,
        response_json=permit.model_dump(mode="json"),
        status_code=201,
    )
    return permit


@router.get("/{permit_id}", response_model=PermitResponse)
async def get_permit(
    permit_id: str,
    auth: AuthContext = Depends(get_auth_context),
) -> PermitResponse:
    permit = await get_permit_service().get_permit(permit_id)
    if not permit:
        raise HTTPException(status_code=404, detail="permit_not_found")
    _authorize_permit_inspection(
        auth=auth,
        issuer_wallet_id=permit.issuer_wallet_id,
        subject_wallet_id=permit.subject_wallet_id,
    )
    return permit


@router.get("/{permit_id}/receipts", response_model=ReceiptListResponse)
async def list_permit_receipts(
    permit_id: str,
    tool: str | None = Query(None),
    outcome: str | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    auth: AuthContext = Depends(get_auth_context),
) -> ReceiptListResponse:
    permit = await get_permit_service().get_permit(permit_id)
    if not permit:
        raise HTTPException(status_code=404, detail="permit_not_found")
    _authorize_permit_inspection(
        auth=auth,
        issuer_wallet_id=permit.issuer_wallet_id,
        subject_wallet_id=permit.subject_wallet_id,
    )
    receipts, total = await get_receipt_service().list_receipts(
        permit_id=permit_id,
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


@router.post("/{permit_id}/revoke", response_model=PermitResponse)
async def revoke_permit(
    permit_id: str,
    auth: AuthContext = Depends(get_auth_context),
    money: AgentMoney = Depends(get_agent_money),
) -> PermitResponse:
    service = get_permit_service()
    existing = await service.get_permit(permit_id)
    if not existing:
        raise HTTPException(status_code=404, detail="permit_not_found")
    # The issuer wallet, or a strict ancestor of it, may revoke.
    via_ancestry = await require_governing_wallet_access(
        auth, existing.issuer_wallet_id, money
    )
    try:
        permit = await service.revoke_permit(
            permit_id,
            caller=CallerIdentity.from_auth(auth),
            allow_ancestor=via_ancestry,
        )
    except PermitAccessDeniedError as exc:
        raise HTTPException(status_code=403, detail=exc.reason)
    except PermitError as exc:
        raise HTTPException(status_code=404, detail=exc.reason)
    if via_ancestry:
        logger.warning(
            "permit %s revoked by ancestor wallet %s (key %s) for descendant "
            "issuer wallet %s",
            permit_id,
            auth.wallet_id,
            auth.key_id,
            existing.issuer_wallet_id,
        )
    return permit


@router.post("/{permit_id}/renew", response_model=PermitResponse)
async def renew_permit(
    permit_id: str,
    request: PermitRenewRequest,
    auth: AuthContext = Depends(get_auth_context),
    money: AgentMoney = Depends(get_agent_money),
) -> PermitResponse:
    """Extend a permit under the same ID and re-sign its updated expiry.

    Authorization matches revoke: the issuer wallet or a strict ancestor.
    Revoked permits cannot be renewed. Immutable terms and spent credits are
    preserved. Signing-key unreadiness answers a typed 503 with the row
    unchanged so the caller may retry.
    """
    service = get_permit_service()
    existing = await service.get_permit(permit_id)
    if not existing:
        raise HTTPException(status_code=404, detail="permit_not_found")
    via_ancestry = await require_governing_wallet_access(
        auth, existing.issuer_wallet_id, money
    )
    await _require_signing_key_ready()
    try:
        permit = await service.renew_permit(
            permit_id,
            expires_at=request.expires_at,
            caller=CallerIdentity.from_auth(auth),
            allow_ancestor=via_ancestry,
            auth=auth,
        )
    except PermitAccessDeniedError as exc:
        raise HTTPException(status_code=403, detail=exc.reason)
    except PermitRenewalRejectedError as exc:
        raise HTTPException(status_code=400, detail=exc.reason)
    except SigningKeyError as exc:
        # Signing runs before the durable write, so the row is unchanged.
        logger.warning("permit_renew_signing_key_unavailable reason=%s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"error": SigningKeyUnavailableError.reason},
        ) from exc
    except PermitError as exc:
        raise HTTPException(status_code=404, detail=exc.reason)
    if via_ancestry:
        logger.warning(
            "permit %s renewed by ancestor wallet %s (key %s) for descendant "
            "issuer wallet %s",
            permit_id,
            auth.wallet_id,
            auth.key_id,
            existing.issuer_wallet_id,
        )
    return permit


@router.post("/verify", response_model=PermitVerifyResponse)
async def verify_permit(
    request: PermitVerifyRequest,
    auth: AuthContext = Depends(get_auth_context),
) -> PermitVerifyResponse:
    wallet_id = resolve_wallet_id(request.wallet_id, auth)
    estimated = request.estimated_credits or Decimal("0")
    validation = await get_permit_service().validate_for_action(
        permit_id=request.permit_id,
        wallet_id=wallet_id,
        tool_name=request.tool or "",
        estimated_credits=estimated,
        key_id=auth.key_id,
    )
    permit = validation.permit
    # The validation result carries the full permit (issuer/subject wallets,
    # scopes, budget). Only return it to a caller authorized for that permit —
    # otherwise any authenticated agent could read any permit by id.
    if permit is not None and not auth.is_bootstrap_admin:
        if auth.wallet_id not in {permit.issuer_wallet_id, permit.subject_wallet_id}:
            raise HTTPException(status_code=403, detail="permit_access_denied")
    # ``verify`` answers "would this exact action be admitted?" The wallet
    # comes from the authenticated key when omitted, but an omitted tool still
    # cannot produce a verdict about a real action.
    #
    # Lifecycle reasons are exempt: a permit that is expired or no longer
    # active is refused whatever action you name, so that verdict is real even
    # from an incomplete request. ``permit_not_found`` (no permit at all) is
    # likewise left to speak for itself below.
    missing = ["tool"] if not request.tool else []
    lifecycle_denial = validation.reason == "permit_expired" or (
        permit is not None and permit.status != "active"
    )
    if missing and permit is not None and not lifecycle_denial:
        return PermitVerifyResponse(
            valid=False,
            reason="permit_verify_context_missing",
            details={"missing": missing},
            permit=permit_model_to_response(permit),
        )
    return PermitVerifyResponse(
        valid=validation.allowed,
        reason=validation.reason,
        details=validation.details,
        permit=permit_model_to_response(permit) if permit else None,
    )


@action_router.post("", response_model=PermitResponse, status_code=201)
async def issue_action_permit(
    request: ActionPermitCreateRequest,
    idempotency_key_lines: list[str] = Header(..., alias="Idempotency-Key"),
    auth: AuthContext = Depends(get_auth_context),
) -> PermitResponse:
    from app.services.action_permits import (
        authorize_action_issuer,
        create_action_permit,
    )

    await authorize_action_issuer(request, auth)
    idempotency_key = resolve_idempotency_key_lines(
        idempotency_key_lines, required=True
    )
    await _require_signing_key_ready()
    idem = get_idempotency_service()
    identity: dict[str, Any] = dict(
        wallet_id=request.issuer_wallet_id,
        endpoint="/v1/action-permits",
        idempotency_key=idempotency_key,
    )
    try:
        begun = await idem.begin_with_record(
            **identity, request_payload=request.model_dump(mode="json")
        )
    except (IdempotencyConflictError, IdempotencyInProgressError) as exc:
        raise HTTPException(status_code=409, detail=exc.args[0])
    if begun.replay and begun.replay.response_json:
        return PermitResponse(**begun.replay.response_json)
    try:
        permit = await create_action_permit(request, auth)
    except PermitCreationRejectedError as exc:
        if not await idem.abandon(**identity, expected_record_id=begun.record_id):
            raise HTTPException(status_code=409, detail="idempotency_in_progress")
        raise HTTPException(status_code=400, detail=exc.reason)
    except PermitError as exc:
        raise HTTPException(status_code=400, detail=exc.reason)
    except SigningKeyError as exc:
        released = await idem.abandon(**identity, expected_record_id=begun.record_id)
        raise _signing_key_lost_after_begin(exc, released) from exc
    await idem.complete(
        **identity,
        response_reference=permit.permit_id,
        response_json=permit.model_dump(mode="json"),
        status_code=201,
    )
    return permit
