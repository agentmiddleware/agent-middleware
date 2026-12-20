"""An unrecognized provider outcome must never enable a worker reply."""

from decimal import Decimal

import pytest
from sqlalchemy import select

from slack_hub.db import Dispatch, Task, Turn
from slack_hub.providers.base import ProviderResult
from slack_hub.providers.fake import FakeProvider

from .test_dispatch_ownership import _queued


@pytest.mark.parametrize("status", ["unknown", "in_progress", None])
async def test_unknown_status_keeps_dispatch_held(factory, status):
    worker = await _queued(factory)
    worker.provider = FakeProvider([ProviderResult(status, "reply", Decimal(1))])
    assert await worker.run_once() == 1
    worker.clock.advance(31)
    assert await worker.run_once() == 0
    assert worker.provider.calls == 1
    async with factory() as session:
        task = await session.scalar(select(Task))
        assert task.state == "dispatched"
        assert task.spent_credits == 0 and task.turn_count == 0
        assert await session.scalar(select(Turn)) is None
        dispatch = await session.scalar(select(Dispatch))
        assert dispatch.last_error_code == "provider_outcome_unknown"
