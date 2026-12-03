"""Team scoping for hub task actions.

Tenancy key: (slack_team_id, amw_tenant_id). This module does not touch a database.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


class TeamMismatch(Exception):
    """The verified Slack team does not own this task."""


@dataclass(frozen=True)
class HubTask:
    task_id: str
    slack_team_id: str
    amw_tenant_id: str


class TaskStore(Protocol):
    def get(self, task_id: str) -> HubTask | None:
        """Return the task or None when this store has no such id."""
        ...


def resolve_task_for_action(store: TaskStore, task_id: str, verified_team_id: str) -> HubTask:
    """Load a task for an action and reject a Slack team mismatch.

    ``verified_team_id`` is the team from the verified Slack request.
    A missing task is rejected the same way, so the caller does not approve.
    """
    task = store.get(task_id)
    if task is None or task.slack_team_id != verified_team_id or task.task_id != task_id:
        raise TeamMismatch("task is not in this Slack team")
    return task
