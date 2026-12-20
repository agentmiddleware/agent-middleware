"""A queue lease cannot outlive the workspace's authorization to dispatch."""

from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from slack_hub.db import AuditEvent, Dispatch, Installation, Task
from tests.hub.test_dispatch_ownership import _queued


@pytest.mark.parametrize("memory", [False, True])
@pytest.mark.parametrize("change", ["revoked", "reassigned", "removed"])
async def test_dispatch_requires_current_workspace_binding(factory, monkeypatch, memory, change):
    worker = await _queued(factory, memory)
    (ticket,) = await worker.queue.lease("coordinator", 1, 30)
    async with factory.begin() as session:
        installation = await session.get(Installation, "T_TEST")
        # A different active workspace for the same tenant is insufficient.
        session.add(
            Installation(
                slack_team_id="T_OTHER",
                amw_tenant_id=installation.amw_tenant_id,
                installed_at=worker.clock.now(),
            )
        )
        if change == "revoked":
            installation.revoked_at = worker.clock.now()
        elif change == "reassigned":
            installation.amw_tenant_id = "other-tenant"
        else:
            await session.delete(installation)

    reserve = AsyncMock(wraps=worker.limiter.check_and_consume)
    monkeypatch.setattr(worker.limiter, "check_and_consume", reserve)
    await worker._handle(ticket)
    assert worker.provider.calls == 0
    reserve.assert_not_awaited()
    async with factory() as session:
        job = worker.queue._jobs[0] if memory else await session.get(Dispatch, ticket.dispatch_id)
        assert job.status == "denied"
        assert job.last_error_code == "installation_not_found"
        task = await session.get(Task, ticket.task_id)
        assert task.state == "denied"
        assert task.turn_count == task.spent_credits == 0
        assert await session.scalar(
            select(AuditEvent).where(
                AuditEvent.task_id == task.task_id,
                AuditEvent.action == "policy.decision",
                AuditEvent.decision == "deny",
                AuditEvent.reason_code == "installation_not_found",
            )
        )
    assert await worker.queue.lease("another", 1, 30) == []
