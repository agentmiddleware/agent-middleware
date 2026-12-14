"""Approver-only users can decide pending work but cannot submit new tasks."""

import pytest
from sqlalchemy import select

from slack_hub.db import Dispatch, Task
from slack_hub.slack.events import handle_event_callback


async def _message(hub, user, text, *, reply=False, **fields):
    root_ts = "1700000000.000001"
    event = {
        "type": "message",
        "channel": "C_CONNECT",
        "text": text,
        "ts": root_ts,
        **fields,
    }
    if user is not None:
        event["user"] = user
    if reply:
        event.setdefault("thread_ts", root_ts)
        event["ts"] = "1700000000.000002"
    async with hub.factory() as session, session.begin():
        return await handle_event_callback(
            session,
            settings=hub.settings,
            queue=hub.deps.queue,
            permits=hub.permits,
            clock=hub.clock,
            payload={
                "type": "event_callback",
                "team_id": "T_TEST",
                "event_id": "Ev_reply" if reply else "Ev_task",
                "event": event,
            },
            retry_num=None,
        )


@pytest.mark.parametrize(
    ("command", "expected"),
    [("approve", "queued"), ("deny", "denied"), ("cancel", "cancelled")],
)
async def test_approver_only_thread_decision(hub, command, expected):
    hub.settings.hub_worker_bots["worker-bot"].requires_approval = True
    created = await _message(hub, "U_REQUESTER", "task @worker-bot Review")
    result = await _message(hub, "U_APPROVER", command, reply=True)
    assert result["task_id"] == created["task_id"]
    async with hub.factory() as session:
        task = await session.get(Task, created["task_id"])
        assert task.state == expected
        jobs = await session.scalars(select(Dispatch).where(Dispatch.task_id == task.task_id))
        assert len(jobs.all()) == (1 if command == "approve" else 0)


async def test_approver_only_cannot_create_or_query_tasks(hub):
    result = await _message(hub, "U_APPROVER", "task @worker-bot Review")
    assert result["ignored"] == "not_allowlisted"
    async with hub.factory() as session:
        assert await session.scalar(select(Task)) is None


@pytest.mark.parametrize(
    ("user", "text"), [("U_UNKNOWN", "approve"), ("U_APPROVER", "status"), ("", "status")]
)
async def test_other_thread_commands_still_require_requester(hub, user, text):
    hub.settings.hub_worker_bots["worker-bot"].requires_approval = True
    created = await _message(hub, "U_REQUESTER", "task @worker-bot Review")
    result = await _message(hub, user, text, reply=True)
    assert result == {"ok": True, "ignored": "not_allowlisted"}
    async with hub.factory() as session:
        task = await session.get(Task, created["task_id"])
        assert task.state == "pending_approval"


@pytest.mark.parametrize(
    ("user", "fields"),
    [
        (None, {"bot_id": "B_UNKNOWN"}),
        (None, {}),
        ("   ", {}),
        ("U_REQUESTER", {"bot_id": "B_UNKNOWN"}),
        ("U_REQUESTER", {"subtype": "bot_message"}),
        ("U_REQUESTER", {"bot_profile": {"id": "B_UNKNOWN"}}),
    ],
)
async def test_wildcard_allows_only_human_task_requests(hub, user, fields):
    hub.settings.hub_allowed_requesters["T_TEST"] = ["*"]
    result = await _message(hub, user, "task @worker-bot Review", **fields)
    assert result == {"ok": True, "ignored": "not_allowlisted"}
    async with hub.factory() as session:
        assert await session.scalar(select(Task)) is None
        assert await session.scalar(select(Dispatch)) is None


@pytest.mark.parametrize("command", ["approve", "deny", "cancel", "status"])
async def test_bot_message_cannot_use_a_human_approver_id(hub, command):
    hub.settings.hub_allowed_requesters["T_TEST"] = ["*"]
    hub.settings.hub_worker_bots["worker-bot"].requires_approval = True
    created = await _message(hub, "U_REQUESTER", "task @worker-bot Review")
    result = await _message(hub, "U_APPROVER", command, reply=True, bot_id="B_UNKNOWN")
    assert result == {"ok": True, "ignored": "not_allowlisted"}
    async with hub.factory() as session:
        task = await session.get(Task, created["task_id"])
        assert task.state == "pending_approval"
        assert await session.scalar(select(Dispatch)) is None


async def test_assigned_worker_thread_reply_needs_no_human_user(hub):
    from .test_worker_turn_terminal import _waiting_task

    task_id = await _waiting_task(hub, 2)
    async with hub.factory() as session:
        task = await session.get(Task, task_id)
        thread_ts = task.thread_ts
        assert thread_ts
    result = await _message(
        hub, None, "done", reply=True, thread_ts=thread_ts, bot_id="B_WORKER", subtype="bot_message"
    )
    assert result["task_id"] == task_id
    async with hub.factory() as session:
        task = await session.get(Task, task_id)
        assert task.state == "completed" and task.turn_count == 2
