"""Idempotency key derivation for Slack hub dispatches.

Wraps the SDK ``request_key`` helper so hub events share the same
canonicalization rules as other governed callers.
"""

from __future__ import annotations

from typing import Any

from b2a_sdk.request_key import request_key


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
