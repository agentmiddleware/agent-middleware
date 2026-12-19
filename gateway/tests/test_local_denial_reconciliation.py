"""Replay only a verified, uncharged local denial after interrupted completion."""

from __future__ import annotations

import json
from decimal import Decimal
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import get_settings
from app.db.database import get_session_factory
from app.db.models import (
    ControlPlaneAuditEventModel,
    IdempotencyRecordModel,
    ReceiptModel,
    WalletModel,
)
from app.main import app
from app.services.idempotency import IdempotencyService, get_idempotency_service
from app.services.receipts import get_receipt_service
from tests.test_mcp_idempotency_key_validation import CountedTool
from tests.test_mcp_trust import _age_idempotency_record
from tests.test_revoked_permit_denial_receipt import _ledger_row_counts, _mcp_call
from tests.test_trust_helpers import (
    BOOTSTRAP_HEADERS,
    create_tool_permit,
    provision_agent_wallet,
)

pytestmark = pytest.mark.anyio


@pytest.fixture
async def client():
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as http:
        yield http


@pytest.fixture
async def interrupted(client, clean_database, monkeypatch, request):
    """Fail only the last write. Capture the envelope built by the real call."""
    reason = getattr(request, "param", "permit_revoked")
    caller = await provision_agent_wallet(client)
    wallet = caller["agent_wallet_id"]
    headers = caller["agent_headers"]
    tool = CountedTool("denial-recovery")
    try:
        key = uuid4().hex
        permit = await create_tool_permit(
            client,
            wallet_id=wallet,
            key_id=caller["key_id"] if reason == "permit_revoked" else None,
            tool_name=tool.name,
        )
        if reason == "permit_revoked":
            response = await client.post(
                f"/v1/permits/{permit['permit_id']}/revoke", headers=headers
            )
            assert response.status_code == 200
        else:
            async with get_session_factory()() as session:
                owner = await session.get(WalletModel, wallet)
                owner.balance = Decimal("0")
                await session.commit()

        body = _mcp_call(wallet, permit["permit_id"], tool.name, key)
        body["params"]["arguments"] = {"text": key}
        before = await _ledger_row_counts()
        original = {}
        idem = get_idempotency_service()
        complete = idem.complete

        async def crash(**kwargs):
            if kwargs["idempotency_key"] == key:
                original.update(kwargs)
                raise RuntimeError("interrupted after receipt commit")
            return await complete(**kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(idem, "complete", crash)
            result = await client.post("/mcp/messages", json=body, headers=headers)
        assert result.json()["error"]["message"] == "internal_error"
        assert original["response_json"]["error"] == reason
        row = await idem.get_governed_mcp_record(wallet_id=wallet, idempotency_key=key)
        assert row.record_id == original["expected_record_id"]
        assert row.response_json is row.ledger_entry_id is None
        assert await idem.reconcile_stuck_records(idle_seconds=300) == (0, 0)
        await _age_idempotency_record(wallet, key)
        yield body, headers, original
        assert tool.effects == []
        assert before == await _ledger_row_counts()
    finally:
        tool.close()


@pytest.mark.parametrize(
    "interrupted", ["permit_revoked", "insufficient_funds"], indirect=True
)
async def test_recover_signed_denial_once(interrupted, client, monkeypatch):
    body, headers, original = interrupted
    idem = IdempotencyService()
    assert await idem.reconcile_stuck_records(idle_seconds=300) == (1, 0)
    assert await idem.reconcile_stuck_records(idle_seconds=300) == (0, 0)
    key = original["idempotency_key"]
    wallet = original["wallet_id"]
    row = await idem.get_governed_mcp_record(wallet_id=wallet, idempotency_key=key)
    assert row.record_id == original["expected_record_id"]
    assert row.response_reference == original["response_reference"]
    assert row.status_code == original["status_code"]
    expected = original["response_json"]
    assert json.loads(row.response_json)["error"] == expected["error"]
    valid, _, _ = await get_receipt_service().verify_receipt(row.response_reference)
    assert valid
    for release in (False, True):
        monkeypatch.setattr(get_settings(), "MCP_RELEASE_EFFECT_FREE_DENIALS", release)
        replay = await client.post("/mcp/messages", json=body, headers=headers)
        error = replay.json()["error"]
        assert error["message"] == expected["error"]
        assert error["code"] == (-32004 if row.status_code == 402 else -32003)
        assert error["data"]["receipt"] == expected["receipt"]

    # Even an unbound permit must not give another key the recovered evidence.
    other = await client.post(
        "/v1/api-keys", json={"wallet_id": wallet}, headers=BOOTSTRAP_HEADERS
    )
    assert other.status_code == 201
    denied = await client.post(
        "/mcp/messages", json=body, headers={"X-API-Key": other.json()["api_key"]}
    )
    assert denied.json()["error"]["message"] == "permit_key_mismatch"
    assert row.response_reference not in denied.text
    body["params"]["arguments"]["text"] = uuid4().hex
    conflict = await client.post("/mcp/messages", json=body, headers=headers)
    assert conflict.json()["error"]["message"] == "idempotency_key_reused"


@pytest.mark.parametrize(
    "damage", ["signature", "audit", "caller", "tool", "request", "owner_key"]
)
async def test_ambiguous_denial_remains_reserved(interrupted, client, damage):
    body, headers, original = interrupted
    async with get_session_factory()() as session:
        receipt = await session.get(ReceiptModel, original["response_reference"])
        audit = await session.get(ControlPlaneAuditEventModel, receipt.audit_event_id)
        if damage == "signature":
            receipt.signature = receipt.signature[:-1]
        elif damage == "audit":
            audit.signature = audit.signature[:-1]
        elif damage == "caller":
            audit.key_id = None
        elif damage == "tool":
            audit.tool = None
        else:
            owner = await session.get(
                IdempotencyRecordModel, receipt.idempotency_record_id
            )
            if damage == "request":
                owner.request_hash = receipt.response_hash
            else:
                owner.idempotency_key = uuid4().hex
                body["params"]["mcpContext"]["idempotency_key"] = owner.idempotency_key
        await session.commit()

    idem = IdempotencyService()
    assert await idem.reconcile_stuck_records(idle_seconds=300) == (0, 1)
    replay = await client.post("/mcp/messages", json=body, headers=headers)
    assert replay.json()["error"]["message"] == (
        "idempotency_key_reused" if damage == "request" else "idempotency_in_progress"
    )
    assert original["response_reference"] not in replay.text
