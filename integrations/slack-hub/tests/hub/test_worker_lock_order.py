"""A worker turn and permit claim must take database locks in the same order."""

from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from slack_hub.app import _worker_task
from slack_hub.hub_errors import HubError


@pytest.mark.parametrize("installation_active", [True, False])
async def test_worker_locks_task_then_rechecks_installation(installation_active):
    task = SimpleNamespace(slack_team_id="T_TEST")
    queries = []

    async def scalar(statement):
        queries.append(str(statement.compile(dialect=postgresql.dialect())))
        if len(queries) == 1:
            return task
        return "T_TEST" if installation_active else None

    session = SimpleNamespace(scalar=scalar)
    if installation_active:
        assert await _worker_task(session, "task-test", "worker", "tenant", lock=True) is task
    else:
        with pytest.raises(HubError, match="not found"):
            await _worker_task(session, "task-test", "worker", "tenant", lock=True)

    assert len(queries) == 2
    assert "FOR UPDATE OF tasks" in queries[0]
    assert "JOIN installations" not in queries[0]
    assert "installations.revoked_at IS NULL" in queries[1]
    assert "FOR SHARE" in queries[1]
