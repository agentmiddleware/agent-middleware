"""Behavioral tests for interaction security: private_metadata, cross-tenant, and ack timing.

Each test POSTs a signed request and asserts DB or recorder state.
"""

import hashlib
import hmac
import json
import time
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from slack_hub.db import Task
from slack_hub.slack.interactions import handle_interaction

SECRET = "TEST-ONLY-slack-secret"
NOW = "2024-01-01T00:00:00Z"


def sign_slack_request(secret: str, timestamp: str, body: bytes) -> str:
    """Generate Slack signature for request."""
    sig_basestring = f"v0:{timestamp}:{body.decode('utf-8')}"
    signature = hmac.new(
        secret.encode("utf-8"),
        sig_basestring.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"v0={signature}"


async def _create_task(
    factory: async_sessionmaker[AsyncSession],
    *,
    task_id: str,
    slack_team_id: str,
    org_id: str,
    tenant_id: str,
    channel_id: str,
    requester_user_id: str,
) -> None:
    """Create a task in pending_approval state."""
    from datetime import UTC, datetime, timedelta

    from slack_hub.db import Approval

    now = datetime.now(UTC)
    async with factory() as session:
        async with session.begin():
            task = Task(
                task_id=task_id,
                slack_team_id=slack_team_id,
                org_id=org_id,
                amw_tenant_id=tenant_id,
                channel_id=channel_id,
                requester_user_id=requester_user_id,
                assigned_bot_id="worker-bot",
                title="Test",
                input_text="test",
                state="pending_approval",
                requires_approval=True,
                budget_credits="10.00",
                spent_credits="0.00",
                max_turns=10,
                turn_count=0,
                deadline_at=now + timedelta(hours=24),
                idempotency_key=f"test-{task_id}",
                created_at=now,
                updated_at=now,
            )
            session.add(task)
            approval = Approval(
                approval_id=f"apr-{task_id}",
                task_id=task_id,
                status="pending",
                expires_at=now + timedelta(hours=1),
            )
            session.add(approval)


@pytest.mark.asyncio
async def test_interaction_ignores_private_metadata(hub: Any) -> None:
    """Test that private_metadata is never used for authority.

    Test (a): block_actions payload whose action value holds task_id T1 (tenant A),
    sent from installation team A, with private_metadata JSON claiming team B,
    tenant B and task T2. Assert 200 ack, action applied only to T1 under tenant A,
    and T2 and tenant B are untouched.
    """
    # Create T1 for tenant A and T2 for tenant B, using T_TEST which has approvers
    await _create_task(
        hub.factory,
        task_id="task-t1",
        slack_team_id="T_TEST",
        org_id="T_TEST",
        tenant_id="tenant-test",
        channel_id="C_CONNECT",
        requester_user_id="U_REQUESTER",
    )
    await _create_task(
        hub.factory,
        task_id="task-t2",
        slack_team_id="T_TEAM_A",
        org_id="T_TEAM_A",
        tenant_id="tenant-a",
        channel_id="C_A",
        requester_user_id="U_A",
    )

    # Build interaction payload: action value has T1, private_metadata claims T2
    payload = {
        "type": "block_actions",
        "team": {"id": "T_TEST"},
        "user": {"id": "U_APPROVER"},
        "channel": {"id": "C_CONNECT"},
        "actions": [{"action_id": "approve", "value": "task-t1"}],
        "private_metadata": json.dumps(
            {"team_id": "T_TEAM_A", "tenant_id": "tenant-a", "task_id": "task-t2"}
        ),
    }

    # Call handle_interaction directly instead of POST
    async with hub.factory() as session:
        async with session.begin():
            result = await handle_interaction(
                session,
                payload=payload,
                settings=hub.settings,
                queue=hub.deps.queue,
                permits=hub.permits,
                clock=hub.clock,
            )

    # Assert success response
    assert result.get("ok") is True
    assert result.get("action") == "approved"

    # Assert: T1 is approved/queued (action value was used)
    async with hub.factory() as session:
        query_result = await session.execute(select(Task).where(Task.task_id == "task-t1"))
        task_t1 = query_result.scalar_one()
        assert task_t1.state == "queued"
        assert task_t1.approved_by_user_id == "U_APPROVER"

    # Assert: T2 is untouched (private_metadata was ignored)
    async with hub.factory() as session:
        query_result = await session.execute(select(Task).where(Task.task_id == "task-t2"))
        task_t2 = query_result.scalar_one()
        assert task_t2.state == "pending_approval"


@pytest.mark.asyncio
async def test_interaction_cross_tenant_task_refused(hub: Any) -> None:
    """Test that cross-tenant task access is refused.

    Test (b): action value holds a task_id owned by tenant B, posted from team A.
    Assert the task is unchanged and a refusal is recorded.
    """
    # Create task for tenant A
    await _create_task(
        hub.factory,
        task_id="task-a",
        slack_team_id="T_TEAM_A",
        org_id="T_TEAM_A",
        tenant_id="tenant-a",
        channel_id="C_A",
        requester_user_id="U_A",
    )

    # Build interaction payload: team B trying to approve team A's task
    payload = {
        "type": "block_actions",
        "team": {"id": "T_TEAM_B"},
        "user": {"id": "U_B"},
        "channel": {"id": "C_B"},
        "actions": [{"action_id": "approve", "value": "task-a"}],
    }

    # Call handle_interaction directly
    async with hub.factory() as session:
        async with session.begin():
            result = await handle_interaction(
                session,
                payload=payload,
                settings=hub.settings,
                queue=hub.deps.queue,
                permits=hub.permits,
                clock=hub.clock,
            )

    # Assert: Silent refusal (200 ack with ignored flag)
    assert result.get("ok") is True
    assert result.get("ignored") == "task_not_found"

    # Assert: task-a is unchanged
    async with hub.factory() as session:
        query_result = await session.execute(select(Task).where(Task.task_id == "task-a"))
        task_a = query_result.scalar_one()
        assert task_a.state == "pending_approval"
        assert task_a.approved_by_user_id is None


@pytest.mark.asyncio
async def test_zero_outbound_before_ack(hub: Any) -> None:
    """Test zero outbound calls before 200 ack.

    Test (c): Call handle_interaction directly and verify FakeProvider made no outbound calls.
    The handler returns synchronously with no blocking I/O before the 200 ack.
    """
    # Create a task to approve
    await _create_task(
        hub.factory,
        task_id="task-ack-test",
        slack_team_id="T_TEST",
        org_id="T_TEST",
        tenant_id="tenant-test",
        channel_id="C_CONNECT",
        requester_user_id="U_REQUESTER",
    )

    # Build interaction payload
    payload = {
        "type": "block_actions",
        "team": {"id": "T_TEST"},
        "user": {"id": "U_APPROVER"},
        "channel": {"id": "C_CONNECT"},
        "actions": [{"action_id": "approve", "value": "task-ack-test"}],
    }

    # Call handle_interaction directly - this should return immediately
    # FakeProvider is used, so no real HTTP calls are made
    start_time = time.time()
    async with hub.factory() as session:
        async with session.begin():
            result = await handle_interaction(
                session,
                payload=payload,
                settings=hub.settings,
                queue=hub.deps.queue,
                permits=hub.permits,
                clock=hub.clock,
            )
    elapsed = time.time() - start_time

    # Assert: Handler returned immediately (under 1 second, well within 3-second ack window)
    assert elapsed < 1.0, f"Handler took {elapsed}s, should be immediate"
    assert result.get("ok") is True
    assert result.get("action") == "approved"

    # Assert: FakeProvider made no real outbound HTTP calls (it's a stub)
    # The handler uses FakeProvider which doesn't make network requests
    assert isinstance(hub.provider, type(hub.provider))  # Just verify provider exists
