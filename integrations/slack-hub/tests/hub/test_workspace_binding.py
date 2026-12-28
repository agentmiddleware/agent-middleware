"""Task creation needs one active workspace and a shared event store."""

import asyncio
import json

import httpx
import pytest
from fastapi import Request
from sqlalchemy import select

from slack_hub.app import build_deps, create_app
from slack_hub.clock import FrozenClock
from slack_hub.db import ApiToken, Base, Dispatch, Installation, PersistentEvent, Task
from tests.hub.conftest import NOW, auth_headers, hub_settings, load_json, signed_slack

TASK_BODY = {
    "channel_id": "C_CONNECT",
    "requester_user_id": "U_REQUESTER",
    "bot_id": "worker-bot",
    "title": "summarize",
    "input_text": "please",
    "budget_credits": "10",
}


@pytest.mark.parametrize("change", ["missing", "ambiguous", "added", "replaced", "revoked_other"])
async def test_create_requires_one_stable_workspace(hub, monkeypatch, change):
    async def update_installations():
        async with hub.factory.begin() as session:
            current = await session.get(Installation, "T_TEST")
            if change in {"missing", "replaced"}:
                current.revoked_at = NOW
            if change != "missing":
                session.add(
                    Installation(
                        slack_team_id="T_SECOND",
                        amw_tenant_id=current.amw_tenant_id,
                        installed_at=NOW,
                        revoked_at=NOW if change == "revoked_other" else None,
                    )
                )

    original = Request.json

    async def parse(request):
        if change in {"missing", "ambiguous"}:
            pytest.fail("Ambiguous or absent installation must fail before parsing")
        body = await original(request)
        if change in {"added", "replaced"}:
            await update_installations()
        return body

    monkeypatch.setattr(Request, "json", parse)
    if change not in {"added", "replaced"}:
        await update_installations()
    response = await hub.client.post(
        "/v1/tasks",
        headers={**auth_headers(), "Idempotency-Key": "workspace-binding"},
        json=TASK_BODY,
    )
    async with hub.factory() as session:
        if change == "revoked_other":
            assert response.status_code == 201
            task = await session.get(Task, response.json()["task_id"])
            assert task.slack_team_id == task.org_id == "T_TEST"
        else:
            assert response.status_code == 403
            assert response.json()["error"]["code"] == "installation_not_found"
            assert not hub.permits.created
            assert await session.scalar(select(Task)) is None
            assert await session.scalar(select(Dispatch)) is None


@pytest.mark.parametrize("change", ["revoked", "reassigned"])
async def test_token_must_still_authorize_workspace_when_creating(hub, monkeypatch, change):
    original = Request.json

    async def parse(request):
        body = await original(request)
        async with hub.factory.begin() as session:
            token = await session.get(ApiToken, "token-test")
            if change == "revoked":
                token.revoked_at = NOW
            else:
                token.amw_tenant_id = "tenant-a"
        return body

    monkeypatch.setattr(Request, "json", parse)
    response = await hub.client.post(
        "/v1/tasks",
        headers={**auth_headers(), "Idempotency-Key": "token-binding"},
        json=TASK_BODY,
    )
    assert response.status_code == 401
    assert not hub.permits.created
    async with hub.factory() as session:
        assert await session.scalar(select(Task)) is None


@pytest.mark.parametrize(
    "url",
    [
        "sqlite+aiosqlite:///:memory:",
        "sqlite+aiosqlite://",
        "sqlite+aiosqlite:///file:hub?mode=memory&uri=true",
    ],
)
async def test_runtime_ack_and_processing_share_memory_store(hub, url):
    settings = hub_settings()
    settings.database_url = url
    settings.hub_provider = "grok"
    settings.grok_api_base = "https://provider.example"
    settings.grok_model = "test"
    settings.grok_api_key = settings.slack_bot_token = "unused"
    deps = build_deps(settings, clock=FrozenClock(NOW))
    deps.permits = hub.permits
    deps.transcript = hub.transcript
    engine = deps.session_factory.kw["bind"]
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with deps.session_factory.begin() as session:
            session.add(
                Installation(slack_team_id="T_TEST", amw_tenant_id="tenant-test", installed_at=NOW)
            )
        transport = httpx.ASGITransport(app=create_app(settings, deps))
        raw = json.dumps(load_json("slack_event_app_mention.json")).encode()
        async with httpx.AsyncClient(transport=transport, base_url="http://hub.test") as client:
            first = await client.post("/slack/events", content=raw, headers=signed_slack(raw))
            assert first.status_code == 200 and first.json() == {"ok": True}
            while deps.background_tasks:
                await asyncio.gather(*deps.background_tasks)
            retry = await client.post("/slack/events", content=raw, headers=signed_slack(raw))
            assert retry.json() == {"ok": True, "duplicate": True}
        async with deps.session_factory() as session:
            assert (await session.scalars(select(PersistentEvent.status))).all() == ["processed"]
            assert (await session.scalars(select(Task.slack_team_id))).all() == ["T_TEST"]
    finally:
        await engine.dispose()
        if deps.ack_session_factory.kw["bind"] is not engine:
            await deps.ack_session_factory.kw["bind"].dispose()
