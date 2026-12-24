"""Partner keys authorize a single organization and assigned worker before replay."""

import json

import pytest

from slack_hub.db import Task
from slack_hub.fallback.signing import new_nonce
from slack_hub.settings import HubSettings

from .test_api_fallback_and_guards import _fallback_headers
from .test_worker_turn_terminal import _waiting_task


def _bind(hub, monkeypatch, *, org="T_TEST", bot="worker-bot"):
    bindings = {"hub-test": {"org_id": org, "bot_id": bot}} if org else {}
    monkeypatch.setenv("HUB_FALLBACK_KEY_BINDINGS", json.dumps(bindings))
    hub.deps.settings = HubSettings(
        **hub.settings.model_dump(exclude={"hub_fallback_key_bindings"})
    )


async def _reply(hub, task_id, *, actor="worker-bot"):
    raw = json.dumps(
        {
            "task_id": task_id,
            "actor_id": actor,
            "kind": "worker_turn",
            "content": "Finished",
            "final": True,
        }
    ).encode()
    return await hub.client.post(
        "/v1/fallback/dispatch",
        content=raw,
        headers=_fallback_headers(raw, nonce=new_nonce(), key="partner-retry-key"),
    )


@pytest.mark.parametrize(
    ("org", "bot", "actor"),
    [
        ("T_OTHER", "worker-bot", "worker-bot"),
        ("T_TEST", "other-bot", "worker-bot"),
        ("T_TEST", "other-bot", "other-bot"),
        ("T_TEST", "worker-bot", "other-bot"),
    ],
)
async def test_partner_turn_checks_key_scope_and_actor(hub, monkeypatch, org, bot, actor):
    task_id = await _waiting_task(hub, 2)
    _bind(hub, monkeypatch, org=org, bot=bot)
    denied = await _reply(hub, task_id, actor=actor)
    absent = await _reply(hub, "unknown", actor=actor)
    assert denied.status_code == absent.status_code == 404
    assert denied.content == absent.content
    async with hub.factory() as session:
        task = await session.get(Task, task_id)
        assert task.state == "awaiting_worker" and task.turn_count == 1


async def test_partner_replay_requires_current_scope(hub, monkeypatch):
    task_id = await _waiting_task(hub, 2)
    first = await _reply(hub, task_id)
    assert first.status_code == 201
    _bind(hub, monkeypatch, org="T_OTHER")
    assert (await _reply(hub, task_id)).status_code == 404
    _bind(hub, monkeypatch, org=None)
    assert (await _reply(hub, task_id)).status_code == 401
    _bind(hub, monkeypatch)
    replay = await _reply(hub, task_id)
    assert replay.status_code == 201 and replay.json() == first.json()


async def test_partner_secret_cannot_be_reused_for_a_different_key(hub):
    task_id = await _waiting_task(hub, 2)
    hub.settings.hub_fallback_keys["another-key"] = hub.settings.hub_fallback_keys["hub-test"]
    assert (await _reply(hub, task_id)).status_code == 401
