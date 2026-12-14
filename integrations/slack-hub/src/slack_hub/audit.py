"""Append-only hash chain for hub audit rows.

Modeled on the chain idea in ``gateway/app/trust/audit_chain.py``: each row
stores the previous row hash and a hash of its own canonical JSON. This is a
hash chain. It is not a signature, and it does not verify agent origin.
Application code inserts rows. It has no update or delete path.

Each append follows the tail visible in its transaction. Parallel PostgreSQL
writers can still read the same predecessor. Serializing them requires a
separate integration decision about transaction boundaries and lock ordering.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from slack_hub.db import AuditEvent
from slack_hub.ids import new_id

_AUDIT_ID = re.compile(r"aud_([0-9a-f]{12})[0-9a-f]{16}")


def _canon_dt(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def canonical_audit_json(payload: dict[str, Any]) -> str:
    """Stable JSON: sorted keys, no extra whitespace. Decimals and datetimes are strings."""

    def normalize(value: Any) -> Any:
        if isinstance(value, datetime):
            return _canon_dt(value)
        if isinstance(value, dict):
            return {str(key): normalize(item) for key, item in value.items()}
        if isinstance(value, list):
            return [normalize(item) for item in value]
        if hasattr(value, "hex") and value.__class__.__name__ == "Decimal":
            return format(value, "f")
        return value

    return json.dumps(normalize(payload), sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def hash_audit_payload(payload: dict[str, Any]) -> str:
    raw = canonical_audit_json(payload).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def payload_for_row(
    *,
    audit_id: str,
    task_id: str | None,
    at: datetime,
    actor_type: str,
    actor_id: str,
    action: str,
    from_state: str | None,
    to_state: str | None,
    decision: str | None,
    reason_code: str | None,
    receipt_id: str | None,
    details: dict[str, Any],
    prev_hash: str | None,
) -> dict[str, Any]:
    return {
        "audit_id": audit_id,
        "task_id": task_id,
        "at": at,
        "actor_type": actor_type,
        "actor_id": actor_id,
        "action": action,
        "from_state": from_state,
        "to_state": to_state,
        "decision": decision,
        "reason_code": reason_code,
        "receipt_id": receipt_id,
        "details": details or {},
        "prev_hash": prev_hash,
    }


def _next_audit_id(previous: str | None) -> str:
    """Keep the 64 random bits and advance only the logical millisecond if needed."""
    candidate = new_id("aud")
    if previous is None:
        return candidate
    match = _AUDIT_ID.fullmatch(previous)
    if match is None:
        raise ValueError("noncanonical audit tail ID")
    if candidate > previous:
        return candidate
    next_tick = int(match[1], 16) + 1
    if next_tick >= 1 << 48:
        raise OverflowError("audit ID time field exhausted")
    return f"aud_{next_tick:012x}{candidate[-16:]}"


async def append_audit(
    session: AsyncSession,
    *,
    at: datetime,
    actor_type: str,
    actor_id: str,
    action: str,
    task_id: str | None = None,
    from_state: str | None = None,
    to_state: str | None = None,
    decision: str | None = None,
    reason_code: str | None = None,
    receipt_id: str | None = None,
    details: dict[str, Any] | None = None,
) -> AuditEvent:
    """Insert one audit row linked to the previous row hash. Same transaction as the caller."""
    # Read the indexed tail within the current transaction on every append. A session
    # can span rollbacks, savepoints and intervening commits from other writers.
    tail = (
        await session.execute(
            select(AuditEvent.audit_id, AuditEvent.row_hash)
            .order_by(AuditEvent.audit_id.desc())
            .limit(1)
        )
    ).first()
    previous_id, prev = tail if tail is not None else (None, None)
    audit_id = _next_audit_id(previous_id)
    body = payload_for_row(
        audit_id=audit_id,
        task_id=task_id,
        at=at,
        actor_type=actor_type,
        actor_id=actor_id,
        action=action,
        from_state=from_state,
        to_state=to_state,
        decision=decision,
        reason_code=reason_code,
        receipt_id=receipt_id,
        details=details or {},
        prev_hash=prev,
    )
    row = AuditEvent(
        audit_id=audit_id,
        task_id=task_id,
        at=at,
        actor_type=actor_type,
        actor_id=actor_id,
        action=action,
        from_state=from_state,
        to_state=to_state,
        decision=decision,
        reason_code=reason_code,
        receipt_id=receipt_id,
        details=details or {},
        prev_hash=prev,
        row_hash=hash_audit_payload(body),
    )
    session.add(row)
    await session.flush()
    return row


async def verify_chain(session: AsyncSession) -> bool:
    """Recompute every row hash and check that each prev_hash matches the prior row."""
    rows = (await session.scalars(select(AuditEvent).order_by(AuditEvent.audit_id.asc()))).all()
    prev: str | None = None
    for row in rows:
        if row.prev_hash != prev:
            return False
        body = payload_for_row(
            audit_id=row.audit_id,
            task_id=row.task_id,
            at=row.at,
            actor_type=row.actor_type,
            actor_id=row.actor_id,
            action=row.action,
            from_state=row.from_state,
            to_state=row.to_state,
            decision=row.decision,
            reason_code=row.reason_code,
            receipt_id=row.receipt_id,
            details=row.details or {},
            prev_hash=row.prev_hash,
        )
        if hash_audit_payload(body) != row.row_hash:
            return False
        prev = row.row_hash
    return True


def audit_public_dict(row: AuditEvent) -> dict[str, Any]:
    return {
        "audit_id": row.audit_id,
        "task_id": row.task_id,
        "at": _canon_dt(row.at),
        "actor_type": row.actor_type,
        "actor_id": row.actor_id,
        "action": row.action,
        "from_state": row.from_state,
        "to_state": row.to_state,
        "decision": row.decision,
        "reason_code": row.reason_code,
        "receipt_id": row.receipt_id,
        "details": row.details or {},
        "prev_hash": row.prev_hash,
        "row_hash": row.row_hash,
    }
