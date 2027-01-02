"""Map AMW forwarded idempotency metadata to Linear client UUIDs.

AMW forwards ``io.agentmiddleware/idempotency_key`` and
``io.agentmiddleware/invocation_id`` in upstream ``tools/call`` ``_meta``.

For ``linear.issue.create`` and ``linear.comment.create``, the adapter derives
a deterministic UUID v4 for Linear's client ``id`` field:

    uuid = format_uuid_v4(
        HMAC-SHA256(
            K_dedupe,
            "linear|" + tool + "|" + wallet_scope + "|" + idempotency_key
        )[0:16]
    )

``linear.issue.update`` and ``linear.issue.set_status`` have no client ``id``.
Until Linear duplicate-``id`` behavior is proven in a test workspace, the
guaranteed claim boundary is: at most one gateway dispatch per idempotency
key (not exactly-once in Linear).
"""

from __future__ import annotations

import hashlib
import hmac
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

from .errors import MissingMetaError

IDEMPOTENCY_META_KEY: Final[str] = "io.agentmiddleware/idempotency_key"
INVOCATION_ID_META_KEY: Final[str] = "io.agentmiddleware/invocation_id"

_TOOLS_WITH_CLIENT_ID: Final[frozenset[str]] = frozenset(
    {"linear.issue.create", "linear.comment.create"}
)


@dataclass(frozen=True, slots=True)
class AmwMeta:
    idempotency_key: str
    invocation_id: str
    wallet_scope: str | None = None


def tool_supports_client_id(tool_name: str) -> bool:
    return tool_name in _TOOLS_WITH_CLIENT_ID


def extract_amw_meta(meta: Mapping[str, Any] | None) -> AmwMeta:
    """Require AMW idempotency and invocation ids before any Linear call."""
    if not meta:
        raise MissingMetaError(
            f"missing required _meta keys: {IDEMPOTENCY_META_KEY}, {INVOCATION_ID_META_KEY}"
        )
    idempotency_key = meta.get(IDEMPOTENCY_META_KEY)
    invocation_id = meta.get(INVOCATION_ID_META_KEY)
    missing: list[str] = []
    if not isinstance(idempotency_key, str) or not idempotency_key.strip():
        missing.append(IDEMPOTENCY_META_KEY)
    if not isinstance(invocation_id, str) or not invocation_id.strip():
        missing.append(INVOCATION_ID_META_KEY)
    if missing:
        raise MissingMetaError(f"missing required _meta keys: {', '.join(missing)}")
    wallet_raw = meta.get("io.agentmiddleware/wallet_id")
    if isinstance(wallet_raw, str) and wallet_raw.strip():
        wallet_scope = wallet_raw.strip()
    else:
        wallet_scope = None
    return AmwMeta(
        idempotency_key=idempotency_key.strip(),
        invocation_id=invocation_id.strip(),
        wallet_scope=wallet_scope,
    )


def derive_client_uuid_v4(
    *,
    tool_name: str,
    idempotency_key: str,
    dedupe_secret: bytes | str,
    wallet_scope: str | None = None,
) -> str:
    """Derive a stable RFC 4122 UUID v4 string for Linear create mutations.

    The same ``(tool_name, wallet_scope, idempotency_key, secret)`` always
    yields the same UUID. Distinct tools yield distinct UUIDs for the same
    key so issue and comment namespaces do not collide.
    """
    if tool_name not in _TOOLS_WITH_CLIENT_ID:
        raise ValueError(
            f"{tool_name} does not accept a client-supplied Linear id; "
            "guarantee boundary is at-most-one gateway dispatch per key"
        )
    secret = dedupe_secret.encode("utf-8") if isinstance(dedupe_secret, str) else dedupe_secret
    if not secret:
        raise ValueError("dedupe_secret must be non-empty")
    scope = wallet_scope or ""
    message = f"linear|{tool_name}|{scope}|{idempotency_key}".encode()
    digest = hmac.new(secret, message, hashlib.sha256).digest()
    return _format_uuid_v4(digest[:16])


def _format_uuid_v4(raw16: bytes) -> str:
    if len(raw16) != 16:
        raise ValueError("UUID formatting requires exactly 16 bytes")
    mutable = bytearray(raw16)
    # Version 4 (bits 12-15 of time_hi_and_version).
    mutable[6] = (mutable[6] & 0x0F) | 0x40
    # RFC 4122 variant (bits 6-7 of clock_seq_hi_and_reserved).
    mutable[8] = (mutable[8] & 0x3F) | 0x80
    return str(uuid.UUID(bytes=bytes(mutable)))
