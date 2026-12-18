"""Demo refusals use existing sign-up authority without spending or minting."""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import select

from app.db.database import get_session_factory
from app.db.models import (
    APIKeyModel,
    ControlPlaneAuditEventModel,
    LedgerEntryModel,
    PermitModel,
    ReceiptModel,
    WalletModel,
)
from app.services.agent_money import AgentMoney
from app.services.ownership import CallerIdentity
from app.services.permits import PermitService, get_permit_service
from app.services.receipts import (
    ReceiptError,
    ReceiptService,
    ReceiptWriteContendedError,
    get_receipt_service,
)
from app.services.signing_keys import get_signing_key_service, sha256_hex
from tests.test_demo_auto_permit import (
    STANDARD_MCP_HEADERS,
    _call,
    _demo_key,
    _error,
    _standard_call,
    client as _client,
    demo_settings as _demo_settings,
    echo_tools as _echo_tools,
)
from tests.test_preperm_one_record_per_refusal import _count_preperm_reject_events
from tests.test_trust_helpers import BOOTSTRAP_HEADERS

client = _client
demo_settings = _demo_settings
echo_tools = _echo_tools
pytestmark = pytest.mark.anyio
SURFACES = ("rest", "jsonrpc", "standard")


@pytest.fixture(autouse=True)
def standard_endpoint(demo_settings, monkeypatch):
    monkeypatch.setattr(demo_settings, "ENABLE_STANDARD_MCP_ENDPOINT", True)


async def test_standard_intent_without_explicit_permit_precedes_demo_denial(
    client, clean_database, demo_settings, echo_tools
):
    demo = await _demo_key(client)
    assert demo["permit_id"]
    before = await _financial_snapshot()
    response = await client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": "demo-intent",
            "method": "tools/call",
            "params": {"name": "partner.other", "arguments": {"message": "hello"}},
        },
        headers={
            **STANDARD_MCP_HEADERS,
            "X-API-Key": demo["api_key"],
            "Idempotency-Key": "demo-intent",
            "X-AMW-Intent": "requires-explicit-permit",
        },
    )
    assert response.status_code == 200
    error = response.json()["error"]
    assert error["message"] == "intent_binding_mismatch"
    assert "receipt" not in error["data"]
    assert await _receipts() == []
    assert await _financial_snapshot() == before
    assert echo_tools == []


async def _invoke(
    client: AsyncClient,
    demo: dict,
    surface: str,
    *,
    tool: str = "partner.other",
    request_key: str = "demo-denial",
    permit_id: str | None = None,
) -> Response:
    if surface != "standard":
        return await _call(
            client,
            transport=surface,
            tool=tool,
            wallet_id=demo["wallet_id"],
            api_key=demo["api_key"],
            request_key=request_key,
            permit_id=permit_id,
        )
    if permit_id is None:
        return await _standard_call(
            client, tool=tool, api_key=demo["api_key"], request_key=request_key
        )
    return await client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": "demo-standard-call",
            "method": "tools/call",
            "params": {
                "name": tool,
                "arguments": {"message": "hello"},
                "_meta": {"io.agentmiddleware/permit_id": permit_id},
            },
        },
        headers={
            **STANDARD_MCP_HEADERS,
            "X-API-Key": demo["api_key"],
            "Idempotency-Key": request_key,
        },
    )


def _denial(response: Response, surface: str) -> dict:
    _error(response, surface, "demo_tool_not_allowed")
    body = response.json()
    if surface == "rest":
        assert body["detail"]["error"] == "demo_tool_not_allowed"
        return body["detail"]
    assert body["jsonrpc"] == "2.0"
    assert body["id"] == (
        "demo-standard-call" if surface == "standard" else "demo-call"
    )
    assert body["error"]["code"] == -32003
    assert body["error"]["message"] == "demo_tool_not_allowed"
    return body["error"]["data"]


async def _financial_snapshot() -> dict:
    """Include every wallet and ledger action, including PLATFORM_FEE."""
    async with get_session_factory()() as session:
        ledger = (await session.execute(select(LedgerEntryModel))).scalars().all()
        wallets = (await session.execute(select(WalletModel))).scalars().all()
        permits = (await session.execute(select(PermitModel))).scalars().all()
    return {
        "ledger": {
            row.entry_id: (row.wallet_id, row.action, row.amount, row.balance_after)
            for row in ledger
        },
        "balances": {row.wallet_id: row.balance for row in wallets},
        "permits": {
            row.permit_id: (row.spent_credits, row.status, row.tool_call_counts_json)
            for row in permits
        },
    }


async def _receipts() -> list[ReceiptModel]:
    async with get_session_factory()() as session:
        return list((await session.execute(select(ReceiptModel))).scalars())


async def _assert_verified(client: AsyncClient, demo: dict, receipt_id: str) -> None:
    response = await client.post(
        "/v1/receipts/verify",
        json={"receipt_id": receipt_id},
        headers={"X-API-Key": demo["api_key"]},
    )
    assert response.status_code == 200, response.text
    assert response.json()["valid"] is True
    assert response.json()["reason"] is None


@pytest.mark.parametrize("surface", SURFACES)
async def test_concurrent_demo_denials_keep_distinct_contiguous_receipts(
    client, clean_database, demo_settings, echo_tools, monkeypatch, surface
):
    demo = await _demo_key(client)
    before = await _financial_snapshot()
    original = ReceiptService.create_receipt
    barrier = asyncio.Barrier(3)
    initial_attempts = 0

    async def collide(self, **kwargs):
        nonlocal initial_attempts
        if initial_attempts < 3:
            initial_attempts += 1
            # Force concurrent requests to select the same head, then use the
            # real receipt writer and database uniqueness constraint.
            await asyncio.wait_for(barrier.wait(), timeout=10)
        return await original(self, **kwargs)

    monkeypatch.setattr(ReceiptService, "create_receipt", collide)
    responses = await asyncio.gather(
        *(
            _invoke(client, demo, surface, request_key=f"concurrent-denial-{index}")
            for index in range(3)
        )
    )
    receipt_ids = {
        _denial(response, surface)["receipt"]["receipt_id"] for response in responses
    }
    assert len(receipt_ids) == 3
    rows = sorted(await _receipts(), key=lambda row: row.sequence)
    assert {row.receipt_id for row in rows} == receipt_ids
    assert [row.sequence for row in rows] == [0, 1, 2]
    assert rows[0].prev_receipt_digest is None
    for previous, current in zip(rows, rows[1:], strict=False):
        signing_input = await get_receipt_service().signing_input(previous.receipt_id)
        assert signing_input is not None
        assert current.prev_receipt_digest == sha256_hex(signing_input)
    for row in rows:
        await _assert_verified(client, demo, row.receipt_id)
    async with get_session_factory()() as session:
        events = (
            (
                await session.execute(
                    select(ControlPlaneAuditEventModel).where(
                        ControlPlaneAuditEventModel.wallet_id == demo["wallet_id"],
                        ControlPlaneAuditEventModel.event == "mcp.invoke",
                        ControlPlaneAuditEventModel.error == "demo_tool_not_allowed",
                    )
                )
            )
            .scalars()
            .all()
        )
    assert {event.event_id for event in events} == {row.audit_event_id for row in rows}
    assert len(events) == 3
    assert await _count_preperm_reject_events(wallet_id=demo["wallet_id"]) == 0
    assert await _financial_snapshot() == before
    assert echo_tools == []


@pytest.mark.parametrize("surface", SURFACES)
async def test_demo_denial_is_signed_isolated_chained_and_zero_charge(
    client, clean_database, demo_settings, echo_tools, monkeypatch, surface
):
    demo = await _demo_key(client)
    other = await _demo_key(client)
    assert demo["permit_id"] and other["permit_id"]
    success = await _invoke(
        client,
        demo,
        surface,
        tool="partner.echo",
        request_key="demo-success-before-denial",
        permit_id=demo["permit_id"],
    )
    assert success.status_code == 200, success.text
    successful = success.json() if surface == "rest" else success.json()["result"]
    assert successful["isError"] is False
    success_receipt = successful["receipt"]
    assert success_receipt["permit_id"] == demo["permit_id"]
    before = await _financial_snapshot()
    calls_before = list(echo_tools)
    receipts_before = {row.receipt_id for row in await _receipts()}
    billing = AsyncMock(side_effect=AssertionError("denial must not call billing"))
    mint = AsyncMock(side_effect=AssertionError("denial must not mint a permit"))
    with monkeypatch.context() as guards:
        guards.setattr(AgentMoney, "charge", billing)
        guards.setattr(PermitService, "create_permit", mint)
        denied = [
            _denial(
                await _invoke(client, demo, surface, request_key="same-denied-request"),
                surface,
            )
            for _ in range(2)
        ]
    billing.assert_not_called()
    mint.assert_not_called()
    assert echo_tools == calls_before == ["partner.echo"]
    assert await _financial_snapshot() == before
    receipt_ids = [body["receipt"]["receipt_id"] for body in denied]
    assert len(set(receipt_ids)) == 2  # Each refused request has its own evidence.
    rows = {row.receipt_id: row for row in await _receipts()}
    assert set(rows) - receipts_before == set(receipt_ids)
    service = get_receipt_service()
    for sequence, receipt_id in enumerate(receipt_ids):
        row = rows[receipt_id]
        assert row.outcome == "denied"
        assert row.reason_code == "demo_tool_not_allowed"
        assert row.credits_authorized == row.credits_charged == Decimal("0")
        assert row.permit_id == demo["permit_id"]
        assert row.wallet_id == demo["wallet_id"]
        assert row.key_id == demo["key_id"]
        assert row.tool == "partner.other"
        assert row.ledger_entry_id is None
        assert row.idempotency_record_id is None
        assert row.dispatch_attempt_id is None
        assert row.sequence == sequence
        assert row.permit_digest == rows[success_receipt["receipt_id"]].permit_digest
        if sequence == 0:
            assert row.prev_receipt_digest is None
        else:
            previous_input = await service.signing_input(receipt_ids[sequence - 1])
            assert previous_input is not None
            assert row.prev_receipt_digest == sha256_hex(previous_input)
        await _assert_verified(client, demo, receipt_id)
        # Alter a copy of the exact signed payload, leaving stored evidence intact.
        signing_input = await service.signing_input(receipt_id)
        assert signing_input is not None
        tampered = json.loads(signing_input)
        tampered["credits_charged"] = "1"
        assert not await get_signing_key_service().verify_payload(
            tampered, signature=row.signature, key_id=row.signature_key_id
        )
        tampered = json.loads(signing_input)
        tampered["tool"] = "partner.echo"
        assert not await get_signing_key_service().verify_payload(
            tampered, signature=row.signature, key_id=row.signature_key_id
        )
    await _assert_verified(client, demo, success_receipt["receipt_id"])
    for owner, expected in ((demo, set(receipt_ids)), (other, set())):
        listing = await client.get(
            "/v1/receipts",
            params={"wallet_id": owner["wallet_id"]},
            headers={"X-API-Key": owner["api_key"]},
        )
        assert listing.status_code == 200, listing.text
        listed = {receipt["receipt_id"] for receipt in listing.json()["receipts"]}
        assert listed.intersection(receipt_ids) == expected
    forbidden = await client.get(
        "/v1/receipts",
        params={"wallet_id": demo["wallet_id"]},
        headers={"X-API-Key": other["api_key"]},
    )
    assert forbidden.status_code == 403
    chain = await client.post(
        "/v1/audit/verify-chain",
        json={"wallet_id": demo["wallet_id"]},
        headers={"X-API-Key": demo["api_key"]},
    )
    assert chain.status_code == 200, chain.text
    assert chain.json()["valid"] is True
    async with get_session_factory()() as session:
        events = list(
            (
                await session.execute(
                    select(ControlPlaneAuditEventModel)
                    .where(ControlPlaneAuditEventModel.wallet_id == demo["wallet_id"])
                    .order_by(ControlPlaneAuditEventModel.seq)
                )
            ).scalars()
        )
    assert [event.seq for event in events] == list(range(1, len(events) + 1))
    for previous, current in zip(events, events[1:], strict=False):
        assert current.previous_hash == previous.chain_hash
    event_ids = {event.event_id for event in events}
    assert {rows[receipt_id].audit_event_id for receipt_id in receipt_ids} <= event_ids
    assert rows[success_receipt["receipt_id"]].audit_event_id in event_ids


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize("allowlist", ["", "partner.other"])
async def test_demo_without_signup_permit_keeps_plain_refusal(
    client, clean_database, demo_settings, echo_tools, monkeypatch, surface, allowlist
):
    monkeypatch.setattr(demo_settings, "DEMO_ALLOWED_TOOLS", allowlist)
    demo = await _demo_key(client)
    assert demo["permit_id"] is None
    before = await _financial_snapshot()
    body = _denial(await _invoke(client, demo, surface, tool="partner.echo"), surface)
    assert "receipt" not in body
    assert await _receipts() == []
    assert await _financial_snapshot() == before
    assert echo_tools == []


@pytest.mark.parametrize("surface", SURFACES)
async def test_later_auto_permit_cannot_replace_missing_signup_authority(
    client, clean_database, demo_settings, echo_tools, monkeypatch, surface
):
    monkeypatch.setattr(demo_settings, "DEMO_ALLOWED_TOOLS", "")
    demo = await _demo_key(client)
    assert demo["permit_id"] is None
    monkeypatch.setattr(demo_settings, "DEMO_ALLOWED_TOOLS", "partner.echo")
    success = await _invoke(
        client,
        demo,
        surface,
        tool="partner.echo",
        request_key="later-auto-permit",
    )
    assert success.status_code == 200, success.text
    result = success.json() if surface == "rest" else success.json()["result"]
    assert result["isError"] is False
    async with get_session_factory()() as session:
        key = await session.get(APIKeyModel, demo["key_id"])
        permit = await session.get(PermitModel, result["receipt"]["permit_id"])
        assert key is not None and key.first_used_at is not None
        assert permit is not None
        assert permit.issued_at > key.first_used_at
    before = await _financial_snapshot()
    receipt_ids = {row.receipt_id for row in await _receipts()}
    billing = AsyncMock(side_effect=AssertionError("denial must not call billing"))
    mint = AsyncMock(side_effect=AssertionError("denial must not mint a permit"))
    monkeypatch.setattr(AgentMoney, "charge", billing)
    monkeypatch.setattr(PermitService, "create_permit", mint)
    body = _denial(await _invoke(client, demo, surface), surface)
    assert "receipt" not in body
    assert {row.receipt_id for row in await _receipts()} == receipt_ids
    assert await _financial_snapshot() == before
    assert echo_tools == ["partner.echo"]
    billing.assert_not_called()
    mint.assert_not_called()


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize("supplied_permit", ["own", "foreign", "absent"])
async def test_pipeline_denial_uses_callers_signup_permit(
    client,
    clean_database,
    demo_settings,
    echo_tools,
    monkeypatch,
    surface,
    supplied_permit,
):
    # Permit the key to name the tool, then narrow the tenant's tools so the
    # in-pipeline demo boundary, rather than the key allowlist, refuses it.
    monkeypatch.setattr(
        demo_settings, "DEMO_ALLOWED_TOOLS", "partner.echo,partner.other"
    )
    demo = await _demo_key(client)
    other = await _demo_key(client)
    monkeypatch.setattr(demo_settings, "DEMO_ALLOWED_TOOLS", "partner.echo")
    before = await _financial_snapshot()
    permit_id = {
        "own": demo["permit_id"],
        "foreign": other["permit_id"],
        "absent": None,
    }[supplied_permit]
    request_key = "demo-denial-private-retry-key"
    body = _denial(
        await _invoke(
            client, demo, surface, permit_id=permit_id, request_key=request_key
        ),
        surface,
    )
    assert body["receipt"]["permit_id"] == demo["permit_id"]
    assert body["receipt"]["wallet_id"] == demo["wallet_id"]
    async with get_session_factory()() as session:
        receipt = await session.get(ReceiptModel, body["receipt"]["receipt_id"])
        assert receipt is not None
        event = await session.get(ControlPlaneAuditEventModel, receipt.audit_event_id)
    assert event is not None and event.event == "mcp.invoke"
    assert event.error == "demo_tool_not_allowed"
    metadata = json.loads(event.metadata_json)
    assert metadata["request_hash"] == receipt.request_hash
    assert request_key not in event.metadata_json
    assert "transport_idempotency_key" not in metadata
    assert await _financial_snapshot() == before
    assert echo_tools == []


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize(
    "invalidity",
    ["revoked", "signature", "truncated", "empty", "null", "object", "scalar", "deep"],
)
async def test_ineligible_signup_authority_does_not_produce_receipt(
    client, clean_database, demo_settings, echo_tools, surface, invalidity
):
    demo = await _demo_key(client)
    if invalidity == "revoked":
        revoked = await client.post(
            f"/v1/permits/{demo['permit_id']}/revoke",
            headers={"X-API-Key": demo["api_key"]},
        )
        assert revoked.status_code == 200, revoked.text
        assert revoked.json()["status"] == "revoked"
    else:
        async with get_session_factory()() as session:
            permit = await session.get(PermitModel, demo["permit_id"])
            assert permit is not None
            # Corrupt the product-issued permit after signing. The allowlist
            # column is non-nullable, but can contain empty text or JSON null.
            if invalidity == "signature":
                permit.signature = permit.signature[::-1]
            else:
                permit.allowed_tools_json = {
                    "truncated": permit.allowed_tools_json[:-1],
                    "empty": "",
                    "null": "null",
                    "object": "{}",
                    "scalar": json.dumps("partner.echo"),
                    "deep": "[" * 4000 + "]" * 4000,
                }[invalidity]
            await session.commit()
    before = await _financial_snapshot()
    body = _denial(await _invoke(client, demo, surface), surface)
    assert "receipt" not in body
    assert await _receipts() == []
    assert await _financial_snapshot() == before
    assert echo_tools == []


@pytest.mark.parametrize("surface", SURFACES)
async def test_other_key_on_demo_wallet_cannot_use_signup_permit(
    client, clean_database, demo_settings, echo_tools, surface
):
    demo = await _demo_key(client)
    second_key = await client.post(
        "/v1/api-keys",
        json={"wallet_id": demo["wallet_id"], "key_name": "demo-other-key"},
        headers=BOOTSTRAP_HEADERS,
    )
    assert second_key.status_code == 201, second_key.text
    other = {**demo, "api_key": second_key.json()["api_key"]}
    before = await _financial_snapshot()
    body = _denial(await _invoke(client, other, surface), surface)
    assert "receipt" not in body
    assert await _receipts() == []
    assert await _financial_snapshot() == before
    assert echo_tools == []


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize("lifecycle", ["expired", "exhausted"])
async def test_expired_or_exhausted_signup_can_still_evidence_denial(
    client, clean_database, demo_settings, echo_tools, monkeypatch, surface, lifecycle
):
    from app.services import permits

    demo = await _demo_key(client)
    permit = await get_permit_service().get_permit(demo["permit_id"])
    assert permit is not None
    if lifecycle == "expired":
        # Advance the validator's clock, preserving the signed expiry field.
        monkeypatch.setattr(
            permits, "utc_now", lambda: permit.expires_at + timedelta(seconds=1)
        )
    else:
        await get_permit_service().reserve_budget(
            permit.permit_id,
            permit.max_credits,
            caller=CallerIdentity.for_wallet(demo["wallet_id"], demo["key_id"]),
        )
    execution = await get_permit_service().validate_for_action(
        permit_id=permit.permit_id,
        wallet_id=demo["wallet_id"],
        tool_name="partner.echo",
        estimated_credits=Decimal("2"),
        key_id=demo["key_id"],
    )
    assert execution.allowed is False
    assert execution.reason == (
        "permit_expired" if lifecycle == "expired" else "permit_budget_exceeded"
    )
    before = await _financial_snapshot()
    body = _denial(await _invoke(client, demo, surface), surface)
    assert body["receipt"]["permit_id"] == demo["permit_id"]
    await _assert_verified(client, demo, body["receipt"]["receipt_id"])
    assert await _financial_snapshot() == before
    assert echo_tools == []


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize("failure", ["signing", "storage", "sequence"])
async def test_receipt_failure_never_executes_bills_or_mints(
    client, clean_database, demo_settings, echo_tools, monkeypatch, surface, failure
):
    demo = await _demo_key(client)
    before = await _financial_snapshot()
    if failure in {"storage", "sequence"}:
        fault = AsyncMock(
            side_effect=(
                ReceiptWriteContendedError("receipt_write_contended")
                if failure == "storage"
                else ReceiptError("receipt_sequence_conflict")
            )
        )
        monkeypatch.setattr(ReceiptService, "create_receipt", fault)
    else:
        signing = get_signing_key_service()
        original = signing.sign_payload

        async def fail_receipt_signing(payload, **kwargs):
            if "receipt_id" in payload:
                raise RuntimeError("injected receipt signing failure")
            return await original(payload, **kwargs)

        fault = AsyncMock(side_effect=fail_receipt_signing)
        monkeypatch.setattr(type(signing), "sign_payload", fault)
    billing = AsyncMock(side_effect=AssertionError("denial must not call billing"))
    mint = AsyncMock(side_effect=AssertionError("denial must not mint a permit"))
    monkeypatch.setattr(AgentMoney, "charge", billing)
    monkeypatch.setattr(PermitService, "create_permit", mint)
    response = await _invoke(client, demo, surface)
    if failure in {"storage", "sequence"}:
        if surface == "rest":
            assert response.status_code == 409, response.text
            assert response.json()["detail"]["error"] == "receipt_write_contended"
        else:
            assert response.status_code == 200, response.text
            assert response.json()["error"]["code"] == -32005
            assert response.json()["error"]["message"] == "receipt_write_contended"
    elif surface == "rest":
        assert response.status_code == 200, response.text
        assert response.json()["isError"] is True
        assert response.json()["structuredContent"]["error"] == "internal_error"
    else:
        assert response.status_code == 200, response.text
        assert response.json()["error"]["code"] == -32603
        assert response.json()["error"]["message"] == "internal_error"
    assert fault.await_count >= 1
    if failure == "sequence":
        from app.core.resilience import WRITE_CONFLICT_MAX_ATTEMPTS

        assert fault.await_count == WRITE_CONFLICT_MAX_ATTEMPTS
    assert "injected receipt signing failure" not in response.text
    billing.assert_not_called()
    mint.assert_not_called()
    assert await _receipts() == []
    assert await _financial_snapshot() == before
    assert echo_tools == []


@pytest.mark.parametrize("surface", SURFACES)
async def test_demo_denial_cannot_append_to_tampered_receipt_chain(
    client, clean_database, demo_settings, echo_tools, monkeypatch, surface
):
    demo = await _demo_key(client)
    first = _denial(await _invoke(client, demo, surface), surface)
    receipt_id = first["receipt"]["receipt_id"]
    await _assert_verified(client, demo, receipt_id)
    async with get_session_factory()() as session:
        receipt = await session.get(ReceiptModel, receipt_id)
        assert receipt is not None and receipt.sequence == 0
        receipt.signature = receipt.signature[::-1]
        await session.commit()
    assert (await get_receipt_service().verify_receipt(receipt_id))[0] is False
    before = await _financial_snapshot()
    billing = AsyncMock(side_effect=AssertionError("denial must not call billing"))
    mint = AsyncMock(side_effect=AssertionError("denial must not mint a permit"))
    monkeypatch.setattr(AgentMoney, "charge", billing)
    monkeypatch.setattr(PermitService, "create_permit", mint)
    before_events = await _count_preperm_reject_events(wallet_id=demo["wallet_id"])
    for _ in range(2):
        response = await _invoke(client, demo, surface, request_key="after-tampering")
        assert "receipt" not in _denial(response, surface)
    assert await _count_preperm_reject_events(wallet_id=demo["wallet_id"]) == (
        before_events + (0 if surface == "standard" else 2)
    )
    assert {row.receipt_id for row in await _receipts()} == {receipt_id}
    assert await _financial_snapshot() == before
    assert echo_tools == []
    billing.assert_not_called()
    mint.assert_not_called()
