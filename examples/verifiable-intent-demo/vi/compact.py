"""Compact Verifiable Intent issuance and constraint checks for the demo.

Faithfulness notes (Verifiable Intent draft v0.1):

* Constraint types ``mandate.checkout.allowed_merchants`` and
  ``mandate.payment.amount_range`` match
  ``spec/constraints.md`` sections 4.1 and 4.5 (amount in integer minor units).
* Fulfillment fields ``merchant`` and ``payment_amount`` match the fulfillment
  model in ``spec/constraints.md`` section 2.4.
* Signing uses ES256 over P-256, matching the reference implementation crypto
  in ``src/verifiable_intent/crypto/signing.py``.

Simplifications (documented in the example README Limitations):

* Full SD-JWT selective disclosure and the L1 to L3 credential chain are omitted.
* The signed object is a compact IntentMandate carrying the L2 constraint
  vocabulary, not a KB-SD-JWT serialization.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from dataclasses import asdict, dataclass, field
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import (
    decode_dss_signature,
    encode_dss_signature,
)

ALLOWED_MERCHANTS = "mandate.checkout.allowed_merchants"
AMOUNT_RANGE = "mandate.payment.amount_range"


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def _int_to_b64url(n: int, length: int = 32) -> str:
    return _b64url_encode(n.to_bytes(length, "big"))


def _b64url_to_int(value: str) -> int:
    return int.from_bytes(_b64url_decode(value), "big")


def canonical_json(value: Any) -> bytes:
    """Stable UTF-8 JSON bytes for signing and digests."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def public_jwk_from_key(
    key: ec.EllipticCurvePrivateKey | ec.EllipticCurvePublicKey,
) -> dict[str, str]:
    pub = key.public_key() if isinstance(key, ec.EllipticCurvePrivateKey) else key
    numbers = pub.public_numbers()
    return {
        "kty": "EC",
        "crv": "P-256",
        "x": _int_to_b64url(numbers.x),
        "y": _int_to_b64url(numbers.y),
    }


def _public_key_from_jwk(jwk: dict[str, str]) -> ec.EllipticCurvePublicKey:
    numbers = ec.EllipticCurvePublicNumbers(
        _b64url_to_int(jwk["x"]),
        _b64url_to_int(jwk["y"]),
        ec.SECP256R1(),
    )
    return numbers.public_key()


def _es256_sign(payload: bytes, private_key: ec.EllipticCurvePrivateKey) -> str:
    der_sig = private_key.sign(payload, ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der_sig)
    return _b64url_encode(r.to_bytes(32, "big") + s.to_bytes(32, "big"))


def _es256_verify(
    payload: bytes, signature_b64: str, public_jwk: dict[str, str]
) -> bool:
    raw = _b64url_decode(signature_b64)
    if len(raw) != 64:
        return False
    r = int.from_bytes(raw[:32], "big")
    s = int.from_bytes(raw[32:], "big")
    der = encode_dss_signature(r, s)
    try:
        _public_key_from_jwk(public_jwk).verify(der, payload, ec.ECDSA(hashes.SHA256()))
    except (InvalidSignature, KeyError, ValueError):
        return False
    return True


@dataclass
class IntentMandate:
    """Compact autonomous-mode intent carrying VI L2 constraint types."""

    intent_id: str
    mode: str
    prompt_summary: str
    checkout_constraints: list[dict[str, Any]]
    payment_constraints: list[dict[str, Any]]
    iat: int
    exp: int
    vct_checkout: str = "mandate.checkout.open.1"
    vct_payment: str = "mandate.payment.open.1"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SignedIntent:
    mandate: IntentMandate
    holder_jwk: dict[str, str]
    alg: str
    signature: str
    signing_input_sha256: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "mandate": self.mandate.to_dict(),
            "holder_jwk": self.holder_jwk,
            "alg": self.alg,
            "signature": self.signature,
            "signing_input_sha256": self.signing_input_sha256,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> SignedIntent:
        mandate_raw = raw["mandate"]
        mandate = IntentMandate(
            intent_id=str(mandate_raw["intent_id"]),
            mode=str(mandate_raw["mode"]),
            prompt_summary=str(mandate_raw["prompt_summary"]),
            checkout_constraints=list(mandate_raw["checkout_constraints"]),
            payment_constraints=list(mandate_raw["payment_constraints"]),
            iat=int(mandate_raw["iat"]),
            exp=int(mandate_raw["exp"]),
            vct_checkout=str(
                mandate_raw.get("vct_checkout", "mandate.checkout.open.1")
            ),
            vct_payment=str(mandate_raw.get("vct_payment", "mandate.payment.open.1")),
        )
        return cls(
            mandate=mandate,
            holder_jwk=dict(raw["holder_jwk"]),
            alg=str(raw["alg"]),
            signature=str(raw["signature"]),
            signing_input_sha256=str(raw["signing_input_sha256"]),
        )


@dataclass
class Fulfillment:
    """L3-derived fulfillment fields used by constraint checks (constraints.md 2.4)."""

    merchant: dict[str, Any]
    payment_amount: dict[str, Any]
    payee: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "merchant": self.merchant,
            "payment_amount": self.payment_amount,
        }
        if self.payee is not None:
            payload["payee"] = self.payee
        return payload


@dataclass
class ConstraintCheckResult:
    satisfied: bool = True
    violations: list[str] = field(default_factory=list)
    checked: list[str] = field(default_factory=list)


def issue_intent(
    *,
    prompt_summary: str,
    allowed_merchants: list[dict[str, str]],
    currency: str,
    min_amount: int,
    max_amount: int,
    lifetime_seconds: int = 3600,
    private_key: ec.EllipticCurvePrivateKey | None = None,
) -> tuple[SignedIntent, ec.EllipticCurvePrivateKey]:
    """Create a compact signed intent with merchant and amount constraints."""
    key = private_key or ec.generate_private_key(ec.SECP256R1())
    now = int(time.time())
    mandate = IntentMandate(
        intent_id=f"vi-intent-{secrets.token_hex(8)}",
        mode="autonomous",
        prompt_summary=prompt_summary,
        checkout_constraints=[
            {
                "type": ALLOWED_MERCHANTS,
                "allowed": allowed_merchants,
            }
        ],
        payment_constraints=[
            {
                "type": AMOUNT_RANGE,
                "currency": currency,
                "min": min_amount,
                "max": max_amount,
            }
        ],
        iat=now,
        exp=now + lifetime_seconds,
    )
    signing_input = canonical_json(mandate.to_dict())
    signature = _es256_sign(signing_input, key)
    signed = SignedIntent(
        mandate=mandate,
        holder_jwk=public_jwk_from_key(key),
        alg="ES256",
        signature=signature,
        signing_input_sha256=hashlib.sha256(signing_input).hexdigest(),
    )
    return signed, key


def verify_signed_intent(
    signed: SignedIntent,
    *,
    trusted_holder_jwk: dict[str, str] | None = None,
    now: int | None = None,
) -> ConstraintCheckResult:
    """Verify the ES256 signature and basic temporal bounds on the intent.

    When ``trusted_holder_jwk`` is supplied, the mandate must present that
    exact public key. Callers should pin the user key outside agent-controlled
    tool arguments so a replacement mandate cannot swap in its own key.
    """
    result = ConstraintCheckResult()
    current = int(time.time()) if now is None else now
    if trusted_holder_jwk is not None and signed.holder_jwk != trusted_holder_jwk:
        result.satisfied = False
        result.violations.append("holder_jwk does not match trusted user key")
        return result
    verify_jwk = trusted_holder_jwk or signed.holder_jwk
    signing_input = canonical_json(signed.mandate.to_dict())
    digest = hashlib.sha256(signing_input).hexdigest()
    if digest != signed.signing_input_sha256:
        result.satisfied = False
        result.violations.append("signing_input digest mismatch")
        return result
    if signed.alg != "ES256":
        result.satisfied = False
        result.violations.append(f"unsupported alg: {signed.alg}")
        return result
    if not _es256_verify(signing_input, signed.signature, verify_jwk):
        result.satisfied = False
        result.violations.append("ES256 signature invalid")
        return result
    if current < signed.mandate.iat:
        result.satisfied = False
        result.violations.append("intent not yet valid")
        return result
    if current >= signed.mandate.exp:
        result.satisfied = False
        result.violations.append("intent expired")
        return result
    result.checked.append("intent_signature")
    result.checked.append("intent_validity_window")
    if trusted_holder_jwk is not None:
        result.checked.append("trusted_holder_jwk")
    return result


def _merchant_matches(candidate: dict[str, Any], target: dict[str, Any]) -> bool:
    if not isinstance(candidate, dict) or not isinstance(target, dict):
        return False
    c_id = candidate.get("id")
    t_id = target.get("id")
    # If either side carries an id, both must present the same non-empty id.
    # An empty fulfillment id must not fall through to name/website matching.
    if c_id or t_id:
        return bool(c_id) and bool(t_id) and c_id == t_id
    return (
        candidate.get("name") == target.get("name")
        and bool(candidate.get("name"))
        and candidate.get("website") == target.get("website")
        and bool(candidate.get("website"))
    )


def check_constraints(
    signed: SignedIntent,
    fulfillment: Fulfillment,
    *,
    trusted_holder_jwk: dict[str, str] | None = None,
) -> ConstraintCheckResult:
    """Check fulfillment against intent constraints (constraints.md section 4)."""
    result = verify_signed_intent(signed, trusted_holder_jwk=trusted_holder_jwk)
    if not result.satisfied:
        return result

    payload = fulfillment.to_dict()
    for constraint in signed.mandate.checkout_constraints:
        ctype = constraint.get("type")
        if ctype == ALLOWED_MERCHANTS:
            _check_allowed_merchants(constraint, payload, result)
        else:
            result.satisfied = False
            result.violations.append(f"unsupported checkout constraint: {ctype}")

    for constraint in signed.mandate.payment_constraints:
        ctype = constraint.get("type")
        if ctype == AMOUNT_RANGE:
            _check_amount_range(constraint, payload, result)
        else:
            result.satisfied = False
            result.violations.append(f"unsupported payment constraint: {ctype}")

    return result


def _check_allowed_merchants(
    constraint: dict[str, Any],
    fulfillment: dict[str, Any],
    result: ConstraintCheckResult,
) -> None:
    result.checked.append(ALLOWED_MERCHANTS)
    merchant = fulfillment.get("merchant", {})
    if not isinstance(merchant, dict) or not merchant:
        result.satisfied = False
        result.violations.append("Missing or invalid merchant in fulfillment")
        return
    allowed = constraint.get("allowed")
    if not isinstance(allowed, list) or not allowed:
        result.satisfied = False
        result.violations.append(
            "mandate.checkout.allowed_merchants constraint missing required 'allowed' field"
        )
        return
    if not any(
        _merchant_matches(entry, merchant)
        for entry in allowed
        if isinstance(entry, dict)
    ):
        result.satisfied = False
        result.violations.append(
            f"Merchant {merchant.get('name', '')} (id={merchant.get('id', '')}) "
            "not in allowed merchants"
        )


def _check_amount_range(
    constraint: dict[str, Any],
    fulfillment: dict[str, Any],
    result: ConstraintCheckResult,
) -> None:
    result.checked.append(AMOUNT_RANGE)
    payment_amount = fulfillment.get("payment_amount")
    if not isinstance(payment_amount, dict) or not payment_amount:
        result.satisfied = False
        result.violations.append("Missing or invalid payment_amount in fulfillment")
        return
    amount_raw = payment_amount.get("amount")
    if amount_raw is None:
        result.satisfied = False
        result.violations.append("Missing amount in fulfillment payment_amount")
        return
    if isinstance(amount_raw, bool) or not isinstance(amount_raw, int):
        result.satisfied = False
        result.violations.append(
            f"Invalid amount: must be an integer, got {type(amount_raw).__name__}"
        )
        return
    currency = constraint.get("currency", "USD")
    fulfillment_currency = payment_amount.get("currency", currency)
    if fulfillment_currency != currency:
        result.satisfied = False
        result.violations.append(
            f"Currency mismatch: expected {currency}, got {fulfillment_currency}"
        )
    min_amount = constraint.get("min")
    max_amount = constraint.get("max")
    if min_amount is not None:
        if isinstance(min_amount, bool) or not isinstance(min_amount, int):
            result.satisfied = False
            result.violations.append("Constraint min must be an integer")
            return
        if amount_raw < min_amount:
            result.satisfied = False
            result.violations.append(
                f"Amount below minimum: {amount_raw} < {min_amount} {currency}"
            )
    if max_amount is not None:
        if isinstance(max_amount, bool) or not isinstance(max_amount, int):
            result.satisfied = False
            result.violations.append("Constraint max must be an integer")
            return
        if amount_raw > max_amount:
            result.satisfied = False
            result.violations.append(
                f"Amount exceeds maximum: {amount_raw} > {max_amount} {currency}"
            )
