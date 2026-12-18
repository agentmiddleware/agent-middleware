"""One record per refusal: preperm_reject events XOR denial receipts.

Verifies the invariant that each refusal writes exactly one durable record:
- Unattributable refusals (failed/missing auth, malformed requests, origin
  failures) write exactly one mcp.preperm_reject event and NO denial receipt.
- A demo key with a verified sign-up permit gets a denial receipt and no
  mcp.preperm_reject event. A demo key without one gets only the audit event.
- The credential allowlist runs before permit inspection. A key_tool_not_allowed
  refusal gets one event even if the caller also supplied an action permit.

Each refusal is retried to prove the record is written per refusal, not once
per request.

Respects AUDIT_PREPERM_REJECTS (default on) and
AUDIT_PREPERM_REJECT_UNAUTHENTICATED (default off).
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.core.config import get_settings
from app.db.database import get_session_factory
from app.db.models import (
    APIKeyModel,
    ControlPlaneAuditEventModel,
    ReceiptModel,
)
from app.main import app
from app.schemas.billing import ServiceCategory
from app.services.api_key_service import get_api_key_service
from app.services.service_registry import get_service_registry
from tests.test_action_invocation import (
    action_runtime as _action_runtime,
    assert_action_accounting,
    invoke_action,
)
from tests.test_trust_helpers import create_tool_permit, provision_agent_wallet

action_runtime = _action_runtime


@pytest.fixture
async def client():
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture
def preperm_flags(monkeypatch: pytest.MonkeyPatch):
    """Default-on preperm rejects; auth-failure auditing off (product default)."""
    settings = get_settings()
    monkeypatch.setattr(settings, "AUDIT_PREPERM_REJECTS", True)
    monkeypatch.setattr(settings, "AUDIT_PREPERM_REJECT_UNAUTHENTICATED", False)
    return settings


def _tools_call(
    *,
    tool: str,
    wallet_id: str,
    request_id: str = "1",
    arguments: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "tools/call",
        "params": {
            "name": tool,
            "arguments": arguments if arguments is not None else {"message": "test"},
            "mcpContext": {"wallet_id": wallet_id},
        },
    }


def _register_tool(name: str) -> None:
    registry = get_service_registry()

    def _echo(message: str = "ok") -> dict[str, str]:
        return {"message": message}

    registry.register_local(
        service_id=name,
        name=name,
        description="preperm one-record test tool",
        category=ServiceCategory.AGENT_COMMS,
        func=_echo,
        credits_per_unit=1.0,
        unit_name="call",
    )


async def _count_preperm_reject_events(*, wallet_id: str | None = None) -> int:
    async with get_session_factory()() as session:
        query = (
            select(func.count())
            .select_from(ControlPlaneAuditEventModel)
            .where(ControlPlaneAuditEventModel.event == "mcp.preperm_reject")
        )
        if wallet_id is not None:
            query = query.where(ControlPlaneAuditEventModel.wallet_id == wallet_id)
        return int((await session.execute(query)).scalar_one())


async def _count_receipts(*, wallet_id: str | None = None) -> int:
    async with get_session_factory()() as session:
        query = select(func.count()).select_from(ReceiptModel)
        if wallet_id is not None:
            query = query.where(ReceiptModel.wallet_id == wallet_id)
        return int((await session.execute(query)).scalar_one())


async def _load_preperm_events(*, wallet_id: str | None = None) -> list[dict[str, Any]]:
    async with get_session_factory()() as session:
        query = select(ControlPlaneAuditEventModel).where(
            ControlPlaneAuditEventModel.event == "mcp.preperm_reject"
        )
        if wallet_id is not None:
            query = query.where(ControlPlaneAuditEventModel.wallet_id == wallet_id)
        rows = (await session.execute(query)).scalars().all()
        return [
            {
                "event_id": r.event_id,
                "wallet_id": r.wallet_id,
                "error": r.error,
                "metadata_json": r.metadata_json,
            }
            for r in rows
        ]


@pytest.mark.anyio
async def test_unattributable_shape_error_creates_one_event_per_refusal(
    client, clean_database, preperm_flags
):
    """Malformed request: one mcp.preperm_reject event per refusal, no receipt.

    Retries the same bad request twice to prove each refusal creates exactly
    one event, not shared across attempts.
    """
    provisioned = await provision_agent_wallet(client)
    headers = {
        **provisioned["agent_headers"],
        "Content-Type": "application/json",
    }

    before_events = await _count_preperm_reject_events()
    before_receipts = await _count_receipts()

    # First refusal
    resp1 = await client.post("/mcp/messages", content=b"{bad-json", headers=headers)
    assert resp1.status_code == 400, resp1.text
    assert resp1.json()["detail"] == "Invalid JSON"

    # Second refusal (same request)
    resp2 = await client.post("/mcp/messages", content=b"{bad-json", headers=headers)
    assert resp2.status_code == 400, resp2.text
    assert resp2.json()["detail"] == "Invalid JSON"

    # Exactly 2 new events (one per refusal), zero receipts
    events_after = await _count_preperm_reject_events()
    receipts_after = await _count_receipts()

    assert events_after == before_events + 2, (
        f"Expected 2 preperm_reject events (one per refusal), "
        f"got {events_after - before_events}"
    )
    assert receipts_after == before_receipts, (
        "Unattributable refusal should not create receipts"
    )

    # Verify both events are distinct
    events = await _load_preperm_events(wallet_id=provisioned["agent_wallet_id"])
    assert len(events) == 2, "Should have exactly 2 events for this wallet"
    # Different event IDs prove they're separate records
    assert events[0]["event_id"] != events[1]["event_id"]
    for event in events:
        meta = json.loads(event["metadata_json"] or "{}")
        assert meta["reject_stage"] == "request_shape"


@pytest.mark.anyio
async def test_unattributable_auth_failure_no_events_when_flag_off(
    client, clean_database, monkeypatch: pytest.MonkeyPatch
):
    """Auth failure with AUDIT_PREPERM_REJECT_UNAUTHENTICATED=False: no events.

    Default product behavior: unauthenticated refusals are not audited.
    """
    settings = get_settings()
    monkeypatch.setattr(settings, "AUDIT_PREPERM_REJECTS", True)
    monkeypatch.setattr(settings, "AUDIT_PREPERM_REJECT_UNAUTHENTICATED", False)

    before_events = await _count_preperm_reject_events()
    before_receipts = await _count_receipts()

    # First unauthenticated attempt
    resp1 = await client.post(
        "/mcp/messages",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        headers={"Content-Type": "application/json"},
    )
    assert resp1.status_code == 401

    # Second attempt
    resp2 = await client.post(
        "/mcp/messages",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        headers={"Content-Type": "application/json"},
    )
    assert resp2.status_code == 401

    # Zero new events (flag off), zero receipts
    events_after = await _count_preperm_reject_events()
    receipts_after = await _count_receipts()

    assert events_after == before_events, (
        "With AUDIT_PREPERM_REJECT_UNAUTHENTICATED=False, no events should be created"
    )
    assert receipts_after == before_receipts, (
        "Unattributable refusal should not create receipts"
    )


@pytest.mark.anyio
async def test_unattributable_auth_failure_one_event_per_refusal_when_flag_on(
    client, clean_database, monkeypatch: pytest.MonkeyPatch
):
    """Auth failure with AUDIT_PREPERM_REJECT_UNAUTHENTICATED=True: one event per refusal.

    When explicitly enabled, unauthenticated refusals are audited.
    """
    settings = get_settings()
    monkeypatch.setattr(settings, "AUDIT_PREPERM_REJECTS", True)
    monkeypatch.setattr(settings, "AUDIT_PREPERM_REJECT_UNAUTHENTICATED", True)

    before_events = await _count_preperm_reject_events()
    before_receipts = await _count_receipts()

    # First unauthenticated attempt
    resp1 = await client.post(
        "/mcp/messages",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        headers={"Content-Type": "application/json"},
    )
    assert resp1.status_code == 401

    # Second attempt
    resp2 = await client.post(
        "/mcp/messages",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        headers={"Content-Type": "application/json"},
    )
    assert resp2.status_code == 401

    # Exactly 2 events (one per refusal), zero receipts
    events_after = await _count_preperm_reject_events()
    receipts_after = await _count_receipts()

    assert events_after == before_events + 2, (
        f"Expected 2 preperm_reject events (one per refusal), "
        f"got {events_after - before_events}"
    )
    assert receipts_after == before_receipts, (
        "Unattributable refusal should not create receipts"
    )


@pytest.mark.anyio
async def test_attributable_key_tool_not_allowed_one_event_per_refusal(
    client, clean_database, preperm_flags
):
    """Attributable refusal (key_tool_not_allowed): one event per refusal, no receipt.

    Without a permit_id, attributable refusals create preperm_reject events, not
    receipts. Each retry creates a new event.
    """
    provisioned = await provision_agent_wallet(client)
    tool_name = "preperm.one.record.key.denied"
    _register_tool(tool_name)
    try:
        key = await get_api_key_service().create_key(
            wallet_id=provisioned["agent_wallet_id"],
            allowed_tools=["other.tool.only"],
        )
        headers = {"X-API-Key": key["api_key"]}

        before_events = await _count_preperm_reject_events(
            wallet_id=provisioned["agent_wallet_id"]
        )
        before_receipts = await _count_receipts(
            wallet_id=provisioned["agent_wallet_id"]
        )

        # First refusal
        resp1 = await client.post(
            "/mcp/messages",
            json=_tools_call(
                tool=tool_name,
                wallet_id=provisioned["agent_wallet_id"],
                request_id="req1",
            ),
            headers=headers,
        )
        assert resp1.status_code == 200, resp1.text
        assert resp1.json()["error"]["message"] == "key_tool_not_allowed"

        # Second refusal (same tool, different request_id)
        resp2 = await client.post(
            "/mcp/messages",
            json=_tools_call(
                tool=tool_name,
                wallet_id=provisioned["agent_wallet_id"],
                request_id="req2",
            ),
            headers=headers,
        )
        assert resp2.status_code == 200, resp2.text
        assert resp2.json()["error"]["message"] == "key_tool_not_allowed"

        # Exactly 2 events (one per refusal), zero receipts
        events_after = await _count_preperm_reject_events(
            wallet_id=provisioned["agent_wallet_id"]
        )
        receipts_after = await _count_receipts(wallet_id=provisioned["agent_wallet_id"])

        assert events_after == before_events + 2, (
            f"Expected 2 preperm_reject events (one per refusal), "
            f"got {events_after - before_events}"
        )
        assert receipts_after == before_receipts, (
            "Attributable refusal without permit should not create receipts"
        )

        # Verify both events are distinct
        events = await _load_preperm_events(wallet_id=provisioned["agent_wallet_id"])
        assert len(events) >= 2, "Should have at least 2 events for this wallet"
        # Last 2 events are from this test
        recent = events[-2:]
        assert recent[0]["event_id"] != recent[1]["event_id"]
        for event in recent:
            assert event["error"] == "key_tool_not_allowed"
            meta = json.loads(event["metadata_json"] or "{}")
            assert meta["reject_stage"] == "tool_allowlist"
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_key_tool_refusal_with_permit_has_audit_without_receipt(
    client, clean_database, preperm_flags
):
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    tool_name = "preperm.one.record.key.denied"
    _register_tool(tool_name)
    try:
        key = await get_api_key_service().create_key(
            wallet_id=wallet_id,
            allowed_tools=["other.tool.only"],
        )
        permit = await create_tool_permit(
            client,
            wallet_id=wallet_id,
            key_id=key["key_id"],
            tool_name=tool_name,
        )
        before_events = await _count_preperm_reject_events(wallet_id=wallet_id)
        before_receipts = await _count_receipts(wallet_id=wallet_id)
        payload = _tools_call(tool=tool_name, wallet_id=wallet_id)
        payload["params"]["mcpContext"]["permit_id"] = permit["permit_id"]

        response = await client.post(
            "/mcp/messages", json=payload, headers={"X-API-Key": key["api_key"]}
        )

        assert response.status_code == 200
        assert response.json()["error"]["message"] == "key_tool_not_allowed"
        assert "receipt" not in response.json()["error"].get("data", {})
        assert (
            await _count_preperm_reject_events(wallet_id=wallet_id) == before_events + 1
        )
        assert await _count_receipts(wallet_id=wallet_id) == before_receipts
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
@pytest.mark.parametrize("surface", ["legacy", "rest", "standard"])
async def test_key_allowlist_precedes_even_a_signed_action_permit(
    action_runtime, monkeypatch, surface
):
    """Tightening the key after issuance cannot turn one denial into two records."""
    _, wallets, permit_id, executor = action_runtime
    wallet_id = wallets["agent_wallet_id"]
    monkeypatch.setattr(get_settings(), "TRANSPARENCY_ENABLED", True)
    async with get_session_factory()() as session:
        key = await session.get(APIKeyModel, wallets["key_id"])
        key.allowed_tools_json = json.dumps(["other.tool.only"])
        await session.commit()

    response = await invoke_action(action_runtime, surface, "blocked-by-key")
    if surface == "rest":
        assert response.status_code == 403
        detail = response.json()["detail"]
        assert detail["error"] == "key_tool_not_allowed"
    else:
        assert response.status_code == 200
        error = response.json()["error"]
        assert error["message"] == "key_tool_not_allowed"
        detail = error.get("data") or {}
    assert "receipt" not in detail
    async with get_session_factory()() as session:
        events = await session.execute(
            select(ControlPlaneAuditEventModel).where(
                ControlPlaneAuditEventModel.wallet_id == wallet_id,
                ControlPlaneAuditEventModel.event.in_(
                    ["mcp.invoke", "mcp.refusal", "mcp.preperm_reject"]
                ),
            )
        )
        [event] = events.scalars().all()
        assert event.event == "mcp.preperm_reject"
        assert event.error == "key_tool_not_allowed"
        assert event.key_id == wallets["key_id"]
        receipts = await session.execute(
            select(ReceiptModel).where(ReceiptModel.permit_id == permit_id)
        )
        assert not receipts.scalars().all()
    assert executor.dispatch_count == 0
    await assert_action_accounting(action_runtime, expected=0)


@pytest.mark.anyio
async def test_attributable_demo_tool_not_allowed_gets_receipt_not_event(
    client, clean_database, preperm_flags, monkeypatch: pytest.MonkeyPatch
):
    """Attributable refusal (demo_tool_not_allowed) with a sign-up permit.

    Each refusal writes one denial receipt under the sign-up permit and no
    mcp.preperm_reject event.
    """
    # Set up demo environment
    settings = get_settings()
    monkeypatch.setattr(settings, "ENVIRONMENT", "local")
    monkeypatch.setattr(settings, "ENABLE_DEMO_TENANT", True)
    monkeypatch.setattr(settings, "DEMO_ALLOWED_TOOLS", "partner.echo")
    monkeypatch.setattr(settings, "DEMO_WALLET_CREDITS", Decimal("10"))
    monkeypatch.setattr(settings, "DEMO_ISSUE_PER_IP_PER_DAY", 10)

    demo_resp = await client.post("/v1/demo/keys", json={})
    assert demo_resp.status_code == 201, demo_resp.text
    demo_data = demo_resp.json()

    tool_name = "preperm.one.record.demo.denied"
    _register_tool(tool_name)
    try:
        headers = {"X-API-Key": demo_data["api_key"]}

        before_events = await _count_preperm_reject_events(
            wallet_id=demo_data["wallet_id"]
        )
        before_receipts = await _count_receipts(wallet_id=demo_data["wallet_id"])

        # First refusal
        resp1 = await client.post(
            "/mcp/messages",
            json=_tools_call(
                tool=tool_name,
                wallet_id=demo_data["wallet_id"],
                request_id="req1",
            ),
            headers=headers,
        )
        assert resp1.status_code == 200, resp1.text
        assert resp1.json()["error"]["message"] == "demo_tool_not_allowed"

        # Second refusal
        resp2 = await client.post(
            "/mcp/messages",
            json=_tools_call(
                tool=tool_name,
                wallet_id=demo_data["wallet_id"],
                request_id="req2",
            ),
            headers=headers,
        )
        assert resp2.status_code == 200, resp2.text
        assert resp2.json()["error"]["message"] == "demo_tool_not_allowed"

        # One denial receipt per refusal, zero preperm events
        events_after = await _count_preperm_reject_events(
            wallet_id=demo_data["wallet_id"]
        )
        receipts_after = await _count_receipts(wallet_id=demo_data["wallet_id"])

        assert events_after == before_events, (
            "An attributable refusal that has a receipt must not also write "
            f"mcp.preperm_reject, got {events_after - before_events}"
        )
        assert receipts_after == before_receipts + 2, (
            f"Expected 2 denial receipts, got {receipts_after - before_receipts}"
        )
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_unattributable_demo_tool_not_allowed_gets_event_only(
    client, clean_database, preperm_flags, monkeypatch: pytest.MonkeyPatch
):
    """A demo key with no sign-up permit gets the plain refusal and one event."""
    settings = get_settings()
    monkeypatch.setattr(settings, "ENVIRONMENT", "local")
    monkeypatch.setattr(settings, "ENABLE_DEMO_TENANT", True)
    # partner.echo is excluded, so issuance mints no sign-up permit.
    monkeypatch.setattr(settings, "DEMO_ALLOWED_TOOLS", "partner.other")
    monkeypatch.setattr(settings, "DEMO_WALLET_CREDITS", Decimal("10"))
    monkeypatch.setattr(settings, "DEMO_ISSUE_PER_IP_PER_DAY", 10)

    demo_resp = await client.post("/v1/demo/keys", json={})
    assert demo_resp.status_code == 201, demo_resp.text
    demo_data = demo_resp.json()
    assert demo_data["permit_id"] is None

    tool_name = "preperm.one.record.demo.nopermit"
    _register_tool(tool_name)
    try:
        headers = {"X-API-Key": demo_data["api_key"]}
        wallet_id = demo_data["wallet_id"]
        before_events = await _count_preperm_reject_events(wallet_id=wallet_id)
        before_receipts = await _count_receipts(wallet_id=wallet_id)
        for request_id in ("nop1", "nop2"):
            resp = await client.post(
                "/mcp/messages",
                json=_tools_call(
                    tool=tool_name, wallet_id=wallet_id, request_id=request_id
                ),
                headers=headers,
            )
            assert resp.status_code == 200, resp.text
            error = resp.json()["error"]
            assert error["message"] == "demo_tool_not_allowed"
            assert "receipt" not in (error.get("data") or {})
        events_after = await _count_preperm_reject_events(wallet_id=wallet_id)
        receipts_after = await _count_receipts(wallet_id=wallet_id)
        assert events_after == before_events + 2
        assert receipts_after == before_receipts
    finally:
        get_service_registry().unregister_local(tool_name)
