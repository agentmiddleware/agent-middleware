"""Issue #460: one contract for a failed call on all three call routes.

``POST /mcp/messages``, ``POST /mcp`` and ``POST /mcp/tools/{id}/invoke`` are
driven through the same real faults, and each must hold three points:

1. When a local tool raises and its refund also raises, the audit event the
   wallet's own key can read (``GET /v1/me/audit/events``) carries the stable
   ``refund_failed`` code, never the tool's or the refund store's exception
   text.
2. When a configured upstream tool returns an error, ``upstream_result`` is
   withheld from the error data on every route, on the first call and on the
   replay of the stored record.
3. When the refund of an upstream failure raises, the refund store's exception
   is logged server-side.
"""

from __future__ import annotations

import logging
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import get_settings
from app.main import app
from app.schemas.billing import ServiceCategory
from app.services.service_registry import get_service_registry
from tests.test_mcp_upstream_governed import FakeUpstreamExecutor, _register_upstream
from tests.test_trust_helpers import create_tool_permit, provision_agent_wallet

ROUTES = ["messages", "standard", "rest"]
MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}
LOGGER = "app.routers.mcp"
TOOL_TEXT = "tool exploded at /srv/operator/handler.py"
REFUND_TEXT = "SELECT balance FROM wallets"
UPSTREAM_TEXT = "partner stack trace at /opt/partner/app.py"


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture(autouse=True)
def standard_mcp_enabled(monkeypatch):
    monkeypatch.setenv("ENABLE_STANDARD_MCP_ENDPOINT", "true")
    get_settings.cache_clear()
    yield
    monkeypatch.setenv("ENABLE_STANDARD_MCP_ENDPOINT", "false")
    get_settings.cache_clear()


@pytest.fixture
def failing_refund(monkeypatch):
    async def refund_charge(self, **_kwargs):
        raise RuntimeError(REFUND_TEXT)

    monkeypatch.setattr(
        "app.services.agent_money.AgentMoney.refund_charge", refund_charge
    )


@pytest.fixture
def exploding_local_tool():
    tool_name = "refund-contract-local"

    def explode() -> dict:
        raise RuntimeError(TOOL_TEXT)

    registry = get_service_registry()
    registry.register_local(
        service_id=tool_name,
        name="Refund Contract Local",
        description="Raises on every call",
        category=ServiceCategory.AGENT_COMMS,
        func=explode,
        credits_per_unit=2.0,
        unit_name="call",
    )
    yield tool_name
    registry.unregister_local(tool_name)


@pytest.fixture
def erroring_upstream_tool():
    tool_name = "refund-contract-upstream"
    executor = FakeUpstreamExecutor(
        "returned_error",
        result_payload={
            "content": [{"type": "text", "text": UPSTREAM_TEXT}],
            "isError": True,
        },
    )
    _register_upstream(tool_name, executor)
    yield tool_name
    get_service_registry().unregister_local(tool_name)


async def _governed_call(
    client: AsyncClient,
    route: str,
    *,
    tool_name: str,
    arguments: dict[str, Any],
) -> tuple[dict[str, Any], Any]:
    """Provision a wallet and permit, then return a repeatable call on ``route``."""
    provisioned = await provision_agent_wallet(client)
    permit = await create_tool_permit(
        client,
        wallet_id=provisioned["agent_wallet_id"],
        key_id=provisioned["key_id"],
        tool_name=tool_name,
        idem_key=f"refund-contract-permit-{route}",
    )
    context = {
        "wallet_id": provisioned["agent_wallet_id"],
        "permit_id": permit["permit_id"],
        "idempotency_key": f"refund-contract-call-{route}",
    }
    headers = dict(provisioned["agent_headers"])
    if route == "rest":
        path = f"/mcp/tools/{tool_name}/invoke"
        body: dict[str, Any] = {
            "name": tool_name,
            "arguments": arguments,
            "mcp_context": context,
        }
    else:
        path = "/mcp/messages" if route == "messages" else "/mcp"
        if route == "standard":
            headers.update(MCP_HEADERS)
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": tool_name,
                "arguments": arguments,
                "mcpContext": context,
            },
        }

    async def call():
        return await client.post(path, json=body, headers=headers)

    return provisioned, call


def _error_view(route: str, response) -> tuple[str, dict[str, Any]]:
    """The public error code and its data, in one shape for all three routes."""
    if route == "rest":
        detail = dict(response.json()["detail"])
        return detail.pop("error"), detail
    error = response.json()["error"]
    return error["message"], dict(error["data"])


def _refund_failure_logs(caplog) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == LOGGER
        and record.getMessage().startswith("Failed to refund MCP charge")
    ]


@pytest.mark.anyio
@pytest.mark.parametrize("route", ROUTES)
async def test_refund_failed_audit_event_carries_the_code_not_exception_text(
    client, clean_database, failing_refund, exploding_local_tool, caplog, route
):
    provisioned, call = await _governed_call(
        client, route, tool_name=exploding_local_tool, arguments={}
    )
    caplog.set_level(logging.ERROR, logger=LOGGER)

    response = await call()

    # The bare ``refund_failed`` message on ``POST /mcp`` is #441's contract
    # and is pinned by its own tests; the receipt names the outcome here.
    _, data = _error_view(route, response)
    assert data["receipt"]["reason_code"] == "refund_failed"
    assert data["receipt"]["outcome"] == "failed_unrefunded"

    audit = await client.get(
        "/v1/me/audit/events",
        params={"tool": exploding_local_tool},
        headers=provisioned["agent_headers"],
    )
    assert audit.status_code == 200
    assert TOOL_TEXT not in audit.text
    assert REFUND_TEXT not in audit.text
    invocations = [e for e in audit.json()["events"] if e["event"] == "mcp.invoke"]
    assert [e["error"] for e in invocations] == ["refund_failed"]
    assert invocations[0]["ok"] is False
    assert invocations[0]["metadata"]["refund_reconciliation_status"] == "pending"
    # What the event no longer holds is still on record for the operator.
    refund_logs = _refund_failure_logs(caplog)
    assert len(refund_logs) == 1
    assert REFUND_TEXT in refund_logs[0]
    assert TOOL_TEXT in refund_logs[0]


@pytest.mark.anyio
@pytest.mark.parametrize("route", ROUTES)
async def test_upstream_error_withholds_upstream_result_on_every_route(
    client, clean_database, erroring_upstream_tool, route
):
    _, call = await _governed_call(
        client, route, tool_name=erroring_upstream_tool, arguments={"message": "hi"}
    )

    first = await call()
    replay = await call()

    views = []
    for response in (first, replay):
        message, data = _error_view(route, response)
        assert message == "upstream_returned_error"
        assert "upstream_result" not in data
        assert UPSTREAM_TEXT not in response.text
        assert data["receipt"]["outcome"] == "failed_refunded"
        assert data["dispatch"]["state"] == "returned_error"
        data.pop("request_id", None)
        views.append(data)
    # The second answer is the stored record, not a second dispatch.
    assert views[1] == views[0]


@pytest.mark.anyio
@pytest.mark.parametrize("route", ROUTES)
async def test_upstream_refund_failure_logs_the_refund_error(
    client, clean_database, failing_refund, erroring_upstream_tool, caplog, route
):
    provisioned, call = await _governed_call(
        client, route, tool_name=erroring_upstream_tool, arguments={"message": "hi"}
    )
    caplog.set_level(logging.ERROR, logger=LOGGER)

    response = await call()

    _, data = _error_view(route, response)
    assert data["receipt"]["reason_code"] == "refund_failed"
    assert REFUND_TEXT not in response.text
    ledger_entry_id = data["refund_reconciliation"]["ledger_entry_id"]
    refund_logs = _refund_failure_logs(caplog)
    assert len(refund_logs) == 1
    assert ledger_entry_id in refund_logs[0]
    assert REFUND_TEXT in refund_logs[0]
    # The line names the charge and the fault, never a credential.
    for credential in provisioned["agent_headers"].values():
        assert credential not in caplog.text

    audit = await client.get(
        "/v1/me/audit/events",
        params={"tool": erroring_upstream_tool},
        headers=provisioned["agent_headers"],
    )
    assert audit.status_code == 200
    assert REFUND_TEXT not in audit.text
    assert UPSTREAM_TEXT not in audit.text
