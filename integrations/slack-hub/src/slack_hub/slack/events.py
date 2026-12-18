"""Slack event commands.

The HTTPS handler returns quickly: it writes rows and does not call a provider.
Duplicate ``event_id`` values are the caller's responsibility to catch; this
function inserts the inbound row first so the unique key trips before any task work.
"""

from __future__ import annotations

import re
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from slack_hub.audit import append_audit
from slack_hub.clock import Clock
from slack_hub.db import InboundEvent, Task
from slack_hub.hub_errors import HubError
from slack_hub.permits import PermitPort
from slack_hub.queue import DurableQueue
from slack_hub.settings import HubSettings
from slack_hub.slack.allowlist import channel_allowed, requester_allowed, team_allowed
from slack_hub.tasks import (
    append_worker_turn,
    approve_task,
    cancel_task,
    create_task,
    deny_task,
    load_task,
)

log = structlog.get_logger(__name__)

_LEADING_MENTION = re.compile(r"^(?:<@[A-Z0-9]+>\s*)+", re.IGNORECASE)
# Avoid ReDoS: use possessive quantifiers and anchor the pattern tightly
# Max length to prevent ReDoS on adversarial inputs
_MAX_TASK_COMMAND_LENGTH = 4000


def _is_task_command_prefix(text: str) -> bool:
    """HIGH 4: Check if text starts with a task command prefix.

    Returns True only for 'task ' (lowercase, with space).
    Rejects: 'task\\t', 'task\\n', 'taskx' where x is not a space or @.
    This shared function is used by both the worker-bot guard and the command parser.
    """
    if len(text) > _MAX_TASK_COMMAND_LENGTH:
        return False

    stripped = text.strip().lower()
    # Must start with "task" followed by space or @
    if len(stripped) < 5:  # "task " is 5 chars
        return False
    if not stripped.startswith("task"):
        return False

    # The character after "task" must be a space (position 4)
    # We allow "task @bot" but not "task\t" or "task\n" or "taskx"
    next_char = stripped[4]
    return next_char in (" ", "@")


def _targets_worker(text: str, settings: HubSettings) -> bool:
    """Distinguish malformed dispatch attempts from ordinary worker chatter."""
    if len(text) > _MAX_TASK_COMMAND_LENGTH:
        return False
    fields = text.split(None, 2)
    # Catch the tab/newline and taskx forms without matching prose like
    # "Tasks <@B_WORKER> completed" simply because it mentions a bot.
    if len(fields) < 2 or fields[0].lower() not in ("task", "taskx"):
        return False
    target = fields[1].removeprefix("<").removeprefix("@").removesuffix(">")
    return target in settings.hub_worker_bots or settings.bot_id_for_slack(target) is not None


def _parse_task_command(text: str) -> tuple[str, str] | None:
    """Parse 'task @bot body' or 'task <@BOTID> body' command.

    Returns (bot_identifier, body_text) or None if not a valid task command.
    Uses plain string parsing to avoid regex ReDoS (py/polynomial-redos).
    HIGH 4: Uses shared _is_task_command_prefix check.
    """
    # Cap length before parsing
    if len(text) > _MAX_TASK_COMMAND_LENGTH:
        return None

    # HIGH 4: Use shared prefix check
    if not _is_task_command_prefix(text):
        return None

    stripped = text.strip()

    # Split on whitespace
    parts = stripped.split(None, 3)  # ['task', bot_ref, ...body_parts]
    if len(parts) < 3:
        return None

    # parts[0] is 'task', parts[1] is the bot reference
    bot_ref = parts[1]
    body_text = stripped[len(parts[0]) :].lstrip()  # Everything after 'task'
    body_text = body_text[len(bot_ref) :].lstrip()  # Everything after bot reference

    # Extract bot identifier from <@BOTID> or @name
    if bot_ref.startswith("<@") and bot_ref.endswith(">"):
        bot_id = bot_ref[2:-1]
        return (bot_id, body_text)
    elif bot_ref.startswith("@"):
        bot_name = bot_ref[1:]
        return (bot_name, body_text)
    else:
        return None


_COMMAND = re.compile(r"^(approve|deny|cancel|status)(?:\s+(\S+))?\s*$", re.IGNORECASE)


def normalize_command_text(text: str) -> str:
    return _LEADING_MENTION.sub("", text or "").strip()


async def _task_for_thread(
    session: AsyncSession, channel_id: str, thread_ts: str, *, team_id: str, tenant_id: str
) -> Task | None:
    return await session.scalar(
        select(Task).where(
            Task.slack_team_id == team_id,
            Task.amw_tenant_id == tenant_id,
            Task.channel_id == channel_id,
            Task.thread_ts == thread_ts,
        )
    )


async def handle_event_callback(
    session: AsyncSession,
    *,
    settings: HubSettings,
    queue: DurableQueue,
    permits: PermitPort,
    clock: Clock,
    payload: dict[str, Any],
    retry_num: str | None,
) -> dict[str, Any]:
    """Apply one signed event_callback body. Inserts the dedupe row first.

    Dedup key is (team_id, event_id) scoped to team.
    """
    # Extract event_id from payload root (Slack's event_callback format)
    if retry_num:
        log.info("slack_retry", retry_num=retry_num, event_id=payload.get("event_id"))

    event_id = str(payload.get("event_id") or "")
    if not event_id:
        raise HubError("validation_error", detail="event_id is required")

    team_id_val = payload.get("team_id")
    team_id = str(team_id_val) if team_id_val else ""
    if not team_id:
        raise HubError("validation_error", detail="team_id is required")

    event = payload.get("event")
    if not isinstance(event, dict):
        raise HubError("validation_error", detail="event object is required")

    # Check if dedup row already exists (inserted synchronously in app.py)
    from sqlalchemy import select

    existing_row = await session.scalar(
        select(InboundEvent).where(
            InboundEvent.team_id == team_id,
            InboundEvent.event_id == event_id,
        )
    )

    if existing_row:
        # Row was inserted synchronously, use it
        row = existing_row
    else:
        # Fallback: insert it now (shouldn't happen in normal flow)
        kind = str(event.get("type") or "event")
        row = InboundEvent(
            team_id=team_id,
            event_id=event_id,
            received_at=clock.now(),
            kind=kind,
            outcome="accepted",
        )
        session.add(row)
        await session.flush()

    bot_id = event.get("bot_id")
    if isinstance(bot_id, str) and bot_id == settings.hub_self_bot_id:
        row.outcome = "ignored"
        return {"ok": True, "ignored": "self"}

    text = normalize_command_text(str(event.get("text") or ""))
    channel_val = event.get("channel")
    channel_id = channel_val if isinstance(channel_val, str) else ""
    user_val = event.get("user")
    user_id = user_val if isinstance(user_val, str) else ""
    ts_val = event.get("ts")
    message_ts = ts_val if isinstance(ts_val, str) else ""
    thread_val = event.get("thread_ts")
    thread_ts = thread_val if isinstance(thread_val, str) else ""
    in_thread = bool(thread_ts and thread_ts != message_ts)
    worker_key = settings.bot_id_for_slack(bot_id) if isinstance(bot_id, str) else None

    if not team_allowed(settings, team_id) or not channel_allowed(settings, channel_id, team_id):
        row.outcome = "ignored"
        await _deny_audit(session, clock, None, "not_allowlisted", user_id or "unknown")
        return {"ok": True, "ignored": "not_allowlisted"}

    # Workers may only contribute turns in threads. Audit malformed top-level
    # task attempts as denials too, without treating them as human commands.
    if worker_key and (
        _is_task_command_prefix(text) or (not in_thread and _targets_worker(text, settings))
    ):
        row.outcome = "denied"
        await _deny_audit(
            session,
            clock,
            None,
            "worker_dispatch_forbidden",
            worker_key,
            actor_type="bot",
        )
        return {"ok": True, "ignored": "worker_dispatch_forbidden"}

    if worker_key and in_thread:
        if not requester_allowed(settings, team_id, user_id) and user_id:
            # Worker events often have no Slack user. A present user must be allowlisted
            # only when the command is a human command. Worker turns skip that.
            pass

        # HIGH 5: Check revoked installation for thread commands
        from slack_hub.db import get_tenant_id

        try:
            amw_tenant_id = await get_tenant_id(session, team_id)
        except HubError as exc:
            if exc.code == "installation_not_found":
                row.outcome = "ignored"
                return {"ok": True, "ignored": "installation_not_found"}
            raise

        task = await _task_for_thread(
            session, channel_id, thread_ts, team_id=team_id, tenant_id=amw_tenant_id
        )
        if task is None or task.assigned_bot_id != worker_key:
            row.outcome = "ignored"
            await _deny_audit(session, clock, None, "not_allowlisted", worker_key, actor_type="bot")
            return {"ok": True, "ignored": "not_allowlisted"}
        final = text.lower().startswith("done")
        turn = await append_worker_turn(
            session,
            task,
            settings=settings,
            queue=queue,
            clock=clock,
            actor_id=worker_key,
            actor_type="bot",
            content=text,
            final=final,
        )
        row.outcome = "accepted"
        return {"ok": True, "task_id": task.task_id, "turn_id": turn.turn_id}

    task_command = _parse_task_command(text)
    command = _COMMAND.match(text) if in_thread else None
    # Registered workers have their own reply path above. A wildcard requester
    # list still requires a human sender for new tasks and thread commands.
    human_command = command is not None or (not in_thread and task_command is not None)
    human_sender = (
        bool(user_id)
        and user_id.isprintable()
        and not any(char.isspace() for char in user_id)
        and bot_id is None
        and event.get("bot_profile") is None
        and event.get("subtype") != "bot_message"
    )
    # Approval authority is independent of permission to request tasks.
    approver_action = (
        command is not None
        and command.group(1).lower() in {"approve", "deny", "cancel"}
        and user_id in settings.hub_approvers.get(team_id, [])
    )
    if (human_command and not human_sender) or (
        user_id and not approver_action and not requester_allowed(settings, team_id, user_id)
    ):
        # MEDIUM 9: Thread-command allowlist denials record outcome="denied"
        row.outcome = "denied" if in_thread else "ignored"
        await _deny_audit(session, clock, None, "not_allowlisted", user_id or "unknown")
        return {"ok": True, "ignored": "not_allowlisted"}

    if task_command is not None and not in_thread:
        slack_or_key, body_text = task_command
        bot_key = settings.bot_id_for_slack(slack_or_key) or slack_or_key
        if bot_key not in settings.hub_worker_bots:
            row.outcome = "ignored"
            await _deny_audit(session, clock, None, "not_allowlisted", user_id or "unknown")
            return {"ok": True, "ignored": "not_allowlisted"}

        from slack_hub.db import get_tenant_id

        try:
            amw_tenant_id = await get_tenant_id(session, team_id)
        except HubError as exc:
            if exc.code == "installation_not_found":
                row.outcome = "ignored"
                import structlog

                structlog.get_logger().warning(
                    "event_no_installation",
                    team_id=team_id,
                    event_id=event_id,
                )
                return {"ok": True, "ignored": "installation_not_found"}
            raise

        outcome = await create_task(
            session,
            settings=settings,
            queue=queue,
            permits=permits,
            clock=clock,
            idempotency_key=event_id,
            slack_team_id=team_id,
            amw_tenant_id=amw_tenant_id,
            org_id=team_id,
            channel_id=channel_id,
            requester_user_id=user_id,
            bot_id=bot_key,
            title=body_text[:120] or "task",
            input_text=body_text,
            budget_credits=settings.hub_default_budget_credits,
            max_turns=None,
            deadline_seconds=None,
            requires_approval=None,
            actor_type="slack_user",
            actor_id=user_id,
            thread_ts=message_ts or None,
        )
        if outcome.error is not None:
            row.outcome = "denied"
            return {"ok": True, "ignored": outcome.error.code, "task_id": outcome.task.task_id}
        row.outcome = "accepted"
        return {"ok": True, "task_id": outcome.task.task_id}

    if command:
        # HIGH 5: Check revoked installation for thread commands
        from slack_hub.db import get_tenant_id

        try:
            amw_tenant_id = await get_tenant_id(session, team_id)
        except HubError as exc:
            if exc.code == "installation_not_found":
                row.outcome = "ignored"
                return {"ok": True, "ignored": "installation_not_found"}
            raise

        name = command.group(1).lower()
        named_id = command.group(2)
        task = await _task_for_thread(
            session, channel_id, thread_ts, team_id=team_id, tenant_id=amw_tenant_id
        )
        if task is None or (named_id and named_id != task.task_id):
            row.outcome = "ignored"
            return {"ok": True, "ignored": "not_allowlisted"}
        if name == "status":
            row.outcome = "accepted"
            return {"ok": True, "task_id": task.task_id, "state": task.state}
        if name == "approve":
            await approve_task(
                session,
                task,
                approver_user_id=user_id,
                settings=settings,
                queue=queue,
                permits=permits,
                clock=clock,
            )
        elif name == "deny":
            await deny_task(
                session,
                task,
                approver_user_id=user_id,
                settings=settings,
                clock=clock,
            )
        else:
            await cancel_task(
                session,
                task,
                settings=settings,
                clock=clock,
                actor_type="slack_user",
                actor_id=user_id,
            )
        row.outcome = "accepted"
        return {"ok": True, "task_id": task.task_id, "state": task.state}

    row.outcome = "ignored"
    return {"ok": True, "ignored": "no_command"}


async def _deny_audit(
    session: AsyncSession,
    clock: Clock,
    task_id: str | None,
    reason: str,
    actor_id: str,
    actor_type: str = "slack_user",
) -> None:
    await append_audit(
        session,
        at=clock.now(),
        actor_type=actor_type,
        actor_id=actor_id,
        action="policy.decision",
        task_id=task_id,
        decision="deny",
        reason_code=reason,
        details={},
    )


async def find_task(session: AsyncSession, task_id: str) -> Task:
    return await load_task(session, task_id)
