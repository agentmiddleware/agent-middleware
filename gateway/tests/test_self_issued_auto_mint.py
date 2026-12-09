"""Self-issued permit auto-mint on POST /mcp is opt-in for non-demo tenants."""

from __future__ import annotations

import json
import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, update

from app.core.auth import AuthContext
from app.core.config import Settings, get_settings
from app.db.database import get_session_factory
from app.db.models import APIKeyModel, PermitModel
from app.main import app
from app.routers.mcp_standard import self_issued_auto_mint_enabled
from app.schemas.billing import ServiceCategory
from app.services.service_registry import get_service_registry
from tests.test_trust_helpers import create_tool_permit, provision_agent_wallet

MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}
TOOL_NAME = "self-issued-echo"


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as value:
        yield value


@pytest.fixture
def standard_mcp_enabled(monkeypatch):
    monkeypatch.setenv("ENABLE_STANDARD_MCP_ENDPOINT", "true")
    get_settings.cache_clear()
    yield
    monkeypatch.setenv("ENABLE_STANDARD_MCP_ENDPOINT", "false")
    get_settings.cache_clear()


def _product_default_off(monkeypatch: pytest.MonkeyPatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "MCP_AUTO_MINT_SELF_ISSUED_PERMIT", False)
    monkeypatch.setattr(settings, "MCP_AUTO_MINT_SELF_ISSUED_PERMIT_TENANTS", "")
    monkeypatch.setattr(settings, "MCP_AUTO_MINT_SELF_ISSUED_PERMIT_KEY_IDS", "")
    return settings


def _rpc(tool_name: str, *, permit_id: str | None = None) -> dict:
    params: dict = {"name": tool_name, "arguments": {"message": "hi"}}
    if permit_id is not None:
        params["_meta"] = {"io.agentmiddleware/permit_id": permit_id}
    return {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}


@pytest.fixture
def echo_tool():
    calls: list[str] = []
    registry = get_service_registry()

    def echo(message: str = "ok") -> dict[str, str]:
        calls.append(message)
        return {"message": message}

    registry.register_local(
        service_id=TOOL_NAME,
        name="Self issued echo",
        description="Opt-in auto-mint test tool",
        category=ServiceCategory.AGENT_COMMS,
        func=echo,
        credits_per_unit=2.0,
        unit_name="call",
    )
    try:
        yield calls
    finally:
        registry.unregister_local(TOOL_NAME)


async def _permit_count(wallet_id: str) -> int:
    async with get_session_factory()() as session:
        count = await session.scalar(
            select(func.count())
            .select_from(PermitModel)
            .where(PermitModel.subject_wallet_id == wallet_id)
        )
    return int(count or 0)


async def _set_key(key_id: str, **values: object) -> None:
    async with get_session_factory()() as session:
        await session.execute(
            update(APIKeyModel).where(APIKeyModel.key_id == key_id).values(**values)
        )
        await session.commit()


async def _call(client: AsyncClient, headers: dict, *, permit_id: str | None = None):
    return await client.post(
        "/mcp",
        json=_rpc(TOOL_NAME, permit_id=permit_id),
        headers={**headers, **MCP_HEADERS, "Idempotency-Key": uuid.uuid4().hex},
    )


def test_auto_mint_settings_default_off() -> None:
    assert Settings.model_fields["MCP_AUTO_MINT_SELF_ISSUED_PERMIT"].default is False
    assert (
        Settings.model_fields["MCP_AUTO_MINT_SELF_ISSUED_PERMIT_TENANTS"].default == ""
    )
    assert (
        Settings.model_fields["MCP_AUTO_MINT_SELF_ISSUED_PERMIT_KEY_IDS"].default == ""
    )


def test_auto_mint_opt_in_precedence(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _product_default_off(monkeypatch)

    def caller(**kwargs: object) -> AuthContext:
        base = dict(
            source="db",
            raw_key="k",
            key_id="key-1",
            wallet_id="wallet-1",
            tenant=None,
        )
        base.update(kwargs)
        return AuthContext(**base)  # type: ignore[arg-type]

    assert self_issued_auto_mint_enabled(caller()) is False
    assert self_issued_auto_mint_enabled(caller(tenant="demo")) is True

    monkeypatch.setattr(settings, "MCP_AUTO_MINT_SELF_ISSUED_PERMIT", True)
    assert self_issued_auto_mint_enabled(caller()) is True

    monkeypatch.setattr(settings, "MCP_AUTO_MINT_SELF_ISSUED_PERMIT", False)
    monkeypatch.setattr(
        settings, "MCP_AUTO_MINT_SELF_ISSUED_PERMIT_TENANTS", " tenant-a , tenant-b "
    )
    assert self_issued_auto_mint_enabled(caller(tenant="tenant-b")) is True
    assert self_issued_auto_mint_enabled(caller(tenant="tenant-c")) is False

    monkeypatch.setattr(settings, "MCP_AUTO_MINT_SELF_ISSUED_PERMIT_TENANTS", "")
    monkeypatch.setattr(
        settings, "MCP_AUTO_MINT_SELF_ISSUED_PERMIT_KEY_IDS", "key-1, key-2"
    )
    assert self_issued_auto_mint_enabled(caller()) is True
    assert self_issued_auto_mint_enabled(caller(key_id="key-9")) is False


@pytest.mark.anyio
async def test_non_demo_without_opt_in_is_rejected(
    client, standard_mcp_enabled, clean_database, echo_tool, monkeypatch
):
    _product_default_off(monkeypatch)
    provisioned = await provision_agent_wallet(client)
    response = await _call(client, provisioned["agent_headers"])
    assert response.status_code == 200, response.text
    error = response.json()["error"]
    assert error["code"] == -32003
    assert error["message"] == "self_issued_permit_auto_mint_disabled"
    data = error["data"]
    assert data["code"] == "self_issued_permit_auto_mint_disabled"
    assert data["reason_code"] == "self_issued_permit_auto_mint_disabled"
    assert data["remediation"]["type"] == "obtain_permit_or_opt_in"
    assert "POST /v1/permits" in data["fix"]
    assert "MCP_AUTO_MINT_SELF_ISSUED_PERMIT" in data["fix"]
    assert data["docs_url"].endswith("#self_issued_permit_auto_mint_disabled")
    assert echo_tool == []
    assert await _permit_count(provisioned["agent_wallet_id"]) == 0


@pytest.mark.anyio
async def test_non_demo_global_opt_in_mints(
    client, standard_mcp_enabled, clean_database, echo_tool, monkeypatch
):
    settings = _product_default_off(monkeypatch)
    monkeypatch.setattr(settings, "MCP_AUTO_MINT_SELF_ISSUED_PERMIT", True)
    provisioned = await provision_agent_wallet(client)
    response = await _call(client, provisioned["agent_headers"])
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert result["isError"] is False
    assert result["receipt"]["wallet_id"] == provisioned["agent_wallet_id"]
    assert echo_tool == ["hi"]
    assert await _permit_count(provisioned["agent_wallet_id"]) == 1


@pytest.mark.anyio
async def test_non_demo_tenant_opt_in_mints(
    client, standard_mcp_enabled, clean_database, echo_tool, monkeypatch
):
    settings = _product_default_off(monkeypatch)
    tenant = uuid.uuid4().hex[:32]
    monkeypatch.setattr(settings, "MCP_AUTO_MINT_SELF_ISSUED_PERMIT_TENANTS", tenant)
    provisioned = await provision_agent_wallet(client)
    await _set_key(provisioned["key_id"], tenant=tenant)
    response = await _call(client, provisioned["agent_headers"])
    assert response.status_code == 200, response.text
    assert response.json()["result"]["isError"] is False
    assert echo_tool == ["hi"]


@pytest.mark.anyio
async def test_non_demo_key_opt_in_mints(
    client, standard_mcp_enabled, clean_database, echo_tool, monkeypatch
):
    settings = _product_default_off(monkeypatch)
    provisioned = await provision_agent_wallet(client)
    monkeypatch.setattr(
        settings,
        "MCP_AUTO_MINT_SELF_ISSUED_PERMIT_KEY_IDS",
        provisioned["key_id"],
    )
    response = await _call(client, provisioned["agent_headers"])
    assert response.status_code == 200, response.text
    assert response.json()["result"]["isError"] is False
    assert echo_tool == ["hi"]


@pytest.mark.anyio
async def test_allowed_tools_enforced_for_non_demo_before_mint(
    client, standard_mcp_enabled, clean_database, echo_tool, monkeypatch
):
    settings = _product_default_off(monkeypatch)
    monkeypatch.setattr(settings, "MCP_AUTO_MINT_SELF_ISSUED_PERMIT", True)
    provisioned = await provision_agent_wallet(client)
    await _set_key(
        provisioned["key_id"],
        allowed_tools_json=json.dumps(["some-other-tool"]),
    )
    response = await _call(client, provisioned["agent_headers"])
    assert response.status_code == 200, response.text
    error = response.json()["error"]
    assert error["code"] == -32003
    assert error["message"] == "key_tool_not_allowed"
    assert error["data"]["code"] == "key_tool_not_allowed"
    assert echo_tool == []
    assert await _permit_count(provisioned["agent_wallet_id"]) == 0


@pytest.mark.anyio
async def test_explicit_permit_id_works_when_auto_mint_is_off(
    client, standard_mcp_enabled, clean_database, echo_tool, monkeypatch
):
    _product_default_off(monkeypatch)
    provisioned = await provision_agent_wallet(client)
    permit = await create_tool_permit(
        client,
        wallet_id=provisioned["agent_wallet_id"],
        key_id=provisioned["key_id"],
        tool_name=TOOL_NAME,
        idem_key="self-issued-explicit-permit",
    )
    before = await _permit_count(provisioned["agent_wallet_id"])
    response = await _call(
        client, provisioned["agent_headers"], permit_id=permit["permit_id"]
    )
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert result["isError"] is False
    assert result["receipt"]["permit_id"] == permit["permit_id"]
    assert echo_tool == ["hi"]
    assert await _permit_count(provisioned["agent_wallet_id"]) == before
