"""Governed invoke of the opt-in in-process partner.echo tool.

ENABLE_PARTNER_ECHO_TOOL registers partner.echo so a permitted call can
run when the governed-upstream slot already serves another catalog. The
registration tests stop at discovery and demo-key issuance. These cases
prove the money path: a permit is required, a successful call echoes and
debits once, a replay does not debit again, and an oversized message is
refused before any debit.
"""

from __future__ import annotations

import json
import os
from decimal import Decimal
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.core.config import get_settings
from app.db.database import get_session_factory
from app.db.models import (
    IdempotencyRecordModel,
    LedgerEntryModel,
    PermitModel,
    ReceiptModel,
)
from app.main import app
from app.services.partner_echo_tool import (
    PARTNER_ECHO_CREDITS_PER_UNIT,
    PARTNER_ECHO_MAX_MESSAGE_CHARS,
    PARTNER_ECHO_TOOL_ID,
    sync_partner_echo_tool_registration,
)
from tests.test_trust_helpers import create_tool_permit, provision_agent_wallet


@pytest.fixture
async def client():
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as value:
        yield value


@pytest.fixture
def partner_echo_on(monkeypatch):
    """Register the real opt-in partner.echo tool for one test."""
    saved = os.environ.get("ENABLE_PARTNER_ECHO_TOOL")
    monkeypatch.setenv("ENABLE_PARTNER_ECHO_TOOL", "true")
    get_settings.cache_clear()
    assert get_settings().ENABLE_PARTNER_ECHO_TOOL is True
    sync_partner_echo_tool_registration()
    try:
        yield
    finally:
        if saved is None:
            monkeypatch.delenv("ENABLE_PARTNER_ECHO_TOOL", raising=False)
        else:
            monkeypatch.setenv("ENABLE_PARTNER_ECHO_TOOL", saved)
        get_settings.cache_clear()
        sync_partner_echo_tool_registration()


@pytest.fixture
def partner_echo_off(monkeypatch):
    saved = os.environ.get("ENABLE_PARTNER_ECHO_TOOL")
    monkeypatch.setenv("ENABLE_PARTNER_ECHO_TOOL", "false")
    get_settings.cache_clear()
    assert get_settings().ENABLE_PARTNER_ECHO_TOOL is False
    sync_partner_echo_tool_registration()
    try:
        yield
    finally:
        if saved is None:
            monkeypatch.delenv("ENABLE_PARTNER_ECHO_TOOL", raising=False)
        else:
            monkeypatch.setenv("ENABLE_PARTNER_ECHO_TOOL", saved)
        get_settings.cache_clear()
        sync_partner_echo_tool_registration()


async def _money_state(client: AsyncClient, provisioned: dict) -> dict[str, Any]:
    wallet_id = provisioned["agent_wallet_id"]
    ledger = await client.get(
        f"/v1/billing/ledger/{wallet_id}",
        headers=provisioned["agent_headers"],
    )
    assert ledger.status_code == 200, ledger.text
    wallet = await client.get(
        f"/v1/billing/wallets/{wallet_id}",
        headers=provisioned["agent_headers"],
    )
    assert wallet.status_code == 200, wallet.text
    async with get_session_factory()() as session:
        receipts = (
            await session.execute(select(func.count()).select_from(ReceiptModel))
        ).scalar_one()
        records = (
            await session.execute(
                select(func.count()).select_from(IdempotencyRecordModel)
            )
        ).scalar_one()
        debits = (
            await session.execute(
                select(func.count())
                .select_from(LedgerEntryModel)
                .where(
                    LedgerEntryModel.wallet_id == wallet_id,
                    LedgerEntryModel.action == "debit",
                )
            )
        ).scalar_one()
        spent = (
            await session.execute(
                select(func.coalesce(func.sum(PermitModel.spent_credits), 0)).where(
                    PermitModel.subject_wallet_id == wallet_id
                )
            )
        ).scalar_one()
    return {
        "ledger_entries": len(ledger.json()["entries"]),
        "receipts": int(receipts),
        "idempotency_records": int(records),
        "debits": int(debits),
        "permit_spent": Decimal(spent or 0),
        "balance": Decimal(str(wallet.json()["balance"])),
    }


def _call_body(
    provisioned: dict, permit_id: str | None, message: str, key: str
) -> dict:
    context = {
        "wallet_id": provisioned["agent_wallet_id"],
        "idempotency_key": key,
    }
    if permit_id is not None:
        context["permit_id"] = permit_id
    return {
        "jsonrpc": "2.0",
        "id": "partner-echo-governed",
        "method": "tools/call",
        "params": {
            "name": PARTNER_ECHO_TOOL_ID,
            "arguments": {"message": message},
            "mcpContext": context,
        },
    }


@pytest.mark.anyio
async def test_opt_in_partner_echo_requires_a_permit_before_any_debit(
    client, clean_database, partner_echo_on
):
    provisioned = await provision_agent_wallet(client)
    before = await _money_state(client, provisioned)
    response = await client.post(
        "/mcp/messages",
        json=_call_body(provisioned, None, "hello", "partner-echo-no-permit"),
        headers=provisioned["agent_headers"],
    )
    assert response.status_code == 200, response.text
    envelope = response.json()["error"]["data"]
    assert envelope["code"] == "permit_required"
    assert await _money_state(client, provisioned) == before


@pytest.mark.anyio
async def test_opt_in_partner_echo_invoke_echoes_and_replay_does_not_debit_again(
    client, clean_database, partner_echo_on
):
    provisioned = await provision_agent_wallet(client)
    permit = await create_tool_permit(
        client,
        wallet_id=provisioned["agent_wallet_id"],
        key_id=provisioned["key_id"],
        tool_name=PARTNER_ECHO_TOOL_ID,
        idem_key="partner-echo-permit-1",
    )
    before = await _money_state(client, provisioned)
    body = _call_body(
        provisioned, permit["permit_id"], "hello", "partner-echo-invoke-1"
    )
    first = await client.post(
        "/mcp/messages", json=body, headers=provisioned["agent_headers"]
    )
    assert first.status_code == 200, first.text
    payload = first.json()
    assert "error" not in payload, first.text
    result = payload["result"]
    assert result["isError"] is False
    echoed = json.loads(result["content"][0]["text"])
    assert echoed == {
        "echo": "hello",
        "invocation_id": None,
        "idempotency_key": None,
    }
    receipt = result["receipt"]
    assert receipt["outcome"] == "success"
    assert receipt["permit_id"] == permit["permit_id"]
    assert receipt["tool"] == PARTNER_ECHO_TOOL_ID
    assert Decimal(receipt["credits_charged"]) == Decimal(
        str(PARTNER_ECHO_CREDITS_PER_UNIT)
    )
    after = await _money_state(client, provisioned)
    assert after["debits"] == before["debits"] + 1
    assert after["permit_spent"] == before["permit_spent"] + Decimal(
        str(PARTNER_ECHO_CREDITS_PER_UNIT)
    )
    assert after["balance"] == before["balance"] - Decimal(
        str(PARTNER_ECHO_CREDITS_PER_UNIT)
    )

    replay = await client.post(
        "/mcp/messages", json=body, headers=provisioned["agent_headers"]
    )
    assert replay.status_code == 200, replay.text
    replay_result = replay.json()["result"]
    assert replay_result["receipt"]["receipt_id"] == receipt["receipt_id"]
    assert await _money_state(client, provisioned) == after


@pytest.mark.anyio
async def test_opt_in_partner_echo_oversized_message_is_refused_before_any_debit(
    client, clean_database, partner_echo_on
):
    provisioned = await provision_agent_wallet(client)
    permit = await create_tool_permit(
        client,
        wallet_id=provisioned["agent_wallet_id"],
        key_id=provisioned["key_id"],
        tool_name=PARTNER_ECHO_TOOL_ID,
        idem_key="partner-echo-permit-2",
    )
    oversized = "x" * (PARTNER_ECHO_MAX_MESSAGE_CHARS + 1)
    before = await _money_state(client, provisioned)
    response = await client.post(
        "/mcp/messages",
        json=_call_body(
            provisioned, permit["permit_id"], oversized, "partner-echo-oversize-1"
        ),
        headers=provisioned["agent_headers"],
    )
    assert response.status_code == 200, response.text
    error = response.json()["error"]
    assert error["code"] == -32602
    assert error["data"]["error"] == "invalid_arguments"
    assert error["data"]["violations"] == [
        {"path": "arguments.message", "keyword": "maxLength"}
    ]
    assert "receipt" not in error["data"]
    assert oversized not in response.text
    assert await _money_state(client, provisioned) == before


@pytest.mark.anyio
async def test_partner_echo_invoke_is_not_found_when_the_flag_is_off(
    client, clean_database, partner_echo_off
):
    provisioned = await provision_agent_wallet(client)
    permit = await create_tool_permit(
        client,
        wallet_id=provisioned["agent_wallet_id"],
        key_id=provisioned["key_id"],
        tool_name=PARTNER_ECHO_TOOL_ID,
        idem_key="partner-echo-permit-off",
    )
    before = await _money_state(client, provisioned)
    response = await client.post(
        "/mcp/messages",
        json=_call_body(
            provisioned, permit["permit_id"], "hello", "partner-echo-flag-off"
        ),
        headers=provisioned["agent_headers"],
    )
    assert response.status_code == 200, response.text
    error = response.json()["error"]
    assert error["code"] == -32001
    assert "Tool not found" in error["message"]
    assert await _money_state(client, provisioned) == before
