"""A successful HTTP status alone cannot establish a provider turn."""

import httpx
import pytest
from sqlalchemy import select

from slack_hub.db import Dispatch, Task, TranscriptPost, Turn
from slack_hub.providers.grok import GrokProvider

from .test_dispatch_ownership import _queued


@pytest.mark.parametrize(
    "body",
    [
        b"invalid json",
        b'{"choices":[]}',
        b'{"choices":[{"finish_reason":"stop","message":{"content":"   "}}]}',
        b'{"choices":[{"message":{"content":"partial"}}]}',
        b'{"choices":[{"finish_reason":null,"message":{"content":"partial"}}]}',
        b'{"choices":[{"finish_reason":"length","message":{"content":"partial"}}]}',
        b'{"choices":[{"finish_reason":"tool_calls","message":{"content":"partial"}}]}',
        b'{"choices":[{"finish_reason":"content_filter","message":{"content":"partial"}}]}',
        b'{"choices":[{"finish_reason":"length","message":{"content":"partial"}},'
        b'{"finish_reason":"stop","message":{"content":"other"}}]}',
        b'{"choices":[{"finish_reason":"stop","message":{"content":{"text":"unexpected"}}}]}',
    ],
)
async def test_invalid_provider_body_holds_dispatch_without_spending(factory, body):
    worker = await _queued(factory)
    calls = []

    def reply(request):
        calls.append(request)
        return httpx.Response(200, content=body)

    worker.provider = GrokProvider(
        base_url="https://provider.example",
        model="test",
        api_key="TEST-ONLY",
        transport=httpx.MockTransport(reply),
    )
    assert await worker.run_once() == 1
    worker.clock.advance(31)
    assert await worker.run_once() == 0
    assert len(calls) == 1
    async with factory() as session:
        task = await session.scalar(select(Task))
        assert task.state == "dispatched" and task.spent_credits == 0
        assert await session.scalar(select(Turn)) is None
        assert await session.scalar(select(TranscriptPost)) is None
        row = await session.scalar(select(Dispatch))
        assert row.last_error_code == "provider_outcome_unknown"
