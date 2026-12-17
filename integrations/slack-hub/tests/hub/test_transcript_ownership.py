"""Two dispatchers may poll the same task, including while Slack is slow."""

import asyncio
from copy import copy

from sqlalchemy import select

from slack_hub.db import Task, TranscriptPost, Turn
from slack_hub.slack.transcript import FakeSlackTranscript
from slack_hub.tasks import queue_transcript
from tests.hub.test_dispatch_ownership import _queued


async def _awaiting_post(factory):
    worker = await _queued(factory)
    (job,) = await worker.queue.lease(worker.owner, 1, 30)
    await worker._handle(job)
    return worker, job.task_id


async def test_only_one_worker_posts_root_and_follow_up_uses_root(factory):
    worker, task_id = await _awaiting_post(factory)
    worker.clock.advance(1)
    async with factory.begin() as session:
        await queue_transcript(session, task_id=task_id, turn_id=None, at=worker.clock.now())

    started, finish = asyncio.Event(), asyncio.Event()

    class DelayedTranscript(FakeSlackTranscript):
        async def post(self, **kwargs):
            ts = await super().post(**kwargs)
            if len(self.posts) == 1:
                started.set()
                await finish.wait()
            return ts

    worker.transcript = DelayedTranscript()
    second = copy(worker)
    async with asyncio.timeout(10), asyncio.TaskGroup() as group:
        group.create_task(worker.flush_transcripts())
        await started.wait()
        await second.flush_transcripts()
        finish.set()

    root, reply = worker.transcript.posts
    assert root["thread_ts"] is None
    assert reply["thread_ts"] == root["ts"]
    async with factory() as session:
        assert (await session.get(Task, task_id)).thread_ts == root["ts"]
        posts = (await session.scalars(select(TranscriptPost))).all()
        assert len(posts) == 2
        assert all(row.status == "posted" and row.attempts == 1 for row in posts)


async def test_concurrent_binding_survives_slow_post(factory):
    worker, task_id = await _awaiting_post(factory)

    class ConcurrentBinding(FakeSlackTranscript):
        async def post(self, **kwargs):
            ts = await super().post(**kwargs)
            bound = await super().post(**kwargs)
            async with factory.begin() as session:
                task = await session.get(Task, task_id)
                task.thread_ts = bound
            return ts

    worker.transcript = ConcurrentBinding()
    await worker.flush_transcripts()
    own, other = worker.transcript.posts
    async with factory() as session:
        assert (await session.get(Task, task_id)).thread_ts == other["ts"]
        assert (await session.scalar(select(TranscriptPost))).slack_ts == own["ts"]
        assert (await session.scalar(select(Turn))).slack_ts == own["ts"]


async def test_uncertain_post_stays_held_after_lost_response(factory):
    worker, _ = await _awaiting_post(factory)

    class LostResponse(FakeSlackTranscript):
        async def post(self, **kwargs):
            await super().post(**kwargs)
            raise RuntimeError("response lost after delivery")

    worker.transcript = LostResponse()
    await worker.flush_transcripts()
    await copy(worker).flush_transcripts()
    assert len(worker.transcript.posts) == 1
    async with factory() as session:
        row = await session.scalar(select(TranscriptPost))
        assert row.status == "pending" and row.attempts == 1
        assert row.last_error.startswith("posting_")


async def test_rejected_post_can_retry(factory):
    worker, _ = await _awaiting_post(factory)
    worker.transcript.fail = True
    await worker.flush_transcripts()
    worker.transcript.fail = False
    await worker.flush_transcripts()
    assert len(worker.transcript.posts) == 1
    async with factory() as session:
        row = await session.scalar(select(TranscriptPost))
        assert row.status == "posted" and row.attempts == 2
        assert row.last_error is None
