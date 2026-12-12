"""Carry advisory evidence through existing signed audit/receipt storage."""

import json
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col

from app.db.database import get_session_factory
from app.db.models import ControlPlaneAuditEventModel, HumanApprovalModel
from app.services.human_approval import invoke_request_hash
from app.services.signing_keys import sha256_hex


def jev_audit_id(
    wallet_id: str,
    endpoint: str,
    idempotency_key: str,
    *,
    request_hash: str | None = None,
) -> str:
    identity = {
        "wallet_id": wallet_id,
        "endpoint": endpoint,
        "idempotency_key": idempotency_key,
    }
    if request_hash:
        # Checkpoints outlive both the idempotency owner and rollout toggles.
        # Omitting the hash is only for looking up pre-rollout checkpoints.
        identity["request_hash"] = request_hash
    return f"audit-jev-{sha256_hex(identity)[:40]}"


async def load_jev_guard_metadata(
    event_id: str | None,
    wallet_id: str,
    *,
    session: AsyncSession | None = None,
) -> dict[str, Any] | None:
    if event_id is None:
        return None
    if session is None:
        async with get_session_factory()() as owned_session:
            return await load_jev_guard_metadata(
                event_id, wallet_id, session=owned_session
            )
    row = await session.get(ControlPlaneAuditEventModel, event_id)
    if (
        row is None
        or row.wallet_id != wallet_id
        or row.event not in {"mcp.invoke", "jev.risk_guard"}
    ):
        return None
    try:
        metadata = json.loads(row.metadata_json or "{}")
    except json.JSONDecodeError:
        return None
    if not isinstance(metadata, dict):
        return None
    guard = metadata.get("jev_risk_guard")
    return guard if isinstance(guard, dict) else None


async def load_legacy_jev_escalation(
    *,
    wallet_id: str,
    endpoint: str,
    idempotency_key: str,
    permit_id: str,
    tool: str,
    arguments: dict[str, Any],
    estimated_credits: Decimal,
) -> dict[str, Any] | None:
    """Recover only the escalation bound to this human approval.

    Older checkpoints lacked a request hash. Match the durable approval's
    scope and exact reviewed payload before carrying an escalation forward.
    Its current status is enforced by the normal single-use approval gate.
    Never recover a pass or a skipped verdict from the key alone.
    """
    async with get_session_factory()() as session:
        reviewed = await session.scalar(
            select(col(HumanApprovalModel.request_hash)).where(
                col(HumanApprovalModel.wallet_id) == wallet_id,
                col(HumanApprovalModel.permit_id) == permit_id,
                col(HumanApprovalModel.tool) == tool,
                col(HumanApprovalModel.idempotency_key) == idempotency_key,
            )
        )
        if not reviewed or reviewed != invoke_request_hash(
            tool, arguments, estimated_credits
        ):
            return None
        guard = await load_jev_guard_metadata(
            jev_audit_id(wallet_id, endpoint, idempotency_key),
            wallet_id,
            session=session,
        )
        return guard if guard and guard.get("verdict") == "escalate" else None
