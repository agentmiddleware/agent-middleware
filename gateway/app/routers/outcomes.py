"""Receipt-scoped outcome observations and read-only revision history."""

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.core.auth import AuthContext, get_auth_context
from app.core.config import get_settings
from app.schemas.outcomes import EvidenceSubmission, OutcomeResponse
from app.services.outcomes import OutcomeError, get_outcome, submit_evidence
from app.services.receipts import get_receipt_service
from app.services.signing_keys import SigningKeyError
from app.trust.evidence import authorize_receipt_access

router = APIRouter(prefix="/v1/receipts", tags=["Trust Receipts"])


def _unique_members(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate_field")
    return obj


async def _authorize(auth: AuthContext, receipt_id: str) -> None:
    if not get_settings().OUTCOMES_ENABLED:
        raise HTTPException(404, "outcomes_disabled")
    receipt = await get_receipt_service().get_receipt(receipt_id)
    if not receipt:
        raise HTTPException(404, "receipt_not_found")
    if not auth.is_bootstrap_admin and (
        receipt.wallet_id != auth.wallet_id or receipt.key_id != auth.key_id
    ):
        raise HTTPException(403, "evidence_access_denied")
    await authorize_receipt_access(auth=auth, receipt=receipt)


@router.post("/{receipt_id}/evidence", response_model=OutcomeResponse)
async def post_evidence(
    receipt_id: str,
    request: Request,
    evidence: EvidenceSubmission,
    auth: AuthContext = Depends(get_auth_context),
) -> OutcomeResponse:
    """Submit one immutable observation. Only scoped provider signatures are trusted."""
    await _authorize(auth, receipt_id)
    body = await request.body()
    if len(body) > 16384:
        raise HTTPException(413, "evidence_too_large")
    try:
        # FastAPI's JSON decoder accepts duplicate names (last value wins).
        # Refuse ambiguous signing inputs, including nested assertions.
        json.loads(body.decode("utf-8"), object_pairs_hook=_unique_members)
    except (ValueError, RecursionError):
        raise HTTPException(422, "evidence_json_invalid") from None
    try:
        return await submit_evidence(receipt_id, evidence)
    except OutcomeError as exc:
        raise HTTPException(exc.status, exc.reason) from exc
    except SigningKeyError as exc:
        raise HTTPException(503, "signing_key_unavailable") from exc


@router.get("/{receipt_id}/outcome", response_model=OutcomeResponse)
async def read_outcome(
    receipt_id: str,
    sequence: int | None = Query(None, ge=1, le=2147483647),
    auth: AuthContext = Depends(get_auth_context),
) -> OutcomeResponse:
    """Fetch the latest verified outcome, or an immutable earlier revision."""
    await _authorize(auth, receipt_id)
    try:
        return await get_outcome(receipt_id, sequence=sequence)
    except OutcomeError as exc:
        raise HTTPException(exc.status, exc.reason) from exc
