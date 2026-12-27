"""Demo calls without a permit use bounded authority and preserve replay."""

from __future__ import annotations

import base64
import json
import logging
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
)
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, update

from app.core.config import get_settings
from app.core.time import utc_now
from app.db.database import get_session_factory
from app.db.models import (
    ControlPlaneAuditEventModel,
    IdempotencyRecordModel,
    PermitModel,
    ReceiptModel,
    SigningKeyModel,
)
from app.main import app
from app.routers import mcp as mcp_router
from app.schemas.billing import ServiceCategory
from app.services.demo_tenant import _memory_counters
from app.services.service_registry import get_service_registry
from app.services.signing_keys import get_signing_key_service
from tests.test_trust_helpers import create_tool_permit, provision_agent_wallet

STANDARD_MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}


@pytest.fixture
async def client():
    transport = ASGITransport(app=app, client=("203.0.113.247", 443))
    async with AsyncClient(transport=transport, base_url="http://test") as value:
        yield value


@pytest.fixture
def demo_settings(monkeypatch: pytest.MonkeyPatch):
    settings = get_settings()
    raw_private_key = Ed25519PrivateKey.generate().private_bytes(
        Encoding.Raw, PrivateFormat.Raw, NoEncryption()
    )
    signing_key = base64.b64encode(raw_private_key).decode()
    _memory_counters.clear()
    for name, value in {
        "ENVIRONMENT": "local",
        "REDIS_URL": "",
        "ENABLE_DEMO_TENANT": True,
        "DEMO_ALLOWED_TOOLS": "partner.echo",
        "DEMO_KEY_MAX_USES": None,
        "DEMO_WALLET_CREDITS": Decimal("10"),
        "DEMO_WALLET_DAILY_LIMIT": None,
        "DEMO_MAX_PERMIT_CREDITS": Decimal("3"),
        "DEMO_MAX_PERMIT_TTL_MINUTES": 3,
        "STANDARD_MCP_PERMIT_TTL_SECONDS": 120,
        "DEMO_ISSUE_PER_IP_PER_DAY": 10,
        "DEMO_ISSUE_GLOBAL_PER_HOUR": 100,
        "DEMO_ISSUE_GLOBAL_PER_DAY": 100,
        "DEMO_MAX_LIVE_KEYS": 100,
        "TRUST_SIGNING_PRIVATE_KEY_B64": signing_key,
    }.items():
        monkeypatch.setattr(settings, name, value)
    monkeypatch.setattr(mcp_router.settings, "TRUST_MODE_ENABLED", True)
    monkeypatch.setattr(mcp_router.settings, "ALLOW_LEGACY_UNPERMITTED_MCP", False)
    monkeypatch.setattr(
        mcp_router.settings, "TRUST_SIGNING_PRIVATE_KEY_B64", signing_key
    )
    monkeypatch.setattr(get_signing_key_service(), "_private_key", None)
    try:
        yield settings
    finally:
        _memory_counters.clear()


@pytest.fixture
def echo_tools():
    calls: list[str] = []
    registry = get_service_registry()

    def echo(message: str = "hello") -> dict[str, str]:
        calls.append("partner.echo")
        return {"message": message}

    def other(message: str = "hello") -> dict[str, str]:
        calls.append("partner.other")
        return {"message": message}

    for tool_name, handler in (("partner.echo", echo), ("partner.other", other)):
        registry.register_local(
            service_id=tool_name,
            name=tool_name,
            description="Demo permit test tool",
            category=ServiceCategory.AGENT_COMMS,
            func=handler,
            credits_per_unit=2.0,
            unit_name="call",
        )
    try:
        yield calls
    finally:
        registry.unregister_local("partner.echo")
        registry.unregister_local("partner.other")


# Permits minted by POST /v1/demo/keys itself; these tests count only the
# permits a call auto-mints.
_ISSUED_PERMIT_IDS: set[str] = set()


async def _demo_key(client: AsyncClient) -> dict:
    response = await client.post("/v1/demo/keys", json={})
    assert response.status_code == 201, response.text
    body = response.json()
    if body["permit_id"]:
        _ISSUED_PERMIT_IDS.add(body["permit_id"])
    return body


def _request_body(
    transport: str, tool: str, wallet_id: str, permit_id: str | None = None
) -> dict:
    context = {"wallet_id": wallet_id}
    if permit_id is not None:
        context["permit_id"] = permit_id
    if transport == "rest":
        return {
            "name": tool,
            "arguments": {"message": "hello"},
            "mcp_context": context,
        }
    return {
        "jsonrpc": "2.0",
        "id": "demo-call",
        "method": "tools/call",
        "params": {
            "name": tool,
            "arguments": {"message": "hello"},
            "mcpContext": context,
        },
    }


async def _call(
    client: AsyncClient,
    *,
    transport: str,
    tool: str,
    wallet_id: str,
    api_key: str,
    request_key: str | None,
    permit_id: str | None = None,
):
    path = f"/mcp/tools/{tool}/invoke" if transport == "rest" else "/mcp/messages"
    headers = {"X-API-Key": api_key}
    if request_key is not None:
        headers["Idempotency-Key"] = request_key
    return await client.post(
        path,
        json=_request_body(transport, tool, wallet_id, permit_id),
        headers=headers,
    )


async def _standard_call(
    client: AsyncClient, *, tool: str, api_key: str, request_key: str | None
):
    return await client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": "demo-standard-call",
            "method": "tools/call",
            "params": {"name": tool, "arguments": {"message": "hello"}},
        },
        headers={
            "X-API-Key": api_key,
            **({"Idempotency-Key": request_key} if request_key is not None else {}),
            **STANDARD_MCP_HEADERS,
        },
    )


def _result(response, transport: str) -> dict:
    assert response.status_code == 200, response.text
    body = response.json()
    return body if transport == "rest" else body["result"]


def _error(response, transport: str, expected_code: str) -> None:
    body = response.json()
    if transport == "rest":
        assert response.status_code == 403, response.text
        envelope = body
    else:
        assert response.status_code == 200, response.text
        envelope = body["error"]["data"]
    assert envelope["code"] == expected_code
    assert envelope["message"]
    assert envelope["fix"]
    assert envelope["docs_url"].endswith(f"#{expected_code}")


async def _permits_for(wallet_id: str) -> list[PermitModel]:
    async with get_session_factory()() as session:
        rows = await session.execute(
            select(PermitModel).where(PermitModel.subject_wallet_id == wallet_id)
        )
        return [p for p in rows.scalars() if p.permit_id not in _ISSUED_PERMIT_IDS]


async def _mcp_invoke_audits(
    wallet_id: str, tool: str
) -> list[ControlPlaneAuditEventModel]:
    async with get_session_factory()() as session:
        rows = await session.execute(
            select(ControlPlaneAuditEventModel).where(
                ControlPlaneAuditEventModel.wallet_id == wallet_id,
                ControlPlaneAuditEventModel.tool == tool,
                ControlPlaneAuditEventModel.event == "mcp.invoke",
            )
        )
        return list(rows.scalars())


async def _receipts_for(wallet_id: str, tool: str) -> list[ReceiptModel]:
    async with get_session_factory()() as session:
        rows = await session.execute(
            select(ReceiptModel).where(
                ReceiptModel.wallet_id == wallet_id,
                ReceiptModel.tool == tool,
            )
        )
        return list(rows.scalars())


def _audit_denial_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.message
        for record in caplog.records
        if record.name == "agent_middleware.audit"
        and '"event": "mcp.invoke"' in record.message
        and '"error": "wallet_access_denied"' in record.message
    ]


@pytest.mark.anyio
@pytest.mark.parametrize("transport", ["rest", "jsonrpc"])
async def test_demo_call_auto_mints_bounded_permit_and_replays_once(
    client: AsyncClient, clean_database, demo_settings, echo_tools, transport: str
) -> None:
    demo = await _demo_key(client)
    call = dict(
        transport=transport,
        tool="partner.echo",
        wallet_id=demo["wallet_id"],
        api_key=demo["api_key"],
        request_key="demo-auto-echo-1",
    )
    first = _result(await _call(client, **call), transport)
    assert first["isError"] is False
    receipt = first["receipt"]
    permit_id = receipt["permit_id"]
    assert first["permit_id"] == permit_id
    permits = await _permits_for(demo["wallet_id"])
    assert len(permits) == 1
    permit = permits[0]
    assert permit.permit_id == permit_id
    assert permit.issuer_wallet_id == demo["wallet_id"]
    assert permit.subject_key_id == demo["key_id"]
    assert json.loads(permit.allowed_tools_json) == ["partner.echo"]
    assert Decimal("0") < permit.max_credits <= demo_settings.DEMO_MAX_PERMIT_CREDITS
    assert (
        timedelta(0)
        < permit.expires_at - permit.issued_at
        <= timedelta(minutes=demo_settings.DEMO_MAX_PERMIT_TTL_MINUTES)
    )

    replay = _result(await _call(client, **call), transport)
    assert replay["receipt"]["receipt_id"] == receipt["receipt_id"]
    assert replay["permit_id"] == permit_id
    assert len(await _permits_for(demo["wallet_id"])) == 1
    assert echo_tools == ["partner.echo"]


@pytest.mark.anyio
@pytest.mark.usefixtures("clean_database", "demo_settings")
@pytest.mark.parametrize("transport", ["rest", "jsonrpc"])
async def test_demo_call_refuses_before_auto_mint_when_signing_key_is_disabled(
    client: AsyncClient, echo_tools, transport: str
) -> None:
    demo = await _demo_key(client)
    signing_key = await get_signing_key_service().ensure_active_key()
    async with get_session_factory()() as session:
        await session.execute(
            update(SigningKeyModel)
            .where(SigningKeyModel.key_id == signing_key.key_id)
            .values(status="disabled")
        )
        await session.commit()
    call = dict(
        transport=transport,
        tool="partner.echo",
        wallet_id=demo["wallet_id"],
        api_key=demo["api_key"],
        request_key="demo-auto-signing-unavailable",
    )

    refused = await _call(client, **call)

    if transport == "rest":
        assert refused.status_code == 409, refused.text
        assert refused.json()["detail"]["error"] == "signing_key_unavailable"
    else:
        assert refused.status_code == 200, refused.text
        error = refused.json()["error"]
        assert error["code"] == -32005, error
        assert error["message"] == "signing_key_unavailable", error
    assert await _permits_for(demo["wallet_id"]) == []
    assert echo_tools == []

    async with get_session_factory()() as session:
        await session.execute(
            update(SigningKeyModel)
            .where(SigningKeyModel.key_id == signing_key.key_id)
            .values(status="active")
        )
        await session.commit()

    retry = _result(await _call(client, **call), transport)
    assert retry["isError"] is False
    assert retry["permit_id"] == retry["receipt"]["permit_id"]
    assert len(await _permits_for(demo["wallet_id"])) == 1
    assert echo_tools == ["partner.echo"]

    replay = _result(await _call(client, **call), transport)
    assert replay["receipt"]["receipt_id"] == retry["receipt"]["receipt_id"]
    assert len(await _permits_for(demo["wallet_id"])) == 1
    assert echo_tools == ["partner.echo"]


@pytest.mark.anyio
@pytest.mark.parametrize("transport", ["rest", "jsonrpc"])
async def test_demo_call_without_request_key_mints_permit_and_receipt(
    client: AsyncClient, clean_database, demo_settings, echo_tools, transport: str
) -> None:
    demo = await _demo_key(client)
    response = await _call(
        client,
        transport=transport,
        tool="partner.echo",
        wallet_id=demo["wallet_id"],
        api_key=demo["api_key"],
        request_key=None,
    )
    result = _result(response, transport)
    assert result["isError"] is False
    assert result["permit_id"] == result["receipt"]["permit_id"]
    assert len(await _permits_for(demo["wallet_id"])) == 1
    assert echo_tools == ["partner.echo"]


@pytest.mark.anyio
async def test_standard_mcp_demo_permit_uses_configured_caps_and_denies_other_tool(
    client: AsyncClient,
    clean_database,
    demo_settings,
    echo_tools,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(demo_settings, "ENABLE_STANDARD_MCP_ENDPOINT", True)
    # Demo mint does not consult the non-demo opt-in. Force the product
    # default off so this call still succeeds only because the tenant is demo.
    monkeypatch.setattr(demo_settings, "MCP_AUTO_MINT_SELF_ISSUED_PERMIT", False)
    monkeypatch.setattr(demo_settings, "MCP_AUTO_MINT_SELF_ISSUED_PERMIT_TENANTS", "")
    monkeypatch.setattr(demo_settings, "MCP_AUTO_MINT_SELF_ISSUED_PERMIT_KEY_IDS", "")
    monkeypatch.setattr(demo_settings, "DEMO_AUTO_PERMIT_MAX_CREDITS", Decimal("2"))
    monkeypatch.setattr(demo_settings, "DEMO_AUTO_PERMIT_TTL_SECONDS", 60)
    demo = await _demo_key(client)

    before = utc_now()
    success = await _standard_call(
        client,
        tool="partner.echo",
        api_key=demo["api_key"],
        request_key="demo-standard-echo-1",
    )
    after = utc_now()
    assert success.status_code == 200, success.text
    result = success.json()["result"]
    assert result["isError"] is False
    receipt = result["receipt"]
    assert result["permit_id"] == receipt["permit_id"]
    permits = await _permits_for(demo["wallet_id"])
    assert len(permits) == 1
    permit = permits[0]
    assert permit.permit_id == receipt["permit_id"]
    assert permit.max_credits == demo_settings.DEMO_AUTO_PERMIT_MAX_CREDITS
    assert before + timedelta(seconds=60) <= permit.expires_at
    assert permit.expires_at <= after + timedelta(seconds=60)

    denied = await _standard_call(
        client,
        tool="partner.other",
        api_key=demo["api_key"],
        request_key="demo-standard-other-1",
    )
    assert denied.status_code == 200, denied.text
    envelope = denied.json()["error"]["data"]
    assert envelope["code"] == "demo_tool_not_allowed"
    assert envelope["message"]
    assert envelope["fix"]
    assert envelope["docs_url"].endswith("#demo_tool_not_allowed")
    assert len(await _permits_for(demo["wallet_id"])) == 1
    assert echo_tools == ["partner.echo"]


@pytest.mark.anyio
@pytest.mark.parametrize("transport", ["rest", "jsonrpc"])
async def test_demo_key_cannot_auto_mint_for_other_tool(
    client: AsyncClient, clean_database, demo_settings, echo_tools, transport: str
) -> None:
    demo = await _demo_key(client)
    response = await _call(
        client,
        transport=transport,
        tool="partner.other",
        wallet_id=demo["wallet_id"],
        api_key=demo["api_key"],
        request_key="demo-auto-other-1",
    )
    body = response.json()
    code = body["code"] if transport == "rest" else body["error"]["data"]["code"]
    assert code in {"key_tool_not_allowed", "demo_tool_not_allowed"}
    _error(response, transport, code)
    assert await _permits_for(demo["wallet_id"]) == []
    assert echo_tools == []


@pytest.mark.anyio
@pytest.mark.parametrize("transport", ["rest", "jsonrpc"])
async def test_demo_auto_mint_refuses_tool_above_credit_cap(
    client: AsyncClient,
    clean_database,
    demo_settings,
    echo_tools,
    monkeypatch: pytest.MonkeyPatch,
    transport: str,
) -> None:
    # Exercise a live credential after a cap reduction. New issuance must
    # already refuse the unaffordable tool before a call can be attempted.
    demo = await _demo_key(client)
    monkeypatch.setattr(demo_settings, "DEMO_AUTO_PERMIT_MAX_CREDITS", Decimal("1"))
    refused = await client.post("/v1/demo/keys", json={})
    assert refused.status_code == 503
    assert refused.json()["code"] == "demo_issuance_unavailable"
    response = await _call(
        client,
        transport=transport,
        tool="partner.echo",
        wallet_id=demo["wallet_id"],
        api_key=demo["api_key"],
        request_key="demo-auto-over-cap-1",
    )
    _error(response, transport, "demo_auto_permit_budget_exceeded")
    assert await _permits_for(demo["wallet_id"]) == []
    assert echo_tools == []


@pytest.mark.anyio
@pytest.mark.parametrize("transport", ["rest", "jsonrpc"])
async def test_demo_auto_mint_preserves_insufficient_funds_error(
    client: AsyncClient,
    clean_database,
    demo_settings,
    echo_tools,
    monkeypatch: pytest.MonkeyPatch,
    transport: str,
) -> None:
    monkeypatch.setattr(demo_settings, "DEMO_WALLET_CREDITS", Decimal("3"))
    demo = await _demo_key(client)
    call = dict(
        transport=transport,
        tool="partner.echo",
        wallet_id=demo["wallet_id"],
        api_key=demo["api_key"],
    )
    first = _result(
        await _call(client, **call, request_key="demo-funds-first"), transport
    )
    assert first["isError"] is False

    response = await _call(client, **call, request_key="demo-funds-second")
    body = response.json()
    if transport == "rest":
        assert response.status_code == 402, response.text
        assert body["detail"]["error"] == "authority_required"
        envelope = body
    else:
        assert response.status_code == 200, response.text
        assert body["error"]["code"] == -32004
        assert body["error"]["message"] == "permit_budget_exceeds_wallet_balance"
        envelope = body["error"]["data"]
    detail = body["detail"] if transport == "rest" else envelope
    assert detail["reason_code"] == "permit_budget_exceeds_wallet_balance"
    assert detail["requested"]["tool"] == "partner.echo"
    assert detail["requested"]["estimated_credits"] == "2.0"
    assert detail["remediation"]["type"] == "fund_wallet_or_request_authority"
    assert envelope["code"] == "permit_budget_exceeds_wallet_balance"
    assert envelope["message"]
    assert envelope["fix"]
    assert envelope["docs_url"].endswith("#permit_budget_exceeds_wallet_balance")
    assert len(await _permits_for(demo["wallet_id"])) == 1
    assert echo_tools == ["partner.echo"]


@pytest.mark.anyio
@pytest.mark.parametrize("transport", ["rest", "jsonrpc"])
async def test_demo_auto_mint_refuses_empty_tool_allowlist(
    client: AsyncClient,
    clean_database,
    demo_settings,
    echo_tools,
    monkeypatch: pytest.MonkeyPatch,
    transport: str,
) -> None:
    monkeypatch.setattr(demo_settings, "DEMO_ALLOWED_TOOLS", "")
    demo = await _demo_key(client)
    assert demo["allowed_tools"] is None
    response = await _call(
        client,
        transport=transport,
        tool="partner.echo",
        wallet_id=demo["wallet_id"],
        api_key=demo["api_key"],
        request_key="demo-auto-empty-tools-1",
    )
    _error(response, transport, "demo_tool_not_allowed")
    assert await _permits_for(demo["wallet_id"]) == []
    assert echo_tools == []


@pytest.mark.anyio
@pytest.mark.parametrize("transport", ["rest", "jsonrpc"])
async def test_demo_key_cannot_auto_mint_for_another_wallet(
    client: AsyncClient, clean_database, demo_settings, echo_tools, transport: str
) -> None:
    normal = await provision_agent_wallet(client)
    demo = await _demo_key(client)
    response = await _call(
        client,
        transport=transport,
        tool="partner.echo",
        wallet_id=normal["agent_wallet_id"],
        api_key=demo["api_key"],
        request_key="demo-auto-other-wallet-1",
    )
    _error(response, transport, "wallet_access_denied")
    assert await _permits_for(demo["wallet_id"]) == []
    assert await _permits_for(normal["agent_wallet_id"]) == []
    assert echo_tools == []


@pytest.mark.anyio
@pytest.mark.parametrize("transport", ["rest", "jsonrpc"])
async def test_demo_preflight_wallet_denial_skips_audit_inner_denial_writes_both(
    client: AsyncClient,
    clean_database,
    demo_settings,
    echo_tools,
    caplog: pytest.LogCaptureFixture,
    transport: str,
) -> None:
    """Demo preflight refuses before the governed pipeline writes audit.

    A non-demo caller hits ``_execute_registered_tool_inner``, which writes
    the ``mcp.invoke`` log line and the hash-chained row before it reads a
    permit. A demo caller with no permit id is refused in
    ``_maybe_mint_demo_permit`` and leaves neither record and no receipt.
    """
    tool = "partner.echo"
    victim = await provision_agent_wallet(client)
    demo = await _demo_key(client)
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="agent_middleware.audit"):
        demo_response = await _call(
            client,
            transport=transport,
            tool=tool,
            wallet_id=victim["agent_wallet_id"],
            api_key=demo["api_key"],
            request_key=f"demo-preflight-wallet-{transport}",
        )
    _error(demo_response, transport, "wallet_access_denied")
    assert "receipt_id" not in demo_response.text
    assert await _mcp_invoke_audits(victim["agent_wallet_id"], tool) == []
    assert await _receipts_for(victim["agent_wallet_id"], tool) == []
    assert _audit_denial_lines(caplog) == []

    caller = await provision_agent_wallet(client)
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="agent_middleware.audit"):
        inner_response = await _call(
            client,
            transport=transport,
            tool=tool,
            wallet_id=victim["agent_wallet_id"],
            api_key=caller["agent_headers"]["X-API-Key"],
            request_key=f"inner-wallet-deny-{transport}",
        )
    _error(inner_response, transport, "wallet_access_denied")
    assert "receipt_id" not in inner_response.text
    assert await _mcp_invoke_audits(victim["agent_wallet_id"], tool) == []
    audits = await _mcp_invoke_audits(caller["agent_wallet_id"], tool)
    assert len(audits) == 1
    assert audits[0].ok is False
    assert audits[0].error == "wallet_access_denied"
    assert audits[0].chain_hash
    assert (
        json.loads(audits[0].metadata_json or "{}")["requested_wallet_id"]
        == (victim["agent_wallet_id"])
    )
    assert await _receipts_for(victim["agent_wallet_id"], tool) == []
    assert len(_audit_denial_lines(caplog)) == 1
    assert echo_tools == []


def test_permit_docs_match_preflight_audit_and_leave_spec_pending_rfc() -> None:
    repo = Path(__file__).resolve().parents[2]
    spec = (repo / "spec" / "permit-v0.1.md").read_text(encoding="utf-8")
    receipts = (repo / "site" / "docs-src" / "receipts.md").read_text(encoding="utf-8")
    permits = (repo / "site" / "docs-src" / "permits.md").read_text(encoding="utf-8")
    assert "agent cannot mint its own permit" in spec
    assert "checked after permit validation" not in spec
    assert "demo caller who sends no Permit" in receipts
    assert "authenticated caller's hash chain" in receipts
    assert "requested_wallet_id" in receipts
    assert (
        "Wallet access denied before the Permit is consulted is written" not in receipts
    )
    assert "unkeyed retry verifies that bearer earlier" in permits
    assert "opt-in for non-demo tenants" in permits
    assert "self_issued_permit_auto_mint_disabled" in permits
    assert "requires an existing Permit instead" in permits
    assert "verifies the signed intent before permit evaluation" in permits


@pytest.mark.anyio
@pytest.mark.parametrize("transport", ["rest", "jsonrpc"])
async def test_normal_key_still_requires_permit_and_unknown_id_is_not_found(
    client: AsyncClient, clean_database, demo_settings, echo_tools, transport: str
) -> None:
    normal = await provision_agent_wallet(client)
    call = dict(
        transport=transport,
        tool="partner.echo",
        wallet_id=normal["agent_wallet_id"],
        api_key=normal["agent_headers"]["X-API-Key"],
    )
    missing = await _call(client, **call, request_key="normal-no-permit-1")
    _error(missing, transport, "permit_required")
    unknown = await _call(
        client, **call, request_key="normal-unknown-permit-1", permit_id="missing"
    )
    _error(unknown, transport, "permit_not_found")
    assert await _permits_for(normal["agent_wallet_id"]) == []
    assert echo_tools == []


@pytest.mark.anyio
@pytest.mark.parametrize("dedicated", [False, True])
async def test_normal_key_manual_rest_permit_omits_auto_permit_response_field(
    client: AsyncClient,
    clean_database,
    demo_settings,
    echo_tools,
    monkeypatch,
    dedicated,
) -> None:
    monkeypatch.setattr(demo_settings, "MCP_DEMO_ECHO_ENABLED", dedicated)
    normal = await provision_agent_wallet(client)
    permit = await create_tool_permit(
        client,
        wallet_id=normal["agent_wallet_id"],
        key_id=normal["key_id"],
        tool_name="partner.echo",
        idem_key="normal-manual-permit-1",
    )
    response = await _call(
        client,
        transport="rest",
        tool="partner.echo",
        wallet_id=normal["agent_wallet_id"],
        api_key=normal["agent_headers"]["X-API-Key"],
        request_key="normal-manual-echo-1",
        permit_id=permit["permit_id"],
    )
    result = _result(response, "rest")
    assert result["receipt"]["permit_id"] == permit["permit_id"]
    assert "permit_id" not in result
    assert echo_tools == ["partner.echo"]


@pytest.mark.anyio
@pytest.mark.parametrize("transport", ["rest", "jsonrpc"])
@pytest.mark.parametrize("denial", ["budget", "expiry"])
async def test_demo_auto_permit_enforces_budget_and_expiry(
    client: AsyncClient,
    clean_database,
    demo_settings,
    echo_tools,
    monkeypatch: pytest.MonkeyPatch,
    transport: str,
    denial: str,
) -> None:
    demo = await _demo_key(client)
    call = dict(
        transport=transport,
        tool="partner.echo",
        wallet_id=demo["wallet_id"],
        api_key=demo["api_key"],
    )
    first = _result(
        await _call(client, **call, request_key="demo-auto-first"), transport
    )
    permit_id = first["receipt"]["permit_id"]
    if denial == "expiry":
        permit = (await _permits_for(demo["wallet_id"]))[0]
        monkeypatch.setattr(
            "app.services.permits.utc_now",
            lambda: permit.expires_at + timedelta(seconds=1),
        )
    denied = await _call(
        client,
        **call,
        request_key="demo-auto-fresh",
        permit_id=permit_id,
    )
    expected = "permit_budget_exceeded" if denial == "budget" else "permit_expired"
    _error(denied, transport, expected)
    assert len(await _permits_for(demo["wallet_id"])) == 1
    assert echo_tools == ["partner.echo"]


@pytest.mark.anyio
@pytest.mark.parametrize("scope", ["", "partner.echo,partner.other"])
async def test_dedicated_echo_restricts_existing_broad_demo_permits(
    client: AsyncClient, clean_database, demo_settings, echo_tools, monkeypatch, scope
) -> None:
    monkeypatch.setattr(demo_settings, "DEMO_ALLOWED_TOOLS", scope)
    demo = await _demo_key(client)
    permit = await client.post(
        "/v1/permits",
        json={
            "issuer_wallet_id": demo["wallet_id"],
            "subject_wallet_id": demo["wallet_id"],
            "allowed_tools": ["partner.other"],
            "scopes": ["tool:partner.other:invoke", "billing:charge"],
            "max_credits": "3",
            "expires_at": (utc_now() + timedelta(minutes=2)).isoformat(),
        },
        headers={"X-API-Key": demo["api_key"], "Idempotency-Key": "legacy-permit"},
    )
    if not scope:
        # Fail closed: an empty allow-list denies demo permits outright. It
        # used to switch the list off, so this broad permit was issued.
        assert permit.status_code == 403, permit.text
        assert "DEMO_ALLOWED_TOOLS is empty" in permit.text
        assert echo_tools == []
        return
    assert permit.status_code == 201, permit.text
    call = dict(
        transport="jsonrpc",
        tool="partner.other",
        wallet_id=demo["wallet_id"],
        api_key=demo["api_key"],
        permit_id=permit.json()["permit_id"],
        request_key="legacy-other",
    )
    monkeypatch.setattr(demo_settings, "MCP_DEMO_ECHO_ENABLED", True)
    _error(await _call(client, **call), "jsonrpc", "demo_tool_not_allowed")
    assert echo_tools == []

    # The opt-in guard must leave the original scope and permit usable when off.
    monkeypatch.setattr(demo_settings, "MCP_DEMO_ECHO_ENABLED", False)
    result = _result(await _call(client, **call), "jsonrpc")
    assert result["receipt"]["permit_id"] == call["permit_id"]
    assert echo_tools == ["partner.other"]


@pytest.mark.anyio
async def test_dedicated_echo_replays_receipt_without_dispatching_to_replacement(
    client: AsyncClient, clean_database, demo_settings, echo_tools, monkeypatch
) -> None:
    demo = await _demo_key(client)
    call = dict(
        transport="jsonrpc",
        tool="partner.echo",
        wallet_id=demo["wallet_id"],
        api_key=demo["api_key"],
        permit_id=demo["permit_id"],
    )
    first = _result(await _call(client, **call, request_key="old-echo"), "jsonrpc")
    monkeypatch.setattr(demo_settings, "MCP_DEMO_ECHO_ENABLED", True)

    primary = _replace_echo_with_primary(0.25)
    replay = _result(await _call(client, **call, request_key="old-echo"), "jsonrpc")
    assert replay["receipt"]["receipt_id"] == first["receipt"]["receipt_id"]
    denied = await _call(client, **call, request_key="fresh-echo")
    assert denied.json()["error"]["code"] == -32001
    assert primary.calls == []
    assert echo_tools == ["partner.echo"]


def _replace_echo_with_primary(cost: float):
    # The primary can own the same public ID after a configuration change.
    from tests.test_mcp_upstream_governed import FakeUpstreamExecutor

    registry = get_service_registry()
    registry.unregister_local("partner.echo")
    primary = FakeUpstreamExecutor("success")
    registry.register_upstream(
        service_id="partner.echo",
        name="lookup",
        description="Primary tool",
        category=ServiceCategory.PLATFORM_FEE,
        executor=primary,
        input_schema={"type": "object"},
        output_schema=None,
        credits_per_unit=cost,
        upstream_tool_name="lookup",
        upstream_origin="https://partner.example",
    )
    return primary


@pytest.mark.anyio
@pytest.mark.parametrize("transport", ["standard", "jsonrpc", "rest"])
@pytest.mark.parametrize("key", ["old-echo", None])
@pytest.mark.parametrize("replacement_cost", [None, 0.25, 9.5])
async def test_dedicated_echo_outage_only_replays_existing_auto_permits(
    client: AsyncClient,
    clean_database,
    demo_settings,
    echo_tools,
    monkeypatch,
    transport,
    key,
    replacement_cost,
) -> None:
    monkeypatch.setattr(demo_settings, "ENABLE_STANDARD_MCP_ENDPOINT", True)
    demo = await _demo_key(client)

    async def call(request_key):
        options = dict(
            tool="partner.echo", api_key=demo["api_key"], request_key=request_key
        )
        if transport == "standard":
            return await _standard_call(client, **options)
        return await _call(
            client, transport=transport, wallet_id=demo["wallet_id"], **options
        )

    async def record_ids():
        async with get_session_factory()() as session:
            ids = await session.scalars(
                select(IdempotencyRecordModel.record_id).where(
                    IdempotencyRecordModel.wallet_id == demo["wallet_id"]
                )
            )
            return set(ids)

    first = _result(await call(key), transport)
    original_ids = await record_ids()
    monkeypatch.setattr(demo_settings, "MCP_DEMO_ECHO_ENABLED", True)
    primary = None
    if replacement_cost is None:
        get_service_registry().unregister_local("partner.echo")
    else:
        primary = _replace_echo_with_primary(replacement_cost)

    replay = _result(await call(key), transport)
    assert replay["receipt"]["receipt_id"] == first["receipt"]["receipt_id"]
    assert replay["permit_id"] == first["permit_id"]
    # A keyed original leaves no unkeyed slot, and conversely.
    denied = await call(None if key else "fresh-echo")
    if transport == "rest":
        assert denied.status_code == 404
    else:
        assert denied.json()["error"]["code"] == -32001
    assert echo_tools == ["partner.echo"]
    assert primary is None or primary.calls == []
    assert len(await _permits_for(demo["wallet_id"])) == 1
    assert await record_ids() == original_ids


@pytest.mark.anyio
@pytest.mark.parametrize("key", ["normal-echo", None])
async def test_dedicated_echo_outage_keeps_normal_auto_mint(
    client: AsyncClient, clean_database, demo_settings, echo_tools, monkeypatch, key
) -> None:
    normal = await provision_agent_wallet(client)
    monkeypatch.setattr(demo_settings, "ENABLE_STANDARD_MCP_ENDPOINT", True)
    monkeypatch.setattr(demo_settings, "MCP_DEMO_ECHO_ENABLED", True)
    monkeypatch.setattr(
        demo_settings, "MCP_AUTO_MINT_SELF_ISSUED_PERMIT_KEY_IDS", normal["key_id"]
    )
    response = await _standard_call(
        client,
        tool="partner.echo",
        api_key=normal["agent_headers"]["X-API-Key"],
        request_key=key,
    )
    result = _result(response, "standard")
    assert result["receipt"]["wallet_id"] == normal["agent_wallet_id"]
    assert echo_tools == ["partner.echo"]
