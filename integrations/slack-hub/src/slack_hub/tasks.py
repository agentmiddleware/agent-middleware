"""Task create, approval, cancel, and worker turns.

The database is authoritative. These functions change task state only through
``transition`` (one audit row in that same transaction) or through an explicit
audit insert for create and policy.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from slack_hub.approvals import deny as deny_approval
from slack_hub.approvals import grant as grant_approval
from slack_hub.approvals import open_approval
from slack_hub.audit import append_audit, pending_creation
from slack_hub.clock import Clock
from slack_hub.db import TERMINAL_STATES, Task, TranscriptPost, Turn
from slack_hub.hub_errors import HubError
from slack_hub.idempotency import compute_idempotency_hmac
from slack_hub.ids import is_receipt_id, new_id, new_task_id
from slack_hub.permit_workflow import stage_permit_intent
from slack_hub.permits import PermitPort, stage_permit
from slack_hub.policy import Action, ActorType, PolicyDecision, PolicyInput, check
from slack_hub.queue import DurableQueue
from slack_hub.settings import HubSettings
from slack_hub.state_machine import transition


@dataclass
class CreateOutcome:
    task: Task
    created: bool
    error: HubError | None = None


def fingerprint_payload(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def create_fingerprint(
    *,
    org_id: str,
    channel_id: str,
    requester_user_id: str,
    bot_id: str,
    title: str,
    input_text: str,
    budget_credits: Decimal,
    max_turns: int | None,
    deadline_seconds: int | None,
    requires_approval: bool | None,
) -> str:
    return fingerprint_payload(
        {
            "org_id": org_id,
            "channel_id": channel_id,
            "requester_user_id": requester_user_id,
            "bot_id": bot_id,
            "title": title,
            "input_text": input_text,
            "budget_credits": format(Decimal(budget_credits), "f"),
            "max_turns": max_turns,
            "deadline_seconds": deadline_seconds,
            "requires_approval": requires_approval,
        }
    )


async def _stored_fingerprint(session: AsyncSession, task_id: str) -> str | None:
    from slack_hub.db import AuditEvent

    rows = (
        await session.scalars(
            select(AuditEvent)
            .where(AuditEvent.task_id == task_id, AuditEvent.action == "task.created")
            .order_by(AuditEvent.audit_id.asc())
        )
    ).all()
    creation = rows[0] if rows else pending_creation(session, task_id)
    if creation is None:
        return None
    details = creation.details or {}
    value = details.get("fingerprint")
    return value if isinstance(value, str) else None


async def record_policy(
    session: AsyncSession,
    decision: PolicyDecision,
    *,
    at: Any,
    task_id: str | None,
    actor_type: ActorType,
    actor_id: str,
) -> None:
    await append_audit(
        session,
        at=at,
        actor_type=actor_type,
        actor_id=actor_id,
        action="policy.decision",
        task_id=task_id,
        decision="allow" if decision.allowed else "deny",
        reason_code=decision.reason_code,
        details={"decision_id": decision.decision_id, "checks": decision.checks},
    )


async def load_task(
    session: AsyncSession,
    task_id: str,
    *,
    slack_team_id: str | None = None,
    amw_tenant_id: str | None = None,
) -> Task:
    """Load task with optional tenancy filtering.

    When slack_team_id and amw_tenant_id are provided, enforces tenancy isolation.
    """
    query = select(Task).where(Task.task_id == task_id)
    if slack_team_id is not None:
        query = query.where(Task.slack_team_id == slack_team_id)
    if amw_tenant_id is not None:
        query = query.where(Task.amw_tenant_id == amw_tenant_id)
    query = query.options(selectinload(Task.turns))

    task = await session.scalar(query)
    if task is None:
        # MEDIUM 6: Use "not_found" (not "task_not_found") for byte-identical 404 body
        raise HubError("not_found", detail="task not found")
    return task


async def bind_thread(session: AsyncSession, task: Task, thread_ts: str) -> None:
    """Bind a thread. The partial unique index is the race backstop."""
    other = await session.scalar(
        select(Task).where(
            Task.channel_id == task.channel_id,
            Task.thread_ts == thread_ts,
            Task.task_id != task.task_id,
        )
    )
    if other is not None:
        raise HubError(
            "thread_already_bound",
            detail="a task is already bound to this Slack thread",
            details={"channel_id": task.channel_id, "thread_ts": thread_ts},
        )
    task.thread_ts = thread_ts
    try:
        await session.flush()
    except IntegrityError as exc:
        raise HubError(
            "thread_already_bound",
            detail="a task is already bound to this Slack thread",
            details={"channel_id": task.channel_id, "thread_ts": thread_ts},
        ) from exc


async def add_turn(
    session: AsyncSession,
    task: Task,
    *,
    at: Any,
    role: str,
    actor_id: str,
    content: str,
    dispatch_id: str | None = None,
    provider: str | None = None,
    credits: Decimal = Decimal("0"),
    receipt_id: str | None = None,
) -> Turn:
    stored_receipt = receipt_id if is_receipt_id(receipt_id) else None
    turn = Turn(
        turn_id=new_id("trn"),
        task_id=task.task_id,
        seq=int(task.turn_count) + 1,
        role=role,
        actor_id=actor_id,
        content=content,
        dispatch_id=dispatch_id,
        provider=provider,
        credits_charged=credits,
        receipt_id=stored_receipt,
        slack_ts=None,
        created_at=at,
    )
    task.turn_count = int(task.turn_count) + 1
    task.spent_credits = Decimal(task.spent_credits) + Decimal(credits)
    if stored_receipt:
        task.last_receipt_id = stored_receipt
    session.add(turn)
    await session.flush()
    return turn


STATUS_POST_PREFIX = "pst_status_"


def status_post_scope(task: Task) -> str:
    """Bind a status-only outbox ID to the original tenant and Slack thread."""
    scope = (task.task_id, task.slack_team_id, task.amw_tenant_id, task.channel_id, task.thread_ts)
    return STATUS_POST_PREFIX + hashlib.sha256(json.dumps(scope).encode()).hexdigest()


async def queue_transcript(
    session: AsyncSession,
    *,
    task_id: str,
    turn_id: str | None,
    at: Any,
    status_for: Task | None = None,
) -> TranscriptPost:
    # A status reply must not create a billable turn or enter provider context.
    prefix = "pst"
    if status_for is not None:
        if task_id != status_for.task_id or not status_for.thread_ts or turn_id is not None:
            raise ValueError("a status reply requires its bound task thread")
        prefix = status_post_scope(status_for)
    post = TranscriptPost(
        post_id=new_id(prefix),
        task_id=task_id,
        turn_id=turn_id,
        status="pending",
        attempts=0,
        slack_ts=None,
        last_error=None,
        created_at=at,
        updated_at=at,
    )
    session.add(post)
    await session.flush()
    return post


def _policy_input(
    *,
    settings: HubSettings,
    org_id: str,
    channel_id: str,
    requester_user_id: str,
    bot_id: str,
    task_id: str,
    task_state: str,
    action: Action,
    actor_type: ActorType,
    actor_id: str,
    estimated: Decimal,
    spent: Decimal,
    budget: Decimal,
) -> PolicyInput:
    channel = settings.hub_allowed_channels.get(channel_id)
    connect = bool(channel and channel.slack_connect)
    return PolicyInput(
        org_id=org_id,
        channel_id=channel_id,
        requester_user_id=requester_user_id,
        bot_id=bot_id,
        task_id=task_id,
        task_state=task_state,
        action=action,
        actor_type=actor_type,
        actor_id=actor_id,
        estimated_credits=estimated,
        spent_credits=spent,
        budget_credits=budget,
        is_slack_connect_channel=connect,
    )


async def create_task(
    session: AsyncSession,
    *,
    settings: HubSettings,
    queue: DurableQueue,
    permits: PermitPort,
    clock: Clock,
    idempotency_key: str,
    slack_team_id: str,
    amw_tenant_id: str,
    org_id: str,
    channel_id: str,
    requester_user_id: str,
    bot_id: str,
    title: str,
    input_text: str,
    budget_credits: Decimal,
    max_turns: int | None,
    deadline_seconds: int | None,
    requires_approval: bool | None,
    actor_type: ActorType,
    actor_id: str,
    thread_ts: str | None = None,
) -> CreateOutcome:
    fingerprint = create_fingerprint(
        org_id=org_id,
        channel_id=channel_id,
        requester_user_id=requester_user_id,
        bot_id=bot_id,
        title=title,
        input_text=input_text,
        budget_credits=budget_credits,
        max_turns=max_turns,
        deadline_seconds=deadline_seconds,
        requires_approval=requires_approval,
    )
    # Compute HMAC of the idempotency key, scoped by tenant
    idempotency_hmac = compute_idempotency_hmac(
        tenant_id=amw_tenant_id,
        raw_key=idempotency_key,
        secret=settings.hub_idempotency_hmac_key,
    )
    now = clock.now()
    turns = max_turns if max_turns is not None else settings.hub_default_max_turns
    seconds = (
        deadline_seconds if deadline_seconds is not None else settings.hub_default_deadline_seconds
    )
    # Claim this one key before permit creation or any other effects. A
    # concurrent insert waits for its owner to commit or roll back. Target
    # only the idempotency constraint so unrelated failures still propagate.
    insert = pg_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
    candidate = insert(Task).values(
        task_id=new_task_id(),
        slack_team_id=slack_team_id,
        amw_tenant_id=amw_tenant_id,
        org_id=org_id,
        channel_id=channel_id,
        thread_ts=None,
        requester_user_id=requester_user_id,
        assigned_bot_id=bot_id,
        title=title,
        input_text=input_text,
        state="received",
        requires_approval=bool(requires_approval),
        budget_credits=Decimal(budget_credits),
        spent_credits=Decimal("0"),
        max_turns=turns,
        turn_count=0,
        deadline_at=now + timedelta(seconds=seconds),
        permit_id=None,
        last_receipt_id=None,
        idempotency_key=idempotency_hmac,
        version=0,
        created_at=now,
        updated_at=now,
    )
    task = await session.scalar(
        candidate.on_conflict_do_nothing(index_elements=[Task.idempotency_key]).returning(Task)
    )
    if task is None:
        # A separate READ COMMITTED statement sees the winner and its
        # creation audit together. The caller's transaction is still usable.
        existing = await session.scalar(
            select(Task).where(Task.idempotency_key == idempotency_hmac)
        )
        if existing is None:
            raise HubError("state_conflict", detail="the original task is no longer available")
        if await _stored_fingerprint(session, existing.task_id) == fingerprint:
            return CreateOutcome(existing, created=False)
        raise HubError(
            "idempotency_conflict",
            detail="this idempotency key was already used with a different body",
            details={"task_id": existing.task_id},
        )
    if thread_ts:
        await bind_thread(session, task, thread_ts)

    await append_audit(
        session,
        at=now,
        actor_type=actor_type,
        actor_id=actor_id,
        action="task.created",
        task_id=task.task_id,
        to_state="received",
        decision="allow",
        details={"fingerprint": fingerprint},
    )
    decision = check(
        _policy_input(
            settings=settings,
            org_id=org_id,
            channel_id=channel_id,
            requester_user_id=requester_user_id,
            bot_id=bot_id,
            task_id=task.task_id,
            task_state="received",
            action="create",
            actor_type=actor_type,
            actor_id=actor_id,
            estimated=Decimal(budget_credits),
            spent=Decimal("0"),
            budget=Decimal(budget_credits),
        ),
        settings,
    )
    await record_policy(
        session,
        decision,
        at=now,
        task_id=task.task_id,
        actor_type=actor_type,
        actor_id=actor_id,
    )
    if not decision.allowed:
        await transition(
            session,
            task,
            "denied",
            at=now,
            actor_type=actor_type,
            actor_id=actor_id,
            reason_code=decision.reason_code,
            details={"decision_id": decision.decision_id},
        )
        return CreateOutcome(
            task,
            created=True,
            error=HubError(
                decision.reason_code,
                detail=decision.reason_code,
                details={"task_id": task.task_id, "decision_id": decision.decision_id},
            ),
        )

    needs_approval = bool(requires_approval) or decision.requires_approval
    task.requires_approval = needs_approval
    if needs_approval:
        await transition(
            session,
            task,
            "pending_approval",
            at=now,
            actor_type=actor_type,
            actor_id=actor_id,
            reason_code="approval_required",
        )
        await open_approval(
            session,
            task,
            at=now,
            ttl_seconds=settings.hub_approval_ttl_seconds,
            reason="approval_required",
            actor_type=actor_type,
            actor_id=actor_id,
        )
        return CreateOutcome(task, created=True)

    if settings.hub_env == "production":
        await stage_permit_intent(
            session, task, settings=settings, now=now, actor_type=actor_type, actor_id=actor_id
        )
        return CreateOutcome(task, created=True)
    await transition(
        session,
        task,
        "queued",
        at=now,
        actor_type=actor_type,
        actor_id=actor_id,
        reason_code="queued",
    )
    await queue.enqueue(task.task_id, now, session=session)
    stage_permit(session, task, permits)
    return CreateOutcome(task, created=True)


async def approve_task(
    session: AsyncSession,
    task: Task,
    *,
    approver_user_id: str,
    settings: HubSettings,
    queue: DurableQueue,
    permits: PermitPort,
    clock: Clock,
    actor_type: ActorType = "slack_user",
) -> Task:
    # Acquire the task before touching Approval; all approval paths use
    # the same order, including timeout processing and permit issuance.
    await session.refresh(task, with_for_update=True)
    now = clock.now()
    decision = check(
        _policy_input(
            settings=settings,
            org_id=task.org_id,
            channel_id=task.channel_id,
            requester_user_id=task.requester_user_id,
            bot_id=task.assigned_bot_id,
            task_id=task.task_id,
            task_state=task.state,
            action="approve",
            actor_type=actor_type,
            actor_id=approver_user_id,
            estimated=Decimal("0"),
            spent=Decimal(task.spent_credits),
            budget=Decimal(task.budget_credits),
        ),
        settings,
    )
    await record_policy(
        session,
        decision,
        at=now,
        task_id=task.task_id,
        actor_type=actor_type,
        actor_id=approver_user_id,
    )
    if not decision.allowed:
        raise HubError(
            decision.reason_code, detail=decision.reason_code, details={"task_id": task.task_id}
        )
    approval = await grant_approval(
        session,
        task,
        approver_user_id=approver_user_id,
        at=now,
        settings=settings,
        actor_type=actor_type,
    )
    task.approved_by_user_id = approver_user_id
    if task.state == "expired":
        return task
    if settings.hub_env == "production":
        await stage_permit_intent(
            session,
            task,
            settings=settings,
            now=now,
            actor_type=actor_type,
            actor_id=approver_user_id,
            approval_id=approval.approval_id,
        )
        return task
    await transition(
        session,
        task,
        "queued",
        at=now,
        actor_type=actor_type,
        actor_id=approver_user_id,
        reason_code="approval_granted",
    )
    await queue.enqueue(task.task_id, now, session=session)
    stage_permit(session, task, permits)
    return task


async def deny_task(
    session: AsyncSession,
    task: Task,
    *,
    approver_user_id: str,
    settings: HubSettings,
    clock: Clock,
    actor_type: ActorType = "slack_user",
) -> Task:
    now = clock.now()
    # All approval writers lock Task before Approval.
    await session.refresh(task, with_for_update=True)
    await deny_approval(
        session,
        task,
        approver_user_id=approver_user_id,
        at=now,
        settings=settings,
        actor_type=actor_type,
    )
    return task


def _can_cancel(settings: HubSettings, task: Task, actor_id: str, actor_type: ActorType) -> bool:
    if actor_type in {"coordinator", "system"}:
        return True
    if actor_id == task.requester_user_id:
        return True
    return actor_id in settings.hub_approvers.get(task.org_id, [])


async def cancel_task(
    session: AsyncSession,
    task: Task,
    *,
    settings: HubSettings,
    clock: Clock,
    actor_type: ActorType,
    actor_id: str,
) -> Task:
    if not _can_cancel(settings, task, actor_id, actor_type):
        raise HubError("unauthorized", detail="only the requester or an admin can cancel")
    now = clock.now()
    await transition(
        session,
        task,
        "cancelled",
        at=now,
        actor_type=actor_type,
        actor_id=actor_id,
        reason_code="cancelled",
    )
    return task


async def append_worker_turn(
    session: AsyncSession,
    task: Task,
    *,
    settings: HubSettings,
    queue: DurableQueue,
    clock: Clock,
    actor_id: str,
    actor_type: ActorType,
    content: str,
    final: bool,
) -> Turn:
    """Accept a reply only after the coordinator settles the provider turn."""
    # Both Slack and the API may have loaded this object before another
    # transaction advanced the task. Re-read under lock before allocating a
    # turn sequence, including for replies from the partner gateway.
    expected = task.version
    await session.refresh(task, with_for_update=True)
    if task.state == "awaiting_worker" and task.version != expected:
        raise HubError("state_conflict", detail="the task advanced before the worker reply")
    now = clock.now()
    decision = check(
        _policy_input(
            settings=settings,
            org_id=task.org_id,
            channel_id=task.channel_id,
            requester_user_id=task.requester_user_id,
            bot_id=task.assigned_bot_id,
            task_id=task.task_id,
            task_state=task.state,
            action="worker_turn" if actor_type != "partner_gateway" else "fallback_deliver",
            actor_type="bot" if actor_type == "bot" else actor_type,
            actor_id=actor_id,
            estimated=Decimal("0"),
            spent=Decimal(task.spent_credits),
            budget=Decimal(task.budget_credits),
        ),
        settings,
    )
    await record_policy(
        session,
        decision,
        at=now,
        task_id=task.task_id,
        actor_type=actor_type,
        actor_id=actor_id,
    )
    if not decision.allowed:
        raise HubError(
            decision.reason_code,
            detail=decision.reason_code,
            details={"task_id": task.task_id, "decision_id": decision.decision_id},
        )
    if task.turn_count >= task.max_turns:
        await transition(
            session,
            task,
            "failed",
            at=now,
            actor_type=actor_type,
            actor_id=actor_id,
            reason_code="turn_limit_exceeded",
        )
        raise HubError(
            "turn_limit_exceeded", detail="turn limit exceeded", details={"task_id": task.task_id}
        )
    turn = await add_turn(
        session,
        task,
        at=now,
        role="worker",
        actor_id=actor_id,
        content=content,
    )
    await queue_transcript(session, task_id=task.task_id, turn_id=turn.turn_id, at=now)
    if final:
        await transition(
            session,
            task,
            "completed",
            at=now,
            actor_type=actor_type,
            actor_id=actor_id,
            reason_code="worker_final",
        )
    else:
        await transition(
            session,
            task,
            "queued",
            at=now,
            actor_type="coordinator",
            actor_id="dispatcher",
            reason_code="follow_up",
        )
        await queue.enqueue(task.task_id, now, session=session)
    return turn


async def expire_deadlines(session: AsyncSession, *, clock: Clock) -> list[str]:
    now = clock.now()
    rows = (
        await session.scalars(
            select(Task)
            .where(Task.deadline_at <= now, Task.state.notin_(tuple(TERMINAL_STATES)))
            .order_by(Task.task_id)
        )
    ).all()
    expired: list[str] = []
    for task in rows:
        await transition(
            session,
            task,
            "expired",
            at=now,
            actor_type="system",
            actor_id="deadline",
            reason_code="deadline_exceeded",
        )
        expired.append(task.task_id)
    return expired


def turn_dict(turn: Turn) -> dict[str, Any]:
    return {
        "turn_id": turn.turn_id,
        "task_id": turn.task_id,
        "seq": turn.seq,
        "role": turn.role,
        "actor_id": turn.actor_id,
        "content": turn.content,
        "dispatch_id": turn.dispatch_id,
        "provider": turn.provider,
        "credits_charged": format(Decimal(turn.credits_charged), "f"),
        "receipt_id": turn.receipt_id,
        "slack_ts": turn.slack_ts,
        "created_at": turn.created_at.isoformat(),
    }


def task_dict(task: Task, turns: list[Turn] | None = None) -> dict[str, Any]:
    ordered = turns if turns is not None else list(task.turns)
    ordered = sorted(ordered, key=lambda item: item.seq)
    return {
        "task_id": task.task_id,
        "state": task.state,
        "org_id": task.org_id,
        "channel_id": task.channel_id,
        "thread_ts": task.thread_ts,
        "bot_id": task.assigned_bot_id,
        "budget_credits": format(Decimal(task.budget_credits), "f"),
        "spent_credits": format(Decimal(task.spent_credits), "f"),
        "turn_count": task.turn_count,
        "max_turns": task.max_turns,
        "deadline_at": task.deadline_at.isoformat(),
        "permit_id": task.permit_id,
        "last_receipt_id": task.last_receipt_id,
        "version": task.version,
        "turns": [turn_dict(turn) for turn in ordered],
    }
