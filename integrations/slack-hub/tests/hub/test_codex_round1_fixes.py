"""Exercise the actual Slack persistence, recovery and authorization contracts."""

from __future__ import annotations

import json
from unittest.mock import patch
from urllib.parse import urlencode

import pytest
from fastapi import BackgroundTasks
from sqlalchemy import select

from slack_hub.app import _recover_stuck_items, _track_background_task
from slack_hub.db import (
    AuditEvent,
    Dispatch,
    InboundEvent,
    Installation,
    PersistentEvent,
    PersistentInteraction,
    Task,
)
from slack_hub.slack.events import handle_event_callback

from .conftest import auth_headers, signed_slack

pytestmark = pytest.mark.asyncio


def _event(event_id, text, **fields):
    return {
        "type": "event_callback",
        "team_id": "T_TEST",
        "event_id": event_id,
        "event": {
            "type": "message",
            "user": "U_REQUESTER",
            "text": text,
            "channel": "C_CONNECT",
            "ts": "1700000000.000001",
            **fields,
        },
    }


async def _handle(hub, session, payload):
    return await handle_event_callback(
        session,
        settings=hub.settings,
        queue=hub.deps.queue,
        permits=hub.permits,
        clock=hub.clock,
        payload=payload,
        retry_num=None,
    )


def _task_body():
    return {
        "channel_id": "C_CONNECT",
        "requester_user_id": "U_REQUESTER",
        "bot_id": "worker-bot",
        "title": "Test",
        "input_text": "Do it",
        "budget_credits": 100,
        "requires_approval": True,
    }


async def _pending_task(hub):
    response = await hub.client.post(
        "/v1/tasks",
        json=_task_body(),
        headers={**auth_headers(), "Idempotency-Key": "approval-test"},
    )
    assert response.status_code == 201
    return response.json()["task_id"]


@pytest.fixture
def drop_after_ack(monkeypatch):
    """Simulate losing the ASGI callback after the durable write."""

    async def drop(self):
        assert len(self.tasks) == 1

    monkeypatch.setattr(BackgroundTasks, "__call__", drop)


async def _recover_once(hub):
    hub.clock.advance(5)
    # A recovered event may finish while the interaction scan awaits the
    # same SQLite connection. Count tasks scheduled, including completed ones.
    with patch("slack_hub.app._track_background_task", wraps=_track_background_task) as track:
        await _recover_stuck_items(hub.deps, threshold_seconds=1)
        track.assert_called_once()
        await track.call_args.args[1]
        await _recover_stuck_items(hub.deps, threshold_seconds=1)
        track.assert_called_once()
    assert not hub.deps.background_tasks


async def test_event_recovery_creates_one_task(hub, drop_after_ack):
    body = json.dumps(_event("Ev12345", "task @worker-bot do something")).encode()
    response = await hub.client.post("/slack/events", content=body, headers=signed_slack(body))
    assert response.status_code == 200
    async with hub.factory() as session:
        assert (await session.scalar(select(PersistentEvent))).status == "received"
        assert await session.scalar(select(Task)) is None
    await _recover_once(hub)
    async with hub.factory() as session:
        assert (await session.scalar(select(PersistentEvent))).status == "processed"
        task = (await session.scalars(select(Task))).one()
        assert task.input_text == "do something"
        assert task.amw_tenant_id == "tenant-test"


async def test_interaction_recovery_applies_once(hub, drop_after_ack):
    task_id = await _pending_task(hub)
    payload = {
        "type": "block_actions",
        "team": {"id": "T_TEST"},
        "user": {"id": "U_APPROVER"},
        "actions": [{"action_id": "approve", "value": task_id, "action_ts": "1700000000.000002"}],
    }
    body = urlencode({"payload": json.dumps(payload)}).encode()
    response = await hub.client.post(
        "/slack/interactions",
        content=body,
        headers={**signed_slack(body), "Content-Type": "application/x-www-form-urlencoded"},
    )
    assert response.status_code == 200
    async with hub.factory() as session:
        assert (await session.scalar(select(PersistentInteraction))).status == "received"
        assert (await session.get(Task, task_id)).state == "pending_approval"
    await _recover_once(hub)
    async with hub.factory() as session:
        assert (await session.scalar(select(PersistentInteraction))).status == "processed"
        task = await session.get(Task, task_id)
        assert task.state == "queued"
        assert task.approved_by_user_id == "U_APPROVER"
        assert (await session.scalars(select(Dispatch))).one().task_id == task_id


async def test_cross_tenant_404_identical(hub, monkeypatch):
    task_id = await _pending_task(hub)
    # Tenant tokens and worker credentials go through different auth paths.
    worker = hub.settings.hub_worker_bots["worker-bot"]
    hub.settings.hub_worker_bots["other-worker"] = worker.model_copy(
        update={"slack_bot_id": "B_OTHER", "token_env": "HUB_OTHER_TEST_TOKEN"}
    )
    monkeypatch.setenv("HUB_OTHER_TEST_TOKEN", "TEST-ONLY-other-worker")

    async def inaccessible(key, body):
        path = f"/v1/tasks/{key}"
        if body is not None:
            return await hub.client.post(
                path + "/turns", headers={"x-hub-bot-token": "TEST-ONLY-other-worker"}, content=body
            )
        return await hub.client.get(path, headers={"Authorization": "Bearer test-token-tenant-a"})

    for body in (None, b'{"content":"hello","final":false}', b"{"):
        existing = await inaccessible(task_id, body)
        missing = await inaccessible("task_nonexistent", body)
        assert existing.status_code == missing.status_code == 404
        assert existing.content == missing.content
        assert existing.json() == missing.json()
        assert existing.json()["error"]["code"] == "not_found"


async def test_malformed_task_commands_rejected(hub):
    async with hub.factory() as session, session.begin():
        for i, text in enumerate(
            [
                "task\tworker-bot do something",
                "task\nworker-bot do something",
                "taskx worker-bot do something",
            ]
        ):
            result = await _handle(hub, session, _event(f"Ev_{i}", text, bot_id="B_WORKER"))
            assert result.get("ok") is True
            assert result.get("ignored") == "worker_dispatch_forbidden"
        for i, text in enumerate(
            ["Tasks completed", "Tasks <@B_WORKER> completed", "Taskforce @worker-bot update"]
        ):
            chatter = await _handle(
                hub, session, _event(f"Ev_chatter_{i}", text, bot_id="B_WORKER")
            )
            assert chatter.get("ignored") == "no_command", text
    async with hub.factory() as session:
        assert (await session.scalars(select(Task))).all() == []
        denials = (await session.scalars(select(AuditEvent))).all()
        assert len(denials) == 3
        assert all(
            row.decision == "deny" and row.reason_code == "worker_dispatch_forbidden"
            for row in denials
        )


async def test_tenant_alias_rejection(hub):
    for alias in ["tenant_id", "org_id", "amw_tenant_id", "slack_team_id", "team_id"]:
        response = await hub.client.post(
            "/v1/tasks",
            headers={**auth_headers(), "Idempotency-Key": f"idem_{alias}"},
            json={**_task_body(), alias: "sneaky_value"},
        )
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "validation_error"
        assert alias in response.json()["error"]["message"]


async def _thread_command(hub, *, user, revoked=False):
    task_id = await _pending_task(hub)
    async with hub.factory() as session, session.begin():
        task = await session.get(Task, task_id)
        task.thread_ts = "1700000000.000000"
        if revoked:
            installation = await session.get(Installation, "T_TEST")
            installation.revoked_at = hub.clock.now()
    async with hub.factory() as session, session.begin():
        result = await _handle(
            hub, session, _event("Ev_thread", "status", user=user, thread_ts="1700000000.000000")
        )
        assert result.get("ok") is True
    async with hub.factory() as session:
        assert (await session.get(Task, task_id)).state == "pending_approval"
        row = await session.get(InboundEvent, ("T_TEST", "Ev_thread"))
        return result.get("ignored"), row.outcome


async def test_thread_command_allowlist_denied(hub):
    assert await _thread_command(hub, user="U_NOT_ALLOWED") == ("not_allowlisted", "denied")


async def test_revoked_installation_thread_command_ignored(hub):
    assert await _thread_command(hub, user="U_REQUESTER", revoked=True) == (
        "installation_not_found",
        "ignored",
    )


async def test_bad_interaction_json_422(hub):
    for body in (b"not valid json at all", b"payload=%7B"):
        response = await hub.client.post(
            "/slack/interactions",
            content=body,
            headers={**signed_slack(body), "Content-Type": "application/x-www-form-urlencoded"},
        )
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "validation_error"
