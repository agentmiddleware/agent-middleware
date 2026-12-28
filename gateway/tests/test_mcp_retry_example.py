"""Drive the retry example with gateway-issued permits and signed receipts."""

from __future__ import annotations

import json
from functools import partial
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from app.core.config import get_settings
from app.main import app
from app.services import dogfood_tool
from app.services.service_registry import get_service_registry
from tests.test_examples_smoke import _load_retry_module
from tests.test_mcp_trust_mode import strict_trust_mode as strict_trust_mode
from tests.test_standard_mcp_endpoint import (
    MCP_HEADERS,
    _ledger_debits,
    _register_counting_tool,
    _rpc,
)
from tests.test_trust_helpers import create_tool_permit, provision_agent_wallet

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("strict_trust_mode")]

NOTES = dogfood_tool.DOGFOOD_TOOL_ID
ECHO = "partner.echo"
PERMIT = "io.agentmiddleware/permit_id"


@pytest.fixture
async def gateway(clean_database, monkeypatch, tmp_path):
    settings = get_settings()
    monkeypatch.setattr(settings, "ENABLE_STANDARD_MCP_ENDPOINT", True)
    monkeypatch.setattr(settings, "ENABLE_DOGFOOD_TOOL", True)
    monkeypatch.setattr(dogfood_tool, "DOGFOOD_NOTES_PATH", tmp_path / "notes.jsonl")
    dogfood_tool.unregister_dogfood_tool()
    echo_calls = []
    _register_counting_tool(ECHO, echo_calls)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            agent = await provision_agent_wallet(client)
            monkeypatch.setenv("AGENT_API_KEY", agent["agent_headers"]["X-API-Key"])
            monkeypatch.delenv("AMW_PERMIT_ID", raising=False)
            yield client, agent, echo_calls
    finally:
        get_service_registry().unregister_local(ECHO)
        dogfood_tool.unregister_dogfood_tool()


async def _issue(client, agent, tool):
    permit = await create_tool_permit(
        client,
        wallet_id=agent["agent_wallet_id"],
        key_id=agent["key_id"],
        tool_name=tool,
        idem_key=uuid4().hex,
    )
    return permit["permit_id"]


@pytest.mark.parametrize(("tool", "field"), [(NOTES, "text"), (ECHO, "message")])
@pytest.mark.parametrize("explicit", [True, False])
async def test_example_replays_one_signed_receipt(
    gateway, monkeypatch, tool, field, explicit
):
    client, agent, echo_calls = gateway
    example = _load_retry_module()
    monkeypatch.setattr(
        get_settings(), "MCP_AUTO_MINT_SELF_ISSUED_PERMIT", not explicit
    )
    permit_id = await _issue(client, agent, tool) if explicit else None
    if explicit:
        monkeypatch.setenv("AMW_PERMIT_ID", permit_id)
    calls = []
    receipts = []

    async def capture(response):
        request = response.request
        if request.method != "POST":
            return
        body = json.loads(request.content)
        if body["method"] == "tools/call":
            calls.append((request.headers["Idempotency-Key"], body["params"]))
            await response.aread()
            result = response.json()["result"]
            receipt = result["receipt"]
            for alias in ("meta", "_meta"):
                wrapped = {alias: result["_meta"]}
                assert example.receipt_id(wrapped) == receipt["receipt_id"]
                assert example._outcome(wrapped) == receipt["outcome"]
            receipts.append(receipt)

    # Keep the official MCP client and the gateway, routing only HTTP in-process.
    example.TOOL = tool
    example.URL = str(client.base_url.join("/mcp"))
    example.httpx = SimpleNamespace(
        Timeout=httpx.Timeout,
        AsyncClient=partial(
            httpx.AsyncClient,
            transport=httpx.ASGITransport(app=app),
            event_hooks={"response": [capture]},
        ),
    )
    assert await example.main() == 0
    assert len(calls) == 2 and calls[0] == calls[1]
    key, params = calls[0]
    assert key and params["name"] == tool
    assert params["arguments"] == {field: "hello from an MCP client"}
    assert params.get("_meta", {}).get(PERMIT) == permit_id
    assert receipts[0] == receipts[1]
    receipt = receipts[0]
    assert receipt["signature"] and receipt["outcome"] == "success"
    if explicit:
        assert receipt["permit_id"] == permit_id
    assert len(await _ledger_debits(client, agent, tool)) == 1
    if tool == NOTES:
        assert len(dogfood_tool.DOGFOOD_NOTES_PATH.read_text().splitlines()) == 1
    else:
        assert echo_calls == [params["arguments"][field]]


@pytest.mark.parametrize("fault", ["denial", "permit", "receipt", "first", "retry"])
async def test_example_rejects_unsuccessful_or_mismatched_results(
    gateway, monkeypatch, fault
):
    client, agent, _ = gateway
    example = _load_retry_module()
    example.TOOL = NOTES
    requested = await _issue(client, agent, ECHO if fault == "denial" else NOTES)
    monkeypatch.setenv("AMW_PERMIT_ID", requested)
    actual = await _issue(client, agent, NOTES) if fault == "permit" else requested
    calls = []

    async def call_once(api_key, key, permit_id):
        assert permit_id == requested
        # For the mismatched receipt case, force a second real operation:
        # a fresh key and a distinct payload, so the gateway treats it as
        # the new operation it is rather than a cross-key duplicate.
        text = "retry"
        if fault == "receipt" and calls:
            key = uuid4().hex
            text = "retry-again"
        response = await client.post(
            "/mcp",
            headers={**MCP_HEADERS, "X-API-Key": api_key, "Idempotency-Key": key},
            json=_rpc(
                "tools/call",
                params={
                    "name": NOTES,
                    "arguments": {"text": text},
                    "_meta": {PERMIT: actual},
                },
            ),
        )
        body = response.json()
        if fault == "denial":
            # Present a real signed denial on the result path without isError.
            receipt = body["error"]["data"]["receipt"]
            assert receipt["outcome"] == "denied" and receipt["signature"]
            result = {"_meta": {example.RECEIPT_META_KEY: receipt}}
        else:
            result = body["result"]
            receipt = result["receipt"]
            assert receipt["signature"] and receipt["outcome"] == "success"
        calls.append(receipt["receipt_id"])
        if (fault == "first" and len(calls) == 1) or (
            fault == "retry" and len(calls) == 2
        ):
            result["isError"] = True
        return result

    monkeypatch.setattr(example, "call_once", call_once)
    assert await example.main() == 1
    assert len(calls) == (2 if fault in ("receipt", "retry") else 1)
    if fault == "receipt":
        assert calls[0] != calls[1]
    elif fault == "retry":
        assert calls[0] == calls[1]
