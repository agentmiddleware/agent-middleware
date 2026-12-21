"""Model output and nonfinal HTTP responses cannot grant worker ownership."""

import json
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from slack_hub.db import AuditEvent, Dispatch, Task, Turn
from slack_hub.ids import is_receipt_id
from slack_hub.providers.grok import GrokProvider

from .test_dispatch_ownership import _queued


@pytest.mark.parametrize("status", [200, 202, 206, 307, 429])
async def test_chat_text_cannot_activate_worker_or_confirm_an_ambiguous_send(factory, status):
    dispatcher = await _queued(factory)
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(
            status,
            headers={"Retry-After": "1"}
            if status == 429
            else {"Location": "https://worker.example/jobs"},
            json={"choices": [{"finish_reason": "stop", "message": {"content": "accepted"}}]},
        )

    dispatcher.provider = GrokProvider(
        base_url="https://provider.example",
        api_key="TEST-ONLY-provider",
        model="test",
        transport=httpx.MockTransport(respond),
    )
    assert await dispatcher.run_once() == 1
    dispatcher.clock.advance(31)
    assert await dispatcher.run_once() == 0
    assert [(r.method, str(r.url)) for r in requests] == [
        ("POST", "https://provider.example/v1/chat/completions")
    ]

    async with factory() as session:
        task = await session.scalar(select(Task))
        job = await session.scalar(select(Dispatch))
        turns = (await session.scalars(select(Turn))).all()
        if status == 200:
            assert task.state == "completed" and task.spent_credits == 1
            assert job.status == "succeeded" and job.last_error_code is None
            assert [(turn.role, turn.content) for turn in turns] == [("coordinator", "accepted")]
        else:
            assert task.state == "dispatched" and task.spent_credits == 0
            assert job.last_error_code == "provider_outcome_unknown"
            assert not turns


async def test_direct_grok_cannot_attach_an_unrelated_gateway_receipt(factory):
    proof = Path(__file__).resolve().parents[4] / "site/proof/receipt.json"
    receipt_id = json.loads(proof.read_text(encoding="utf-8"))["receipt_id"]
    assert is_receipt_id(receipt_id)
    dispatcher = await _queued(factory)

    def respond(request):
        return httpx.Response(
            200,
            json={
                "choices": [{"finish_reason": "stop", "message": {"content": "done"}}],
                "receipt_id": receipt_id,
            },
        )

    dispatcher.provider = GrokProvider(
        base_url="https://provider.example",
        api_key="TEST-ONLY-provider",
        model="test",
        transport=httpx.MockTransport(respond),
    )
    assert await dispatcher.run_once() == 1
    async with factory() as session:
        task = (await session.scalars(select(Task))).one()
        turn = (await session.scalars(select(Turn))).one()
        assert task.state == "completed" and turn.content == "done"
        assert task.last_receipt_id is None and turn.receipt_id is None
        assert (
            await session.scalar(select(AuditEvent).where(AuditEvent.receipt_id.is_not(None)))
            is None
        )
