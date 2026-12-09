"""Slack button actions.

A button value is only the hub task id. The handler loads that row and
rejects the click when the verified Slack team does not own it.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from slack_hub.clock import Clock
from slack_hub.db import Task
from slack_hub.hub_errors import HubError
from slack_hub.ids import is_task_id
from slack_hub.permits import PermitPort
from slack_hub.queue import DurableQueue
from slack_hub.settings import HubSettings
from slack_hub.tasks import approve_task, deny_task
from slack_hub.tenancy import HubTask, TeamMismatch, resolve_task_for_action

_APPROVE = "amw_hub_approve"
_DENY = "amw_hub_deny"


class _RowStore:
    """One already loaded row. ``get`` does not query."""

    def __init__(self, task: Task | None) -> None:
        self._task = task

    def get(self, task_id: str) -> HubTask | None:
        row = self._task
        if row is None or row.task_id != task_id:
            return None
        # org_id is the Slack team id. This service has no separate tenant
        # column, so both parts of the tenancy key are that team.
        return HubTask(task_id=row.task_id, slack_team_id=row.org_id, amw_tenant_id=row.org_id)


def _object_id(node: object) -> str:
    if isinstance(node, dict):
        value = node.get("id")
        if isinstance(value, str):
            return value
    return ""


async def handle_block_actions(
    session: AsyncSession,
    *,
    settings: HubSettings,
    queue: DurableQueue,
    permits: PermitPort,
    clock: Clock,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Apply one Approve or Deny click. Other action ids are ignored."""
    actions = payload.get("actions")
    if not isinstance(actions, list) or len(actions) != 1 or not isinstance(actions[0], dict):
        raise HubError("validation_error", detail="one block action is required")
    action = actions[0]
    action_id = action.get("action_id")
    if action_id not in {_APPROVE, _DENY}:
        return {"ok": True, "ignored": "unsupported_action"}
    value = action.get("value")
    if not isinstance(value, str) or not is_task_id(value):
        raise HubError("validation_error", detail="action value must be a task id")
    user_id = _object_id(payload.get("user"))
    team_id = _object_id(payload.get("team"))
    if not user_id:
        raise HubError("validation_error", detail="Slack user id is required")

    row = await session.get(Task, value)
    try:
        resolve_task_for_action(_RowStore(row), value, team_id, team_id)
    except TeamMismatch as exc:
        raise HubError(
            "org_not_allowed",
            detail="task is not in this tenancy scope",
        ) from exc
    assert row is not None

    if action_id == _APPROVE:
        task = await approve_task(
            session,
            row,
            approver_user_id=user_id,
            settings=settings,
            queue=queue,
            permits=permits,
            clock=clock,
        )
    else:
        task = await deny_task(
            session,
            row,
            approver_user_id=user_id,
            settings=settings,
            clock=clock,
        )
    return {"ok": True, "task_id": task.task_id, "state": task.state}
