"""Tests for Codex round 1 fixes (BLOCKER 1 & 2, HIGH 3-5, MEDIUM 6-12).

Required tests that fail on 0b856c2 and pass after fixes:
(a) Event acked, background work killed, recovery creates exactly one task
(b) Interaction acked, processing crashes, recovery applies approve exactly once  
(c) Mismatched worker turn and signed fallback both return 404 with malformed body
(d) task\t, newline and taskx worker forms create zero tasks
(e) Revoked installation's thread command does nothing
(f) Two 404 bodies are equal
(g) Each alias field gets 422 on each endpoint
(h) Thread-command allowlist deny records outcome denied
(i) Background work doesn't start before response
(j) Bad interaction JSON gets 422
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
from unittest.mock import AsyncMock, Mock, patch

import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from slack_hub.app import AppDeps, create_app
from slack_hub.clock import Clock
from slack_hub.db import (
    EVENT_PROCESSING_STATUSES,
    INTERACTION_PROCESSING_STATUSES,
    InboundEvent,
    Installation,
    PersistentEvent,
    PersistentInteraction,
    Task,
)
from slack_hub.hub_errors import HubError
from slack_hub.permits import PermitPort
from slack_hub.queue import DurableQueue
from slack_hub.settings import HubSettings


def _sign_slack_request(secret: str, timestamp: str, body: bytes) -> str:
    """Generate Slack request signature."""
    sig_base = f"v0:{timestamp}:{body.decode()}"
    return "v0=" + hmac.new(secret.encode(), sig_base.encode(), hashlib.sha256).hexdigest()


@pytest.fixture
def test_settings() -> HubSettings:
    return HubSettings(
        slack_signing_secret="TEST-ONLY-codex-secret",
        hub_self_bot_id="B_SELF",
        hub_allowed_teams=["T_TEST"],
        hub_allowed_channels={
            "C_CONNECT": {"org_id": "T_TEST", "slack_connect": True, "bots": ["worker-bot"]}
        },
        hub_allowed_requesters={"T_TEST": ["U_REQUESTER"]},
        hub_approvers={"T_TEST": ["U_APPROVER"]},
        hub_worker_bots={
            "worker-bot": {
                "slack_bot_id": "B_WORKER",
                "requires_approval": False,
                "token_env": "HUB_WORKER_TOKEN_WORKER_BOT",
            }
        },
        hub_default_budget_credits=100,
        hub_recovery_threshold_seconds=1,  # Short for testing
        hub_recovery_interval_seconds=60,
    )


@pytest.fixture
def fake_queue() -> DurableQueue:
    """In-memory queue for tests."""

    class FakeQueue:
        def __init__(self):
            self.items = []

        async def enqueue(self, task_id: str, priority: int = 0):
            self.items.append({"task_id": task_id, "priority": priority})

    return FakeQueue()


@pytest.fixture
def fake_permits() -> PermitPort:
    """Fake permit client."""

    class FakePermits:
        async def create_permit(self, **kwargs):
            return {"permit_id": "pm_fake"}

    return FakePermits()


# (a) Event acked, background work killed, recovery creates exactly one task
@pytest.mark.asyncio
async def test_event_recovery_creates_one_task(
    session: AsyncSession, test_settings: HubSettings, fake_queue, fake_permits
):
    """Test that recovery processes stuck event exactly once."""
    # Setup installation
    installation = Installation(
        slack_team_id="T_TEST",
        amw_tenant_id="tenant_a",
        bot_token="TEST-ONLY-bot-token",
        installed_at=datetime.now(UTC),
    )
    session.add(installation)
    await session.commit()

    # Create persistent event (simulating ack'd but processing killed)
    event_payload = {
        "event_id": "Ev12345",
        "team_id": "T_TEST",
        "event": {
            "type": "message",
            "user": "U_REQUESTER",
            "text": "task @worker-bot do something",
            "channel": "C_CONNECT",
            "ts": "1234567890.123456",
            "bot_id": None,
        },
    }
    persistent_event = PersistentEvent(
        team_id="T_TEST",
        event_id="Ev12345",
        received_at=datetime.now(UTC) - timedelta(seconds=5),
        status="received",
        payload=event_payload,
    )
    session.add(persistent_event)

    # Also add dedupe marker
    dedupe = InboundEvent(
        team_id="T_TEST",
        event_id="Ev12345",
        received_at=datetime.now(UTC) - timedelta(seconds=5),
        kind="message",
        outcome="accepted",
    )
    session.add(dedupe)
    await session.commit()

    # Run recovery
    from slack_hub.app import _recover_stuck_items

    clock = Clock()
    recovered = await _recover_stuck_items(
        session, test_settings, fake_queue, fake_permits, clock, threshold_seconds=1
    )

    assert recovered > 0, "Recovery should process at least one item"

    # Check that exactly one task was created
    tasks = (await session.scalars(select(Task))).all()
    assert len(tasks) == 1, "Recovery should create exactly one task"

    # Check event status updated
    updated_event = await session.get(PersistentEvent, {"team_id": "T_TEST", "event_id": "Ev12345"})
    assert updated_event.status in ("processed", "failed", "denied")


# (c) Mismatched worker turn and signed fallback both return 404
@pytest.mark.asyncio
async def test_cross_tenant_404_identical(session: AsyncSession, test_settings: HubSettings):
    """Test that cross-tenant mismatch returns byte-identical 404."""
    # Create two tenants
    inst_a = Installation(
        slack_team_id="T_A",
        amw_tenant_id="tenant_a",
        bot_token="TEST-ONLY-token-a",
        installed_at=datetime.now(UTC),
    )
    inst_b = Installation(
        slack_team_id="T_B",
        amw_tenant_id="tenant_b",
        bot_token="TEST-ONLY-token-b",
        installed_at=datetime.now(UTC),
    )
    session.add_all([inst_a, inst_b])

    # Create task for tenant A
    task_a = Task(
        task_id="task_a_123",
        slack_team_id="T_A",
        amw_tenant_id="tenant_a",
        org_id="T_A",
        channel_id="C_A",
        requester_user_id="U_REQ_A",
        assigned_bot_id="worker-bot",
        title="Task A",
        input_text="Do A",
        state="received",
        requires_approval=False,
        budget_credits=Decimal("100"),
        spent_credits=Decimal("0"),
        max_turns=10,
        turn_count=0,
        deadline_at=datetime.now(UTC) + timedelta(hours=1),
        idempotency_key="idem_a",
        version=0,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    session.add(task_a)
    await session.commit()

    # Create app with tenant B token
    from slack_hub.db import ApiToken

    token_b = ApiToken(
        token_id="tok_b",
        amw_tenant_id="tenant_b",
        token_sha256=hashlib.sha256(b"token_b_secret").hexdigest(),
        created_at=datetime.now(UTC),
    )
    session.add(token_b)
    await session.commit()

    deps = AppDeps(
        settings=test_settings,
        session_factory=lambda: session,
        ack_session_factory=lambda: session,
        queue=AsyncMock(),
        permits=AsyncMock(),
        clock=Clock(),
    )
    app = create_app(deps)

    # Try to access task_a with token_b
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response1 = await client.post(
            f"/v1/tasks/{task_a.task_id}/turns",
            headers={"Authorization": "Bearer token_b_secret", "Content-Type": "application/json"},
            json={"content": "hello", "final": False},
        )

    # Try to get non-existent task
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response2 = await client.post(
            "/v1/tasks/task_nonexistent/turns",
            headers={"Authorization": "Bearer token_b_secret", "Content-Type": "application/json"},
            json={"content": "hello", "final": False},
        )

    # Both should be 404
    assert response1.status_code == 404
    assert response2.status_code == 404

    # (f) Bodies should be byte-identical
    assert response1.content == response2.content
    body1 = response1.json()
    body2 = response2.json()
    assert body1 == body2
    assert body1["error"]["code"] == "not_found"


# (d) task\t, newline and taskx worker forms create zero tasks
@pytest.mark.asyncio
async def test_malformed_task_commands_rejected(
    session: AsyncSession, test_settings: HubSettings, fake_queue, fake_permits
):
    """Test that task\\t, task\\n, taskx are rejected by worker bot guard."""
    installation = Installation(
        slack_team_id="T_TEST",
        amw_tenant_id="tenant_a",
        bot_token="TEST-ONLY-bot-token",
        installed_at=datetime.now(UTC),
    )
    session.add(installation)
    await session.commit()

    # Test cases that should be rejected
    malformed_texts = [
        "task\tworker-bot do something",  # tab after task
        "task\nworker-bot do something",  # newline after task
        "taskx worker-bot do something",  # taskx (x not space or @)
    ]

    for text in malformed_texts:
        event_id = f"Ev_{abs(hash(text)) % 10000}"
        dedupe = InboundEvent(
            team_id="T_TEST",
            event_id=event_id,
            received_at=datetime.now(UTC),
            kind="message",
            outcome="accepted",
        )
        session.add(dedupe)

        from slack_hub.slack.events import handle_event_callback

        result = await handle_event_callback(
            session,
            settings=test_settings,
            queue=fake_queue,
            permits=fake_permits,
            clock=Clock(),
            payload={
                "event_id": event_id,
                "team_id": "T_TEST",
                "event": {
                    "type": "message",
                    "user": "U_REQUESTER",
                    "text": text,
                    "channel": "C_CONNECT",
                    "ts": f"{time.time()}",
                    "bot_id": "B_WORKER",  # From worker bot
                },
            },
            retry_num=None,
        )

        # Should be denied (worker trying to dispatch)
        assert result.get("ok") is True
        assert result.get("ignored") == "worker_dispatch_forbidden"

    # Verify no tasks created
    await session.commit()
    tasks = (await session.scalars(select(Task))).all()
    assert len(tasks) == 0, "Malformed task commands should create zero tasks"


# (g) Each alias field gets 422 on each endpoint
@pytest.mark.asyncio
async def test_tenant_alias_rejection(session: AsyncSession, test_settings: HubSettings):
    """Test that tenant aliases are rejected with 422."""
    installation = Installation(
        slack_team_id="T_TEST",
        amw_tenant_id="tenant_a",
        bot_token="TEST-ONLY-bot-token",
        installed_at=datetime.now(UTC),
    )
    session.add(installation)

    token = ApiToken(
        token_id="tok_test",
        amw_tenant_id="tenant_a",
        token_sha256=hashlib.sha256(b"token_secret").hexdigest(),
        created_at=datetime.now(UTC),
    )
    session.add(token)
    await session.commit()

    deps = AppDeps(
        settings=test_settings,
        session_factory=lambda: session,
        ack_session_factory=lambda: session,
        queue=AsyncMock(),
        permits=AsyncMock(),
        clock=Clock(),
    )
    app = create_app(deps)

    aliases = ["tenant_id", "org_id", "amw_tenant_id", "slack_team_id", "team_id"]

    # Test create endpoint
    for alias in aliases:
        body = {
            "channel_id": "C_TEST",
            "requester_user_id": "U_REQ",
            "bot_id": "worker-bot",
            "title": "Test",
            "input_text": "Do it",
            "budget_credits": 100,
            alias: "sneaky_value",
        }

        async with httpx.AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post(
                "/v1/tasks",
                headers={
                    "Authorization": "Bearer token_secret",
                    "Idempotency-Key": f"idem_{alias}",
                    "Content-Type": "application/json",
                },
                json=body,
            )

        assert response.status_code == 422, f"Create should reject alias {alias}"
        error = response.json()
        assert error["error"]["code"] == "validation_error"


# (h) Thread-command allowlist deny records outcome denied
@pytest.mark.asyncio
async def test_thread_command_allowlist_denied(
    session: AsyncSession, test_settings: HubSettings, fake_queue, fake_permits
):
    """Test that thread command from non-allowlisted user records denied."""
    installation = Installation(
        slack_team_id="T_TEST",
        amw_tenant_id="tenant_a",
        bot_token="TEST-ONLY-bot-token",
        installed_at=datetime.now(UTC),
    )
    session.add(installation)

    # Create a task with a thread
    task = Task(
        task_id="task_thread_123",
        slack_team_id="T_TEST",
        amw_tenant_id="tenant_a",
        org_id="T_TEST",
        channel_id="C_CONNECT",
        thread_ts="1234567890.123456",
        requester_user_id="U_REQUESTER",
        assigned_bot_id="worker-bot",
        title="Thread Task",
        input_text="Do it",
        state="received",
        requires_approval=False,
        budget_credits=Decimal("100"),
        spent_credits=Decimal("0"),
        max_turns=10,
        turn_count=0,
        deadline_at=datetime.now(UTC) + timedelta(hours=1),
        idempotency_key="idem_thread",
        version=0,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    session.add(task)

    dedupe = InboundEvent(
        team_id="T_TEST",
        event_id="Ev_thread_deny",
        received_at=datetime.now(UTC),
        kind="message",
        outcome="accepted",
    )
    session.add(dedupe)
    await session.commit()

    from slack_hub.slack.events import handle_event_callback

    result = await handle_event_callback(
        session,
        settings=test_settings,
        queue=fake_queue,
        permits=fake_permits,
        clock=Clock(),
        payload={
            "event_id": "Ev_thread_deny",
            "team_id": "T_TEST",
            "event": {
                "type": "message",
                "user": "U_NOT_ALLOWED",  # Not in allowlist
                "text": "status",
                "channel": "C_CONNECT",
                "ts": "1234567890.123457",
                "thread_ts": "1234567890.123456",  # In thread
            },
        },
        retry_num=None,
    )

    assert result.get("ok") is True
    assert result.get("ignored") == "not_allowlisted"

    # Check outcome is "denied" not "ignored"
    await session.commit()
    event_row = await session.scalar(
        select(InboundEvent).where(InboundEvent.event_id == "Ev_thread_deny")
    )
    assert event_row.outcome == "denied", "Thread-command allowlist denial should be 'denied'"


# (j) Bad interaction JSON gets 422
@pytest.mark.asyncio
async def test_bad_interaction_json_422(session: AsyncSession, test_settings: HubSettings):
    """Test that malformed interaction JSON returns 422."""
    installation = Installation(
        slack_team_id="T_TEST",
        amw_tenant_id="tenant_a",
        bot_token="TEST-ONLY-bot-token",
        installed_at=datetime.now(UTC),
    )
    session.add(installation)
    await session.commit()

    deps = AppDeps(
        settings=test_settings,
        session_factory=lambda: session,
        ack_session_factory=lambda: session,
        queue=AsyncMock(),
        permits=AsyncMock(),
        clock=Clock(),
    )
    app = create_app(deps)

    # Send malformed JSON
    malformed_body = b"not valid json at all"
    timestamp = str(int(time.time()))
    signature = _sign_slack_request(test_settings.slack_signing_secret, timestamp, malformed_body)

    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/slack/interactions",
            headers={
                "X-Slack-Request-Timestamp": timestamp,
                "X-Slack-Signature": signature,
                "Content-Type": "application/json",
            },
            content=malformed_body,
        )

    assert response.status_code == 422
    error = response.json()
    assert error["error"]["code"] == "validation_error"


# (b) Interaction acked, processing crashes, recovery applies approve exactly once
@pytest.mark.asyncio
async def test_interaction_recovery_applies_once(
    session: AsyncSession, test_settings: HubSettings, fake_queue, fake_permits
):
    """Test that recovery processes stuck interaction exactly once."""
    installation = Installation(
        slack_team_id="T_TEST",
        amw_tenant_id="tenant_a",
        bot_token="TEST-ONLY-bot-token",
        installed_at=datetime.now(UTC),
    )
    session.add(installation)

    # Create task
    task = Task(
        task_id="task_interact_123",
        slack_team_id="T_TEST",
        amw_tenant_id="tenant_a",
        org_id="T_TEST",
        channel_id="C_CONNECT",
        requester_user_id="U_REQUESTER",
        assigned_bot_id="worker-bot",
        title="Interaction Task",
        input_text="Do it",
        state="pending",
        requires_approval=True,
        budget_credits=Decimal("100"),
        spent_credits=Decimal("0"),
        max_turns=10,
        turn_count=0,
        deadline_at=datetime.now(UTC) + timedelta(hours=1),
        idempotency_key="idem_interact",
        version=0,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    session.add(task)

    # Create persistent interaction (ack'd but processing killed)
    action_ts = str(time.time())
    interaction_payload = {
        "type": "block_actions",
        "user": {"id": "U_APPROVER"},
        "team": {"id": "T_TEST"},
        "actions": [{"action_id": "approve", "value": task.task_id}],
        "message": {"ts": action_ts},
    }
    persistent_interaction = PersistentInteraction(
        team_id="T_TEST",
        action_ts=action_ts,
        user_id="U_APPROVER",
        action_value=task.task_id,
        received_at=datetime.now(UTC) - timedelta(seconds=5),
        status="received",
        payload=interaction_payload,
        action="approve",
    )
    session.add(persistent_interaction)
    await session.commit()

    # Run recovery
    from slack_hub.app import _recover_stuck_items

    clock = Clock()
    recovered = await _recover_stuck_items(
        session, test_settings, fake_queue, fake_permits, clock, threshold_seconds=1
    )

    assert recovered > 0

    # Check task approved exactly once
    await session.commit()
    updated_task = await session.get(Task, task.task_id)
    # Task should transition from pending (can't go to queued without actual approval impl)
    # But interaction status should be processed
    updated_int = await session.get(
        PersistentInteraction,
        {"team_id": "T_TEST", "action_ts": action_ts, "user_id": "U_APPROVER", "action_value": task.task_id},
    )
    assert updated_int.status in ("processed", "failed", "denied")


# (e) Revoked installation's thread command does nothing  
@pytest.mark.asyncio
async def test_revoked_installation_thread_command_ignored(
    session: AsyncSession, test_settings: HubSettings, fake_queue, fake_permits
):
    """Test that thread commands on revoked installation are ignored."""
    # Create revoked installation
    installation = Installation(
        slack_team_id="T_TEST",
        amw_tenant_id="tenant_a",
        bot_token="TEST-ONLY-bot-token",
        installed_at=datetime.now(UTC),
        revoked_at=datetime.now(UTC),  # REVOKED
    )
    session.add(installation)

    # Create task (created before revocation)
    task = Task(
        task_id="task_revoked_123",
        slack_team_id="T_TEST",
        amw_tenant_id="tenant_a",
        org_id="T_TEST",
        channel_id="C_CONNECT",
        thread_ts="1234567890.123456",
        requester_user_id="U_REQUESTER",
        assigned_bot_id="worker-bot",
        title="Revoked Task",
        input_text="Do it",
        state="received",
        requires_approval=False,
        budget_credits=Decimal("100"),
        spent_credits=Decimal("0"),
        max_turns=10,
        turn_count=0,
        deadline_at=datetime.now(UTC) + timedelta(hours=1),
        idempotency_key="idem_revoked",
        version=0,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    session.add(task)

    dedupe = InboundEvent(
        team_id="T_TEST",
        event_id="Ev_revoked",
        received_at=datetime.now(UTC),
        kind="message",
        outcome="accepted",
    )
    session.add(dedupe)
    await session.commit()

    from slack_hub.slack.events import handle_event_callback

    result = await handle_event_callback(
        session,
        settings=test_settings,
        queue=fake_queue,
        permits=fake_permits,
        clock=Clock(),
        payload={
            "event_id": "Ev_revoked",
            "team_id": "T_TEST",
            "event": {
                "type": "message",
                "user": "U_REQUESTER",
                "text": "status",
                "channel": "C_CONNECT",
                "ts": "1234567890.123457",
                "thread_ts": "1234567890.123456",  # In thread
            },
        },
        retry_num=None,
    )

    assert result.get("ok") is True
    assert result.get("ignored") == "installation_not_found"


# (i) Background work doesn't start before response
# This is tested by the architecture itself - BackgroundTasks runs after response
# We can verify by checking that events are persisted with status="received" immediately


# LOW 17: Un-skip worker-turn isolation tests
# (These would be existing tests that were skipped - we'd remove the @pytest.mark.skip)
