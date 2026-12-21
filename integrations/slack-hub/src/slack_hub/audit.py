"""Append-only hash chain for hub audit rows.

Modeled on the chain idea in ``gateway/app/trust/audit_chain.py``: each row
stores the previous row hash and a hash of its own canonical JSON. This is a
hash chain. It is not a signature, and it does not verify agent origin.
Application code inserts rows. It has no update or delete path.

PostgreSQL stages each append in the caller's session. The outer commit
flushes business rows, then briefly serializes tail selection and insertion.
No provider work is performed under the chain lock. The chain is only
safe with transactional READ COMMITTED sessions and coordinated writers.
SQLite continues to use immediate writes for the serial test fixture.
"""

from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import event, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, SessionTransaction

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


def _ordered_id(previous: str | None, candidate: str) -> str:
    """Keep the 64 random bits and advance only the logical millisecond if needed."""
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


# One database-wide chain. The lock also covers the initial empty state.
_CHAIN_LOCK = int.from_bytes(b"slackaud", "big")
_PENDING = "hub_audit_pending"
_LISTENING = "hub_audit_listening"


def _rehash(row: AuditEvent) -> str:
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
    return hash_audit_payload(body)


def _on_commit(session: Session) -> None:
    if session.in_nested_transaction():
        return
    pending = session.info.get(_PENDING)
    if not pending:
        return
    # SQLAlchemy emits before_commit before the normal flush. Do not take the
    # chain lock until task, approval and queue writes have obtained their locks.
    session.flush()
    session.execute(text("SELECT pg_advisory_xact_lock(:chain)"), {"chain": _CHAIN_LOCK})
    # Separate statement so a waiter sees the previous writer's committed tail.
    tail = session.execute(_tail_query()).first()
    previous_id, prev = tail if tail else (None, None)
    for owner, row in pending:
        if owner is not session.get_transaction():
            raise RuntimeError("unresolved audit savepoint")
        row.audit_id = _ordered_id(previous_id, row.audit_id)
        row.prev_hash = prev
        row.row_hash = _rehash(row)
        session.add(row)
        previous_id, prev = row.audit_id, row.row_hash
    session.flush()


def _savepoint_committed(session: Session) -> None:
    txn = session.get_nested_transaction()
    if txn is not None and _PENDING in session.info:
        session.info[_PENDING] = [
            (txn.parent if owner is txn else owner, row) for owner, row in session.info[_PENDING]
        ]


def _transaction_ended(session: Session, txn: SessionTransaction) -> None:
    # A committed savepoint's rows have already moved to its parent. Discard
    # only rolled-back rows here, and always clear state on outer close.
    if txn.parent is None:
        session.info.pop(_PENDING, None)
    elif txn.nested and _PENDING in session.info:
        session.info[_PENDING] = [
            (owner, row) for owner, row in session.info[_PENDING] if owner is not txn
        ]


def _stage(session: Session, row: AuditEvent) -> None:
    if not session.info.get(_LISTENING):
        event.listen(session, "before_commit", _on_commit)
        event.listen(session, "after_commit", _savepoint_committed)
        event.listen(session, "after_transaction_end", _transaction_ended)
        session.info[_LISTENING] = True
    owner = session.get_nested_transaction() or session.get_transaction()
    if owner is None:
        raise RuntimeError("audit append needs an active transaction")
    session.info.setdefault(_PENDING, []).append((owner, row))


def pending_creation(session: AsyncSession, task_id: str) -> AuditEvent | None:
    """Provide read-your-own-write for same-transaction idempotency checks."""
    for _, row in session.info.get(_PENDING, ()):
        if row.task_id == task_id and row.action == "task.created":
            return row
    return None


def _tail_query():
    return (
        select(AuditEvent.audit_id, AuditEvent.row_hash)
        .order_by(AuditEvent.audit_id.desc())
        .limit(1)
    )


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
    """Append atomically. PostgreSQL IDs and hashes are provisional until commit."""
    postgres = session.get_bind().dialect.name == "postgresql"
    pending = session.info.get(_PENDING)
    if postgres and not pending:
        # A driver in autocommit mode can still report READ COMMITTED, but
        # releases a transaction-scoped lock before the next statement.
        connection = await session.connection()
        raw = await connection.get_raw_connection()
        isolation = await connection.get_isolation_level()
        if raw.dbapi_connection.autocommit or isolation != "READ COMMITTED":
            raise RuntimeError("Hub audit commits require transactional READ COMMITTED")
    # Existing callers rely on a completed business flush before external work.
    await session.flush()
    if pending:
        last = pending[-1][1]
        previous_id, prev = last.audit_id, last.row_hash
    else:
        tail = (await session.execute(_tail_query())).first()
        previous_id, prev = tail if tail is not None else (None, None)
    audit_id = _ordered_id(previous_id, new_id("aud"))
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
        details=deepcopy(details) if details else {},
        prev_hash=prev,
    )
    row.row_hash = _rehash(row)
    if postgres:
        _stage(session.sync_session, row)
    else:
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
        if _rehash(row) != row.row_hash:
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
