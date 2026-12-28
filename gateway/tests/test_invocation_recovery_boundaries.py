"""Every local transport gets one reservation and dispatch across finalization retries."""

from __future__ import annotations

import pytest

from app.services.permits import get_permit_service
from app.services.receipts import ReceiptService
from tests.test_permit_write_contention_surface import (
    TOOL_COST,
    _call_body,
    _count_receipts,
    _rest_body,
    client as client,
    echo_tool as echo_tool,
    standard_mcp_enabled as standard_mcp_enabled,
)
from tests.test_trust_helpers import create_tool_permit, provision_agent_wallet

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize("surface", ["messages", "rest", "standard"])
async def test_finalization_failure_only_retries_persistence(
    surface, client, clean_database, standard_mcp_enabled, echo_tool, monkeypatch
):
    tool_name, calls = echo_tool
    owner = await provision_agent_wallet(client)
    wallet_id = owner["agent_wallet_id"]
    permit = await create_tool_permit(
        client,
        wallet_id=wallet_id,
        key_id=owner["key_id"],
        tool_name=tool_name,
    )
    key = "finalization-fault"
    fields = dict(
        tool_name=tool_name,
        wallet_id=wallet_id,
        permit_id=permit["permit_id"],
        idempotency_key=key,
    )
    headers = dict(owner["agent_headers"])
    url = "/mcp/messages"
    body = _call_body(**fields)
    if surface == "rest":
        url = f"/mcp/tools/{tool_name}/invoke"
        body = _rest_body(**fields)
    if surface == "standard":
        url = "/mcp"
        headers.update(
            {"Idempotency-Key": key, "Accept": "application/json, text/event-stream"}
        )
        body["params"].pop("mcpContext")
        body["params"]["_meta"] = {"io.agentmiddleware/permit_id": permit["permit_id"]}

    original = ReceiptService.create_receipt
    ledger_links = []

    async def interrupt_once(self, **kwargs):
        ledger_links.append(kwargs["ledger_entry_id"])
        if len(ledger_links) == 1:
            raise RuntimeError("temporary receipt failure")
        return await original(self, **kwargs)

    monkeypatch.setattr(ReceiptService, "create_receipt", interrupt_once)
    receipts = []
    for _ in range(2):
        response = await client.post(url, json=body, headers=headers)
        assert response.status_code == 200, response.text
        wire = response.json()
        payload = wire if surface == "rest" else wire["result"]
        assert payload["isError"] is False
        receipts.append(payload["receipt"])
    assert receipts[0] == receipts[1]
    assert receipts[0]["outcome"] == "success"
    assert receipts[0]["permit_id"] == permit["permit_id"]
    assert ledger_links == [receipts[0]["ledger_entry_id"]] * 2
    assert calls["count"] == await _count_receipts() == 1
    stored = await get_permit_service().get_permit(permit["permit_id"])
    assert stored is not None and stored.spent_credits == TOOL_COST
