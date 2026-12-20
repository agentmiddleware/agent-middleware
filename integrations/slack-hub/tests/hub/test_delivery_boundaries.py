"""Protect replay decisions at the HTTP boundaries."""

import json
from datetime import timedelta
from email.utils import format_datetime
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

from slack_hub.clock import FrozenClock
from slack_hub.db import TranscriptPost
from slack_hub.fallback.client import FallbackDispatchClient
from slack_hub.providers.base import TurnView
from slack_hub.providers.grok import GrokProvider
from slack_hub.slack.transcript import HttpSlackTranscript

from .test_transcript_ownership import _awaiting_post


@pytest.mark.parametrize(
    "error", ["internal_error", "fatal_error", "request_timeout", "unknown", None]
)
async def test_ambiguous_slack_failures_hold_original_post(factory, error):
    worker, _ = await _awaiting_post(factory)
    calls = []

    def reply(req):
        calls.append(req)
        return httpx.Response(200, json={"ok": False, "error": error})

    worker.transcript = HttpSlackTranscript("TEST-ONLY", transport=httpx.MockTransport(reply))
    await worker.flush_transcripts()
    await worker.flush_transcripts()
    assert len(calls) == 1
    async with factory() as session:
        record = await session.scalar(select(TranscriptPost))
        assert record.status == "pending" and record.last_error.startswith("posting_")


async def test_definitive_slack_rejections_allow_recovery(factory):
    worker, _ = await _awaiting_post(factory)
    calls = []

    def reply(req):
        calls.append(req)
        if len(calls) == 1:
            return httpx.Response(200, json={"ok": False, "error": "invalid_auth"})
        return httpx.Response(200, json={"ok": True, "ts": "1700000000.000001"})

    worker.transcript = HttpSlackTranscript("TEST-ONLY", transport=httpx.MockTransport(reply))
    await worker.flush_transcripts()
    await worker.flush_transcripts()
    assert len(calls) == 2
    async with factory() as session:
        assert (await session.scalar(select(TranscriptPost))).status == "posted"


@pytest.mark.parametrize(
    ("retry_after", "expected"),
    [
        ("8", 8),
        ("0.25", 0.25),
        ("date", 4),
        ("9", None),
        ("later", None),
        ("-2", 0.5),
        ("NaN", 0.5),
        ("Infinity", 0.5),
        ("bogus", 0.5),
    ],
)
async def test_retry_window_and_partner_minimum(retry_after, expected):
    clock = FrozenClock()
    if retry_after in {"date", "later"}:
        delta = timedelta(seconds=4 if retry_after == "date" else 30)
        retry_after = format_datetime(clock.now() + delta, usegmt=True)
    sleeps = []
    calls = []

    def reply(req):
        calls.append(req)
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": retry_after})
        return httpx.Response(200)

    async def sleep(seconds):
        sleeps.append(seconds)

    client = FallbackDispatchClient(
        "https://partner.example",
        "test",
        "TEST-ONLY",
        clock=clock,
        transport=httpx.MockTransport(reply),
        sleep=sleep,
    )
    result = await client.deliver({"kind": "worker_turn"}, "retry-test")
    if expected is None:
        assert len(calls) == 1 and not sleeps and result.status_code == 429
    else:
        assert sleeps == [expected] and result.status_code == 200


async def test_coordinator_and_worker_followups_use_chat_roles():
    def reply(req):
        messages = json.loads(req.content)["messages"]
        assert [msg["role"] for msg in messages] == ["user", "assistant", "user"]
        return httpx.Response(429)

    client = GrokProvider(
        base_url="https://provider.example",
        api_key="TEST-ONLY",
        model="test",
        transport=httpx.MockTransport(reply),
    )
    history = [TurnView(1, "coordinator", "one", "first"), TurnView(2, "worker", "two", "second")]
    result = await client.run(SimpleNamespace(input_text="topic"), history)
    assert result.status == "uncertain" and result.credits == 0
    assert result.error_code == "rate_limited"
