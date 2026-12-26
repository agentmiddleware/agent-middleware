"""Durable AMW permit issuance; no database session survives gateway I/O.

A committed pending intent means no call has been attempted. An issuing
claim is irreversible without authoritative outcome evidence: expiration
or transport ambiguity never authorizes another request. A matching late
result is retained for reconciliation, not attached to a task.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from copy import deepcopy
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from slack_hub.audit import append_audit
from slack_hub.clock import Clock
from slack_hub.db import Approval, Installation, PermitIntent, Task
from slack_hub.ids import new_id
from slack_hub.permits import (
    PermitPort,
    PermitResponseMismatch,
    aware,
    gateway_fingerprint,
    gateway_permit_id,
)
from slack_hub.policy import PolicyInput, check
from slack_hub.queue import DurableQueue
from slack_hub.settings import HubSettings
from slack_hub.state_machine import transition

_WAITING_STATES = {"received", "pending_approval"}
_UNKNOWN_OUTCOME = "permit_outcome_unknown"


def _digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _amount(value: Decimal) -> str:
    return format(Decimal(value).normalize(), "f")


def _task_binding(task: Task) -> dict[str, Any]:
    return {
        "task_id": task.task_id,
        "slack_team_id": task.slack_team_id,
        "amw_tenant_id": task.amw_tenant_id,
        "org_id": task.org_id,
        "channel_id": task.channel_id,
        "requester_user_id": task.requester_user_id,
        "bot_id": task.assigned_bot_id,
        "requires_approval": task.requires_approval,
        "approved_by_user_id": task.approved_by_user_id,
        "payload_hash": _digest(
            [task.idempotency_key, task.title, task.input_text, task.max_turns]
        ),
    }


def _worker_binding(task: Task, settings: HubSettings) -> dict[str, Any] | None:
    worker = settings.hub_worker_bots.get(task.assigned_bot_id)
    if worker is None:
        return None
    return {
        "slack_bot_id": worker.slack_bot_id,
        "slack_user_id": worker.slack_user_id,
        "amw_tenant_id": worker.amw_tenant_id,
    }


def _permit_fields(task: Task, settings: HubSettings) -> dict[str, Any]:
    return {
        "issuer_wallet_id": settings.amw_issuer_wallet_id,
        "subject_wallet_id": settings.amw_subject_wallet_id or settings.amw_issuer_wallet_id,
        "max_credits": _amount(task.budget_credits),
        "expires_at": aware(task.deadline_at).isoformat(),
        # The gateway always adds billing:charge when absent. Freeze the
        # same effective scope that existing tasks already received.
        "scopes": ["slack-hub:dispatch", "billing:charge"],
        "allowed_tools": [task.assigned_bot_id],
        # The gateway accepts and signs a caller-supplied nonce, so its
        # returned permit can be bound to this exact issuance identity.
        "nonce": hashlib.sha256(f"hub-task-{task.task_id}".encode()).hexdigest(),
    }


async def _audit(
    session: AsyncSession,
    intent: PermitIntent,
    now: datetime,
    action: str,
    reason: str,
    decision: str,
) -> None:
    # Intent details contain only correlation fields, never gateway errors,
    # request text, or credentials.
    await append_audit(
        session,
        at=now,
        actor_type="system",
        actor_id="permit-worker",
        action=action,
        task_id=intent.task_id,
        decision=decision,
        reason_code=reason,
        details={"request_hash": intent.request_hash},
    )


async def stage_permit_intent(
    session: AsyncSession,
    task: Task,
    *,
    settings: HubSettings,
    now: datetime,
    actor_type: str,
    actor_id: str,
    approval_id: str | None = None,
) -> None:
    """Write authorization evidence and the one issuance intent atomically."""
    if task.state not in _WAITING_STATES or task.permit_id is not None:
        raise RuntimeError("permit intent requires an unissued authorized task")
    key = f"hub-task-{task.task_id}"
    request_json = {
        "idempotency_key": key,
        "gateway_sha256": gateway_fingerprint(settings),
        "actor_type": actor_type,
        "actor_id": actor_id,
        "approval_id": approval_id,
        "task_version": task.version,
        "task": _task_binding(task),
        "worker": _worker_binding(task, settings),
        "permit": _permit_fields(task, settings),
    }
    intent = PermitIntent(
        task_id=task.task_id,
        idempotency_key=key,
        request_json=request_json,
        request_hash=_digest(request_json),
        task_version=task.version,
        status="pending",
        attempts=0,
        created_at=now,
        updated_at=now,
    )
    session.add(intent)
    await session.flush()
    await _audit(session, intent, now, "permit.intent", "permit_pending", "allow")


async def _binding_error(
    session: AsyncSession,
    task: Task,
    intent: PermitIntent,
    settings: HubSettings,
    now: datetime,
    *,
    dispatch: bool = False,
) -> str | None:
    """Revalidate immutable request, active installation, approval and policy."""
    if dispatch:
        if task.state != "queued" or task.version <= intent.task_version:
            return "task_not_dispatchable"
    elif (
        task.state not in _WAITING_STATES
        or task.version != intent.task_version
        or task.permit_id is not None
    ):
        return "task_not_dispatchable"
    if not dispatch and aware(task.deadline_at) <= now:
        return "deadline_exceeded"
    # Compare canonical fields, not only the digest: a modified task or
    # mismatched runtime gateway scope must not be authorized by an old intent.
    saved = intent.request_json
    if (
        not isinstance(saved, dict)
        or _digest(saved) != intent.request_hash
        or saved.get("task_version") != intent.task_version
        or saved.get("task") != _task_binding(task)
        or saved.get("worker") != _worker_binding(task, settings)
        or saved.get("permit") != _permit_fields(task, settings)
        or saved.get("gateway_sha256") != gateway_fingerprint(settings)
        or saved.get("idempotency_key") != intent.idempotency_key
        or intent.idempotency_key != f"hub-task-{task.task_id}"
        or not settings.amw_issuer_wallet_id.strip()
        or not settings.amw_gateway_url.strip()
    ):
        return "permit_binding_changed"

    # The lock prevents installation reassignment through this transaction's
    # commit. It is never held across an external request.
    installed = await session.scalar(
        select(Installation.slack_team_id)
        .where(
            Installation.slack_team_id == task.slack_team_id,
            Installation.amw_tenant_id == task.amw_tenant_id,
            Installation.revoked_at.is_(None),
        )
        .with_for_update(read=True)
    )
    if installed is None:
        return "installation_not_found"
    worker = settings.hub_worker_bots.get(task.assigned_bot_id)
    if worker is None or worker.amw_tenant_id not in (None, task.amw_tenant_id):
        return "permit_worker_binding_changed"

    # Re-evaluate the *original* policy decision, including whether approval
    # is now required. Dispatch accounting is evaluated separately.
    channel = settings.hub_allowed_channels.get(task.channel_id)
    decision = check(
        PolicyInput(
            org_id=task.org_id,
            channel_id=task.channel_id,
            requester_user_id=task.requester_user_id,
            bot_id=task.assigned_bot_id,
            task_id=task.task_id,
            task_state="received",
            action="create",
            actor_type="coordinator",
            actor_id=task.requester_user_id,
            estimated_credits=Decimal(task.budget_credits),
            spent_credits=Decimal("0"),
            budget_credits=Decimal(task.budget_credits),
            is_slack_connect_channel=bool(channel and channel.slack_connect),
        ),
        settings,
    )
    if not decision.allowed:
        return decision.reason_code
    if task.requires_approval or decision.requires_approval:
        approval_id = saved.get("approval_id")
        approver = task.approved_by_user_id
        if (
            not isinstance(approval_id, str)
            or not approver
            or approver == task.requester_user_id
            or approver not in settings.hub_approvers.get(task.org_id, [])
        ):
            return "permit_approval_invalid"
        approval = await session.scalar(
            select(Approval)
            .where(Approval.approval_id == approval_id, Approval.task_id == task.task_id)
            .with_for_update(read=True)
        )
        if (
            approval is None
            or approval.status != "granted"
            or approval.approver_user_id != approver
            or approval.decided_at is None
            or aware(approval.decided_at) >= aware(approval.expires_at)
            or aware(approval.decided_at) > now
        ):
            return "permit_approval_invalid"
    return None


async def dispatch_permit_error(
    session: AsyncSession, task: Task, settings: HubSettings, now: datetime
) -> str | None:
    """A production provider claim may never rely on a legacy/bare permit ID."""
    if settings.hub_env != "production":
        return None
    intent = await session.get(PermitIntent, task.task_id, with_for_update=True)
    if (
        intent is None
        or intent.status != "issued"
        or not task.permit_id
        or intent.permit_id != task.permit_id
    ):
        return "permit_not_committed"
    return await _binding_error(session, task, intent, settings, now, dispatch=True)


async def _mark(
    session: AsyncSession,
    intent: PermitIntent,
    now: datetime,
    status: str,
    reason: str,
    *,
    permit_id: str | None = None,
) -> bool:
    # CAS the exact observed status and owner, including SQLite where row
    # locks are not supported. A late response can record a quarantined ID
    # but never overwrite completed work or a different claim.
    result = await session.execute(
        update(PermitIntent)
        .where(
            PermitIntent.task_id == intent.task_id,
            PermitIntent.status == intent.status,
            PermitIntent.claim_token == intent.claim_token,
        )
        .values(status=status, last_error_code=reason, updated_at=now, permit_id=permit_id)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        return False
    await _audit(session, intent, now, f"permit.{status}", reason, "deny")
    return True


async def _expire_claims(
    factory: async_sessionmaker[AsyncSession], clock: Clock, limit: int
) -> None:
    now = clock.now()
    async with factory.begin() as session:
        expired = (
            await session.scalars(
                select(PermitIntent)
                .where(PermitIntent.status == "issuing", PermitIntent.claim_expires_at <= now)
                .order_by(PermitIntent.claim_expires_at, PermitIntent.task_id)
                .limit(limit)
            )
        ).all()
        for intent in expired:
            await _mark(session, intent, now, "held", _UNKNOWN_OUTCOME)


async def _claim(
    factory: async_sessionmaker[AsyncSession],
    task_id: str,
    settings: HubSettings,
    clock: Clock,
    lease_seconds: int,
) -> tuple[str, dict[str, Any], datetime, datetime] | None:
    async with factory.begin() as session:
        # Task -> intent lock order is also used in completion and dispatch.
        task = await session.get(Task, task_id, with_for_update=True)
        intent = await session.get(PermitIntent, task_id, with_for_update=True)
        if task is None or intent is None or intent.status != "pending":
            return None
        now = clock.now()
        error = await _binding_error(session, task, intent, settings, now)
        # Installation/approval locks may also wait. Never act on the
        # timestamp sampled before a row-lock acquisition.
        now = clock.now()
        deadline = aware(task.deadline_at)
        if deadline <= now:
            error = "deadline_exceeded"
        if error:
            if await _mark(session, intent, now, "cancelled", error):
                if task.state in _WAITING_STATES:
                    await transition(
                        session,
                        task,
                        "expired" if error == "deadline_exceeded" else "denied",
                        at=now,
                        actor_type="system",
                        actor_id="permit-worker",
                        reason_code=error,
                        decision="deny",
                    )
            return None
        token = new_id("pcl")
        claim_expiry = now + timedelta(seconds=lease_seconds)
        result = await session.execute(
            update(PermitIntent)
            .where(
                PermitIntent.task_id == task_id,
                PermitIntent.status == "pending",
                PermitIntent.attempts == 0,
            )
            .values(
                status="issuing",
                claim_token=token,
                claim_expires_at=claim_expiry,
                attempts=1,
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        if result.rowcount != 1:
            return None
        await _audit(session, intent, now, "permit.claimed", "permit_issuing", "allow")
        return token, deepcopy(intent.request_json), claim_expiry, deadline


async def _settle(
    factory: async_sessionmaker[AsyncSession],
    task_id: str,
    token: str,
    permit_id: str | None,
    settings: HubSettings,
    queue: DurableQueue,
    clock: Clock,
    *,
    unverified_ref: bool = False,
) -> None:
    async with factory.begin() as session:
        task = await session.get(Task, task_id, with_for_update=True)
        intent = await session.get(PermitIntent, task_id, with_for_update=True)
        now = clock.now()
        if (
            task is None
            or intent is None
            or intent.claim_token != token
            or intent.status not in {"issuing", "held"}
        ):
            return
        if unverified_ref:
            # A malformed response may still reference an actual gateway
            # issuance. Preserve only its bounded ID as *unverified*
            # reconciliation evidence; this branch can never queue a task.
            candidate_id = gateway_permit_id(permit_id)
            reason = "permit_response_mismatch"
            if candidate_id is not None:
                changed = await _mark(
                    session, intent, now, "quarantined", reason, permit_id=candidate_id
                )
                if changed and task.state in _WAITING_STATES:
                    await transition(
                        session,
                        task,
                        "denied",
                        at=now,
                        actor_type="system",
                        actor_id="permit-worker",
                        reason_code=reason,
                        decision="deny",
                    )
            elif intent.status == "issuing":
                await _mark(session, intent, now, "held", reason)
            return
        if permit_id is None:
            if intent.status == "issuing":
                await _mark(session, intent, now, "held", _UNKNOWN_OUTCOME)
            return
        error = (
            "permit_claim_expired"
            if intent.status == "held"
            or intent.claim_expires_at is None
            or aware(intent.claim_expires_at) <= now
            else await _binding_error(session, task, intent, settings, now)
        )
        # Re-read time after acquiring installation/approval locks. A claim
        # or task may expire during validation even though the response arrived
        # while both were live.
        now = clock.now()
        if (
            intent.status == "held"
            or intent.claim_expires_at is None
            or aware(intent.claim_expires_at) <= now
        ):
            error = "permit_claim_expired"
        elif aware(task.deadline_at) <= now:
            error = "deadline_exceeded"
        if error is not None:
            if await _mark(session, intent, now, "quarantined", error, permit_id=permit_id):
                # A known orphan is retained as evidence but NEVER attached
                # to the task; operator reconciliation/revocation is separate.
                if task.state in _WAITING_STATES and error != "permit_claim_expired":
                    await transition(
                        session,
                        task,
                        "expired" if error == "deadline_exceeded" else "denied",
                        at=now,
                        actor_type="system",
                        actor_id="permit-worker",
                        reason_code=error,
                        decision="deny",
                    )
            return
        result = await session.execute(
            update(PermitIntent)
            .where(
                PermitIntent.task_id == task_id,
                PermitIntent.status == "issuing",
                PermitIntent.claim_token == token,
            )
            .values(status="issued", permit_id=permit_id, updated_at=now)
            .execution_options(synchronize_session=False)
        )
        if result.rowcount != 1:
            return
        task.permit_id = permit_id
        await transition(
            session,
            task,
            "queued",
            at=now,
            actor_type="system",
            actor_id="permit-worker",
            reason_code="permit_committed",
        )
        await queue.enqueue(task_id, now, session=session)
        await _audit(session, intent, now, "permit.issued", "permit_committed", "allow")


async def process_pending_permits(
    factory: async_sessionmaker[AsyncSession],
    *,
    settings: HubSettings,
    permits: PermitPort,
    queue: DurableQueue,
    clock: Clock,
    lease_seconds: int,
    limit: int,
) -> None:
    """Sweep expired claims and process new intents; never redispatch a claim."""
    if settings.hub_env != "production":
        return
    await _expire_claims(factory, clock, limit)
    async with factory() as session:
        task_ids = (
            await session.scalars(
                select(PermitIntent.task_id)
                .where(PermitIntent.status == "pending")
                .order_by(PermitIntent.created_at, PermitIntent.task_id)
                .limit(limit)
            )
        ).all()
    for task_id in task_ids:
        claimed = await _claim(factory, task_id, settings, clock, lease_seconds)
        if claimed is None:
            continue
        token, request_json, claim_expiry, deadline = claimed
        # A claim commit can itself wait for the audit lock. Do not send if
        # the task or claim has already expired; the committed claim remains
        # held conservatively. Use only the remaining authorized time for I/O.
        remaining = (min(claim_expiry, deadline) - clock.now()).total_seconds()
        if remaining <= 0:
            await _settle(factory, task_id, token, None, settings, queue, clock)
            continue
        # No session or lock is alive. A crash here leaves a durable hold;
        # even explicit HTTP errors do not prove nonissuance.
        permit_id = None
        unverified_ref = False
        try:
            async with asyncio.timeout(remaining):
                returned = await permits.issue_intent(request_json)
            if isinstance(returned, str) and returned.strip() == returned and returned:
                permit_id = returned
        except PermitResponseMismatch as exc:
            permit_id = exc.candidate_id
            unverified_ref = True
        except Exception:
            # Never persist arbitrary exception strings, which may contain
            # gateway bodies, keys or endpoints.
            pass
        await _settle(
            factory,
            task_id,
            token,
            permit_id,
            settings,
            queue,
            clock,
            unverified_ref=unverified_ref,
        )
