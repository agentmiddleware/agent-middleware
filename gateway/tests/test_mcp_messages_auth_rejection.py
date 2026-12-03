"""Tests for /mcp/messages API-key authentication.

The get_mcp_messages_auth_context dependency validates API-key authentication only.
Wallet ownership validation happens later in evaluate_tool_invocation.
"""

import inspect

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.db.models import ControlPlaneAuditEventModel
from app.main import app
from app.schemas.billing import ServiceCategory
from app.services.api_key_service import get_api_key_service
from app.services.service_registry import get_service_registry
from tests.test_trust_helpers import provision_agent_wallet


@pytest.fixture
async def client():
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.mark.anyio
async def test_mcp_messages_rejects_unauthenticated(client, clean_database):
    """Unauthenticated requests are rejected by get_mcp_messages_auth_context.

    Expected: HTTP 401 from FastAPI security dependency.
    """
    response = await client.post(
        "/mcp/messages",
        json={
            "jsonrpc": "2.0",
            "id": "test-unauth",
            "method": "tools/list",
            "params": {},
        },
    )
    assert response.status_code == 401, (
        "Expected 401 Unauthorized; if this test fails with 200, "
        "the auth dependency was likely removed from /mcp/messages"
    )


@pytest.mark.anyio
async def test_mcp_messages_has_explicit_auth_guard(client, clean_database):
    """Verify that handle_messages has an explicit auth guard.

    The function should check for None auth and return a classified error
    (-32002 auth_required) rather than relying on a crash being caught by
    the bare except handler (which would return -32603).

    This test verifies the guard exists by checking the source code.
    """
    from app.routers.mcp import handle_messages

    source = inspect.getsource(handle_messages)

    assert "if auth is None:" in source, (
        "handle_messages should have explicit guard for None auth"
    )
    assert '"-32002"' in source or "-32002" in source, (
        "Guard should return -32002 (auth_required), not rely on -32603 crash"
    )
    assert '"auth_required"' in source, (
        "Guard should return classified auth_required error"
    )


@pytest.mark.anyio
async def test_mcp_messages_rejects_wrong_wallet(client, clean_database):
    """Wrong-wallet tool calls are rejected by wallet ownership validation.

    This rejection happens in evaluate_tool_invocation after the auth dependency
    succeeds. Tests the full contract: HTTP 200, JSON-RPC -32003, and
    wallet_access_denied, with exactly one record.
    """
    from app.db.database import get_session_factory

    provisioned = await provision_agent_wallet(client)
    key = await get_api_key_service().create_key(
        wallet_id=provisioned["agent_wallet_id"],
        allowed_tools=None,
    )

    tool_name = "mcp.messages.auth.test.tool"
    registry = get_service_registry()

    def _echo(message: str = "ok") -> dict[str, str]:
        return {"message": message}

    registry.register_local(
        service_id=tool_name,
        name=tool_name,
        description="auth rejection test tool",
        category=ServiceCategory.AGENT_COMMS,
        func=_echo,
        credits_per_unit=1.0,
        unit_name="call",
    )

    try:
        response = await client.post(
            "/mcp/messages",
            headers={"x-api-key": key["api_key"]},
            json={
                "jsonrpc": "2.0",
                "id": "test-wrong-wallet",
                "method": "tools/call",
                "params": {
                    "name": tool_name,
                    "arguments": {"message": "test"},
                    "mcpContext": {"wallet_id": "00000000-0000-0000-0000-000000000099"},
                },
            },
        )

        assert response.status_code == 200, "Should return HTTP 200 with JSON-RPC error"
        data = response.json()
        assert "error" in data, "Should have JSON-RPC error"
        assert data["error"]["code"] == -32003, (
            "Should be wallet_access_denied (-32003)"
        )
        assert (
            "wallet_access_denied" in data["error"]["message"]
            or data["error"].get("data", {}).get("code") == "wallet_access_denied"
        ), "Error should indicate wallet_access_denied"

        # Verify exactly one preperm_reject event was created
        async with get_session_factory()() as session:
            result = await session.execute(
                select(ControlPlaneAuditEventModel).where(
                    ControlPlaneAuditEventModel.error == "wallet_access_denied"
                )
            )
            events = result.scalars().all()
            assert len(events) == 1, "Should create exactly one preperm_reject event"
    finally:
        registry.unregister_local(tool_name)


@pytest.mark.anyio
async def test_wrong_wallet_creates_one_record_per_refusal(client, clean_database):
    """Sending the same wrong-wallet request twice creates two separate records."""
    from app.db.database import get_session_factory

    provisioned = await provision_agent_wallet(client)
    key = await get_api_key_service().create_key(
        wallet_id=provisioned["agent_wallet_id"],
        allowed_tools=None,
    )

    tool_name = "mcp.messages.auth.retry.test.tool"
    registry = get_service_registry()

    def _echo(message: str = "ok") -> dict[str, str]:
        return {"message": message}

    registry.register_local(
        service_id=tool_name,
        name=tool_name,
        description="auth rejection retry test tool",
        category=ServiceCategory.AGENT_COMMS,
        func=_echo,
        credits_per_unit=1.0,
        unit_name="call",
    )

    try:
        request_body = {
            "jsonrpc": "2.0",
            "id": "test-wrong-wallet-retry",
            "method": "tools/call",
            "params": {
                "name": tool_name,
                "arguments": {"message": "test"},
                "mcpContext": {"wallet_id": "00000000-0000-0000-0000-000000000099"},
            },
        }

        # First request
        response1 = await client.post(
            "/mcp/messages",
            headers={"x-api-key": key["api_key"]},
            json=request_body,
        )
        assert response1.status_code == 200
        assert response1.json()["error"]["code"] == -32003

        # Second request (same as first)
        response2 = await client.post(
            "/mcp/messages",
            headers={"x-api-key": key["api_key"]},
            json=request_body,
        )
        assert response2.status_code == 200
        assert response2.json()["error"]["code"] == -32003

        # Verify exactly two preperm_reject events
        async with get_session_factory()() as session:
            result = await session.execute(
                select(ControlPlaneAuditEventModel).where(
                    ControlPlaneAuditEventModel.error == "wallet_access_denied"
                )
            )
            events = result.scalars().all()
            assert len(events) == 2, "Should create two separate preperm_reject events"
    finally:
        registry.unregister_local(tool_name)
