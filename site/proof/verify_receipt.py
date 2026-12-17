#!/usr/bin/env python3
"""Standalone offline verifier for one Agent Middleware API receipt bundle.

What it checks: that the Ed25519 signature in the bundle verifies over the
bundle's `signing_input` bytes with the public key named by the signed `kid`,
that the envelope around those bytes agrees with them, that an optional
expected issuer label matches, and treats an embedded `payload_hash` as advisory (already covered by the
signature over signing_input). Exit 0 means verified, 1 means the bundle is well-formed
but does not hold together (bad signature or contradicting envelope - treat
as tampered), 2 means verification could not run (unknown key, malformed
input, bad usage).

A signature tagged `Ed25519-sha256-envelope:<base64>` (used for signing
inputs over 4096 bytes) is plain Ed25519 over the canonical JSON of
{"alg": "Ed25519-sha256-envelope", "kid": <kid>, "payload_sha256": <hex
SHA-256 of signing_input>}; it is accepted only above that threshold, so a
small receipt has one valid signature form. Any other tag is
malformed.

What it does NOT prove: exit 0 proves the receipt matches the key snapshot
you supplied. It does not authenticate who supplied that snapshot - fetch the
keys once over a channel you trust, or pin them out of band, before relying
on issuer identity. It signs hashes, not content: the signature covers
SHA-256 hashes of the request and the tool's response, never the response
body itself, and it says nothing about whether the tool's output was
correct.

This script is deliberately offline: Python 3.9+ standard library plus the
`cryptography` package, plus the sibling `jcs.py` RFC 8785 helper published
alongside it on /proof/. It imports nothing from the gateway or its SDK, and
it never makes a network call - the key set must already be on disk (pass
--keys). Download both Python files into the same directory. Usage:

    python3 -m pip install cryptography
    python3 verify_receipt.py --bundle receipt.json --keys trust-keys.json \
        --expect-issuer https://api.thisisatest.tech
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import json
import sys
from typing import NamedTuple

CANONICALIZATION = "awi-canonical-json/1"
ED25519_RAW_LEN = 32
ED25519_SIGNATURE_LEN = 64

# Bounded signing envelope, mirrored from b2a_sdk.receipt_verifier: an
# untagged signature covers signing_input; an envelope-tagged one covers the
# canonical {alg, kid, payload_sha256} record, and only above the threshold.
SIGNATURE_ALG = "Ed25519"
SIGNATURE_ENVELOPE_ALG = "Ed25519-sha256-envelope"
SIGNATURE_ENVELOPE_THRESHOLD_BYTES = 4096

EXIT_VERIFIED = 0
EXIT_INVALID = 1
EXIT_UNDETERMINED = 2

# Statuses that mean "do not accept this bundle".
REJECTED = ("invalid", "mismatch")


def canonical_json(payload):
    """RFC 8785 (JCS) compact JSON, the byte layout the gateway signs."""
    dumps_text = _load_jcs_dumps_text()
    return dumps_text(payload)


def _load_jcs_dumps_text():
    """Load dumps_text from sibling jcs.py (or an already-importable jcs)."""
    try:
        from jcs import dumps_text

        return dumps_text
    except ImportError:
        pass
    import importlib.util
    from pathlib import Path

    sibling = Path(__file__).resolve().parent / "jcs.py"
    if not sibling.is_file():
        raise SystemExit(
            "missing sibling jcs.py next to verify_receipt.py; download both "
            "from https://www.agentmiddleware.dev/proof/"
        )
    spec = importlib.util.spec_from_file_location("_amw_proof_jcs", sibling)
    if spec is None or spec.loader is None:
        raise SystemExit("could not load sibling jcs.py next to verify_receipt.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.dumps_text


def _b64decode(value, urlsafe=False):
    if not isinstance(value, str):
        return None
    try:
        if urlsafe:
            padded = value + "=" * (-len(value) % 4)
            return base64.urlsafe_b64decode(padded)
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        return None


def split_signature(value):
    """Return (scheme, base64). Standard base64 has no ':', so an untagged
    signature is unambiguous."""
    scheme, separator, encoded = value.partition(":")
    if not separator:
        return SIGNATURE_ALG, value
    return scheme, encoded


def signature_message(scheme, kid, signing_bytes):
    """The bytes a signature of `scheme` covers, or None if it cannot apply:
    an unknown scheme, or an envelope over a payload small enough to have
    been signed directly (no downgrade confusion)."""
    if scheme == SIGNATURE_ALG:
        return signing_bytes
    if (
        scheme == SIGNATURE_ENVELOPE_ALG
        and len(signing_bytes) > SIGNATURE_ENVELOPE_THRESHOLD_BYTES
    ):
        envelope = {
            "alg": SIGNATURE_ENVELOPE_ALG,
            "kid": kid,
            "payload_sha256": hashlib.sha256(signing_bytes).hexdigest(),
        }
        return canonical_json(envelope).encode("utf-8")
    return None


def _has_lone_surrogate(value):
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


class KeySetError(ValueError):
    """The JSON document is not a valid key set."""


class _P256Key(NamedTuple):
    der: bytes


def key_set_from_document(document):
    """Map kid to Ed25519 bytes or a tagged P-256 key. Drops `disabled` keys: the gateway
    refuses to verify against them, so a cached copy must not either."""
    if not isinstance(document, dict):
        raise KeySetError("key set document must be a JSON object")
    entries = document.get("keys")
    if not isinstance(entries, list):
        raise KeySetError("key set document has no 'keys' list")
    keys = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        kid = entry.get("kid") or entry.get("key_id")
        if not isinstance(kid, str) or not kid:
            continue
        if entry.get("status") == "disabled":
            continue
        if entry.get("alg") == "ECDSA-P256-SHA256":
            keys[kid] = _P256Key(_b64decode(entry.get("public_key_b64")) or b"")
            continue
        if entry.get("alg") not in (None, "Ed25519"):
            continue
        raw = _b64decode(entry.get("public_key_b64", ""))
        if raw is None or len(raw) != ED25519_RAW_LEN:
            jwk = entry.get("jwk")
            if isinstance(jwk, dict) and jwk.get("crv") == "Ed25519":
                raw = _b64decode(jwk.get("x", ""), urlsafe=True)
        if raw is None or len(raw) != ED25519_RAW_LEN:
            continue
        keys[kid] = raw
    return keys


def _ed25519_verify(raw_public_key, signature, signing_bytes):
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PublicKey,
        )
    except ImportError as exc:
        raise ValueError(
            "Ed25519 verification needs the 'cryptography' package: "
            "python3 -m pip install cryptography"
        ) from exc
    try:
        Ed25519PublicKey.from_public_bytes(raw_public_key).verify(
            signature, signing_bytes
        )
    except InvalidSignature:
        return False
    except Exception as exc:
        # A verifier failure is not a cryptographic negative: report it as
        # "could not determine", never as forgery.
        raise ValueError("Ed25519 verifier failed unexpectedly") from exc
    return True


def _verify_p256_signature(
    der_public_key: bytes,
    signature: bytes,
    signing_bytes: bytes,
):
    """Return None for malformed P-256 key/signature material."""
    try:
        from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
    except ImportError as exc:  # pragma: no cover - depends on install extras
        raise ValueError(
            "P-256 verification requires the 'cryptography' package. "
            "Install it with: pip install cryptography"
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
        raise ValueError("P-256 verifier failed unexpectedly") from exc
    return True


def _check_signature(key, signature, message, scheme):
    if isinstance(key, _P256Key):
        if scheme != SIGNATURE_ALG:
            return None
        return _verify_p256_signature(key.der, signature, message)
    if (
        not isinstance(key, bytes)
        or len(key) != ED25519_RAW_LEN
        or len(signature) != ED25519_SIGNATURE_LEN
    ):
        return None
    return _ed25519_verify(key, signature, message)


def verify_bundle(bundle, key_set, expected_issuer=None):
    """Return (status, reason, receipt_id, key_id, claims).

    Key selection reads the kid inside the *signed* payload, never the
    unauthenticated envelope, so a relabelled envelope cannot steer it.
    """
    if isinstance(bundle, (str, bytes)):
        try:
            bundle = json.loads(bundle)
        except (ValueError, RecursionError):
            return ("malformed", "bundle is not valid JSON", None, None, {})
    if not isinstance(bundle, dict):
        return ("malformed", "bundle must be a JSON object", None, None, {})

    signing_input = bundle.get("signing_input")
    signature_b64 = bundle.get("signature")
    envelope_key_id = bundle.get("kid")
    if not isinstance(signing_input, str) or not signing_input:
        return ("malformed", "bundle has no signing_input", None, None, {})
    if not isinstance(signature_b64, str) or not signature_b64:
        return ("malformed", "bundle has no signature", None, None, {})
    if not isinstance(envelope_key_id, str) or not envelope_key_id:
        return ("malformed", "bundle has no kid", None, None, {})

    if expected_issuer is not None and bundle.get("issuer") != expected_issuer:
        return (
            "mismatch",
            f"issuer mismatch: bundle claims {bundle.get('issuer')!r}",
            None,
            envelope_key_id,
            {},
        )

    try:
        payload = json.loads(signing_input)
    except (ValueError, RecursionError):
        return (
            "malformed",
            "signing_input is not valid JSON",
            None,
            envelope_key_id,
            {},
        )
    if not isinstance(payload, dict):
        return (
            "malformed",
            "signing_input is not a JSON object",
            None,
            envelope_key_id,
            {},
        )
    if _has_lone_surrogate(payload):
        return (
            "malformed",
            "signing_input contains invalid Unicode text",
            None,
            envelope_key_id,
            {},
        )

    key_id = payload.get("kid")
    if not isinstance(key_id, str) or not key_id:
        return ("malformed", "signed payload has no kid", None, envelope_key_id, {})

    signature_scheme, encoded_signature = split_signature(signature_b64)
    if signature_scheme not in (SIGNATURE_ALG, SIGNATURE_ENVELOPE_ALG):
        # The tag sits outside the signed bytes, so an unknown one is a
        # damaged signature field, not a statement about this verifier.
        return (
            "malformed",
            f"unknown signature scheme: {signature_scheme!r}",
            None,
            key_id,
            {},
        )
    signature = _b64decode(encoded_signature)
    if signature is None:
        return ("malformed", "signature is not valid base64", None, key_id, {})
    raw_public_key = key_set.get(key_id)
    if raw_public_key is None:
        # The payload names a key we do not hold - normally "cannot judge".
        # But first check whether the envelope names a key we *do* hold that
        # signs these bytes: then the bundle contradicts itself, which is a
        # verdict (mismatch), not a gap.
        envelope_key = (
            key_set.get(envelope_key_id) if envelope_key_id != key_id else None
        )
        if envelope_key is not None:
            try:
                probe = signing_input.encode("utf-8")
            except UnicodeEncodeError:
                probe = None
            if probe is not None:
                probe = signature_message(signature_scheme, envelope_key_id, probe)
            if (
                probe is not None
                and _check_signature(envelope_key, signature, probe, signature_scheme)
                is True
            ):
                return (
                    "mismatch",
                    (
                        f"signed under kid {envelope_key_id!r} but the signed payload names "
                        f"kid {key_id!r}"
                    ),
                    None,
                    key_id,
                    {},
                )
        return (
            "unknown_key",
            f"no published key for kid {key_id!r}",
            None,
            key_id,
            {},
        )
    try:
        signing_bytes = signing_input.encode("utf-8")
    except UnicodeEncodeError:
        return ("malformed", "signing_input is not valid UTF-8 text", None, key_id, {})

    # The signature covers signing_input verbatim (or, for the envelope, its
    # SHA-256): the original string is used, never a re-serialization that
    # could silently "fix" altered bytes.
    signed_message = signature_message(signature_scheme, key_id, signing_bytes)
    if signed_message is None:
        return (
            "mismatch",
            "envelope signature on a signing_input small enough to sign directly",
            None,
            key_id,
            {},
        )
    valid = _check_signature(
        raw_public_key, signature, signed_message, signature_scheme
    )
    if valid is None:
        return ("malformed", "invalid key or signature format", None, key_id, {})
    if not valid:
        return (
            "invalid",
            "signature does not verify over signing_input",
            None,
            key_id,
            {},
        )

    # Authenticate before reporting a format as unsupported. The receipt
    # contract never accepts P-256, even if the signed payload claims Ed25519.
    if isinstance(raw_public_key, _P256Key):
        return ("unsupported", "unsupported P-256 key", None, key_id, {})
    if payload.get("alg", "Ed25519") != "Ed25519":
        return (
            "unsupported",
            f"unsupported signature algorithm: {payload.get('alg')!r}",
            None,
            key_id,
            {},
        )
    signed_canon = payload.get("canonicalization")
    if isinstance(signed_canon, str) and signed_canon != CANONICALIZATION:
        return (
            "unsupported",
            (
                f"unsupported canonicalization: {signed_canon!r} (this verifier "
                f"implements {CANONICALIZATION!r})"
            ),
            None,
            key_id,
            {},
        )

    # The signature holds, so the payload is authenticated ground truth.
    # Every envelope value describing it is cross-checked here; disagreement
    # is mismatch (a finding about the bundle), never "unsupported".
    if envelope_key_id != key_id:
        return (
            "mismatch",
            "bundle names a different kid than the signed payload",
            None,
            key_id,
            {},
        )
    if bundle.get("alg", "Ed25519") != "Ed25519":
        return (
            "mismatch",
            (
                f"bundle claims algorithm {bundle.get('alg')!r} but the signed "
                "payload declares 'Ed25519'"
            ),
            None,
            key_id,
            {},
        )
    expected_canon = signed_canon if isinstance(signed_canon, str) else CANONICALIZATION
    if bundle.get("canonicalization", CANONICALIZATION) != expected_canon:
        return (
            "mismatch",
            (
                f"bundle claims canonicalization {bundle.get('canonicalization')!r} but "
                f"the signed payload verifies under {expected_canon!r}"
            ),
            None,
            key_id,
            {},
        )

    # payload_hash is advisory once the signature covers signing_input. Do not
    # recompute it under today's JCS rules and reject: a pre-JCS float /
    # non-ASCII signing_input verifies over its transmitted bytes, but its
    # embedded hash was produced by the legacy serializer and will not match a
    # fresh JCS digest of the same object tree.

    receipt_id = payload.get("receipt_id")
    if not isinstance(receipt_id, str) or not receipt_id:
        return ("malformed", "signed payload has no receipt_id", None, key_id, {})
    envelope_receipt_id = bundle.get("receipt_id")
    if envelope_receipt_id is not None and envelope_receipt_id != receipt_id:
        return (
            "mismatch",
            "bundle receipt_id does not match the signed receipt_id",
            receipt_id,
            key_id,
            {},
        )

    return ("verified", None, receipt_id, key_id, payload)


def _read_json(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="verify_receipt.py",
        description="Verify one portable receipt bundle offline against a "
        "local key snapshot. No account, no network.",
    )
    parser.add_argument(
        "--bundle", required=True, help="Path to the portable receipt bundle JSON."
    )
    parser.add_argument(
        "--keys",
        required=True,
        help="Path to a locally held trust-keys.json snapshot (fully offline).",
    )
    parser.add_argument(
        "--expect-issuer",
        help="Require the bundle's unsigned issuer label to "
        "equal this origin. A consistency guard, not "
        "issuer authentication.",
    )
    args = parser.parse_args(argv)

    try:
        bundle = _read_json(args.bundle)
    except (OSError, ValueError, RecursionError) as exc:
        print(f"could not read bundle: {exc!s}", file=sys.stderr)
        return EXIT_UNDETERMINED
    try:
        key_set = key_set_from_document(_read_json(args.keys))
    except (OSError, ValueError, RecursionError) as exc:
        print(f"could not load key set: {exc!s}", file=sys.stderr)
        return EXIT_UNDETERMINED

    try:
        status, reason, receipt_id, key_id, claims = verify_bundle(
            bundle, key_set, expected_issuer=args.expect_issuer
        )
    except ValueError as exc:
        print(f"verification could not run: {exc!s}", file=sys.stderr)
        return EXIT_UNDETERMINED

    if status == "verified":
        print(f"VERIFIED  {receipt_id!s}")
        print(f"  signed by   {key_id!s}")
        print(f"  permit      {claims.get('permit_id')!s}")
        print(f"  tool        {claims.get('tool')!s}")
        print(f"  outcome     {claims.get('outcome')!s}")
        if claims.get("reason_code"):
            print(f"  reason      {claims.get('reason_code')!s}")
        print(
            f"  credits     {claims.get('credits_charged')!s} charged "
            f"of {claims.get('credits_authorized')!s} authorized"
        )
        print(f"  at          {claims.get('created_at')!s}")
        return EXIT_VERIFIED
    print(f"{status.upper()!s}  {reason!s}", file=sys.stderr)
    if status in REJECTED:
        return EXIT_INVALID
    return EXIT_UNDETERMINED


if __name__ == "__main__":
    raise SystemExit(main())
