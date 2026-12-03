"""Derive wallet-scoped idempotency keys forwarded to upstream MCP tools.

Non-action calls forward ``fwd1-<hex>`` instead of the caller's raw key so two
wallets that choose the same raw key do not collide at a shared tool. Action
permit calls keep forwarding their existing ``act1-`` native key unchanged.

The construction is a pure function of wallet, idempotency endpoint, stored
idempotency key, and the request hash already bound to the idempotency record.
No clock, randomness, or process state: stable across processes and restarts.
"""

from __future__ import annotations

import hashlib
import json
import re

FORWARDED_KEY_VERSION = 1
FORWARDED_KEY_PREFIX = "fwd1-"
FORWARDED_KEY_NAMESPACE = "io.agentmiddleware/forwarded-idempotency-key"

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
# Both prefixes are 5 characters plus a SHA-256 hex digest. A raw caller key
# cannot match, so the attempt column never becomes a second copy of it.
_PERSISTED_FORWARDED_KEY = re.compile(r"^(?:fwd1-|act1-)[0-9a-f]{64}$")


def _require_nonblank(name: str, value: str) -> str:
    if type(value) is not str or not value or value.strip() == "":
        raise ValueError(f"{name}_required")
    return value


def canonical_forwarded_key_json(
    *,
    wallet_id: str,
    endpoint: str,
    idempotency_key: str,
    request_hash: str,
) -> str:
    """Serialize the forwarded-key input object under amw-action-json-v1 rules."""
    wallet_id = _require_nonblank("wallet_id", wallet_id)
    endpoint = _require_nonblank("endpoint", endpoint)
    idempotency_key = _require_nonblank("idempotency_key", idempotency_key)
    request_hash = _require_nonblank("request_hash", request_hash)
    if _HEX64.fullmatch(request_hash) is None:
        raise ValueError("request_hash_invalid")
    payload = {
        "v": FORWARDED_KEY_VERSION,
        "owner_namespace": FORWARDED_KEY_NAMESPACE,
        "wallet_id": wallet_id,
        "endpoint": endpoint,
        "idempotency_key": idempotency_key,
        "request_hash": request_hash,
    }
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def derive_forwarded_idempotency_key(
    *,
    wallet_id: str,
    endpoint: str,
    idempotency_key: str,
    request_hash: str,
) -> str:
    """Return ``fwd1-`` + SHA-256 hex of the canonical input (69 chars)."""
    canonical = canonical_forwarded_key_json(
        wallet_id=wallet_id,
        endpoint=endpoint,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return f"{FORWARDED_KEY_PREFIX}{digest}"


def validate_persisted_forwarded_key(value: str) -> str:
    """Accept only the exact ``fwd1-`` or ``act1-`` digest written at claim time."""
    if type(value) is not str or _PERSISTED_FORWARDED_KEY.fullmatch(value) is None:
        raise ValueError("forwarded_idempotency_key_invalid")
    return value


def forwarded_idempotency_key_hash(forwarded_key: str) -> str:
    """Lowercase hex SHA-256 of the UTF-8 bytes of the exact forwarded key."""
    forwarded_key = _require_nonblank("forwarded_key", forwarded_key)
    return hashlib.sha256(forwarded_key.encode("utf-8")).hexdigest()
