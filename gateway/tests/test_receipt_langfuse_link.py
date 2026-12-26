"""Test that receipts store the Langfuse trace id of their invoke.

The gateway emits one Langfuse trace per governed invoke and mints the
trace id in ``invoke_trace_scope`` before dispatch. The receipt service
reads that id from the tracing context variable when it persists the
receipt and stores it on the row (migration 065) as a reverse link:
receipt -> trace, complementing the trace metadata's receipt id.

The column is outside the signed payload, so a linked receipt must
still verify. With tracing unconfigured the scope mints no id and the
column stays NULL.
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core import langfuse_tracing
from app.db.database import get_session_factory
from app.db.models import ReceiptModel
from app.main import app
from app.schemas.billing import ServiceCategory
from app.services.service_registry import get_service_registry
from tests.test_trust_helpers import create_tool_permit, provision_agent_wallet


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture
def registered_tool():
    registry = get_service_registry()

    def tool_func(message: str = "ok") -> dict:
        return {"message": message}

    registry.register_local(
        service_id="langfuse-link-test-tool",
        name="Langfuse Link Test Tool",
        description="Tool for testing receipt langfuse_trace_id linkage",
        category=ServiceCategory.AGENT_COMMS,
        func=tool_func,
        credits_per_unit=2.0,
        unit_name="call",
    )
    yield registry
    registry.unregister_local("langfuse-link-test-tool")


async def _invoke(client, agent, permit, idem_key: str) -> dict:
    resp = await client.post(
        "/mcp/tools/langfuse-link-test-tool/invoke",
        json={
            "name": "langfuse-link-test-tool",
            "arguments": {"message": "testing langfuse linkage"},
            "mcp_context": {
                "wallet_id": agent["agent_wallet_id"],
                "permit_id": permit["permit_id"],
                "idempotency_key": idem_key,
            },
        },
        headers=agent["agent_headers"],
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["receipt"]


async def _stored_model(receipt_id: str) -> ReceiptModel:
    factory = get_session_factory()
    async with factory() as session:
        result = await session.execute(
            select(ReceiptModel).where(ReceiptModel.receipt_id == receipt_id)
        )
        return result.scalar_one()


async def _assert_signature_valid(client, agent, receipt_id: str) -> None:
    verify_resp = await client.post(
        "/v1/receipts/verify",
        json={"receipt_id": receipt_id},
        headers=agent["agent_headers"],
    )
    assert verify_resp.status_code == 200
    assert verify_resp.json()["valid"] is True


@pytest.mark.asyncio
async def test_receipt_langfuse_trace_id_null_when_tracing_unconfigured(
    client, clean_database, registered_tool
):
    """No Langfuse config: the scope mints no id and the column stays NULL."""
    agent = await provision_agent_wallet(client)
    permit = await create_tool_permit(
        client,
        wallet_id=agent["agent_wallet_id"],
        key_id=agent["key_id"],
        tool_name="langfuse-link-test-tool",
        idem_key="langfuse-link-permit-unconfigured",
    )

    receipt = await _invoke(client, agent, permit, "langfuse-link-invoke-unconfigured")

    assert receipt["langfuse_trace_id"] is None
    model = await _stored_model(receipt["receipt_id"])
    assert model.langfuse_trace_id is None
    await _assert_signature_valid(client, agent, receipt["receipt_id"])


@pytest.mark.asyncio
async def test_receipt_stores_trace_id_of_its_invoke(
    client, clean_database, registered_tool, monkeypatch
):
    """Configured tracing: the stored id equals the emitted trace's id."""
    emitted: list = []

    async def fake_emit(config, **kwargs):
        emitted.append(kwargs)

    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-test")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-test")
    monkeypatch.setenv("LANGFUSE_HOST", "https://langfuse.example.test")
    monkeypatch.setattr(langfuse_tracing, "emit_invoke_trace", fake_emit)

    agent = await provision_agent_wallet(client)
    permit = await create_tool_permit(
        client,
        wallet_id=agent["agent_wallet_id"],
        key_id=agent["key_id"],
        tool_name="langfuse-link-test-tool",
        idem_key="langfuse-link-permit-configured",
    )

    receipt = await _invoke(client, agent, permit, "langfuse-link-invoke-configured")

    assert len(emitted) == 1
    trace_id = emitted[0]["trace_id"]
    assert trace_id
    assert len(trace_id) == 32

    # The response and the stored row carry the same id the trace carries.
    assert receipt["langfuse_trace_id"] == trace_id
    model = await _stored_model(receipt["receipt_id"])
    assert model.langfuse_trace_id == trace_id

    # The link is outside the signed payload: the receipt still verifies.
    await _assert_signature_valid(client, agent, receipt["receipt_id"])

    read_resp = await client.get(
        f"/v1/receipts/{receipt['receipt_id']}",
        headers=agent["agent_headers"],
    )
    assert read_resp.status_code == 200
    assert read_resp.json()["langfuse_trace_id"] == trace_id
