"""Durable audit events for pre-permit MCP refusals.

Writes ``mcp.preperm_reject`` via the existing control-plane audit store and
per-wallet hash chain. Never mints a receipt ID, never opens an idempotency
record, and never stores secrets. Origin verification is not implemented;
the helper accepts ``reject_stage="origin"`` and origin metadata fields so a
future verifier can plug in without a schema change.
"""

from __future__ import annotations

import hashlib
import logging
import re
from typing import Any, Literal

from fastapi import HTTPException

from app.audit.lightweight import record_audit
from app.core.auth import AuthContext
from app.core.build_metadata import get_build_commit_sha
from app.core.config import get_settings
from app.services.audit_log import record_audit_event

logger = logging.getLogger(__name__)

RejectStage = Literal[
    "auth",
    "request_shape",
    "wallet_ownership",
    "tool_allowlist",
    "origin",
]

REJECT_STAGES: frozenset[str] = frozenset(
    {"auth", "request_shape", "wallet_ownership", "tool_allowlist", "origin"}
)
REQUEST_HASH_KINDS: frozenset[str] = frozenset({"governed_request", "raw_body"})

_THUMBPRINT_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")

_AUTH_MISSING_ERRORS = frozenset({"missing_credentials"})
_AUTH_MALFORMED_ERRORS = frozenset({"invalid_token"})

# migration 014: control_plane_audit_events.request_id is VARCHAR(100).
# PostgreSQL also rejects NUL in that column. A longer or NUL-bearing id is
# stored as this prefix plus the SHA-256 hex digest (71 characters).
AUDIT_REQUEST_ID_MAX_LENGTH = 100
_AUDIT_REQUEST_ID_DIGEST_PREFIX = "sha256:"


def bound_audit_request_id(request_id: str | None) -> str | None:
    """Return a request id the audit column can store.

    The JSON-RPC response still echoes the caller's id. This value is written
    only on the audit row. An id PostgreSQL would reject (longer than
    VARCHAR(100), or containing NUL) becomes a bounded digest so the insert
    still lands. ``record_preperm_reject`` swallows store errors, and a
    rejected insert would otherwise drop the durable rejection record.
    """
    if request_id is None:
        return None
    if (
        len(request_id) <= AUDIT_REQUEST_ID_MAX_LENGTH
        and "\x00" not in request_id
    ):
        return request_id
    digest = hashlib.sha256(request_id.encode("utf-8", "surrogatepass")).hexdigest()
    return f"{_AUDIT_REQUEST_ID_DIGEST_PREFIX}{digest}"


def auth_reject_reason_code(exc: HTTPException) -> str:
    """Map an auth ``HTTPException`` to a stable non-secret reason code.

    Reads only ``detail["error"]`` (or status) — never header or token bytes.
    """
    detail = exc.detail
    error: str | None = None
    if isinstance(detail, dict):
        raw = detail.get("error")
        if isinstance(raw, str) and raw:
            error = raw
    if error in _AUTH_MISSING_ERRORS:
        return "auth_missing"
    if error in _AUTH_MALFORMED_ERRORS:
        return "auth_malformed"
    return "auth_invalid"


def is_valid_key_thumbprint(value: str) -> bool:
    """RFC 7638 SHA-256 thumbprint as unpadded base64url (43 chars)."""
    return bool(_THUMBPRINT_RE.fullmatch(value))


def is_valid_signature_base_sha256(value: str) -> bool:
    """Lowercase hex SHA-256 of an RFC 9421 signature base."""
    return bool(_SHA256_HEX_RE.fullmatch(value))


def build_preperm_reject_metadata(
    *,
    reject_stage: str,
    transport: str,
    claimed_wallet_id: str | None = None,
    key_thumbprint: str | None = None,
    signature_base_sha256: str | None = None,
    request_hash: str | None = None,
    request_hash_kind: str | None = None,
    raw_body: bytes | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build allowlisted metadata; unknown keys and invalid optionals are dropped."""
    if reject_stage not in REJECT_STAGES:
        raise ValueError("reject_stage_invalid")

    metadata: dict[str, Any] = {
        "reject_stage": reject_stage,
        "transport": transport,
    }
    if claimed_wallet_id is not None:
        metadata["claimed_wallet_id"] = claimed_wallet_id
    if key_thumbprint is not None and is_valid_key_thumbprint(key_thumbprint):
        metadata["key_thumbprint"] = key_thumbprint
    if signature_base_sha256 is not None and is_valid_signature_base_sha256(
        signature_base_sha256
    ):
        metadata["signature_base_sha256"] = signature_base_sha256

    resolved_hash = request_hash
    resolved_kind = request_hash_kind
    if resolved_hash is None and raw_body is not None:
        resolved_hash = hashlib.sha256(raw_body).hexdigest()
        resolved_kind = "raw_body"
    if (
        resolved_hash is not None
        and resolved_kind in REQUEST_HASH_KINDS
        and _SHA256_HEX_RE.fullmatch(resolved_hash)
    ):
        metadata["request_hash"] = resolved_hash
        metadata["request_hash_kind"] = resolved_kind

    gateway_build = get_build_commit_sha()
    if gateway_build is not None:
        metadata["gateway_build"] = gateway_build

    # Explicitly ignore anything outside the allowlist (including ``extra``).
    _ = extra
    return metadata


async def record_preperm_reject(
    *,
    reason_code: str,
    reject_stage: RejectStage | str,
    auth: AuthContext | None,
    transport: str,
    endpoint: str,
    request_id: str | None,
    claimed_wallet_id: str | None = None,
    key_thumbprint: str | None = None,
    signature_base_sha256: str | None = None,
    request_hash: str | None = None,
    request_hash_kind: str | None = None,
    raw_body: bytes | None = None,
) -> None:
    """Record one ``mcp.preperm_reject`` audit event, or swallow write failures.

    Caller's refusal response must be unchanged when this returns.
    """
    settings = get_settings()
    if not settings.AUDIT_PREPERM_REJECTS:
        return
    if reject_stage == "auth" and not settings.AUDIT_PREPERM_REJECT_UNAUTHENTICATED:
        return

    try:
        metadata = build_preperm_reject_metadata(
            reject_stage=reject_stage,
            transport=transport,
            claimed_wallet_id=claimed_wallet_id,
            key_thumbprint=key_thumbprint,
            signature_base_sha256=signature_base_sha256,
            request_hash=request_hash,
            request_hash_kind=request_hash_kind,
            raw_body=raw_body,
        )
        await record_audit_event(
            event="mcp.preperm_reject",
            wallet_id=auth.wallet_id if auth is not None else None,
            key_id=auth.key_id if auth is not None else None,
            auth_source=auth.source if auth is not None else None,
            endpoint=endpoint,
            request_id=bound_audit_request_id(request_id),
            ok=False,
            error=reason_code,
            metadata=metadata,
        )
    except Exception as exc:
        # Includes AuditChainContendedError and any store failure. The refusal
        # the caller already chose must still go out unchanged.
        logger.error(
            "mcp.preperm_reject audit write failed: %s",
            type(exc).__name__,
            exc_info=True,
        )
        record_audit(
            "mcp.preperm_reject_write_failed",
            reason_code=reason_code,
            reject_stage=reject_stage,
        )
