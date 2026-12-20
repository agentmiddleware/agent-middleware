"""Offline verification of trust-plane receipts and permits.

A receipt or permit is portable evidence when someone can check its signature
using a public key they trust. Everything in this module therefore runs with
no network, no database, and no credential: it takes a portable bundle plus
a caller-supplied key set and answers whether the signature holds. Key
distribution and issuer identity remain the caller's trust decision.

Two rules keep that answer meaningful:

1. Every field this module reports is read out of the *signed bytes*. Nothing
   is taken from the enclosing bundle, which is unauthenticated envelope data.
   A bundle claiming ``receipt_id: X`` around a payload for ``Y`` is rejected.
2. Failure is never silently "false". An unreachable key set, an unknown key,
   and a bad signature are different situations, and a caller that cannot tell
   them apart will eventually read an outage as fraud. See
   :class:`VerificationStatus`.

Typical use::

    from b2a_sdk.receipt_verifier import verify_bundle

    result = verify_bundle(bundle, key_set)
    if result.ok:
        print(result.claims["tool"], result.claims["credits_charged"])

The only dependency beyond the standard library is ``cryptography``, installed
via the ``verify`` extra::

    pip install "amw-sdk[verify]"
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

__all__ = [
    "CANONICALIZATION",
    "VerificationError",
    "VerificationKey",
    "VerificationResult",
    "VerificationStatus",
    "canonical_json",
    "key_set_from_document",
    "verify_archived_receipt",
    "verify_bundle",
    "verify_ed25519",
    "verify_permit_bundle",
]

# The canonicalization contract these rules implement. A bundle declaring a
# different version is refused rather than verified under rules it was not
# signed with.
CANONICALIZATION = "awi-canonical-json/1"

_ED25519_RAW_LEN = 32
_ED25519_SIGNATURE_LEN = 64
_P256_ALGORITHM = "ECDSA-P256-SHA256"


class VerificationStatus(str, Enum):
    """Why verification concluded what it did.

    ``VERIFIED`` and ``INVALID`` are cryptographic claims. ``MISMATCH`` means
    the envelope, signed payload, or caller expectation disagrees despite no
    demonstrated signature failure. The remaining statuses describe missing
    input/capability and must not be reported as evidence of tampering.
    """

    VERIFIED = "verified"
    INVALID = "invalid"
    MALFORMED = "malformed"
    UNKNOWN_KEY = "unknown_key"
    # Kept for SDK compatibility. The current raw ``kid -> bytes`` key-set
    # representation cannot carry lifecycle metadata, so disabled keys are
    # filtered before verification and resolve as UNKNOWN_KEY instead.
    KEY_REVOKED = "key_revoked"
    MISMATCH = "mismatch"
    UNSUPPORTED = "unsupported"


class VerificationError(Exception):
    """Raised only for programming errors, never for a failed verification."""


@dataclass(frozen=True)
class VerificationKey:
    """A non-Ed25519 public key with its published signing algorithm."""

    alg: str
    public_key: bytes


@dataclass(frozen=True)
class VerificationResult:
    """Outcome of checking one receipt or permit bundle."""

    status: VerificationStatus
    reason: str | None = None
    receipt_id: str | None = None
    key_id: str | None = None
    #: Fields parsed out of the signed bytes. Populated only when ``ok``.
    claims: dict[str, Any] = field(default_factory=dict)
    permit_id: str | None = None

    @property
    def ok(self) -> bool:
        """True only when the signature verified over the signed bytes."""
        return self.status is VerificationStatus.VERIFIED

    @property
    def is_tampered(self) -> bool:
        """True only for a bundle that is well-formed but does not verify.

        Distinct from :attr:`ok` being False, which also covers "cannot tell".

        Deliberately narrow: this is a claim that a *signature failed*. It does
        not cover ``MISMATCH``, because ``MISMATCH`` also carries caller-
        expectation failures such as ``expected_issuer`` -- and reporting "you
        asked for a different issuer" as forgery would be the same category
        error, in the opposite direction, as reporting a missing key as
        tampering. Use :attr:`is_rejected` to decide whether to accept a
        bundle; use this only to assert that the cryptography failed.
        """
        return self.status is VerificationStatus.INVALID

    @property
    def is_rejected(self) -> bool:
        """True when the bundle must not be accepted as evidence.

        The verifier reached a verdict and the verdict is no. Covers a failed
        signature (``INVALID``) and a bundle that does not hold together
        (``MISMATCH`` -- the signature verified but the envelope, the signed
        payload, or an explicit caller expectation disagree).

        This is the property most callers want. It is distinct from ``not ok``,
        which additionally sweeps in ``UNKNOWN_KEY``, ``MALFORMED`` and
        ``UNSUPPORTED`` -- the "I cannot judge this" statuses, where the right
        response is to fetch keys or upgrade, not to allege fraud.
        """
        return self.status in (
            VerificationStatus.INVALID,
            VerificationStatus.MISMATCH,
        )


def canonical_json(payload: Any) -> str:
    """Serialize already-decoded JSON the way the trust plane signs it.

    Emission follows RFC 8785 (JCS): ECMAScript number serialization, UTF-16BE
    key order, UTF-8 strings with only the JCS escapes, no insignificant
    whitespace. This helper is for *signing* new payloads only. Verification
    never re-serializes the signed bytes: the signature covers them verbatim.
    """
    from b2a_sdk.jcs import dumps_text

    return dumps_text(payload)


def _b64decode(value: str, *, urlsafe: bool = False) -> bytes | None:
    """Strict base64 decode that returns None instead of raising."""
    if not isinstance(value, str):
        return None
    try:
        if urlsafe:
            # JWK members omit padding; restore it before decoding.
            padded = value + "=" * (-len(value) % 4)
            return base64.urlsafe_b64decode(padded)
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        return None


def _contains_invalid_unicode(value: Any) -> bool:
    """Return True when decoded JSON contains a lone Unicode surrogate."""
    pending = [value]
    while pending:
        current = pending.pop()
        if isinstance(current, str):
            try:
                current.encode("utf-8")
            except UnicodeEncodeError:
                return True
        elif isinstance(current, dict):
            pending.extend(current.keys())
            pending.extend(current.values())
        elif isinstance(current, list):
            pending.extend(current)
    return False


def key_set_from_document(document: Any) -> dict[str, bytes | VerificationKey]:
    """Extract verification keys from a ``trust-keys.json`` document.

    Ed25519 keys retain their legacy raw-byte representation. P-256 keys use
    DER SubjectPublicKeyInfo bytes and retain their algorithm tag. Keys the
    issuing plane marks ``disabled`` are dropped.
    """
    if not isinstance(document, dict):
        raise VerificationError("key set document must be a JSON object")

    entries = document.get("keys")
    if not isinstance(entries, list):
        raise VerificationError("key set document has no 'keys' list")

    keys: dict[str, bytes | VerificationKey] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        kid = entry.get("kid") or entry.get("key_id")
        if not isinstance(kid, str) or not kid:
            continue
        if entry.get("status") == "disabled":
            continue
        alg = entry.get("alg")
        if alg == _P256_ALGORITHM:
            raw = _b64decode(entry.get("public_key_b64", ""))
            # A published kid with unusable material is malformed, not absent.
            keys[kid] = VerificationKey(alg, raw or b"")
            continue
        if alg not in (None, "Ed25519"):
            continue

        # Fall through to the JWK mirror whenever the raw form is absent,
        # unreadable, or the wrong length — an empty string decodes cleanly to
        # zero bytes, so "decoded without error" is not enough to accept it.
        raw = _b64decode(entry.get("public_key_b64", ""))
        if raw is None or len(raw) != _ED25519_RAW_LEN:
            jwk = entry.get("jwk")
            if isinstance(jwk, dict) and jwk.get("crv") == "Ed25519":
                raw = _b64decode(jwk.get("x", ""), urlsafe=True)
        if raw is None or len(raw) != _ED25519_RAW_LEN:
            continue
        keys[kid] = raw
    return keys


def _load_verifier(raw_public_key: bytes):
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PublicKey,
        )
    except ImportError as exc:  # pragma: no cover - depends on install extras
        raise VerificationError(
            "Ed25519 verification requires the 'cryptography' package. "
            'Install it with: pip install "amw-sdk[verify]"'
        ) from exc
    return Ed25519PublicKey.from_public_bytes(raw_public_key)


def _verify_ed25519_signature(
    raw_public_key: bytes,
    signature: bytes,
    signing_bytes: bytes,
) -> bool:
    """Return False only for cryptography's explicit bad-signature result."""
    try:
        from cryptography.exceptions import InvalidSignature
    except ImportError as exc:  # pragma: no cover - depends on install extras
        raise VerificationError(
            "Ed25519 verification requires the 'cryptography' package. "
            'Install it with: pip install "amw-sdk[verify]"'
        ) from exc

    try:
        _load_verifier(raw_public_key).verify(signature, signing_bytes)
    except VerificationError:
        raise
    except InvalidSignature:
        return False
    except Exception as exc:
        # A backend/programming failure is not a cryptographic negative. Let
        # the caller report verifier failure rather than mislabel evidence as
        # forged.
        raise VerificationError("Ed25519 verifier failed unexpectedly") from exc
    return True


def _verify_p256_signature(
    der_public_key: bytes,
    signature: bytes,
    signing_bytes: bytes,
) -> bool | None:
    """Return None for malformed P-256 key/signature material."""
    try:
        from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
    except ImportError as exc:  # pragma: no cover - depends on install extras
        raise VerificationError(
            "P-256 verification requires the 'cryptography' package. "
            'Install it with: pip install "amw-sdk[verify]"'
        ) from exc

    try:
        public_key = serialization.load_der_public_key(der_public_key)
        decode_dss_signature(signature)
    except (ValueError, UnsupportedAlgorithm):
        return None
    if not isinstance(public_key, ec.EllipticCurvePublicKey) or not isinstance(
        public_key.curve, ec.SECP256R1
    ):
        return None
    try:
        public_key.verify(signature, signing_bytes, ec.ECDSA(hashes.SHA256()))
    except InvalidSignature:
        return False
    except Exception as exc:
        raise VerificationError("P-256 verifier failed unexpectedly") from exc
    return True


def _verify_signature_for_key(
    key: bytes | VerificationKey,
    signature: bytes,
    signing_bytes: bytes,
) -> bool | None:
    if isinstance(key, bytes):
        if len(key) != _ED25519_RAW_LEN or len(signature) != _ED25519_SIGNATURE_LEN:
            return None
        return _verify_ed25519_signature(key, signature, signing_bytes)
    if isinstance(key, VerificationKey) and key.alg == _P256_ALGORITHM:
        return _verify_p256_signature(key.public_key, signature, signing_bytes)
    return None


def verify_ed25519(
    raw_public_key: bytes,
    signature: bytes,
    signing_bytes: bytes,
) -> bool:
    """Verify one raw Ed25519 signature over ``signing_bytes``.

    Public seam for other SDK modules (e.g. the edge client's local permit
    validator) that need the same primitive :func:`verify_bundle` is built on,
    without reaching into this module's private helpers. Delegates to the
    private implementation with identical signature and behavior: returns
    ``False`` only for cryptography's explicit bad-signature result, and
    raises :class:`VerificationError` when the verifier itself is unavailable
    (``cryptography`` not installed) or fails unexpectedly — a verifier
    failure is never reported as a cryptographic negative.
    """
    return _verify_ed25519_signature(raw_public_key, signature, signing_bytes)


def _fail(
    status: VerificationStatus,
    reason: str,
    *,
    receipt_id: str | None = None,
    permit_id: str | None = None,
    key_id: str | None = None,
) -> VerificationResult:
    return VerificationResult(
        status=status,
        reason=reason,
        receipt_id=receipt_id,
        permit_id=permit_id,
        key_id=key_id,
    )


_SUMMARY_ALGORITHM = "Ed25519-sha256-envelope"


def _archived_message(kid: str, original: bytes) -> bytes | None:
    """Only the archived receipt contract permits summary signatures above 4 KiB."""
    if len(original) <= 4096:
        return None
    summary = {
        "alg": _SUMMARY_ALGORITHM,
        "kid": kid,
        "payload_sha256": hashlib.sha256(original).hexdigest(),
    }
    return canonical_json(summary).encode("utf-8")


def _verify_signed_bundle(
    bundle: Any,
    key_set: dict[str, bytes | VerificationKey],
    *,
    id_field: str,
    archived_receipt: bool = False,
    expected_issuer: str | None = None,
) -> VerificationResult:
    """Shared core behind :func:`verify_bundle` and :func:`verify_permit_bundle`.

    Receipts and permits share a signed-envelope shape and status taxonomy.
    Permit verification also checks the signed permit's required members.

    Args:
        bundle: The portable receipt or permit bundle, as a dict or JSON string.
        key_set: Mapping of key id to raw Ed25519 bytes or a tagged P-256
            public key, as produced by :func:`key_set_from_document`.
        id_field: The signed object id to verify against the envelope.
        archived_receipt: Accept legacy summary signatures for archived receipts only.
        expected_issuer: When given, the unauthenticated envelope's ``issuer``
            label must match. This catches accidental relabeling but does not
            authenticate the issuer; that requires a trusted public key.

    Returns:
        A :class:`VerificationResult`. Inspect ``status`` rather than only
        ``ok`` when the difference between "invalid" and "cannot tell"
        matters.
    """
    if isinstance(bundle, str | bytes):
        try:
            bundle = json.loads(bundle)
        except (json.JSONDecodeError, UnicodeDecodeError, RecursionError, ValueError):
            return _fail(VerificationStatus.MALFORMED, "bundle is not valid JSON")
    if not isinstance(bundle, dict):
        return _fail(VerificationStatus.MALFORMED, "bundle must be a JSON object")

    signing_input = bundle.get("signing_input")
    signature_b64 = bundle.get("signature")
    envelope_key_id = bundle.get("kid")
    if not isinstance(signing_input, str) or not signing_input:
        return _fail(VerificationStatus.MALFORMED, "bundle has no signing_input")
    if not isinstance(signature_b64, str) or not signature_b64:
        return _fail(VerificationStatus.MALFORMED, "bundle has no signature")
    if not isinstance(envelope_key_id, str) or not envelope_key_id:
        return _fail(VerificationStatus.MALFORMED, "bundle has no kid")

    if expected_issuer is not None and bundle.get("issuer") != expected_issuer:
        return _fail(
            VerificationStatus.MISMATCH,
            f"issuer mismatch: bundle claims {bundle.get('issuer')!r}",
            key_id=envelope_key_id,
        )

    # Parse the signed bytes before anything else that can decide an outcome.
    #
    # The envelope is unauthenticated: anyone on the path can edit it. Key
    # selection, algorithm, and canonicalization are therefore read from
    # signing_input, never from the envelope. Those claims are still just
    # bytes until the signature over those exact bytes holds. Judging them
    # first reported a tampered receipt as UNSUPPORTED ("this verifier is too
    # old") instead of INVALID. Envelope values are checked after the
    # signature verifies, and disagreement is MISMATCH.
    try:
        payload = json.loads(signing_input)
    except (json.JSONDecodeError, UnicodeDecodeError, RecursionError, ValueError):
        return _fail(
            VerificationStatus.MALFORMED,
            "signing_input is not valid JSON",
            key_id=envelope_key_id,
        )
    if not isinstance(payload, dict):
        return _fail(
            VerificationStatus.MALFORMED,
            "signing_input is not a JSON object",
            key_id=envelope_key_id,
        )
    if _contains_invalid_unicode(payload):
        return _fail(
            VerificationStatus.MALFORMED,
            "signing_input contains invalid Unicode text",
            key_id=envelope_key_id,
        )

    # Select the verification key by the kid inside the signed bytes. If the
    # signature then verifies, that kid is authenticated retroactively, so a
    # relabelled envelope cannot steer key selection at all.
    key_id = payload.get("kid")
    if not isinstance(key_id, str) or not key_id:
        return _fail(
            VerificationStatus.MALFORMED,
            "signed payload has no kid",
            key_id=envelope_key_id,
        )

    # Held for the check after the signature. Not authenticated yet.
    algorithm = payload.get("alg", "Ed25519")
    signed_canonicalization = payload.get("canonicalization")

    summary = (
        archived_receipt
        and id_field == "receipt_id"
        and signature_b64.startswith(_SUMMARY_ALGORITHM + ":")
    )
    if summary:
        signature_b64 = signature_b64.removeprefix(_SUMMARY_ALGORITHM + ":")
    signature = _b64decode(signature_b64)
    if signature is None:
        return _fail(
            VerificationStatus.MALFORMED,
            "signature is not valid base64",
            key_id=key_id,
        )

    raw_public_key = key_set.get(key_id)
    if raw_public_key is None:
        # The payload names a key this verifier does not hold. Normally that is
        # "cannot judge" -- but first check whether the envelope points at a
        # key we *do* hold that actually signs these bytes. If it does, the
        # bundle is provably self-contradicting (signed under one key while
        # claiming another), and that is a verdict, not a gap. Skipping this
        # would let a forger name a nonexistent kid to downgrade a detectable
        # inconsistency into "refresh your key set and try again".
        envelope_key = key_set.get(envelope_key_id) if envelope_key_id != key_id else None
        if envelope_key is not None:
            try:
                probe_bytes = signing_input.encode("utf-8")
            except UnicodeEncodeError:
                probe_bytes = None
            if summary and probe_bytes is not None:
                probe_bytes = (
                    _archived_message(envelope_key_id, probe_bytes)
                    if isinstance(envelope_key, bytes)
                    else None
                )
            if (
                probe_bytes is not None
                and _verify_signature_for_key(envelope_key, signature, probe_bytes) is True
            ):
                return _fail(
                    VerificationStatus.MISMATCH,
                    f"signed under kid {envelope_key_id!r} but the signed "
                    f"payload names kid {key_id!r}",
                    key_id=key_id,
                )
        # Not a verdict on the receipt: this verifier simply does not hold the
        # key. Refresh the key set from the issuer before drawing conclusions.
        return _fail(
            VerificationStatus.UNKNOWN_KEY,
            f"no published key for kid {key_id!r}",
            key_id=key_id,
        )
    if isinstance(raw_public_key, bytes) and len(raw_public_key) != _ED25519_RAW_LEN:
        return _fail(
            VerificationStatus.MALFORMED,
            f"public key for kid {key_id!r} is not a 32-byte Ed25519 key",
            key_id=key_id,
        )
    if isinstance(raw_public_key, bytes) and len(signature) != _ED25519_SIGNATURE_LEN:
        return _fail(
            VerificationStatus.MALFORMED,
            "signature is not a 64-byte Ed25519 signature",
            key_id=key_id,
        )

    try:
        signing_bytes = signing_input.encode("utf-8")
    except UnicodeEncodeError:
        return _fail(
            VerificationStatus.MALFORMED,
            "signing_input is not valid UTF-8 text",
            key_id=key_id,
        )

    if summary:
        if not isinstance(raw_public_key, bytes):
            return _fail(VerificationStatus.MALFORMED, "summary requires Ed25519", key_id=key_id)
        message = _archived_message(key_id, signing_bytes)
        if message is None:
            return _fail(
                VerificationStatus.MISMATCH, "summary requires more than 4096 bytes", key_id=key_id
            )
        signing_bytes = message

    # The signature covers the original bytes or their exact signed digest.
    # Re-serializing the parsed
    # object here would silently "fix" a payload whose bytes were altered in a
    # way that survives a JSON round trip, so the original string is used.
    signature_valid = _verify_signature_for_key(raw_public_key, signature, signing_bytes)
    if signature_valid is None:
        return _fail(
            VerificationStatus.MALFORMED,
            "public key or signature is not valid for its published algorithm",
            key_id=key_id,
        )
    if not signature_valid:
        return _fail(
            VerificationStatus.INVALID,
            "signature does not verify over signing_input",
            key_id=key_id,
        )

    # The signature held under the published key's algorithm. Receipt v0.1
    # accepts Ed25519 only; a genuine P-256 signature can now be identified
    # as unsupported without mistaking it for a malformed Ed25519 signature.
    if algorithm != "Ed25519":
        return _fail(
            VerificationStatus.UNSUPPORTED,
            f"unsupported signature algorithm: {algorithm!r}",
            key_id=key_id,
        )
    if isinstance(raw_public_key, VerificationKey):
        return _fail(
            VerificationStatus.UNSUPPORTED,
            f"unsupported verification key algorithm: {raw_public_key.alg!r}",
            key_id=key_id,
        )
    if isinstance(signed_canonicalization, str) and signed_canonicalization != CANONICALIZATION:
        return _fail(
            VerificationStatus.UNSUPPORTED,
            f"unsupported canonicalization: {signed_canonicalization!r} (this "
            f"verifier implements {CANONICALIZATION!r})",
            key_id=key_id,
        )

    # The signature holds, so the signed payload is now authenticated ground
    # truth. Every envelope value that claims to describe it is checked against
    # it here. Disagreement is a finding about the bundle -- MISMATCH -- never
    # UNSUPPORTED, because at this point the verifier demonstrably *could*
    # judge the evidence.
    if envelope_key_id != key_id:
        return _fail(
            VerificationStatus.MISMATCH,
            "bundle names a different kid than the signed payload",
            key_id=key_id,
        )

    envelope_algorithm = bundle.get("alg", "Ed25519")
    if envelope_algorithm != algorithm:
        return _fail(
            VerificationStatus.MISMATCH,
            f"bundle claims algorithm {envelope_algorithm!r} but the signed "
            f"payload declares {algorithm!r}",
            key_id=key_id,
        )

    envelope_canonicalization = bundle.get("canonicalization", CANONICALIZATION)
    expected_canonicalization = (
        signed_canonicalization if isinstance(signed_canonicalization, str) else CANONICALIZATION
    )
    if envelope_canonicalization != expected_canonicalization:
        return _fail(
            VerificationStatus.MISMATCH,
            f"bundle claims canonicalization {envelope_canonicalization!r} but "
            f"the signed payload verifies under {expected_canonicalization!r}",
            key_id=key_id,
        )

    # payload_hash is advisory and never recomputed here. The signature check
    # above already covers signing_input verbatim, payload_hash included, so
    # any edit to the signed bytes is INVALID. Re-serializing the parsed
    # payload would reject genuine receipts: JSON numbers do not round-trip
    # across languages (the gateway signs floats such as 1 and 0.00004 under JCS, and
    # integers above 2^53 lose precision in some parsers).
    object_id = payload.get(id_field)
    if not isinstance(object_id, str) or not object_id:
        return _fail(
            VerificationStatus.MALFORMED,
            f"signed payload has no {id_field}",
            key_id=key_id,
        )

    if id_field == "permit_id":
        string_fields = (
            "issuer_wallet_id",
            "subject_wallet_id",
            "max_credits",
            "issued_at",
            "expires_at",
            "nonce",
            "payload_hash",
        )
        if (
            any(not isinstance(payload.get(name), str) for name in string_fields)
            or "receipt_id" in payload
            or "subject_key_id" not in payload
            or (
                payload["subject_key_id"] is not None
                and not isinstance(payload["subject_key_id"], str)
            )
            or any(
                not isinstance(payload.get(name), list)
                or any(not isinstance(item, str) for item in payload[name])
                for name in ("scopes", "allowed_tools")
            )
            or payload.get("status") != "active"
        ):
            return _fail(
                VerificationStatus.MALFORMED,
                "signed payload is not a permit",
                key_id=key_id,
            )

    # Envelope fields are unauthenticated. If the bundle advertises an id
    # other than the signed one, whoever presented it is describing the
    # evidence incorrectly — refuse rather than quietly trusting the signed
    # value and letting the mismatch pass unnoticed.
    envelope_object_id = bundle.get(id_field)
    if envelope_object_id is not None and envelope_object_id != object_id:
        if id_field == "permit_id":
            return _fail(
                VerificationStatus.MISMATCH,
                f"bundle {id_field} does not match the signed {id_field}",
                permit_id=object_id,
                key_id=key_id,
            )
        return _fail(
            VerificationStatus.MISMATCH,
            f"bundle {id_field} does not match the signed {id_field}",
            receipt_id=object_id,
            key_id=key_id,
        )

    if id_field == "permit_id":
        return VerificationResult(
            status=VerificationStatus.VERIFIED,
            permit_id=object_id,
            key_id=key_id,
            claims=payload,
        )
    return VerificationResult(
        status=VerificationStatus.VERIFIED,
        receipt_id=object_id,
        key_id=key_id,
        claims=payload,
    )


def verify_bundle(
    bundle: Any,
    key_set: dict[str, bytes | VerificationKey],
    *,
    expected_issuer: str | None = None,
) -> VerificationResult:
    """Verify a portable receipt bundle against published public keys.

    Args:
        bundle: The object returned by ``GET /v1/receipts/{id}/portable``,
            either as a dict or a JSON string.
        key_set: Mapping of key id to raw Ed25519 bytes or a tagged P-256
            public key, as
            produced by :func:`key_set_from_document`.
        expected_issuer: When given, the unauthenticated envelope's ``issuer``
            label must match. This catches accidental relabeling but does not
            authenticate the issuer; that requires a trusted public key.

    Returns:
        A :class:`VerificationResult`. Inspect ``status`` rather than only
        ``ok`` when the difference between "invalid" and "cannot tell"
        matters.
    """
    return _verify_signed_bundle(
        bundle, key_set, id_field="receipt_id", expected_issuer=expected_issuer
    )


def verify_archived_receipt(
    bundle: Any,
    key_set: dict[str, bytes | VerificationKey],
    *,
    expected_issuer: str | None = None,
) -> VerificationResult:
    """Check a receipt issued under the archived summary-signature contract.

    Choose this path from trusted issuer policy before inspecting the bundle.
    Never retry a rejected current-format receipt with this verifier.
    """
    return _verify_signed_bundle(
        bundle,
        key_set,
        id_field="receipt_id",
        expected_issuer=expected_issuer,
        archived_receipt=True,
    )


def verify_permit_bundle(
    bundle: Any,
    key_set: dict[str, bytes | VerificationKey],
    *,
    expected_issuer: str | None = None,
) -> VerificationResult:
    """Verify a portable permit bundle against published public keys.

    Same envelope shape and status taxonomy as :func:`verify_bundle`, with
    ``permit_id`` in place of ``receipt_id``. The verified id is reported on
    :attr:`VerificationResult.permit_id`. Like receipts, this checks the
    signature only: expiry and revocation are enforced by the gateway at
    validation time, so a verified permit must still be rechecked live
    before it is honored.
    """
    return _verify_signed_bundle(
        bundle, key_set, id_field="permit_id", expected_issuer=expected_issuer
    )
