"""An in-flight provider owns its result until the dispatcher settles the turn."""

import asyncio
import json
from decimal import Decimal

import pytest
from sqlalchemy import select

from slack_hub.db import Dispatch, Task, Turn
from slack_hub.fallback.signing import new_nonce
from slack_hub.hub_errors import HubError
from slack_hub.tasks import append_worker_turn

from .test_api_fallback_and_guards import _fallback_headers
from .test_dispatch_ownership import _queued
from .test_worker_turn_terminal import _waiting_task


async def _reply(hub, task_id, route, final):
    payload = {"content": "Worker response", "final": final}
    if route == "worker":
        return await hub.client.post(
            f"/v1/tasks/{task_id}/turns",
            headers={"X-Hub-Bot-Token": "TEST-ONLY-worker-token"},
            json=payload,
        )
    raw = json.dumps(
        {**payload, "kind": "worker_turn", "task_id": task_id, "actor_id": "worker-bot"}
    ).encode()
    return await hub.client.post(
        "/v1/fallback/dispatch",
        content=raw,
        headers=_fallback_headers(raw, nonce=new_nonce(), key=f"reply-race-{final}"),
    )


@pytest.mark.parametrize("route", ["worker", "fallback"])
async def test_reply_waits_for_provider_credits(hub, monkeypatch, route):
    entered, release = asyncio.Event(), asyncio.Event()
    run = hub.provider.run

    async def pause(task, turns):
        entered.set()
        await release.wait()
        return await run(task, turns)

    monkeypatch.setattr(hub.provider, "run", pause)
    async with asyncio.timeout(10), asyncio.TaskGroup() as group:
        result = group.create_task(_waiting_task(hub, 4))
        await entered.wait()
        async with hub.factory() as session:
            task_id = await session.scalar(select(Task.task_id).where(Task.state == "dispatched"))
            assert task_id is not None
        early = await _reply(hub, task_id, route, final=False)
        release.set()
        assert early.status_code == 409, early.text
        assert early.json()["error"]["code"] == "task_not_dispatchable"

    assert result.result() == task_id
    async with hub.factory() as session:
        task = await session.get(Task, task_id)
        assert task.spent_credits == Decimal("1")
        turn = (await session.scalars(select(Turn))).one()
        assert turn.content == hub.provider.script[0].content
        job = (await session.scalars(select(Dispatch))).one()
        assert job.status == "succeeded" and job.last_error_code is None
    late = await _reply(hub, task_id, route, final=True)
    assert late.status_code == 201, late.text
    async with hub.factory() as session:
        task = await session.get(Task, task_id)
        assert task.state == "completed" and task.turn_count == 2
        assert task.spent_credits == Decimal("1")


async def test_worker_with_stale_awaiting_snapshot_cannot_advance_next_dispatch(factory):
    worker = await _queued(factory)
    await worker.run_once()
    args = dict(
        settings=worker.settings,
        queue=worker.queue,
        clock=worker.clock,
        actor_id="worker-bot",
        actor_type="bot",
        content="Please follow up",
    )
    async with factory() as stale:
        snapshot = await stale.scalar(select(Task))
        assert snapshot.state == "awaiting_worker"
        await stale.commit()
        async with factory.begin() as fresh:
            task = await fresh.get(Task, snapshot.task_id)
            await append_worker_turn(fresh, task, **args, final=False)

        run = worker.provider.run
        errors = []

        async def reply_from_stale_session(task, turns):
            try:
                async with stale.begin():
                    await append_worker_turn(stale, snapshot, **args, final=True)
            except HubError as exc:
                errors.append(exc.code)
            return await run(task, turns)

        worker.provider.run = reply_from_stale_session
        await worker.run_once()
        assert errors == ["task_not_dispatchable"]
    async with factory() as session:
        task = await session.scalar(select(Task))
        assert task.state == "awaiting_worker" and task.turn_count == 3
        assert task.spent_credits == Decimal("2")
