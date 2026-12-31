"""Keyed digest of an idempotency key for audit metadata.

The raw key authorizes replay, so audit rows store a digest instead. The
digest is HMAC-SHA256 over a domain-separated message, keyed with the same
pepper as API-key hashing (``API_KEY_HASH_PEPPER``, or the public local-dev
pepper when that is what API-key hashing uses). Production-like environments
refuse to boot without the pepper, so they always take the HMAC path. If no
pepper is available, the digest is SHA-256 of the same message.
"""

from __future__ import annotations

import hashlib
import hmac

from app.services.api_key_service import pepper_for_keyed_digest

# Domain separation so this MAC is not an API-key hash and not a bare hash
# of the idempotency key.
_DOMAIN = b"amw-audit-idempotency-key-v1\x00"


def idempotency_key_audit_digest(idempotency_key: str) -> str:
    """Hex digest of ``idempotency_key``. Never log ``idempotency_key``."""
    message = _DOMAIN + idempotency_key.encode("utf-8")
    pepper = pepper_for_keyed_digest()
    if pepper:
        return hmac.new(pepper, message, hashlib.sha256).hexdigest()
    return hashlib.sha256(message).hexdigest()
