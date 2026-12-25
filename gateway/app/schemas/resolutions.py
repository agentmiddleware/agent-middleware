"""Public wire shape for signed receipt resolutions."""

from __future__ import annotations

import json
from typing import Literal, cast

from pydantic import BaseModel

from app.core.config import receipt_issuer
from app.db.models import ReceiptResolutionModel
from app.services.signing_keys import RECEIPT_CANONICALIZATION


class ResolutionCreateRequest(BaseModel):
    outcome: Literal["confirmed_success", "confirmed_not_delivered"]
    # When true with confirmed_not_delivered, clears a stranded
    # wire_send_started_at on a parked delivery_uncertain attempt so a dead
    # worker cannot block refund forever. Does not unlock by stamp age alone;
    # a still-claimed attempt is refused. Audited on the settle request.
    abandon_in_flight_send: bool = False


class ResolutionResponse(BaseModel):
    version: Literal["resolution-v0.1"]
    issuer: str
    resolution_id: str
    receipt_id: str
    wallet_id: str
    sequence: int
    prev_hash: str | None
    receipt_hash: str
    outcome: Literal["confirmed_success", "confirmed_not_delivered"]
    created_at: str
    payload_hash: str
    resolution_hash: str
    signing_input: str
    signature: str
    alg: Literal["Ed25519"] = "Ed25519"
    kid: str
    canonicalization: str = RECEIPT_CANONICALIZATION
    keys_url: str = "/.well-known/trust-keys.json"


class ResolutionListResponse(BaseModel):
    records: list[ResolutionResponse]
    total: int
    limit: int
    offset: int
    has_more: bool
    next_offset: int | None


def resolution_to_response(model: ReceiptResolutionModel) -> ResolutionResponse:
    signed = json.loads(model.signing_input)
    return ResolutionResponse(
        version=signed["version"],
        issuer=receipt_issuer(),
        resolution_id=model.resolution_id,
        receipt_id=model.receipt_id,
        wallet_id=model.wallet_id,
        sequence=model.sequence,
        prev_hash=model.prev_hash,
        receipt_hash=model.receipt_hash,
        outcome=cast(
            Literal["confirmed_success", "confirmed_not_delivered"], model.outcome
        ),
        created_at=signed["created_at"],
        payload_hash=model.payload_hash,
        resolution_hash=model.resolution_hash,
        signing_input=model.signing_input,
        signature=model.signature,
        kid=model.signature_key_id,
    )
