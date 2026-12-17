"""Worker turn exhaustion must commit the failure before returning 409."""

import pytest
from sqlalchemy import select

from slack_hub.db import AuditEvent, Task, Turn
from slack_hub.dispatcher import Dispatcher

from .conftest import auth_headers


async def _waiting_task(hub, max_turns):
    response = await hub.client.post(
        "/v1/tasks",
        json={
            "org_id": "T_TEST",
            "channel_id": "C_CONNECT",
            "requester_user_id": "U_REQUESTER",
            "bot_id": "worker-bot",
            "title": "Worker reply",
            "input_text": "Please reply",
            "budget_credits": "10",
            "max_turns": max_turns,
        },
        headers={**auth_headers(), "Idempotency-Key": "worker-turn-limit"},
    )
    assert response.status_code == 201, response.text
    task_id = response.json()["task_id"]
    dispatcher = Dispatcher(
        settings=hub.settings,
        session_factory=hub.factory,
        queue=hub.deps.queue,
        limiter=hub.limiter,
        provider=hub.provider,
        transcript=hub.transcript,
        permits=hub.permits,
        clock=hub.clock,
    )
    assert await dispatcher.run_once() == 1
    async with hub.factory() as session:
        task = await session.get(Task, task_id)
        assert task.state == "awaiting_worker" and task.turn_count == 1
    return task_id


@pytest.mark.parametrize("max_turns", [1, 2])
async def test_worker_reply_at_turn_boundary(hub, max_turns):
    task_id = await _waiting_task(hub, max_turns)
    response = await hub.client.post(
        f"/v1/tasks/{task_id}/turns",
        headers={"X-Hub-Bot-Token": "TEST-ONLY-worker-token"},
        json={"content": "Finished", "final": True},
    )
    if max_turns == 1:
        assert response.status_code == 409, response.text
        assert response.json()["error"]["code"] == "turn_limit_exceeded"
    else:
        assert response.status_code == 201, response.text
    async with hub.factory() as session:
        task = await session.get(Task, task_id)
        assert task.state == ("failed" if max_turns == 1 else "completed")
        assert task.turn_count == max_turns
        turns = await session.scalars(select(Turn).where(Turn.task_id == task_id))
        assert len(turns.all()) == max_turns
        failures = await session.scalars(
            select(AuditEvent).where(
                AuditEvent.task_id == task_id,
                AuditEvent.reason_code == "turn_limit_exceeded",
                AuditEvent.to_state == "failed",
            )
        )
        assert len(failures.all()) == (1 if max_turns == 1 else 0)
