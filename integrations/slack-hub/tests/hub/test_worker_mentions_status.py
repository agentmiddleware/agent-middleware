"""Exercise signed Slack Events through durable command and transcript processing."""

import asyncio

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from slack_hub.db import Installation, Task, TranscriptPost, Turn
from slack_hub.dispatcher import Dispatcher
from slack_hub.settings import HubSettings
from tests.hub.conftest import load_json
from tests.hub.test_signature_and_events import _post_event


async def _send(hub, payload):
    response = await _post_event(hub, payload)
    assert response.status_code == 200
    while hub.deps.background_tasks:
        await asyncio.gather(*hub.deps.background_tasks)
    return response.json()


async def _task(hub, target="@worker-bot"):
    payload = load_json("slack_event_app_mention.json")
    payload["event"]["text"] = f"task {target} private task input"
    assert await _send(hub, payload) == {"ok": True}
    async with hub.factory() as session:
        return (await session.scalars(select(Task))).one()


def _status():
    payload = load_json("slack_event_thread_reply.json")
    payload["event"]["user"] = "U_REQUESTER"
    return payload


def _dispatcher(hub):
    return Dispatcher(
        settings=hub.settings,
        session_factory=hub.factory,
        queue=hub.deps.queue,
        limiter=hub.limiter,
        provider=hub.provider,
        transcript=hub.transcript,
        permits=hub.permits,
        clock=hub.clock,
    )


async def test_picker_uses_worker_user_id_but_inbound_identity_still_requires_bot_id(hub):
    hub.settings.hub_worker_bots["worker-bot"].slack_user_id = "U123WORKER"
    task = await _task(hub, "<@U123WORKER>")
    assert task.assigned_bot_id == "worker-bot"
    assert hub.settings.bot_id_for_slack("B_WORKER") == "worker-bot"
    assert hub.settings.bot_id_for_slack("U123WORKER") is None


async def test_picker_does_not_override_channel_permissions(hub):
    hub.settings.hub_worker_bots["worker-bot"].slack_user_id = "U123WORKER"
    hub.settings.hub_allowed_channels["C_CONNECT"].bots = []
    payload = load_json("slack_event_app_mention.json")
    payload["event"]["text"] = "task <@U123WORKER> check"
    assert (await _send(hub, payload))["ignored"] == "not_allowlisted"
    async with hub.factory() as session:
        assert await session.scalar(select(Task)) is None


@pytest.mark.parametrize("identity", ["U_OTHER", "B_OTHER", "other"])
def test_user_mention_must_resolve_unambiguously(identity):
    def worker(bot_id, user_id):
        return {"slack_bot_id": bot_id, "slack_user_id": user_id, "token_env": "UNUSED"}

    with pytest.raises(ValidationError, match="slack_user_id"):
        HubSettings(
            hub_worker_bots={
                "worker": worker("B_WORKER", identity),
                "other": worker("B_OTHER", "U_OTHER"),
            }
        )


@pytest.mark.parametrize("named", [False, True])
async def test_status_is_delivered_in_bound_thread_once_after_retry(hub, named):
    task = await _task(hub)
    payload = _status()
    if named:
        payload["event"]["text"] = f"status {task.task_id}"
    assert await _send(hub, payload) == {"ok": True}
    assert (await _send(hub, payload))["duplicate"]
    assert not hub.transcript.posts
    async with hub.factory() as session:
        post = (await session.scalars(select(TranscriptPost))).one()
        assert post.status == "pending" and post.turn_id is None
        assert await session.scalar(select(Turn)) is None
    hub.transcript.fail = True
    await _dispatcher(hub).flush_transcripts()
    assert not hub.transcript.posts
    hub.transcript.fail = False
    await _dispatcher(hub).flush_transcripts()
    await _dispatcher(hub).flush_transcripts()
    (message,) = hub.transcript.posts
    assert message["channel_id"] == task.channel_id
    assert message["thread_ts"] == task.thread_ts
    assert message["text"] == f"Task {task.task_id}: {task.state}"
    async with hub.factory() as session:
        post = (await session.scalars(select(TranscriptPost))).one()
        assert post.status == "posted" and post.attempts == 2
        assert (await session.get(Task, task.task_id)).state == task.state
        assert await session.scalar(select(Turn)) is None


@pytest.mark.parametrize("reason", ["revoked", "reassigned", "thread", "channel"])
async def test_status_does_not_escape_original_task_scope(hub, reason):
    task = await _task(hub)
    await _send(hub, _status())
    async with hub.factory.begin() as session:
        install = await session.get(Installation, task.slack_team_id)
        if reason == "revoked":
            install.revoked_at = hub.clock.now()
        elif reason == "reassigned":
            install.amw_tenant_id = "tenant-new"
        elif reason == "thread":
            (await session.get(Task, task.task_id)).thread_ts = "1700000000.000900"
        else:
            hub.settings.hub_allowed_channels.clear()
    await _dispatcher(hub).flush_transcripts()
    assert not hub.transcript.posts


@pytest.mark.parametrize("reason", ["wrong-task", "unbound", "not-requester"])
async def test_unavailable_status_does_not_queue_transcript(hub, reason):
    await _task(hub)
    payload = _status()
    if reason == "wrong-task":
        payload["event"]["text"] = "status another"
    elif reason == "unbound":
        payload["event"]["thread_ts"] = "1700000000.000900"
    else:
        payload["event"]["user"] = "U_OTHER"
    await _send(hub, payload)
    async with hub.factory() as session:
        assert await session.scalar(select(TranscriptPost)) is None
