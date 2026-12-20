"""Task grammar at Slack acknowledgement and during durable processing."""

import asyncio

import pytest
from sqlalchemy import select

from slack_hub.db import AuditEvent, InboundEvent, PersistentEvent, Task
from slack_hub.slack.events import _parse_task_command
from tests.hub.conftest import load_json
from tests.hub.test_signature_and_events import _post_event


@pytest.mark.parametrize(
    "text",
    [
        "task @worker-bot   \t\n",
        "task @worker-bot/other check",
        "task <@BAD-ID> check",
        "task @ check",
        "task <@> check",
        "task@other @worker-bot check",
    ],
)
def test_invalid_task_command_is_ignored(text):
    assert _parse_task_command(text) is None


@pytest.mark.parametrize("separator", [" ", "\t", "\n"])
@pytest.mark.parametrize("target", ["@worker-bot", "<@B_WORKER>"])
async def test_human_task_preserves_multiline_body_after_whitespace(hub, separator, target):
    payload = load_json("slack_event_app_mention.json")
    body = "one  two\nthree"
    payload["event"]["text"] = f"<@U123> TaSk{separator}{target}" + " " * 256 + body
    response = await _post_event(hub, payload)
    assert response.json() == {"ok": True}
    while hub.deps.background_tasks:
        await asyncio.gather(*hub.deps.background_tasks)

    async with hub.factory() as session:
        task = (await session.scalars(select(Task))).one()
        assert task.assigned_bot_id == "worker-bot"
        assert task.input_text == body


@pytest.mark.parametrize("worker", [False, True])
async def test_task_whitespace_shares_the_same_sender_checks(hub, worker):
    payload = load_json("slack_event_app_mention.json")
    payload["event"]["text"] = "task\t@worker-bot check"
    if worker:
        payload["event"]["bot_id"] = "B_WORKER"
    else:
        payload["event"]["user"] = "U_OTHER"
    response = await _post_event(hub, payload)
    if not worker:
        assert response.json()["ignored"] == "not_allowlisted"
    while hub.deps.background_tasks:
        await asyncio.gather(*hub.deps.background_tasks)
    async with hub.factory() as session:
        assert await session.scalar(select(Task)) is None
        reason = "worker_dispatch_forbidden" if worker else "not_allowlisted"
        assert await session.scalar(select(AuditEvent.reason_code)) == reason


@pytest.mark.parametrize(
    ("target", "channel_bots"),
    [
        ("@other-bot", ["worker-bot"]),
        ("<@B_OTHER>", ["worker-bot"]),
        ("@worker-bot", []),
        ("<@B_WORKER>", []),
        ("@other-bot", ["other-bot"]),
        ("<@B_OTHER>", ["B_OTHER"]),
    ],
)
async def test_task_ack_requires_registered_worker_allowed_in_channel(hub, target, channel_bots):
    payload = load_json("slack_event_app_mention.json")
    channel = payload["event"]["channel"]
    hub.settings.hub_allowed_channels[channel].bots = channel_bots
    payload["event"]["text"] = f"task\t{target} check"
    for _ in range(2):
        response = await _post_event(hub, payload)
        assert response.status_code == 200
        assert response.json() == {"ok": True, "ignored": "not_allowlisted"}
    assert not hub.deps.background_tasks
    async with hub.factory() as session:
        assert list(await session.scalars(select(InboundEvent.outcome))) == ["denied"]
        assert await session.scalar(select(PersistentEvent)) is None
        assert await session.scalar(select(Task)) is None
        assert list(await session.scalars(select(AuditEvent.reason_code))) == ["not_allowlisted"]
