"""Slack interactive components (buttons, menus) handler.

Block action values carry only task_id. Tenancy scoping: (team_id, amw_tenant_id).
Never use private_metadata for authority - all state from DB scoped to team.
"""

from __future__ import annotations

from typing import Any

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from slack_hub.clock import Clock
from slack_hub.hub_errors import HubError
from slack_hub.permits import PermitPort
from slack_hub.queue import DurableQueue
from slack_hub.settings import HubSettings
from slack_hub.tasks import approve_task, deny_task, load_task

log = structlog.get_logger(__name__)


async def handle_interaction(
    session: AsyncSession,
    *,
    settings: HubSettings,
    clock: Clock,
    queue: DurableQueue,
    permits: PermitPort,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Handle Slack block action (approve/deny buttons).

    Tenancy: task must belong to (team_id, org_id=amw_tenant_id).
    Block action value contains only task_id; all authority comes from DB lookup.
    """
    action_type = payload.get("type")
    if action_type != "block_actions":
        return {"ok": True, "ignored": "not_block_actions"}

    team_id_val = (
        payload.get("team", {}).get("id") if isinstance(payload.get("team"), dict) else None
    )
    team_id = str(team_id_val) if team_id_val else ""
    if not team_id:
        raise HubError("validation_error", detail="team.id is required")

    user_id_val = (
        payload.get("user", {}).get("id") if isinstance(payload.get("user"), dict) else None
    )
    user_id = str(user_id_val) if user_id_val else ""
    if not user_id:
        raise HubError("validation_error", detail="user.id is required")

    actions = payload.get("actions")
    if not isinstance(actions, list) or not actions:
        raise HubError("validation_error", detail="actions list is required")

    action = actions[0]
    if not isinstance(action, dict):
        raise HubError("validation_error", detail="action must be an object")

    action_id = action.get("action_id", "")
    value = action.get("value", "")

    # Value is task_id only
    task_id = value
    if not task_id:
        raise HubError("validation_error", detail="action value (task_id) is required")

    # Load task scoped to (team_id, tenant_id)
    # Tenancy key is (slack_team_id, amw_tenant_id)
    from slack_hub.db import get_tenant_id

    # Look up tenant from verified installation
    try:
        amw_tenant_id = await get_tenant_id(session, team_id)
    except HubError as exc:
        if exc.code == "installation_not_found":
            log.warning(
                "interaction_no_installation",
                task_id=task_id,
                team_id=team_id,
            )
            # Return ephemeral refusal
            return {
                "response_type": "ephemeral",
                "text": "This workspace is not installed. Please reinstall the app.",
            }
        raise

    # Load task with tenancy filtering
    try:
        task = await load_task(session, task_id, slack_team_id=team_id, amw_tenant_id=amw_tenant_id)
    except HubError as e:
        if e.code == "task_not_found":
            # Silently reject cross-tenant access attempts (return 200 ack with no action)
            log.warning(
                "interaction_cross_tenant_blocked",
                task_id=task_id,
                team_id=team_id,
            )
            return {"ok": True, "ignored": "task_not_found"}
        raise

    # If we reach here, the task exists and belongs to this (slack_team_id, amw_tenant_id)

    # Handle approve/deny
    if action_id == "approve":
        await approve_task(
            session,
            task,
            approver_user_id=user_id,
            settings=settings,
            queue=queue,
            permits=permits,
            clock=clock,
        )
        return {"ok": True, "action": "approved"}
    elif action_id == "deny":
        await deny_task(
            session,
            task,
            approver_user_id=user_id,
            settings=settings,
            clock=clock,
        )
        return {"ok": True, "action": "denied"}
    else:
        return {"ok": True, "ignored": "unknown_action"}
