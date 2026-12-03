"""Cross-team approval is rejected against an in-memory task store."""

from __future__ import annotations

import pytest

from amw_slack_hub.tenancy import HubTask, TeamMismatch, resolve_task_for_action

# Fixture inputs, not product records.
TASK_ID = "00000000-0000-4000-8000-000000000001"
OWNER_TEAM = "T_FIXTURE_OWNER"
OTHER_TEAM = "T_FIXTURE_OTHER"
TENANT_ID = "ten_fixture_0001"


class MemoryTaskStore:
    """In-memory stand-in. No database driver."""

    def __init__(self, tasks: dict[str, HubTask]) -> None:
        self._tasks = dict(tasks)

    def get(self, task_id: str) -> HubTask | None:
        return self._tasks.get(task_id)


def _store() -> MemoryTaskStore:
    task = HubTask(
        task_id=TASK_ID,
        slack_team_id=OWNER_TEAM,
        amw_tenant_id=TENANT_ID,
    )
    return MemoryTaskStore({TASK_ID: task})


def test_cross_team_approve_is_rejected() -> None:
    with pytest.raises(TeamMismatch):
        resolve_task_for_action(_store(), TASK_ID, OTHER_TEAM)


def test_same_team_resolve_returns_task() -> None:
    task = resolve_task_for_action(_store(), TASK_ID, OWNER_TEAM)
    assert task.task_id == TASK_ID
    assert task.slack_team_id == OWNER_TEAM
    assert task.amw_tenant_id == TENANT_ID
