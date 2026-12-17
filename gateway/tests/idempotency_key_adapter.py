"""Test-only API boundary and independent forwarded-key v1 reference model.

``tool`` maps to the stored idempotency endpoint. Request payloads use the
gateway's JCS hash; the outer six-field key uses amw-action-json-v1. Renaming
the production derivation only requires changing its import alias below.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

from app.services.forwarded_idempotency_key import (
    derive_forwarded_idempotency_key as _derive,
    forwarded_idempotency_key_hash as _hash,
)
from app.services.signing_keys import canonical_json, sha256_hex


def canonical_payload_hash(payload: dict[str, Any]) -> str:
    return sha256_hex(payload)


def derive_from_request_hash(
    wallet_id: str, tool: str, request_hash: str, caller_raw_key: str
) -> str:
    return _derive(
        wallet_id=wallet_id,
        endpoint=tool,
        request_hash=request_hash,
        idempotency_key=caller_raw_key,
    )


def derive_forwarded_key(
    wallet_id: str, tool: str, payload: dict[str, Any], caller_raw_key: str
) -> str:
    return derive_from_request_hash(
        wallet_id, tool, canonical_payload_hash(payload), caller_raw_key
    )


def receipt_key_hash(receipt: Mapping[str, Any]) -> str | None:
    return receipt.get("forwarded_idempotency_key_hash")


def hash_forwarded_key(key: str) -> str:
    return _hash(key)


def reference_canonical_key_json(
    *, wallet_id: str, endpoint: str, idempotency_key: str, request_hash: str
) -> str:
    # Deliberately no production constants or key serializer: this is the
    # literal spec, so a production namespace/version/encoding drift fails.
    return json.dumps(
        {
            "v": 1,
            "owner_namespace": "io.agentmiddleware/forwarded-idempotency-key",
            "wallet_id": wallet_id,
            "endpoint": endpoint,
            "idempotency_key": idempotency_key,
            "request_hash": request_hash,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def reference_forwarded_key(**inputs: str) -> str:
    canonical = reference_canonical_key_json(**inputs)
    return "fwd1-" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def canonical_payload(payload: dict[str, Any]) -> str:
    return canonical_json(payload)


# A fresh interpreter can exercise exactly the same adapter over JSON lines.
# Inputs stay on stdin, never in shell commands or generated Python source.
if __name__ == "__main__":
    import sys

    for line in sys.stdin:
        print(json.dumps(derive_forwarded_key(**json.loads(line))), flush=True)
