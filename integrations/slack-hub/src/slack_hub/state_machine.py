"""Task state machine.

Every allowed move is listed here. ``transition`` bumps ``version`` with an
optimistic lock and writes the audit row in the same transaction.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from slack_hub.audit import append_audit
from slack_hub.db import TERMINAL_STATES, Task
from slack_hub.hub_errors import HubError

NON_TERMINAL = frozenset(
    {"received", "pending_approval", "queued", "dispatched", "awaiting_worker"}
)

# Pairs that are legal regardless of reason_code (except same-state, which is separate).
_PAIRS: frozenset[tuple[str, str]] = frozenset(
    {
        ("received", "pending_approval"),
        ("received", "queued"),
        ("received", "denied"),
        ("pending_approval", "queued"),
        ("pending_approval", "denied"),
        ("pending_approval", "expired"),
        ("queued", "dispatched"),
        ("queued", "denied"),
        ("dispatched", "awaiting_worker"),
        ("dispatched", "completed"),
        ("dispatched", "queued"),
        ("dispatched", "failed"),
        ("awaiting_worker", "queued"),
        ("awaiting_worker", "completed"),
    }
)


def transition_allowed(src: str, dst: str, reason_code: str | None = None) -> bool:
    """Return whether ``src -> dst`` is in the spec table for this reason."""
    if src in TERMINAL_STATES or src not in NON_TERMINAL:
        return False
    if dst == "cancelled":
        return True
    if dst == "expired":
        return True
    if dst == "failed" and reason_code == "turn_limit_exceeded":
        return True
    if src == "queued" and dst == "queued" and reason_code == "rate_limited":
        return True
    if src == dst:
        return False
    return (src, dst) in _PAIRS


def legal_pairs() -> set[tuple[str, str, str | None]]:
    """Pairs a table-driven test can walk. The third item is the reason when one is required."""
    pairs: set[tuple[str, str, str | None]] = set()
    for src, dst in _PAIRS:
        reason = "provider_error" if (src, dst) == ("dispatched", "failed") else None
        pairs.add((src, dst, reason))
    for src in NON_TERMINAL:
        pairs.add((src, "cancelled", "cancelled"))
        pairs.add((src, "expired", "deadline_exceeded"))
        pairs.add((src, "failed", "turn_limit_exceeded"))
    pairs.add(("queued", "queued", "rate_limited"))
    return pairs


async def transition(
    session: AsyncSession,
    task: Task,
    to: str,
    *,
    at: datetime,
    actor_type: str,
    actor_id: str,
    reason_code: str | None = None,
    details: dict[str, Any] | None = None,
    receipt_id: str | None = None,
    decision: str = "allow",
) -> Task:
    """Move ``task`` to ``to`` and append one audit row, or raise HubError."""
    src = task.state
    if not transition_allowed(src, to, reason_code):
        raise HubError(
            "invalid_transition",
            detail=f"cannot move {src} to {to}",
            details={"from": src, "to": to, "reason_code": reason_code},
        )
    expected = task.version
    new_version = expected + 1
    action = "limit.decision" if reason_code == "rate_limited" and src == to else "task.transition"
    result = await session.execute(
        update(Task)
        .where(Task.task_id == task.task_id, Task.version == expected)
        .values(
            state=to,
            version=new_version,
            updated_at=at,
            spent_credits=task.spent_credits,
            turn_count=task.turn_count,
            # A concurrent permit attachment owns permit_id independently.
            last_receipt_id=task.last_receipt_id,
            # Thread binding has its own writer. A stale transition must
            # never overwrite a Slack timestamp committed during the send.
            requires_approval=task.requires_approval,
        )
        .execution_options(synchronize_session=False)
    )
    cursor = result if isinstance(result, CursorResult) else None
    rowcount = cursor.rowcount if cursor is not None else -1
    if rowcount != 1:
        raise HubError(
            "state_conflict",
            detail="task version changed before this transition committed",
            details={"task_id": task.task_id, "expected_version": expected},
        )
    task.state = to
    task.version = new_version
    task.updated_at = at
    await append_audit(
        session,
        at=at,
        actor_type=actor_type,
        actor_id=actor_id,
        action=action,
        task_id=task.task_id,
        from_state=src,
        to_state=to,
        decision=decision,
        reason_code=reason_code,
        receipt_id=receipt_id,
        details=details or {},
    )
    return task
