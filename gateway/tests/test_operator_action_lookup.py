import json

import httpx
import pytest
from sqlalchemy import select

from app.db.database import get_session_factory
from app.db.models import McpDispatchAttemptModel, ReceiptModel
from app.services import operator_resolution as service
from app.services.idempotency import ACTION_MCP_IDEMPOTENCY_ENDPOINT
from app.services.mcp_dispatch_attempts import get_mcp_dispatch_attempt_service
from tests.test_action_invocation import action_runtime as action_runtime
from tests.test_action_invocation import invoke_action
from tests.test_operator_resolution import body
from tests.test_trust_helpers import BOOTSTRAP_HEADERS


@pytest.mark.anyio
@pytest.mark.parametrize("legacy", [False, True])
async def test_operator_action_lookup_uses_persisted_key(
    clean_database, action_runtime, monkeypatch, legacy
):
    client, _, _, executor = action_runtime
    executor.mode = "delivery_uncertain"
    response = await invoke_action(action_runtime, "standard", "operator-action-lookup")
    assert response.json()["result"]["_meta"]["outcome"] == "delivery_uncertain"
    async with get_session_factory()() as session:
        attempt = (await session.execute(select(McpDispatchAttemptModel))).scalar_one()
        receipt = (await session.execute(select(ReceiptModel))).scalar_one()
        assert receipt.outcome == "delivery_uncertain"
        native_key = executor.calls[0]["idempotency_key"]
        assert native_key.startswith("act1-")
        assert attempt.forwarded_idempotency_key == native_key
        if legacy:
            attempt.forwarded_idempotency_key = None
            session.add(attempt)
            await session.commit()
    context = await get_mcp_dispatch_attempt_service().get_context(attempt.attempt_id)
    assert context is not None
    assert context.endpoint == ACTION_MCP_IDEMPOTENCY_ENDPOINT
    expected_key = None if legacy else native_key
    calls = []

    def handler(request):
        calls.append(json.loads(request.content))
        status = (
            "executed" if calls[-1]["idempotency_key"] == expected_key else "unknown"
        )
        return httpx.Response(200, json={"status": status})

    monkeypatch.setattr(service, "_LOOKUPS", {})
    service.register_receipt_status_lookup(
        attempt.upstream_origin,
        service.RefundFixtureStatusLookup(
            attempt.upstream_origin,
            "test",
            transport=httpx.MockTransport(handler),
        ),
    )
    resolved = await client.post(
        f"/v1/admin/receipts/{receipt.receipt_id}/resolution",
        headers=BOOTSTRAP_HEADERS,
        json=body(lookup=True),
    )
    assert resolved.status_code == 200, resolved.text
    assert len(calls) == 1
    assert calls[0]["idempotency_key"] == expected_key
    assert executor.dispatch_count == 1
