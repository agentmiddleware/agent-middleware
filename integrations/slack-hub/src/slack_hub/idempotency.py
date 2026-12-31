"""Idempotency key HMAC utilities.

Design: Store only an HMAC-SHA256 of client-provided idempotency keys, never
the raw value. This prevents disclosure of client keys in database dumps, logs,
or observability tools.

The HMAC is scoped per tenant to prevent cross-tenant key reuse.
"""

import hashlib
import hmac
from typing import Any

from amw import request_key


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


def derive_slack_hub_idempotency_key(
    *,
    workspace_id: str,
    thread_id: str,
    agent_id: str,
    event_id: str,
    kind: str,
    payload: dict[str, Any] | None = None,
) -> str:
    """Derive a stable idempotency key for one logical Slack hub dispatch.

    Retries of the same Slack event (same ``event_id``) must reuse the key so
    downstream governed calls can replay by receipt ID instead of charging
    again. Volatile fields inside ``payload`` are dropped by ``request_key``.
    """
    args: dict[str, Any] = {
        "workspace_id": workspace_id,
        "thread_id": thread_id,
        "agent_id": agent_id,
        "event_id": event_id,
        "kind": kind,
    }
    if payload:
        args["payload"] = payload
    return request_key(
        tool=f"slack_hub.{kind}",
        args=args,
        business_id=workspace_id,
        scope=f"agent:{agent_id}",
    )
