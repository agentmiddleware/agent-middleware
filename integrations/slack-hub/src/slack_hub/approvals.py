"""Approval requests. The approver must be on the org list and must not be the requester."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from slack_hub.audit import append_audit
from slack_hub.db import Approval, Task
from slack_hub.hub_errors import HubError
from slack_hub.ids import new_id
from slack_hub.policy import ActorType
from slack_hub.settings import HubSettings
from slack_hub.state_machine import transition


async def open_approval(
    session: AsyncSession,
    task: Task,
    *,
    at: datetime,
    ttl_seconds: int,
    reason: str,
    actor_type: ActorType,
    actor_id: str,
) -> Approval:
    row = Approval(
        approval_id=new_id("apr"),
        task_id=task.task_id,
        status="pending",
        requested_reason=reason,
        approver_user_id=None,
        decided_at=None,
        expires_at=at + timedelta(seconds=ttl_seconds),
    )
    session.add(row)
    await append_audit(
        session,
        at=at,
        actor_type=actor_type,
        actor_id=actor_id,
        action="approval.requested",
        task_id=task.task_id,
        reason_code="approval_required",
        details={"expires_at": row.expires_at.isoformat()},
    )
    await session.flush()
    return row


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _assert_approver(settings: HubSettings, task: Task, approver_user_id: str) -> None:
    if approver_user_id == task.requester_user_id:
        raise HubError(
            "approver_is_requester",
            detail="the requester cannot approve their own task",
            details={"task_id": task.task_id},
        )
    allowed = settings.hub_approvers.get(task.org_id, [])
    if approver_user_id not in allowed:
        raise HubError(
            "approver_not_allowed",
            detail="approver is not on the org allowlist",
            details={"task_id": task.task_id, "approver_user_id": approver_user_id},
        )


async def _pending(session: AsyncSession, task_id: str) -> Approval:
    row = await session.scalar(
        select(Approval).where(Approval.task_id == task_id, Approval.status == "pending")
    )
    if row is None:
        raise HubError(
            "invalid_transition",
            detail="this task has no pending approval",
            details={"task_id": task_id},
        )
    return row


async def grant(
    session: AsyncSession,
    task: Task,
    *,
    approver_user_id: str,
    at: datetime,
    settings: HubSettings,
    actor_type: ActorType = "slack_user",
) -> Approval:
    _assert_approver(settings, task, approver_user_id)
    row = await _pending(session, task.task_id)
    if _aware(row.expires_at) <= at:
        row.status = "expired"
        row.decided_at = at
        row.approver_user_id = approver_user_id
        await transition(
            session,
            task,
            "expired",
            at=at,
            actor_type=actor_type,
            actor_id=approver_user_id,
            reason_code="approval_expired",
        )
        await append_audit(
            session,
            at=at,
            actor_type=actor_type,
            actor_id=approver_user_id,
            action="approval.expired",
            task_id=task.task_id,
            reason_code="approval_expired",
        )
        return row
    row.status = "granted"
    row.approver_user_id = approver_user_id
    row.decided_at = at
    await append_audit(
        session,
        at=at,
        actor_type=actor_type,
        actor_id=approver_user_id,
        action="approval.granted",
        task_id=task.task_id,
        decision="allow",
        reason_code="approval_granted",
    )
    return row


async def deny(
    session: AsyncSession,
    task: Task,
    *,
    approver_user_id: str,
    at: datetime,
    settings: HubSettings,
    actor_type: ActorType = "slack_user",
) -> Approval:
    _assert_approver(settings, task, approver_user_id)
    row = await _pending(session, task.task_id)
    row.status = "denied"
    row.approver_user_id = approver_user_id
    row.decided_at = at
    await transition(
        session,
        task,
        "denied",
        at=at,
        actor_type=actor_type,
        actor_id=approver_user_id,
        reason_code="approval_denied",
    )
    await append_audit(
        session,
        at=at,
        actor_type=actor_type,
        actor_id=approver_user_id,
        action="approval.denied",
        task_id=task.task_id,
        decision="deny",
        reason_code="approval_denied",
    )
    return row


async def expire_due(
    session: AsyncSession,
    *,
    at: datetime,
) -> list[str]:
    """Move pending approvals whose deadline has passed to expired."""
    rows = (
        await session.scalars(
            select(Approval)
            .where(Approval.status == "pending", Approval.expires_at <= at)
            .order_by(Approval.task_id)
        )
    ).all()
    expired: list[str] = []
    for row in rows:
        if _aware(row.expires_at) > at:
            continue
        task = await session.get(Task, row.task_id, with_for_update=True, populate_existing=True)
        if task is None or task.state != "pending_approval":
            continue
        # The pending snapshot can predate a grant. After locking Task,
        # reload Approval, preserving the common task -> approval order.
        await session.refresh(row, with_for_update=True)
        if row.status != "pending" or _aware(row.expires_at) > at:
            continue
        row.status = "expired"
        row.decided_at = at
        await transition(
            session,
            task,
            "expired",
            at=at,
            actor_type="system",
            actor_id="approvals",
            reason_code="approval_expired",
        )
        await append_audit(
            session,
            at=at,
            actor_type="system",
            actor_id="approvals",
            action="approval.expired",
            task_id=task.task_id,
            reason_code="approval_expired",
        )
        expired.append(task.task_id)
    return expired
