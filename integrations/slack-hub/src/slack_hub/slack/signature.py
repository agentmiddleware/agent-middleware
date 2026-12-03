"""Slack request signature check.

The signing base string is ``v0:{timestamp}:{raw body}``. Comparison is
constant-time, the same pattern as ``gateway/app/core/webhook_auth.secure_compare``.
The gateway app is not a dependency, so the helper lives here. Verification
uses the raw body bytes and happens before JSON parsing.
"""

from __future__ import annotations

import hashlib
import hmac

from slack_hub.hub_errors import HubError


def secure_compare(first: str | bytes, second: str | bytes) -> bool:
    """Compare two values in constant time.

    Same pattern as ``gateway/app/core/webhook_auth.secure_compare``: text is
    UTF-8 encoded, then ``hmac.compare_digest`` decides equality.
    """
    if isinstance(first, str):
        first = first.encode("utf-8")
    if isinstance(second, str):
        second = second.encode("utf-8")
    if len(first) != len(second):
        return False
    return hmac.compare_digest(first, second)


def sign_slack_body(raw_body: bytes, timestamp: str, secret: str) -> str:
    base = b"v0:" + timestamp.encode("utf-8") + b":" + raw_body
    digest = hmac.new(secret.encode("utf-8"), base, hashlib.sha256).hexdigest()
    return f"v0={digest}"


def verify_slack_signature(
    *,
    raw_body: bytes,
    timestamp: str | None,
    signature: str | None,
    secret: str,
    now_unix: int,
    window_seconds: int,
) -> None:
    """Raise HubError when the Slack signature or timestamp cannot be trusted."""
    if not timestamp or not signature:
        raise HubError("slack_signature_missing", detail="Slack signature headers are missing")
    if not secret:
        # Fail closed: a hub with no signing secret cannot tell Slack from anyone else.
        raise HubError("slack_signature_invalid", detail="Slack signing secret is not configured")
    try:
        ts = int(timestamp)
    except ValueError as exc:
        raise HubError(
            "slack_signature_invalid", detail="Slack timestamp is not an integer"
        ) from exc
    if abs(now_unix - ts) > window_seconds:
        raise HubError(
            "slack_timestamp_out_of_window",
            detail="Slack timestamp is outside the replay window",
        )
    expected = sign_slack_body(raw_body, timestamp, secret)
    if not secure_compare(expected, signature.strip()):
        raise HubError("slack_signature_invalid", detail="Slack signature does not match")
