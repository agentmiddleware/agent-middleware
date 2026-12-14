"""Compact Verifiable Intent issuance and constraint checks for the demo.

Faithfulness notes (Verifiable Intent draft v0.1):

* Constraint types ``mandate.checkout.allowed_merchants`` and
  ``mandate.payment.amount_range`` match
  ``spec/constraints.md`` sections 4.1 and 4.4 (amount in integer minor units).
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
import binascii
import copy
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

_MANDATE_REQUIRED_KEYS = frozenset(
    {
        "intent_id",
        "mode",
        "prompt_summary",
        "checkout_constraints",
        "payment_constraints",
        "iat",
        "exp",
        "vct_checkout",
        "vct_payment",
    }
)


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(value: str) -> bytes:
    """Decode canonical base64url (no padding, URL alphabet only).

    Rejects ``+``, ``/``, ``=``, and any spelling that does not round-trip
    through :func:`_b64url_encode`.
    """
    if not isinstance(value, str) or not value:
        raise ValueError("base64url value must be a non-empty string")
    if any(ch in value for ch in "+/="):
        raise ValueError("non-canonical base64url spelling")
    padding = "=" * (-len(value) % 4)
    raw = base64.urlsafe_b64decode(value + padding)
    if _b64url_encode(raw) != value:
        raise ValueError("non-canonical base64url spelling")
    return raw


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
    """Return False for any malformed encoding or cryptographic failure."""
    try:
        if not isinstance(signature_b64, str):
            return False
        raw = _b64url_decode(signature_b64)
        if len(raw) != 64:
            return False
        r = int.from_bytes(raw[:32], "big")
        s = int.from_bytes(raw[32:], "big")
        der = encode_dss_signature(r, s)
        _public_key_from_jwk(public_jwk).verify(der, payload, ec.ECDSA(hashes.SHA256()))
    except (
        InvalidSignature,
        KeyError,
        ValueError,
        TypeError,
        binascii.Error,
        OverflowError,
    ):
        return False
    return True


def _require_str(value: Any, field_name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be a string")
    return value


def _require_int(value: Any, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{field_name} must be an integer")
    return value


def _require_list(value: Any, field_name: str) -> list[Any]:
    if not isinstance(value, list):
        raise TypeError(f"{field_name} must be a list")
    return value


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

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> IntentMandate:
        """Parse a mandate object with no type coercion or default fill-in.

        Unknown fields, missing required fields, and invalid field types are
        rejected so a modified wire object cannot round-trip into the signed
        shape silently.
        """
        if not isinstance(raw, dict):
            raise TypeError("mandate must be an object")
        keys = set(raw.keys())
        missing = _MANDATE_REQUIRED_KEYS - keys
        if missing:
            raise ValueError(f"mandate missing fields: {sorted(missing)}")
        extra = keys - _MANDATE_REQUIRED_KEYS
        if extra:
            raise ValueError(f"mandate has unknown fields: {sorted(extra)}")
        return cls(
            intent_id=_require_str(raw["intent_id"], "intent_id"),
            mode=_require_str(raw["mode"], "mode"),
            prompt_summary=_require_str(raw["prompt_summary"], "prompt_summary"),
            checkout_constraints=_require_list(
                raw["checkout_constraints"], "checkout_constraints"
            ),
            payment_constraints=_require_list(
                raw["payment_constraints"], "payment_constraints"
            ),
            iat=_require_int(raw["iat"], "iat"),
            exp=_require_int(raw["exp"], "exp"),
            vct_checkout=_require_str(raw["vct_checkout"], "vct_checkout"),
            vct_payment=_require_str(raw["vct_payment"], "vct_payment"),
        )


@dataclass
class SignedIntent:
    mandate: IntentMandate
    holder_jwk: dict[str, str]
    alg: str
    signature: str
    signing_input_sha256: str
    # Exact mandate object that was (or must be) signed. Verification uses this
    # received payload, never a rebuilt dataclass dump.
    mandate_payload: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "mandate": copy.deepcopy(self.mandate_payload),
            "holder_jwk": self.holder_jwk,
            "alg": self.alg,
            "signature": self.signature,
            "signing_input_sha256": self.signing_input_sha256,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> SignedIntent:
        if not isinstance(raw, dict):
            raise TypeError("signed intent must be an object")
        mandate_raw = raw.get("mandate")
        if not isinstance(mandate_raw, dict):
            raise TypeError("mandate must be an object")
        # Freeze the received mandate JSON before any conversion so verification
        # can bind the signature to the bytes as sent.
        mandate_payload = copy.deepcopy(mandate_raw)
        mandate = IntentMandate.from_dict(mandate_payload)
        holder_jwk = raw.get("holder_jwk")
        if not isinstance(holder_jwk, dict):
            raise TypeError("holder_jwk must be an object")
        return cls(
            mandate=mandate,
            holder_jwk={str(k): str(v) for k, v in holder_jwk.items()},
            alg=_require_str(raw.get("alg"), "alg"),
            signature=_require_str(raw.get("signature"), "signature"),
            signing_input_sha256=_require_str(
                raw.get("signing_input_sha256"), "signing_input_sha256"
            ),
            mandate_payload=mandate_payload,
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


def _signed_mandate(signed: SignedIntent) -> IntentMandate:
    """Parse constraints and validity only from the signed mandate payload."""
    return IntentMandate.from_dict(copy.deepcopy(signed.mandate_payload))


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
    # Freeze caller inputs so later mutation cannot widen the signed allowlist.
    frozen_merchants = copy.deepcopy(allowed_merchants)
    mandate = IntentMandate(
        intent_id=f"vi-intent-{secrets.token_hex(8)}",
        mode="autonomous",
        prompt_summary=prompt_summary,
        checkout_constraints=[
            {
                "type": ALLOWED_MERCHANTS,
                "allowed": frozen_merchants,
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
    mandate_payload = copy.deepcopy(mandate.to_dict())
    # Rebuild the in-memory mandate from the frozen payload so both views share
    # no live references with the caller's objects.
    mandate = IntentMandate.from_dict(copy.deepcopy(mandate_payload))
    signing_input = canonical_json(mandate_payload)
    signature = _es256_sign(signing_input, key)
    signed = SignedIntent(
        mandate=mandate,
        holder_jwk=public_jwk_from_key(key),
        alg="ES256",
        signature=signature,
        signing_input_sha256=hashlib.sha256(signing_input).hexdigest(),
        mandate_payload=mandate_payload,
    )
    return signed, key


def verify_signed_intent(
    signed: SignedIntent,
    *,
    trusted_holder_jwk: dict[str, str] | None = None,
    now: int | None = None,
) -> ConstraintCheckResult:
    """Verify the ES256 signature and basic temporal bounds on the intent.

    The digest, signature, and validity window bind to
    ``signed.mandate_payload`` (the received mandate JSON), not a mutable
    in-memory ``mandate`` object. Callers that pin ``trusted_holder_jwk`` keep
    the user key outside agent-controlled tool arguments so a replacement
    mandate cannot swap in its own key.
    """
    result = ConstraintCheckResult()
    current = int(time.time()) if now is None else now
    if trusted_holder_jwk is not None and signed.holder_jwk != trusted_holder_jwk:
        result.satisfied = False
        result.violations.append("holder_jwk does not match trusted user key")
        return result
    verify_jwk = trusted_holder_jwk or signed.holder_jwk
    # Verify the received mandate JSON as sent, before conversion effects.
    signing_input = canonical_json(signed.mandate_payload)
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
    try:
        mandate = _signed_mandate(signed)
    except (TypeError, ValueError) as exc:
        result.satisfied = False
        result.violations.append(f"invalid signed mandate payload: {exc}")
        return result
    if current < mandate.iat:
        result.satisfied = False
        result.violations.append("intent not yet valid")
        return result
    if current >= mandate.exp:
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
    """Check fulfillment against intent constraints (constraints.md section 4).

    Constraint lists and expiry come only from the signed ``mandate_payload``,
    never from a separately mutated ``signed.mandate`` object.
    """
    result = verify_signed_intent(signed, trusted_holder_jwk=trusted_holder_jwk)
    if not result.satisfied:
        return result

    try:
        mandate = _signed_mandate(signed)
    except (TypeError, ValueError) as exc:
        result.satisfied = False
        result.violations.append(f"invalid signed mandate payload: {exc}")
        return result

    payload = fulfillment.to_dict()
    for constraint in mandate.checkout_constraints:
        ctype = constraint.get("type")
        if ctype == ALLOWED_MERCHANTS:
            _check_allowed_merchants(constraint, payload, result)
        else:
            result.satisfied = False
            result.violations.append(f"unsupported checkout constraint: {ctype}")

    for constraint in mandate.payment_constraints:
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
    currency = constraint.get("currency")
    if not isinstance(currency, str) or not currency:
        result.satisfied = False
        result.violations.append("Constraint currency must be a non-empty string")
        return
    fulfillment_currency = payment_amount.get("currency")
    if not isinstance(fulfillment_currency, str) or not fulfillment_currency:
        result.satisfied = False
        result.violations.append("Missing currency in fulfillment payment_amount")
        return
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
