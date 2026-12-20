"""HMAC for partner fallback delivery.

The signature covers method, path, timestamp, nonce, idempotency key, and the
SHA-256 of the raw body. It proves the peer holds the shared secret. It does
not verify agent origin.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

from slack_hub.hub_errors import HubError
from slack_hub.slack.signature import secure_compare


def body_sha256(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def signing_string(
    *,
    method: str,
    path: str,
    timestamp: str,
    nonce: str,
    idempotency_key: str,
    body: bytes,
) -> str:
    return "\n".join(
        [
            "v1",
            method.upper(),
            path,
            timestamp,
            nonce,
            idempotency_key,
            body_sha256(body),
        ]
    )


def sign_fallback(
    *,
    secret: str,
    method: str,
    path: str,
    timestamp: str,
    nonce: str,
    idempotency_key: str,
    body: bytes,
) -> str:
    message = signing_string(
        method=method,
        path=path,
        timestamp=timestamp,
        nonce=nonce,
        idempotency_key=idempotency_key,
        body=body,
    )
    digest = hmac.new(secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"v1={digest}"


def new_nonce() -> str:
    """16 bytes of randomness, urlsafe base64 (no padding)."""
    return secrets.token_urlsafe(16)


def nonce_is_well_formed(nonce: str) -> bool:
    try:
        padded = nonce + "=" * (-len(nonce) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
    except (ValueError, UnicodeEncodeError):
        return False
    return len(raw) >= 16


def verify_fallback_signature(
    *,
    secret: str,
    method: str,
    path: str,
    timestamp: str | None,
    nonce: str | None,
    idempotency_key: str | None,
    signature: str | None,
    body: bytes,
    now_unix: int,
    window_seconds: int,
) -> None:
    if not timestamp or not nonce or not idempotency_key or not signature or not secret:
        raise HubError("fallback_signature_invalid", detail="fallback signature is incomplete")
    if not nonce_is_well_formed(nonce):
        raise HubError("fallback_signature_invalid", detail="fallback nonce is too short")
    try:
        ts = int(timestamp)
    except ValueError as exc:
        raise HubError(
            "fallback_signature_invalid", detail="fallback timestamp is not an integer"
        ) from exc
    if abs(now_unix - ts) > window_seconds:
        raise HubError(
            "fallback_timestamp_out_of_window",
            detail="fallback timestamp is outside the replay window",
        )
    expected = sign_fallback(
        secret=secret,
        method=method,
        path=path,
        timestamp=timestamp,
        nonce=nonce,
        idempotency_key=idempotency_key,
        body=body,
    )
    if not secure_compare(expected, signature.strip()):
        raise HubError("fallback_signature_invalid", detail="fallback signature does not match")
