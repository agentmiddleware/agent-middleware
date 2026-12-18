"""Idempotency key HMAC utilities.

Design: Store only an HMAC-SHA256 of client-provided idempotency keys, never
the raw value. This prevents disclosure of client keys in database dumps, logs,
or observability tools.

The HMAC is scoped per tenant to prevent cross-tenant key reuse.
"""

import hashlib
import hmac


def compute_idempotency_hmac(*, tenant_id: str, raw_key: str, secret: str) -> str:
    """Compute HMAC-SHA256 of tenant_id + ':' + raw_key, keyed by secret.

    Args:
        tenant_id: AMW tenant ID or slack_team_id for scope isolation
        raw_key: Client-provided idempotency key (8-128 printable ASCII)
        secret: Server-side HMAC key from HUB_IDEMPOTENCY_HMAC_KEY

    Returns:
        64-character lowercase hex digest
    """
    message = f"{tenant_id}:{raw_key}"
    return hmac.new(
        secret.encode("utf-8"),
        message.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
