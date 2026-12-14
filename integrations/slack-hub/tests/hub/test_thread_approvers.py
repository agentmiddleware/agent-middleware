"""Approver-only users can decide pending work but cannot submit new tasks."""

import pytest
from sqlalchemy import select

from slack_hub.db import Dispatch, Task
from slack_hub.slack.events import handle_event_callback


async def _message(hub, user, text, *, reply=False):
    root_ts = "1700000000.000001"
    event = {
        "type": "message",
        "channel": "C_CONNECT",
        "user": user,
        "text": text,
        "ts": root_ts,
    }
    if reply:
        event.update(thread_ts=root_ts, ts="1700000000.000002")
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
