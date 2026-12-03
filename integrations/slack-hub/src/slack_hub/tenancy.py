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


def resolve_task_for_action(
    store: TaskStore,
    task_id: str,
    verified_team_id: str,
    verified_tenant_id: str,
) -> HubTask:
    """Load a task for an action and reject a tenancy mismatch.

    ``verified_team_id`` and ``verified_tenant_id`` form the composite tenancy
    key from the verified Slack request. A missing task or either ID mismatch
    is rejected the same way, so the caller does not approve.
    """
    task = store.get(task_id)
    if (
        task is None
        or task.slack_team_id != verified_team_id
        or task.amw_tenant_id != verified_tenant_id
        or task.task_id != task_id
    ):
        raise TeamMismatch("task is not in this tenancy scope")
    return task
