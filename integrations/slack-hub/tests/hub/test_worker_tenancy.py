"""A shared bot ID or a reused channel must not grant access to another tenant."""

import pytest
from fastapi import Request

from slack_hub.db import Installation, Task

from .test_codex_round1_fixes import _event, _handle
from .test_worker_turn_terminal import _waiting_task

WORKER_HEADER = {"X-Hub-Bot-Token": "TEST-ONLY-worker-token"}


@pytest.mark.parametrize("worker", [False, True])
@pytest.mark.parametrize("change", ["none", "team", "tenant"])
async def test_thread_requires_both_workspace_and_current_tenant(hub, worker, change):
    task_id = await _waiting_task(hub, 2)
    async with hub.factory() as session, session.begin():
        task = await session.get(Task, task_id)
        assert task.thread_ts
        event = _event(
            "Ev_thread_command",
            "done" if worker else "cancel",
            thread_ts=task.thread_ts,
            bot_id="B_WORKER" if worker else None,
        )
        if change == "team":
            # Channel reassigned to a different workspace under the same tenant.
            event["team_id"] = "T_TEAM_A"
            event["event"]["user"] = "U_A"
            hub.settings.hub_allowed_channels["C_CONNECT"].org_id = "T_TEAM_A"
            installation = await session.get(Installation, "T_TEAM_A")
            installation.amw_tenant_id = task.amw_tenant_id
        if change == "tenant":
            # Existing workspace reinstalled under another tenant.
            installation = await session.get(Installation, "T_TEST")
            installation.amw_tenant_id = "tenant-a"
    async with hub.factory() as session, session.begin():
        result = await _handle(hub, session, event)
    async with hub.factory() as session:
        task = await session.get(Task, task_id)
        if change == "none":
            assert result["task_id"] == task_id
            assert task.state == ("completed" if worker else "cancelled")
        else:
            assert result == {"ok": True, "ignored": "not_allowlisted"}
            assert task.state == "awaiting_worker" and task.turn_count == 1


@pytest.mark.parametrize("body", [b'{"content":"done","final":true}', b"{"])
async def test_worker_token_cannot_address_same_bot_in_another_tenant(hub, body):
    task_id = await _waiting_task(hub, 2)
    worker = hub.settings.hub_worker_bots["worker-bot"]
    hub.settings.hub_worker_bots["worker-bot"] = worker.model_copy(
        update={"amw_tenant_id": "tenant-a"}
    )

    async def reply(key):
        return await hub.client.post(f"/v1/tasks/{key}/turns", headers=WORKER_HEADER, content=body)

    existing = await reply(task_id)
    missing = await reply("absent")
    assert existing.status_code == missing.status_code == 404
    assert existing.content == missing.content
    async with hub.factory() as session:
        task = await session.get(Task, task_id)
        assert task.state == "awaiting_worker" and task.turn_count == 1


@pytest.mark.parametrize("bad_binding", ["missing", "ambiguous", "duplicate-header"])
async def test_worker_token_requires_unambiguous_tenant(hub, bad_binding):
    task_id = await _waiting_task(hub, 2)
    worker = hub.settings.hub_worker_bots["worker-bot"]
    headers = list(WORKER_HEADER.items())
    if bad_binding == "missing":
        hub.settings.hub_worker_bots["worker-bot"] = worker.model_copy(
            update={"amw_tenant_id": None}
        )
    elif bad_binding == "ambiguous":
        hub.settings.hub_worker_bots["other"] = worker.model_copy(
            update={"amw_tenant_id": "tenant-a", "slack_bot_id": "B_OTHER"}
        )
    else:
        headers *= 2
    response = await hub.client.post(
        f"/v1/tasks/{task_id}/turns", headers=headers, json={"content": "done", "final": True}
    )
    assert response.status_code == 401


async def test_installation_revoked_while_parsing_worker_turn(hub, monkeypatch):
    task_id = await _waiting_task(hub, 2)
    original = Request.json

    async def parse_and_revoke(request):
        body = await original(request)
        async with hub.factory() as session, session.begin():
            installation = await session.get(Installation, "T_TEST")
            installation.revoked_at = hub.clock.now()
        return body

    monkeypatch.setattr(Request, "json", parse_and_revoke)
    response = await hub.client.post(
        f"/v1/tasks/{task_id}/turns", headers=WORKER_HEADER, json={"content": "done", "final": True}
    )
    assert response.status_code == 404
    async with hub.factory() as session:
        task = await session.get(Task, task_id)
        assert task.state == "awaiting_worker" and task.turn_count == 1
