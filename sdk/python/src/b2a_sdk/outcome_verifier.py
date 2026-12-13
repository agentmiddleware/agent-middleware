"""Offline verification of AMW's observation and its original portable receipt.

Verification authenticates the gateway's statement. It does not independently
attest that a provider or a self-report was truthful.
"""

from __future__ import annotations

import base64
import hashlib
from typing import Any

from .receipt_verifier import (
    VerificationKey,
    VerificationResult,
    VerificationStatus,
    canonical_json,
    verify_bundle,
)


def verify_outcome(
    outcome: dict[str, Any],
    receipt: dict[str, Any],
    key_set: dict[str, bytes | VerificationKey],
) -> VerificationResult:
    """Authenticate both signatures, the signed mirrors and the operation link."""
    if not isinstance(outcome, dict) or not isinstance(receipt, dict):
        return VerificationResult(VerificationStatus.MALFORMED, "expected two bundles")
    original = verify_bundle(receipt, key_set)
    if not original.ok:
        return original
    signature = outcome.get("signature")
    try:
        if not isinstance(signature, str) or len(signature) != 86:
            raise ValueError
        raw = base64.b64decode(signature + "==", altchars=b"-_", validate=True)
        if base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=") != signature:
            raise ValueError
    except ValueError:
        return VerificationResult(VerificationStatus.MALFORMED, "invalid outcome signature")
    # The receipt verifier consumes standard base64. The signed bytes stay exact.
    checked = verify_bundle(
        {**outcome, "signature": base64.b64encode(raw).decode("ascii")}, key_set
    )
    if not checked.ok:
        return checked
    claims = checked.claims
    constraints = original.claims.get("constraints_evaluated")
    if not isinstance(constraints, dict) or claims.get("version") != "outcome-v1":
        return VerificationResult(VerificationStatus.MISMATCH, "unbound or unsupported outcome")
    expected = {
        "receipt_id": original.receipt_id,
        "receipt_digest": hashlib.sha256(receipt["signing_input"].encode()).hexdigest(),
        "wallet_id": original.claims.get("wallet_id"),
        "tool": original.claims.get("tool"),
        "invocation_id": original.claims.get("idempotency_record_id"),
        "effect_contract_ref": constraints.get("outcome_contract"),
        "business_operation_id": constraints.get("business_operation_id"),
        "intended_effect_digest": constraints.get("intended_effect_digest"),
    }
    if any(not value or claims.get(key) != value for key, value in expected.items()) or any(
        claims.get(key) != constraints.get(key) for key in ("intent_ref", "execution_ref")
    ):
        return VerificationResult(VerificationStatus.MISMATCH, "receipt binding mismatch")
    try:
        payload = {k: v for k, v in claims.items() if k != "payload_hash"}
        digest = hashlib.sha256(canonical_json(payload).encode()).hexdigest()
        mirrors = {k: outcome[k] for k in claims}
        if (
            claims.get("alg") != "Ed25519"
            or digest != claims.get("payload_hash")
            or canonical_json(claims) != outcome["signing_input"]
            or canonical_json(mirrors) != outcome["signing_input"]
        ):
            return VerificationResult(VerificationStatus.MISMATCH, "signed outcome mismatch")
    except (ValueError, KeyError, TypeError, RecursionError):
        return VerificationResult(VerificationStatus.MALFORMED, "invalid outcome fields")
    return checked
