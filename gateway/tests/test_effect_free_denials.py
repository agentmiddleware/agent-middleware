"""Key release must preserve signed history and protect accepted calls."""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlmodel import col

from app.core.config import get_settings
from app.core.time import utc_now
from app.db.database import get_session_factory
from app.db.models import (
    IdempotencyRecordModel,
    LedgerEntryModel,
    PermitModel,
    ReceiptModel,
    WalletModel,
)
from app.main import app
from app.services.idempotency import (
    DENIAL_HISTORY_ENDPOINT,
    GOVERNED_MCP_IDEMPOTENCY_ENDPOINT,
    get_idempotency_service,
)
from app.services.jev_guard_metadata import jev_audit_id
from app.services.mcp_dispatch_reconciliation import (
    get_mcp_dispatch_reconciliation_service,
)
from app.services.receipts import get_receipt_service
from app.services.service_registry import get_service_registry
from tests.test_human_approval_gate import (  # noqa: F401
    FakeSentinel,
    _sentinel_env,
    fresh_service,
)
from tests.test_mcp_idempotency_key_validation import (  # noqa: F401
    MCP_HEADERS,
    CountedTool,
    standard_mcp_enabled,
)
from tests.test_mcp_upstream_governed import (
    FakeUpstreamExecutor,
    _call_body,
    _register_upstream,
)
from tests.test_trust_helpers import (
    create_tool_permit,
    provision_agent_wallet,
    resign_permit_model,
)

pytestmark = pytest.mark.anyio


@pytest.fixture
async def client():
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as http_client:
        yield http_client


@pytest.fixture
def counted_tool():
    tool = CountedTool(uuid4().hex)
    try:
        yield tool
    finally:
        tool.close()


async def _permit(client, agent, tool_name, **kwargs):
    return await create_tool_permit(
        client,
        wallet_id=agent["agent_wallet_id"],
        key_id=agent["key_id"],
        tool_name=tool_name,
        idem_key=uuid4().hex,
        **kwargs,
    )


async def _invoke(client, agent, name, permit, key, transport="legacy", text="one"):
    headers = {**agent["agent_headers"], "Idempotency-Key": key}
    context = {"wallet_id": agent["agent_wallet_id"], "permit_id": permit["permit_id"]}
    params = {"name": name, "arguments": {"text": text}}
    if transport == "rest":
        response = await client.post(
            f"/mcp/tools/{name}/invoke",
            json={**params, "mcp_context": context},
            headers=headers,
        )
        return response.json().get("detail", response.json())
    if transport == "standard":
        params["_meta"] = {"io.agentmiddleware/permit_id": permit["permit_id"]}
        headers.update(MCP_HEADERS)
    else:
        params["mcpContext"] = context
    response = await client.post(
        "/mcp" if transport == "standard" else "/mcp/messages",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    envelope = response.json()
    return (
        envelope["result"]
        if "result" in envelope
        else envelope["error"].get("data", envelope["error"])
    )


async def _active(agent, key):
    return await get_idempotency_service().get_governed_mcp_record(
        wallet_id=agent["agent_wallet_id"], idempotency_key=key
    )


@pytest.mark.usefixtures("standard_mcp_enabled")
@pytest.mark.parametrize("transport", ["standard", "legacy", "rest"])
@pytest.mark.parametrize("historical", [False, True])
async def test_refusal_history_survives_replacement_permit(
    client,
    clean_database,
    counted_tool,
    monkeypatch,
    transport,
    historical,
):
    settings = get_settings()
    monkeypatch.setattr(settings, "MCP_RELEASE_EFFECT_FREE_DENIALS", not historical)
    agent = await provision_agent_wallet(client)
    wallet_id = agent["agent_wallet_id"]
    name, key = counted_tool.name, uuid4().hex
    expired = await _permit(client, agent, name)
    async with get_session_factory()() as session:
        old = await session.get(PermitModel, expired["permit_id"])
        old.expires_at = utc_now() - timedelta(minutes=1)
        await resign_permit_model(old)
        await session.commit()

    first = await _invoke(client, agent, name, expired, key, transport)
    receipt = first["receipt"]
    assert receipt["outcome"] == "denied"
    assert receipt["reason_code"] == "permit_expired"
    assert receipt["ledger_entry_id"] is None
    assert counted_tool.effects == []
    owner = await _active(agent, key)
    assert (owner is not None) == historical
    monkeypatch.setattr(settings, "MCP_RELEASE_EFFECT_FREE_DENIALS", True)
    replacement = await _permit(client, agent, name)
    good = await _invoke(client, agent, name, replacement, key, transport, text="two")
    assert good["receipt"]["outcome"] == "success"
    if owner is not None:
        # A stale cleanup or late completion must not touch the winner.
        idem = get_idempotency_service()
        assert not await idem.release_stored_denial(
            record=owner, key_id=agent["key_id"]
        )
        await idem.complete(
            expected_record_id=owner.record_id,
            wallet_id=wallet_id,
            endpoint=owner.endpoint,
            idempotency_key=key,
            response_reference=owner.response_reference,
            response_json=json.loads(owner.response_json),
            status_code=owner.status_code,
        )
    replay = await _invoke(client, agent, name, replacement, key, "legacy", text="two")
    assert replay["receipt"]["receipt_id"] == good["receipt"]["receipt_id"]
    assert counted_tool.effects == ["two"]
    valid, _, denied = await get_receipt_service().verify_receipt(receipt["receipt_id"])
    assert valid and denied.signature == receipt["signature"]
    async with get_session_factory()() as session:
        history = await session.get(
            IdempotencyRecordModel, denied.idempotency_record_id
        )
        assert (
            history.endpoint == DENIAL_HISTORY_ENDPOINT
            and history.idempotency_key != key
        )
        assert history.response_reference == denied.receipt_id
        debits = (
            await session.scalars(
                select(LedgerEntryModel).where(
                    col(LedgerEntryModel.wallet_id) == wallet_id,
                    col(LedgerEntryModel.action) == "debit",
                )
            )
        ).all()
    assert [entry.entry_id for entry in debits] == [good["receipt"]["ledger_entry_id"]]


async def test_budget_denials_rechecked_and_racing_retries_executed_once(
    client,
    clean_database,
    counted_tool,
    monkeypatch,
):
    monkeypatch.setattr(get_settings(), "MCP_RELEASE_EFFECT_FREE_DENIALS", True)
    name, key = counted_tool.name, uuid4().hex
    agent = await provision_agent_wallet(client)
    underfunded = await _permit(client, agent, name, max_credits=1)
    first = await _invoke(client, agent, name, underfunded, key)
    second = await _invoke(client, agent, name, underfunded, key)
    assert first["receipt"]["reason_code"] == "permit_budget_exceeded"
    assert first["receipt"]["receipt_id"] != second["receipt"]["receipt_id"]
    assert await _active(agent, key) is None
    valid = await _permit(client, agent, name)
    results = await asyncio.gather(
        *(_invoke(client, agent, name, valid, key) for _ in range(4))
    )
    successes = {r["receipt"]["receipt_id"] for r in results if r.get("receipt")}
    assert len(successes) == 1
    assert counted_tool.effects == ["one"]


async def test_only_original_credential_may_retire_historical_owner(
    client, clean_database, counted_tool, monkeypatch
):
    settings = get_settings()
    monkeypatch.setattr(settings, "MCP_RELEASE_EFFECT_FREE_DENIALS", False)
    agent = await provision_agent_wallet(client)
    other = await provision_agent_wallet(client)
    name, key = counted_tool.name, uuid4().hex
    refusal = await _permit(client, agent, name, max_credits=1)
    first = await _invoke(client, agent, name, refusal, key)
    owner = await _active(agent, key)
    assert owner.response_reference == first["receipt"]["receipt_id"]
    monkeypatch.setattr(settings, "MCP_RELEASE_EFFECT_FREE_DENIALS", True)
    assert not await get_idempotency_service().release_stored_denial(
        record=owner, key_id=other["key_id"]
    )
    assert (await _active(agent, key)).record_id == owner.record_id
    valid = await _permit(client, agent, name)
    results = await asyncio.gather(
        *(_invoke(client, agent, name, valid, key) for _ in range(4))
    )
    successes = {r["receipt"]["receipt_id"] for r in results if r.get("receipt")}
    assert successes == {(await _active(agent, key)).response_reference}
    assert counted_tool.effects == ["one"]


async def test_rechecking_rejected_approval_keeps_human_decision(
    client,
    clean_database,
    counted_tool,
    fresh_service,  # noqa: F811
    monkeypatch,
):
    settings = _sentinel_env(monkeypatch, simulated=False)
    monkeypatch.setattr(settings, "MCP_RELEASE_EFFECT_FREE_DENIALS", True)
    sentinel = FakeSentinel()
    monkeypatch.setattr(fresh_service, "_sentinel", lambda: sentinel)
    agent = await provision_agent_wallet(client)
    name, key = counted_tool.name, uuid4().hex
    permit = await _permit(client, agent, name, requires_human_approval=True)
    pending = await _invoke(client, agent, name, permit, key)
    sentinel.status = "rejected"
    first = await _invoke(client, agent, name, permit, key)
    second = await _invoke(client, agent, name, permit, key)
    assert first["receipt"]["receipt_id"] != second["receipt"]["receipt_id"]
    for result in (first, second):
        assert result["receipt"]["approval_id"] == pending["approval_id"]
        assert result["receipt"]["reason_code"] == "human_approval_rejected"
    assert len(sentinel.created) == 1
    assert await _active(agent, key) is None
    assert counted_tool.effects == []


async def test_historical_tampered_receipt_never_frees_owner(
    client,
    clean_database,
    counted_tool,
    monkeypatch,
):
    settings = get_settings()
    monkeypatch.setattr(settings, "MCP_RELEASE_EFFECT_FREE_DENIALS", False)
    agent = await provision_agent_wallet(client)
    name, key = counted_tool.name, uuid4().hex
    refusal = await _permit(client, agent, name, max_credits=1)
    first = await _invoke(client, agent, name, refusal, key)
    async with get_session_factory()() as session:
        receipt = await session.get(ReceiptModel, first["receipt"]["receipt_id"])
        receipt.tool += "-tampered"
        await session.commit()
    monkeypatch.setattr(settings, "MCP_RELEASE_EFFECT_FREE_DENIALS", True)
    replacement = await _permit(client, agent, name)
    result = await _invoke(client, agent, name, replacement, key)
    assert "idempotency_key_reused" in str(result)
    assert counted_tool.effects == []
    assert (await _active(agent, key)).response_reference == receipt.receipt_id


@pytest.mark.parametrize("approval", [True, False])
async def test_upstream_funding_refusal_retains_only_spent_authority(
    client,
    clean_database,
    monkeypatch,
    approval,
):
    monkeypatch.setattr(get_settings(), "MCP_RELEASE_EFFECT_FREE_DENIALS", True)
    monkeypatch.setattr(get_settings(), "SIMULATION_MODE_HUMAN_APPROVAL", True)
    agent = await provision_agent_wallet(client)
    wallet_id, name, key = agent["agent_wallet_id"], uuid4().hex, uuid4().hex
    executor = FakeUpstreamExecutor("success")
    _register_upstream(name, executor)
    try:
        permit = await _permit(client, agent, name, requires_human_approval=approval)
        body = _call_body(
            tool_name=name,
            wallet_id=wallet_id,
            permit_id=permit["permit_id"],
            idempotency_key=key,
        )
        async with get_session_factory()() as session:
            wallet = await session.get(WalletModel, wallet_id)
            previous = wallet.status
            wallet.status = "frozen"
            await session.commit()
        first = await client.post(
            "/mcp/messages", json=body, headers=agent["agent_headers"]
        )
        receipt = first.json()["error"]["data"]["receipt"]
        assert receipt["reason_code"] == "wallet_frozen"
        assert (await _active(agent, key) is not None) == approval
        assert executor.dispatch_count == 0
        async with get_session_factory()() as session:
            wallet = await session.get(WalletModel, wallet_id)
            wallet.status = previous
            await session.commit()
        retry = await client.post(
            "/mcp/messages", json=body, headers=agent["agent_headers"]
        )
        if approval:
            assert (
                retry.json()["error"]["data"]["receipt"]["receipt_id"]
                == receipt["receipt_id"]
            )
            assert executor.dispatch_count == 0
        else:
            assert retry.json()["result"]["receipt"]["outcome"] == "success"
            await get_mcp_dispatch_reconciliation_service().reconcile_attempt(
                receipt["dispatch_attempt_id"]
            )
            replay = await client.post(
                "/mcp/messages", json=body, headers=agent["agent_headers"]
            )
            assert (
                replay.json()["result"]["receipt"] == retry.json()["result"]["receipt"]
            )
            assert executor.dispatch_count == 1
    finally:
        get_service_registry().unregister_local(name)


@pytest.mark.parametrize(
    "mode", ["delivery_uncertain", "returned_error", "pre_dispatch_failure"]
)
async def test_debit_or_claim_cannot_be_released(
    client, clean_database, monkeypatch, mode
):
    monkeypatch.setattr(get_settings(), "MCP_RELEASE_EFFECT_FREE_DENIALS", True)
    agent = await provision_agent_wallet(client)
    name, key = uuid4().hex, uuid4().hex
    executor = FakeUpstreamExecutor(mode)
    _register_upstream(name, executor)
    try:
        permit = await _permit(client, agent, name)
        body = _call_body(
            tool_name=name,
            wallet_id=agent["agent_wallet_id"],
            permit_id=permit["permit_id"],
            idempotency_key=key,
        )
        first = await client.post(
            "/mcp/messages", json=body, headers=agent["agent_headers"]
        )
        retry = await client.post(
            "/mcp/messages", json=body, headers=agent["agent_headers"]
        )
        receipt = first.json()["error"]["data"]["receipt"]
        assert (
            retry.json()["error"]["data"]["receipt"]["receipt_id"]
            == receipt["receipt_id"]
        )
        assert (await _active(agent, key)).ledger_entry_id is not None
        assert len(executor.calls) == 1
    finally:
        get_service_registry().unregister_local(name)


def test_changed_action_cannot_inherit_jev_allow(monkeypatch):
    monkeypatch.setattr(get_settings(), "MCP_RELEASE_EFFECT_FREE_DENIALS", True)
    inputs = (uuid4().hex, GOVERNED_MCP_IDEMPOTENCY_ENDPOINT, uuid4().hex)
    assert jev_audit_id(*inputs, request_hash="one") != jev_audit_id(
        *inputs, request_hash="two"
    )
