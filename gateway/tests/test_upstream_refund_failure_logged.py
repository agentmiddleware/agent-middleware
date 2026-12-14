"""A failed refund after an upstream error is logged on the server.

The local-tool branch logs the refund store's error. The upstream branch
dropped it, so an operator had no record of why the refund did not complete.
The text must reach the server log and must not reach the caller.
"""

from __future__ import annotations

import logging
from typing import Any

import pytest
from httpx import AsyncClient

from app.services.service_registry import get_service_registry
from tests.test_mcp_upstream_governed import (
    FakeUpstreamExecutor,
    _call_body,
    _register_upstream,
    client,  # noqa: F401  (fixture)
)
from tests.test_trust_helpers import create_tool_permit, provision_agent_wallet

REFUND_ERROR = "refund store unreachable at 10.9.8.7"


@pytest.mark.anyio
async def test_refund_error_after_an_upstream_error_reaches_the_log_not_the_caller(
    client: AsyncClient,  # noqa: F811
    clean_database: None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    provisioned = await provision_agent_wallet(client)
    tool_name = "partner-upstream-refund-logged"
    executor = FakeUpstreamExecutor("returned_error")

    async def failing_refund(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError(REFUND_ERROR)

    monkeypatch.setattr(
        "app.services.agent_money.AgentMoney.refund_charge", failing_refund
    )
    _register_upstream(tool_name, executor)
    try:
        permit = await create_tool_permit(
            client,
            wallet_id=provisioned["agent_wallet_id"],
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            idem_key="partner-upstream-refund-logged-permit",
        )
        with caplog.at_level(logging.ERROR, logger="app.routers.mcp"):
            response = await client.post(
                "/mcp/messages",
                json=_call_body(
                    tool_name=tool_name,
                    wallet_id=provisioned["agent_wallet_id"],
                    permit_id=permit["permit_id"],
                    idempotency_key="partner-upstream-refund-logged-1",
                ),
                headers=provisioned["agent_headers"],
            )
    finally:
        get_service_registry().unregister_local(tool_name)

    assert response.status_code == 200
    assert response.json()["error"]["message"] == "refund_failed"
    assert REFUND_ERROR not in response.text
    logged = [
        record.getMessage()
        for record in caplog.records
        if "Failed to refund upstream MCP charge" in record.getMessage()
    ]
    assert len(logged) == 1
    assert REFUND_ERROR in logged[0]
