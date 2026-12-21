"""Wallet-scoped exports and operator import of independent attestations."""

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.core.auth import AuthContext, get_auth_context
from app.core.config import get_settings
from app.services.transparency import BATCH_SECONDS, attest_batch, export_batch

router = APIRouter(prefix="/v1/transparency", tags=["Transparency"])


class Attestation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    witness_signature: str = Field(min_length=88, max_length=88)
    timestamp_response: str = Field(min_length=1, max_length=131072)


def _check_period(period: int) -> None:
    if not get_settings().TRANSPARENCY_ENABLED:
        raise HTTPException(404, "transparency_disabled")
    if not 0 <= period < 2**53 or period % BATCH_SECONDS:
        raise HTTPException(422, "expected_aligned_unix_seconds")


@router.get("/batches/{period}")
async def batch(
    period: int,
    wallet_id: str | None = None,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    """Export a ten-minute batch. Missing external evidence means pending."""
    _check_period(period)
    wallet = auth.wallet_id if wallet_id is None else wallet_id
    if wallet:
        auth.require_wallet_access(wallet)
    else:
        auth.require_bootstrap_admin()
    proof = await export_batch(wallet or "", period)
    if proof is None:
        raise HTTPException(404, "checkpoint_not_found")
    return proof


@router.post("/batches/{period}/attest")
async def attest(
    period: int,
    body: Attestation,
    wallet_id: str,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, bool]:
    """Attach an independent countersignature and a DER RFC 3161 response."""
    from b2a_sdk.transparency import IncompleteProofError

    _check_period(period)
    auth.require_bootstrap_admin()
    try:
        accepted = await attest_batch(
            wallet_id, period, body.witness_signature, body.timestamp_response
        )
    except LookupError as exc:
        raise HTTPException(404, "checkpoint_not_found") from exc
    except IncompleteProofError as exc:
        raise HTTPException(503, "attestation_unavailable") from exc
    except ValueError as exc:
        raise HTTPException(422, "invalid_attestation") from exc
    if not accepted:
        raise HTTPException(409, "attestation_conflict")
    return {"accepted": True}
