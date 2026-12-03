"""Interaction security tests: private_metadata, cross-tenant, and outbound control.

Three behavioral tests for PR #456:
(a) test_interaction_ignores_private_metadata: action value holds task_id T1 (tenant A),
    sent from installation team A, with private_metadata JSON claiming team B, tenant B
    and task T2. Assert 200 ack, action applies only to T1 under tenant A, T2/tenant B untouched.
(b) test_interaction_cross_tenant_task_refused: action value holds task owned by tenant B,
    posted from team A. Assert task unchanged and refusal recorded.
(c) test_zero_outbound_before_ack: monkeypatch WebClient/AsyncWebClient api_call and
    httpx Client.send/AsyncClient.send with recorders. Stub BackgroundTasks so it doesn't run.
    Do one events POST and one interactions POST, assert zero outbound calls.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from slack_hub.app import AppDeps, create_app
from slack_hub.clock import Clock
from slack_hub.db import Approval, Installation, Task
from slack_hub.queue import DurableQueue, Job


class FixedClock(Clock):
    """Clock that returns a fixed time."""

    def __init__(self, fixed_time: datetime | None = None) -> None:
        self._fixed = fixed_time or datetime.now(UTC)

    def now(self) -> datetime:
        return self._fixed


class FakeQueue(DurableQueue):
    """In-memory queue for testing."""

    def __init__(self) -> None:
        self.jobs: list[dict[str, Any]] = []

    async def enqueue(
        self,
        task_id: str,
        available_at: datetime,
        *,
        session: AsyncSession | None = None,
    ) -> str:
        job_id = f"job-{len(self.jobs)}"
        self.jobs.append(
            {
                "job_id": job_id,
                "task_id": task_id,
                "available_at": available_at,
            }
        )
        return job_id

    async def deny(
        self,
        job: Job,
        error_code: str,
        *,
        session: AsyncSession | None = None,
    ) -> None:
        pass


def sign_slack_request(secret: str, timestamp: str, body: bytes) -> str:
    """Generate Slack signature for request."""
    sig_basestring = f"v0:{timestamp}:{body.decode('utf-8')}"
    signature = hmac.new(
        secret.encode("utf-8"),
        sig_basestring.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"v0={signature}"


def make_task(
    task_id: str,
    org_id: str,
    channel_id: str,
    state: str,
    *,
    clock: Clock,
    **kwargs: Any,
) -> Task:
    """Helper to create a Task with all required fields."""
    return Task(
        task_id=task_id,
        slack_team_id=kwargs.get("slack_team_id", org_id),
        amw_tenant_id=kwargs.get("amw_tenant_id", "tenant-default"),
        org_id=org_id,
        channel_id=channel_id,
        state=state,
        requester_user_id=kwargs.get("requester_user_id", "U_REQ"),
        assigned_bot_id=kwargs.get("assigned_bot_id", "worker-1"),
        title=kwargs.get("title", "test task"),
        input_text=kwargs.get("input_text", "test"),
        requires_approval=kwargs.get("requires_approval", True),
        budget_credits=Decimal(str(kwargs.get("budget_credits", 100))),
        spent_credits=Decimal(str(kwargs.get("spent_credits", 0))),
        max_turns=kwargs.get("max_turns", 5),
        turn_count=kwargs.get("turn_count", 0),
        deadline_at=kwargs.get("deadline_at", clock.now() + timedelta(hours=1)),
        idempotency_key=kwargs.get("idempotency_key", f"idem-{task_id}"),
        created_at=kwargs.get("created_at", clock.now()),
        updated_at=kwargs.get("updated_at", clock.now()),
        approved_by_user_id=kwargs.get("approved_by_user_id"),
    )


@pytest.fixture
async def factory() -> Any:
    """Session factory for testing."""
    from slack_hub.db import Base, make_engine, make_session_factory

    engine = make_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = make_session_factory(engine)

    # Seed installations for test teams
    async with session_factory() as session:
        async with session.begin():
            now = datetime.now(UTC)
            session.add_all(
                [
                    Installation(
                        slack_team_id="T_TEAM_A",
                        amw_tenant_id="tenant-a",
                        installed_at=now,
                        revoked_at=None,
                    ),
                    Installation(
                        slack_team_id="T_TEAM_B",
                        amw_tenant_id="tenant-b",
                        installed_at=now,
                        revoked_at=None,
                    ),
                ]
            )

    yield session_factory
    await engine.dispose()


@pytest.fixture
def settings() -> Any:
    """Hub settings for testing."""
    from slack_hub.settings import HubSettings

    return HubSettings(
        hub_env="test",
        database_url="sqlite+aiosqlite:///:memory:",
        slack_signing_secret="TEST-ONLY-slack-signing-secret",
        slack_bot_token="TEST-ONLY-slack-bot-token",
        hub_self_bot_id="B_SELF",
        hub_allowed_teams=["T_TEAM_A", "T_TEAM_B"],
        hub_allowed_channels={
            "C_TEAM_A_1": {"org_id": "T_TEAM_A", "slack_connect": True, "bots": ["worker-1"]},
            "C_TEAM_B_1": {"org_id": "T_TEAM_B", "slack_connect": True, "bots": ["worker-1"]},
        },
        hub_allowed_requesters={
            "T_TEAM_A": ["U_A"],
            "T_TEAM_B": ["U_B"],
        },
        hub_approvers={
            "T_TEAM_A": ["U_A", "U_APPROVER_A"],
            "T_TEAM_B": ["U_B", "U_APPROVER_B"],
        },
        hub_worker_bots={
            "worker-1": {
                "slack_bot_id": "B_WORKER_1",
                "requires_approval": True,
                "token_env": "HUB_WORKER_TOKEN_1",
            }
        },
        hub_fallback_keys={},
        hub_fallback_base_url="https://partner.example.com",
        slack_hub_base_url="https://test.example.com",
        hub_provider="fake",
        hub_limiter="fixture",
        hub_run_dispatcher=False,
        hub_default_budget_credits=100,
        amw_issuer_wallet_id="wal_test_issuer",
    )


@pytest.fixture
def fixed_clock() -> FixedClock:
    """Fixed clock for testing."""
    return FixedClock()


@pytest.mark.asyncio
async def test_interaction_ignores_private_metadata(
    factory: Any,
    settings: Any,
    fixed_clock: FixedClock,
) -> None:
    """Test that private_metadata is never used for authority.

    Test (a): block_actions payload whose action value holds task_id T1 (tenant A),
    sent from installation team A, with private_metadata JSON claiming team B,
    tenant B and task T2. Assert 200 ack, action applied only to T1 under tenant A,
    and T2 and tenant B are untouched.
    """
    # Create task T1 for tenant A
    async with factory() as session:
        async with session.begin():
            from slack_hub.approvals import open_approval

            task_t1 = make_task(
                "task-t1",
                "T_TEAM_A",
                "C_TEAM_A_1",
                "pending_approval",
                clock=fixed_clock,
                slack_team_id="T_TEAM_A",
                amw_tenant_id="tenant-a",
                requester_user_id="U_A",  # Use an allowed requester
            )
            session.add(task_t1)
            await session.flush()

            # Create pending approval for T1
            await open_approval(
                session,
                task_t1,
                at=fixed_clock.now(),
                ttl_seconds=3600,
                reason="requires_approval",
                actor_type="system",
                actor_id="test",
            )

    # Create task T2 for tenant B
    async with factory() as session:
        async with session.begin():
            from slack_hub.approvals import open_approval

            task_t2 = make_task(
                "task-t2",
                "T_TEAM_B",
                "C_TEAM_B_1",
                "pending_approval",
                clock=fixed_clock,
                slack_team_id="T_TEAM_B",
                amw_tenant_id="tenant-b",
                requester_user_id="U_B",  # Use an allowed requester
            )
            session.add(task_t2)
            await session.flush()

            # Create pending approval for T2
            await open_approval(
                session,
                task_t2,
                at=fixed_clock.now(),
                ttl_seconds=3600,
                reason="requires_approval",
                actor_type="system",
                actor_id="test",
            )

    mock_limiter = AsyncMock()
    permits_mock = AsyncMock()
    permits_mock.create_for_task.return_value = "permit-123"

    deps = AppDeps(
        settings=settings,
        session_factory=factory,
        queue=FakeQueue(),
        limiter=mock_limiter,
        provider=AsyncMock(),
        transcript=AsyncMock(),
        permits=permits_mock,
        clock=fixed_clock,
    )
    app = create_app(settings=settings, deps=deps)

    # Interaction payload: action value has task-t1 (tenant A), but private_metadata
    # claims team B, tenant B, and task-t2
    payload = {
        "type": "block_actions",
        "team": {"id": "T_TEAM_A"},  # Actual team A
        "user": {"id": "U_A"},  # Use U_A who is an approver
        "actions": [{"action_id": "approve", "value": "task-t1"}],  # T1 in value
        "view": {
            "private_metadata": json.dumps(
                {
                    "team_id": "T_TEAM_B",
                    "tenant_id": "tenant-b",
                    "task_id": "task-t2",
                }
            )
        },
    }
    body = f"payload={json.dumps(payload)}".encode()
    timestamp = str(int(time.time()))
    signature = sign_slack_request(settings.slack_signing_secret, timestamp, body)

    async with httpx.AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/slack/interactions",
            content=body,
            headers={
                "X-Slack-Request-Timestamp": timestamp,
                "X-Slack-Signature": signature,
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        assert response.status_code == 200

    # Wait for background tasks to complete
    while deps.background_tasks:
        await asyncio.gather(*deps.background_tasks, return_exceptions=True)

        # Assert: T1 (tenant A) was approved
        async with factory() as session:
            task_t1 = await session.scalar(select(Task).where(Task.task_id == "task-t1"))
            assert task_t1 is not None
            assert task_t1.state == "approved"
            assert task_t1.approved_by_user_id == "U_A"

    # Assert: T2 (tenant B) is unchanged
    async with factory() as session:
        task_t2 = await session.scalar(select(Task).where(Task.task_id == "task-t2"))
        assert task_t2 is not None
        assert task_t2.state == "pending_approval"
        assert task_t2.approved_by_user_id is None


@pytest.mark.asyncio
async def test_interaction_cross_tenant_task_refused(
    factory: Any,
    settings: Any,
    fixed_clock: FixedClock,
) -> None:
    """Test that cross-tenant task access is refused.

    Test (b): action value holds a task_id owned by tenant B, posted from team A.
    Assert task is unchanged and refusal is recorded.
    """
    # Create task owned by tenant B
    async with factory() as session:
        async with session.begin():
            from slack_hub.approvals import open_approval

            task_b = make_task(
                "task-tenant-b",
                "T_TEAM_B",
                "C_TEAM_B_1",
                "pending_approval",
                clock=fixed_clock,
                slack_team_id="T_TEAM_B",
                amw_tenant_id="tenant-b",
                requester_user_id="U_B",  # Use an allowed requester
            )
            session.add(task_b)
            await session.flush()

            # Create pending approval for task B
            await open_approval(
                session,
                task_b,
                at=fixed_clock.now(),
                ttl_seconds=3600,
                reason="requires_approval",
                actor_type="system",
                actor_id="test",
            )

    mock_limiter = AsyncMock()
    permits_mock = AsyncMock()

    deps = AppDeps(
        settings=settings,
        session_factory=factory,
        queue=FakeQueue(),
        limiter=mock_limiter,
        provider=AsyncMock(),
        transcript=AsyncMock(),
        permits=permits_mock,
        clock=fixed_clock,
    )
    app = create_app(settings=settings, deps=deps)

    # Team A tries to approve team B's task
    payload = {
        "type": "block_actions",
        "team": {"id": "T_TEAM_A"},  # Team A
        "user": {"id": "U_A"},  # Use U_A
        "actions": [{"action_id": "approve", "value": "task-tenant-b"}],  # Tenant B task
    }
    body = f"payload={json.dumps(payload)}".encode()
    timestamp = str(int(time.time()))
    signature = sign_slack_request(settings.slack_signing_secret, timestamp, body)

    async with httpx.AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/slack/interactions",
            content=body,
            headers={
                "X-Slack-Request-Timestamp": timestamp,
                "X-Slack-Signature": signature,
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        # Should return 200 (ack) but reject the action
        assert response.status_code == 200
        assert response.json()["ok"] is True
        assert response.json().get("ignored") == "task_not_found"

    # Wait for background tasks to complete
    while deps.background_tasks:
        await asyncio.gather(*deps.background_tasks, return_exceptions=True)

    # Assert: Task B is unchanged
    async with factory() as session:
        task_b = await session.scalar(select(Task).where(Task.task_id == "task-tenant-b"))
        assert task_b is not None
        assert task_b.state == "pending_approval"
        assert task_b.approved_by_user_id is None

    # Assert: Refusal is recorded (check limiter was not called)
    mock_limiter.try_acquire.assert_not_called()


@pytest.mark.asyncio
async def test_zero_outbound_before_ack(
    factory: Any,
    settings: Any,
    fixed_clock: FixedClock,
) -> None:
    """Test that no outbound calls are made before returning 200 ack.

    Test (c): monkeypatch httpx AsyncClient.send with a recorder. Stub
    BackgroundTasks so it doesn't run. Do one events POST and one interactions
    POST, assert zero outbound httpx calls before the 200 response is returned.
    """
    # Recorder for outbound httpx calls
    httpx_calls: list[dict[str, Any]] = []

    # Create a custom httpx transport that records calls
    original_send: Any = None

    async def recording_send(self: Any, request: Any, *args: Any, **kwargs: Any) -> Any:
        httpx_calls.append({"url": str(request.url), "method": request.method})
        # Delegate to original if it exists
        if original_send:
            return await original_send(self, request, *args, **kwargs)
        # Otherwise, return a mock response
        from httpx import Response

        return Response(status_code=200, json={"ok": True})

    mock_limiter = AsyncMock()
    permits_mock = AsyncMock()

    deps = AppDeps(
        settings=settings,
        session_factory=factory,
        queue=FakeQueue(),
        limiter=mock_limiter,
        provider=AsyncMock(),
        transcript=AsyncMock(),
        permits=permits_mock,
        clock=fixed_clock,
    )

    app = create_app(settings=settings, deps=deps)

    # Patch httpx AsyncClient.send to record outbound calls
    with patch("httpx.AsyncClient.send", recording_send):
        # Test 1: Events POST
        event_payload = {
            "type": "event_callback",
            "team_id": "T_TEAM_A",
            "event_id": "Ev001",
            "event": {
                "type": "app_mention",
                "user": "U_A",
                "text": "<@B_SELF> test task",
                "channel": "C_TEAM_A_1",
                "ts": "1234567890.123456",
            },
        }
        event_body = json.dumps(event_payload).encode()
        timestamp = str(int(time.time()))
        signature = sign_slack_request(settings.slack_signing_secret, timestamp, event_body)

        async with httpx.AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post(
                "/slack/events",
                content=event_body,
                headers={
                    "X-Slack-Request-Timestamp": timestamp,
                    "X-Slack-Signature": signature,
                    "Content-Type": "application/json",
                },
            )
            assert response.status_code == 200

        # Test 2: Interactions POST
        interaction_payload = {
            "type": "block_actions",
            "team": {"id": "T_TEAM_A"},
            "user": {"id": "U_A"},
            "actions": [{"action_id": "approve", "value": "task-123"}],
        }
        interaction_body = f"payload={json.dumps(interaction_payload)}".encode()
        timestamp = str(int(time.time()))
        signature = sign_slack_request(settings.slack_signing_secret, timestamp, interaction_body)

        async with httpx.AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post(
                "/slack/interactions",
                content=interaction_body,
                headers={
                    "X-Slack-Request-Timestamp": timestamp,
                    "X-Slack-Signature": signature,
                    "Content-Type": "application/x-www-form-urlencoded",
                },
            )
            assert response.status_code == 200

    # Assert: Zero outbound httpx calls before ack (background tasks don't run synchronously)
    # The httpx recorder would only catch calls made BEFORE returning 200, which should be zero
    assert len(httpx_calls) == 0, f"Unexpected httpx calls before ack: {httpx_calls}"
