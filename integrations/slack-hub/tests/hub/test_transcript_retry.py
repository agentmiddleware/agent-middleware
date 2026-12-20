"""Slack retry windows survive worker handoff and retain thread ownership."""

import asyncio
import json
from copy import copy
from datetime import timedelta
from email.utils import format_datetime

import httpx
import pytest
from sqlalchemy import select

from slack_hub.db import Base, Installation, TranscriptPost, make_session_factory
from slack_hub.dispatcher import MAX_ATTEMPTS
from slack_hub.slack.transcript import HttpSlackTranscript
from slack_hub.tasks import queue_transcript

from .conftest import NOW
from .test_audit_postgres import pools as pools
from .test_transcript_ownership import _awaiting_post


def _transcript(reply):
    return HttpSlackTranscript("TEST-ONLY", transport=httpx.MockTransport(reply))


@pytest.mark.parametrize(
    ("status", "header", "delay"),
    [
        (429, "30", 30),
        (429, "date", 30),
        (429, None, 30),
        (429, "NaN", 30),
        (429, "-1", 30),
        (429, "invalid", 30),
        (200, "12", 12),
        (200, None, 30),
    ],
)
async def test_retry_is_persisted_from_response_time_and_keeps_thread_order(
    factory, status, header, delay
):
    worker, task_id = await _awaiting_post(factory)
    calls = []

    def reply(request):
        calls.append(json.loads(request.content))
        if len(calls) == 1:
            worker.clock.advance(2)
            value = (
                format_datetime(worker.clock.now() + timedelta(seconds=30), usegmt=True)
                if header == "date"
                else header
            )
            headers = {"Retry-After": value} if value else {}
            if status == 200:
                return httpx.Response(
                    200, headers=headers, json={"ok": False, "error": "ratelimited"}
                )
            return httpx.Response(429, headers=headers)
        return httpx.Response(200, json={"ok": True, "ts": f"1700000000.{len(calls):06}"})

    worker.transcript = _transcript(reply)
    await worker.flush_transcripts()
    async with factory.begin() as session:
        await queue_transcript(session, task_id=task_id, turn_id=None, at=worker.clock.now())
    restarted = copy(worker)
    for _ in range(delay - 1):
        restarted.clock.advance(1)
        await restarted.flush_transcripts()
    assert len(calls) == 1
    async with factory() as session:
        rows = (
            await session.scalars(select(TranscriptPost).order_by(TranscriptPost.created_at))
        ).all()
        assert [(p.attempts, p.status) for p in rows] == [(1, "failed"), (0, "pending")]
        assert rows[0].retry_at is not None
    restarted.clock.advance(1)
    await restarted.flush_transcripts()
    await restarted.flush_transcripts()
    assert len(calls) == 3
    assert "thread_ts" not in calls[1]
    assert calls[2]["thread_ts"] == "1700000000.000002"
    async with factory() as session:
        rows = (await session.scalars(select(TranscriptPost))).all()
        assert all(p.status == "posted" and p.retry_at is None for p in rows)


async def test_exhausted_root_does_not_turn_next_reply_into_a_new_root(factory):
    worker, task_id = await _awaiting_post(factory)
    calls = []

    def always_limited(req):
        calls.append(req)
        return httpx.Response(429, headers={"Retry-After": "2"})

    worker.transcript = _transcript(always_limited)
    worker.clock.advance(1)
    async with factory.begin() as session:
        await queue_transcript(session, task_id=task_id, turn_id=None, at=worker.clock.now())
    for _ in range(MAX_ATTEMPTS + 2):
        await worker.flush_transcripts()
        worker.clock.advance(2)
    assert len(calls) == MAX_ATTEMPTS


async def test_two_postgres_workers_share_retry_ownership(pools):
    async with pools[0].begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory, observer = [make_session_factory(pool) for pool in pools]
    async with factory.begin() as session:
        session.add(
            Installation(slack_team_id="T_TEST", amw_tenant_id="tenant-test", installed_at=NOW)
        )
    worker, _ = await _awaiting_post(factory)
    calls = []
    started, finish = asyncio.Event(), asyncio.Event()

    async def reply(req):
        calls.append(req)
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "30"})
        started.set()
        await finish.wait()
        return httpx.Response(200, json={"ok": True, "ts": "1700000000.000001"})

    worker.transcript = _transcript(reply)
    other = copy(worker)
    other.session_factory = observer
    await worker.flush_transcripts()
    async with observer() as session:
        row = await session.scalar(select(TranscriptPost))
        assert row.retry_at == worker.clock.now() + timedelta(seconds=30)
    worker.clock.advance(29)
    async with asyncio.timeout(10):
        await other.flush_transcripts()
        assert len(calls) == 1
        worker.clock.advance(1)
        async with asyncio.TaskGroup() as group:
            group.create_task(other.flush_transcripts())
            await started.wait()
            await worker.flush_transcripts()
            finish.set()
    assert len(calls) == 2
    async with factory() as session:
        row = await session.scalar(select(TranscriptPost))
        assert row.status == "posted" and row.attempts == 2 and row.retry_at is None
