from __future__ import annotations

from typing import Any

from app.core.auth import AuthContext
from app.policy.decisions import (
    PolicyDecision,
    audit_chain_wallet_for_event,
    evaluate_governed_action,
)
from app.services.audit_log import record_audit_event


async def record_governed_action(
    *,
    event: str,
    auth: AuthContext | None,
    wallet_id: str | None,
    target: str,
    endpoint: str | None,
    request_id: str | None = None,
    estimated_cost: float | None = None,
    committed_cost: float | None = None,
    allowed: bool = True,
    reason: str | None = None,
    ok: bool = True,
    error: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> PolicyDecision:
    decision = evaluate_governed_action(
        auth=auth,
        wallet_id=wallet_id,
        action_type=event,
        target=target,
        estimated_cost=estimated_cost,
        request_id=request_id,
        allowed=allowed,
        reason=reason,
    )
    audit_metadata = {
        "action_type": event,
        "target": target,
        "policy_reason": decision.reason,
        "estimated_cost": estimated_cost,
        "committed_cost": committed_cost,
    }
    if metadata:
        audit_metadata.update(metadata)
    # wallet_access_denied must not extend the chain of the wallet named in
    # the request. The requested id stays in the payload.
    chain_wallet_id = wallet_id
    if error == "wallet_access_denied":
        chain_wallet_id = audit_chain_wallet_for_event(decision, error=error)
        audit_metadata["requested_wallet_id"] = wallet_id

    await record_audit_event(
        event=event,
        wallet_id=chain_wallet_id,
        tool=target,
        endpoint=endpoint,
        auth_source=decision.auth_source,
        key_id=decision.key_id,
        policy_decision_id=decision.decision_id,
        request_id=request_id,
        ok=ok,
        error=error,
        metadata=audit_metadata,
    )
    return decision
