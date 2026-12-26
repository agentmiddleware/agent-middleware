"""Caller-supplied intent_id binds at most one dispatch across request keys."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.exc import IntegrityError

from app.core.config import get_settings
from app.core.time import utc_now
from app.main import app
from app.schemas.billing import ServiceCategory
from app.services.mcp_dispatch_attempts import _is_intent_id_unique_conflict
from app.services.service_registry import get_service_registry
from app.services.upstream_mcp import UpstreamMcpResult
from tests.test_trust_helpers import BOOTSTRAP_HEADERS
from tests.test_trust_helpers import provision_agent_wallet
from tests.test_upstream_retry_cap_enforcement import (
    FakeUpstreamExecutor,
    _register_upstream,
    _upstream_result,
)


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def _call_body(
    *,
    tool_name: str,
    wallet_id: str,
    permit_id: str,
    idempotency_key: str,
    message: str = "intent-payload",
    intent_id: str | None = None,
) -> dict[str, Any]:
    context: dict[str, Any] = {
        "wallet_id": wallet_id,
        "permit_id": permit_id,
        "idempotency_key": idempotency_key,
    }
    if intent_id is not None:
        context["intent_id"] = intent_id
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": tool_name,
            "arguments": {"message": message},
            "mcpContext": context,
        },
    }


async def _permit(
    client,
    *,
    wallet_id: str,
    key_id: str,
    tool_name: str,
) -> str:
    resp = await client.post(
        "/v1/permits",
        json={
            "issuer_wallet_id": wallet_id,
            "subject_wallet_id": wallet_id,
            "subject_key_id": key_id,
            "allowed_tools": [tool_name],
            "scopes": [f"tool:{tool_name}:invoke", "billing:charge"],
            "max_credits": 100,
            "expires_at": (utc_now() + timedelta(hours=1)).isoformat(),
        },
        headers={**BOOTSTRAP_HEADERS, "Idempotency-Key": f"permit-{uuid4().hex}"},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["permit_id"]


@pytest.fixture(params=["preflight", "prepare"])
def intent_visibility(request, monkeypatch):
    """A competing binding may become visible only at transactional prepare."""
    if request.param == "prepare":
        # Leave the dispatch service's authoritative database lookup intact.
        monkeypatch.setattr(
            "app.routers.mcp.find_intent_binding", AsyncMock(return_value=None)
        )


@pytest.mark.anyio
async def test_same_intent_new_key_same_args_replays_without_second_dispatch(
    client, clean_database, monkeypatch
):
    """Second key + same intent_id + same args: prior receipt, no second debit."""
    # Keep the hash duplicate guard off so only intent_id can catch this.
    monkeypatch.setattr(get_settings(), "MCP_UPSTREAM_DUPLICATE_GUARD", "off")

    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    key_id = provisioned["key_id"]
    agent_headers = provisioned["agent_headers"]
    tool_name = f"test.intent.replay.{uuid4().hex[:8]}"
    intent_id = f"intent-{uuid4().hex}"

    executor = FakeUpstreamExecutor("success")
    _register_upstream(tool_name, executor)
    try:
        permit_id = await _permit(
            client, wallet_id=wallet_id, key_id=key_id, tool_name=tool_name
        )

        first = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="intent-key-1",
                intent_id=intent_id,
            ),
            headers=agent_headers,
        )
        assert first.status_code == 200, first.text
        first_body = first.json()
        assert "error" not in first_body
        assert executor.dispatch_count == 1
        first_receipt = first_body["result"]["receipt"]["receipt_id"]

        second = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="intent-key-2",
                intent_id=intent_id,
            ),
            headers=agent_headers,
        )
        assert second.status_code == 200, second.text
        second_body = second.json()
        assert "error" not in second_body
        assert executor.dispatch_count == 1
        assert second_body["result"]["receipt"]["receipt_id"] == first_receipt
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.usefixtures("intent_visibility")
@pytest.mark.anyio
async def test_same_intent_different_args_rejected(client, clean_database, monkeypatch):
    """Same intent_id + different args is refused with intent_id_reused."""
    monkeypatch.setattr(get_settings(), "MCP_UPSTREAM_DUPLICATE_GUARD", "off")

    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    key_id = provisioned["key_id"]
    agent_headers = provisioned["agent_headers"]
    tool_name = f"test.intent.conflict.{uuid4().hex[:8]}"
    intent_id = f"intent-{uuid4().hex}"

    executor = FakeUpstreamExecutor("success")
    _register_upstream(tool_name, executor)
    try:
        permit_id = await _permit(
            client, wallet_id=wallet_id, key_id=key_id, tool_name=tool_name
        )

        first = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="intent-conflict-1",
                message="alpha",
                intent_id=intent_id,
            ),
            headers=agent_headers,
        )
        assert first.status_code == 200, first.text
        assert "error" not in first.json()
        assert executor.dispatch_count == 1

        second = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="intent-conflict-2",
                message="beta",
                intent_id=intent_id,
            ),
            headers=agent_headers,
        )
        assert second.status_code == 200, second.text
        body = second.json()
        assert "error" in body
        assert body["error"]["message"] == "intent_id_reused"
        assert executor.dispatch_count == 1
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_same_key_intent_id_change_refused_before_cross_key_bind(
    client, clean_database, monkeypatch
):
    """Same-key retry that changes intent_id must refuse, not silent-replay.

    Without this check a key-A success under intent-X can be replayed with
    intent-Y (no new binding recorded), then key-B with intent-Y dispatches
    again so intent-Y has two upstream calls.
    """
    monkeypatch.setattr(get_settings(), "MCP_UPSTREAM_DUPLICATE_GUARD", "off")

    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    key_id = provisioned["key_id"]
    agent_headers = provisioned["agent_headers"]
    tool_name = f"test.intent.keybind.{uuid4().hex[:8]}"
    intent_x = f"intent-x-{uuid4().hex}"
    intent_y = f"intent-y-{uuid4().hex}"

    executor = FakeUpstreamExecutor("success")
    _register_upstream(tool_name, executor)
    try:
        permit_id = await _permit(
            client, wallet_id=wallet_id, key_id=key_id, tool_name=tool_name
        )

        first = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="intent-key-a",
                intent_id=intent_x,
            ),
            headers=agent_headers,
        )
        assert first.status_code == 200, first.text
        assert "error" not in first.json()
        assert executor.dispatch_count == 1

        changed = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="intent-key-a",
                intent_id=intent_y,
            ),
            headers=agent_headers,
        )
        assert changed.status_code == 200, changed.text
        changed_body = changed.json()
        assert "error" in changed_body
        err = changed_body["error"]
        assert err["message"] in {
            "invalid_intent_id",
            "idempotency_key_reused",
        } or str(err.get("message", "")).startswith("invalid_intent_id")
        data = err.get("data") or {}
        if data.get("reason_code"):
            assert data["reason_code"] in {
                "intent_id_conflict",
                "idempotency_key_reused",
            }
        assert executor.dispatch_count == 1

        # A new key may still bind intent-Y once; that is a first dispatch for Y,
        # not a second success for a silently claimed Y on key-A.
        third = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="intent-key-b",
                intent_id=intent_y,
            ),
            headers=agent_headers,
        )
        assert third.status_code == 200, third.text
        assert "error" not in third.json()
        assert executor.dispatch_count == 2
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_same_key_absent_to_present_intent_id_refused(
    client, clean_database, monkeypatch
):
    """Same-key retry that newly supplies intent_id must refuse."""
    monkeypatch.setattr(get_settings(), "MCP_UPSTREAM_DUPLICATE_GUARD", "off")

    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    key_id = provisioned["key_id"]
    agent_headers = provisioned["agent_headers"]
    tool_name = f"test.intent.absent2present.{uuid4().hex[:8]}"
    intent_y = f"intent-y-{uuid4().hex}"

    executor = FakeUpstreamExecutor("success")
    _register_upstream(tool_name, executor)
    try:
        permit_id = await _permit(
            client, wallet_id=wallet_id, key_id=key_id, tool_name=tool_name
        )

        first = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="intent-key-a",
            ),
            headers=agent_headers,
        )
        assert first.status_code == 200, first.text
        assert "error" not in first.json()
        assert executor.dispatch_count == 1

        changed = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="intent-key-a",
                intent_id=intent_y,
            ),
            headers=agent_headers,
        )
        assert changed.status_code == 200, changed.text
        changed_body = changed.json()
        assert "error" in changed_body
        assert executor.dispatch_count == 1

        third = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="intent-key-b",
                intent_id=intent_y,
            ),
            headers=agent_headers,
        )
        assert third.status_code == 200, third.text
        assert "error" not in third.json()
        assert executor.dispatch_count == 2
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_omitting_intent_id_preserves_cross_key_behavior(
    client, clean_database, monkeypatch
):
    """Without intent_id, two keys with identical args both dispatch when guard is off."""
    monkeypatch.setattr(get_settings(), "MCP_UPSTREAM_DUPLICATE_GUARD", "off")

    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    key_id = provisioned["key_id"]
    agent_headers = provisioned["agent_headers"]
    tool_name = f"test.intent.absent.{uuid4().hex[:8]}"

    executor = FakeUpstreamExecutor("success")
    _register_upstream(tool_name, executor)
    try:
        permit_id = await _permit(
            client, wallet_id=wallet_id, key_id=key_id, tool_name=tool_name
        )

        first = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="no-intent-1",
            ),
            headers=agent_headers,
        )
        assert first.status_code == 200, first.text
        assert "error" not in first.json()

        second = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="no-intent-2",
            ),
            headers=agent_headers,
        )
        assert second.status_code == 200, second.text
        assert "error" not in second.json()
        assert executor.dispatch_count == 2
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_original_key_still_replays_with_intent_id(
    client, clean_database, monkeypatch
):
    """Idempotent replay of the original key still works when intent_id was set."""
    monkeypatch.setattr(get_settings(), "MCP_UPSTREAM_DUPLICATE_GUARD", "off")

    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    key_id = provisioned["key_id"]
    agent_headers = provisioned["agent_headers"]
    tool_name = f"test.intent.samekey.{uuid4().hex[:8]}"
    intent_id = f"intent-{uuid4().hex}"
    key = "intent-same-key"

    executor = FakeUpstreamExecutor("success")
    _register_upstream(tool_name, executor)
    try:
        permit_id = await _permit(
            client, wallet_id=wallet_id, key_id=key_id, tool_name=tool_name
        )

        first = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key=key,
                intent_id=intent_id,
            ),
            headers=agent_headers,
        )
        assert first.status_code == 200, first.text
        first_body = first.json()
        assert "error" not in first_body
        first_receipt = first_body["result"]["receipt"]["receipt_id"]

        retry = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key=key,
                intent_id=intent_id,
            ),
            headers=agent_headers,
        )
        assert retry.status_code == 200, retry.text
        retry_body = retry.json()
        assert "error" not in retry_body
        assert retry_body["result"]["receipt"]["receipt_id"] == first_receipt
        assert executor.dispatch_count == 1
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_blank_intent_id_refused(client, clean_database):
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    agent_headers = provisioned["agent_headers"]

    resp = await client.post(
        "/mcp/messages",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "any.tool",
                "arguments": {},
                "mcpContext": {
                    "wallet_id": wallet_id,
                    "idempotency_key": "k1",
                    "intent_id": "   ",
                },
            },
        },
        headers=agent_headers,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["error"]["code"] == -32602
    assert body["error"]["data"]["reason_code"] == "intent_id_blank"


@pytest.fixture
def standard_mcp_enabled(monkeypatch):
    monkeypatch.setenv("ENABLE_STANDARD_MCP_ENDPOINT", "true")
    get_settings.cache_clear()
    yield
    monkeypatch.setenv("ENABLE_STANDARD_MCP_ENDPOINT", "false")
    get_settings.cache_clear()


@pytest.mark.anyio
async def test_local_tool_rejects_intent_id(client, clean_database):
    """Local tools refuse intent_id rather than silently skipping enforcement."""
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    key_id = provisioned["key_id"]
    agent_headers = provisioned["agent_headers"]
    tool_name = f"test.intent.local.{uuid4().hex[:8]}"
    intent_id = f"intent-{uuid4().hex}"

    def _echo(message: str = "ok") -> dict[str, Any]:
        return {"message": message}

    get_service_registry().register_local(
        service_id=tool_name,
        name="Local intent refusal tool",
        description="Local tool used to prove intent_id is refused",
        category=ServiceCategory.AGENT_COMMS,
        func=_echo,
        credits_per_unit=2.0,
        unit_name="call",
    )
    try:
        permit_id = await _permit(
            client, wallet_id=wallet_id, key_id=key_id, tool_name=tool_name
        )
        resp = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="local-intent-1",
                intent_id=intent_id,
            ),
            headers=agent_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert "error" in body
        assert body["error"]["code"] == -32602
        assert body["error"]["data"]["reason_code"] == (
            "intent_id_unsupported_for_backend"
        )
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_standard_mcp_local_intent_keeps_reason_code(
    client, clean_database, standard_mcp_enabled
):
    """Standard /mcp keeps reason_code when a local tool rejects intent_id."""
    provisioned = await provision_agent_wallet(client)
    tool_name = f"test.intent.stdlocal.{uuid4().hex[:8]}"
    intent_id = f"intent-{uuid4().hex}"

    def _echo(message: str = "ok") -> dict[str, Any]:
        return {"message": message}

    get_service_registry().register_local(
        service_id=tool_name,
        name="Standard local intent refusal tool",
        description="Local tool used to prove /mcp keeps intent error details",
        category=ServiceCategory.AGENT_COMMS,
        func=_echo,
        credits_per_unit=2.0,
        unit_name="call",
    )
    try:
        permit_id = await _permit(
            client,
            wallet_id=provisioned["agent_wallet_id"],
            key_id=provisioned["key_id"],
            tool_name=tool_name,
        )
        resp = await client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": tool_name,
                    "arguments": {"message": "hi"},
                    "_meta": {
                        "io.agentmiddleware/permit_id": permit_id,
                        "io.agentmiddleware/intent_id": intent_id,
                    },
                },
            },
            headers={
                **provisioned["agent_headers"],
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
                "Idempotency-Key": "std-local-intent-1",
            },
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert "error" in body
        assert body["error"]["code"] == -32602
        assert body["error"]["data"]["reason_code"] == (
            "intent_id_unsupported_for_backend"
        )
        assert body["error"]["data"]["error"] == "invalid_intent_id"
        assert "remediation" in body["error"]["data"]
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_same_intent_replays_after_permit_budget_exhausted(
    client, clean_database, monkeypatch
):
    """Settled same-hash intent still replays after the first call spent the budget."""
    monkeypatch.setattr(get_settings(), "MCP_UPSTREAM_DUPLICATE_GUARD", "off")

    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    key_id = provisioned["key_id"]
    agent_headers = provisioned["agent_headers"]
    tool_name = f"test.intent.budget.{uuid4().hex[:8]}"
    intent_id = f"intent-{uuid4().hex}"

    executor = FakeUpstreamExecutor("success")
    _register_upstream(tool_name, executor, credits_per_call=2.0)
    try:
        permit_resp = await client.post(
            "/v1/permits",
            json={
                "issuer_wallet_id": wallet_id,
                "subject_wallet_id": wallet_id,
                "subject_key_id": key_id,
                "allowed_tools": [tool_name],
                "scopes": [f"tool:{tool_name}:invoke", "billing:charge"],
                "max_credits": 2,
                "expires_at": (utc_now() + timedelta(hours=1)).isoformat(),
            },
            headers={
                **BOOTSTRAP_HEADERS,
                "Idempotency-Key": f"permit-budget-{uuid4().hex}",
            },
        )
        assert permit_resp.status_code == 201, permit_resp.text
        permit_id = permit_resp.json()["permit_id"]

        first = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="intent-budget-1",
                intent_id=intent_id,
            ),
            headers=agent_headers,
        )
        assert first.status_code == 200, first.text
        first_body = first.json()
        assert "error" not in first_body
        assert executor.dispatch_count == 1
        first_receipt = first_body["result"]["receipt"]["receipt_id"]

        second = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="intent-budget-2",
                intent_id=intent_id,
            ),
            headers=agent_headers,
        )
        assert second.status_code == 200, second.text
        second_body = second.json()
        assert "error" not in second_body
        assert executor.dispatch_count == 1
        assert second_body["result"]["receipt"]["receipt_id"] == first_receipt
    finally:
        get_service_registry().unregister_local(tool_name)


@dataclass
class _HangingUpstreamExecutor:
    """Blocks after claiming dispatch so a concurrent new-key intent can race."""

    started: asyncio.Event = field(default_factory=asyncio.Event)
    release: asyncio.Event = field(default_factory=asyncio.Event)
    dispatch_count: int = 0
    calls: list[dict[str, Any]] = field(default_factory=list)

    async def call_tool(
        self,
        arguments: dict[str, Any],
        *,
        invocation_id: str,
        idempotency_key: str,
        before_dispatch: Callable[[], Awaitable[None]],
        before_send=None,
        **_kwargs,
    ) -> UpstreamMcpResult:
        self.calls.append(
            {
                "arguments": arguments,
                "invocation_id": invocation_id,
                "idempotency_key": idempotency_key,
            }
        )
        await before_dispatch()
        if before_send is not None:
            await before_send()
        self.dispatch_count += 1
        self.started.set()
        await self.release.wait()
        return _upstream_result(
            {"content": [{"type": "text", "text": "success"}], "isError": False}
        )


@pytest.mark.usefixtures("intent_visibility")
@pytest.mark.anyio
async def test_in_flight_intent_new_key_stays_retryable(
    client, clean_database, monkeypatch
):
    """While the prior intent is still flying, a new key returns in-progress."""
    monkeypatch.setattr(get_settings(), "MCP_UPSTREAM_DUPLICATE_GUARD", "off")

    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    key_id = provisioned["key_id"]
    agent_headers = provisioned["agent_headers"]
    tool_name = f"test.intent.inflight.{uuid4().hex[:8]}"
    intent_id = f"intent-{uuid4().hex}"

    executor = _HangingUpstreamExecutor()
    _register_upstream(tool_name, executor)
    try:
        permit_id = await _permit(
            client, wallet_id=wallet_id, key_id=key_id, tool_name=tool_name
        )

        first_task = asyncio.create_task(
            client.post(
                "/mcp/messages",
                json=_call_body(
                    tool_name=tool_name,
                    wallet_id=wallet_id,
                    permit_id=permit_id,
                    idempotency_key="intent-inflight-1",
                    intent_id=intent_id,
                ),
                headers=agent_headers,
            )
        )
        await asyncio.wait_for(executor.started.wait(), timeout=5)

        second = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="intent-inflight-2",
                intent_id=intent_id,
            ),
            headers=agent_headers,
        )
        assert second.status_code == 200, second.text
        second_body = second.json()
        assert "error" in second_body
        assert second_body["error"]["message"] == "idempotency_in_progress"
        assert second_body["error"]["data"]["code"] == "idempotency_in_progress"
        assert "upstream_prepare_failed" not in str(second_body)

        executor.release.set()
        first = await asyncio.wait_for(first_task, timeout=5)
        assert first.status_code == 200, first.text
        assert "error" not in first.json()
        assert executor.dispatch_count == 1
    finally:
        executor.release.set()
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_rest_blank_intent_id_is_client_error(client, clean_database):
    """REST invoke maps invalid intent_id to 400, not an internal failure."""
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    key_id = provisioned["key_id"]
    agent_headers = provisioned["agent_headers"]
    tool_name = f"test.intent.restblank.{uuid4().hex[:8]}"

    executor = FakeUpstreamExecutor("success")
    _register_upstream(tool_name, executor)
    try:
        permit_id = await _permit(
            client, wallet_id=wallet_id, key_id=key_id, tool_name=tool_name
        )
        resp = await client.post(
            f"/mcp/tools/{tool_name}/invoke",
            json={
                "name": tool_name,
                "arguments": {"message": "hi"},
                "mcp_context": {
                    "wallet_id": wallet_id,
                    "permit_id": permit_id,
                    "idempotency_key": "rest-blank-intent",
                    "intent_id": "   ",
                },
            },
            headers=agent_headers,
        )
        assert resp.status_code == 400, resp.text
        detail = resp.json()["detail"]
        assert detail["reason_code"] == "intent_id_blank"
        assert executor.dispatch_count == 0
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_rest_invoke_forwards_intent_id(client, clean_database, monkeypatch):
    """HTTP invoke builds mcp_payload with intent_id and enforces the binding."""
    monkeypatch.setattr(get_settings(), "MCP_UPSTREAM_DUPLICATE_GUARD", "off")

    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    key_id = provisioned["key_id"]
    agent_headers = provisioned["agent_headers"]
    tool_name = f"test.intent.restfwd.{uuid4().hex[:8]}"
    intent_id = f"intent-{uuid4().hex}"

    executor = FakeUpstreamExecutor("success")
    _register_upstream(tool_name, executor)
    try:
        permit_id = await _permit(
            client, wallet_id=wallet_id, key_id=key_id, tool_name=tool_name
        )
        first = await client.post(
            f"/mcp/tools/{tool_name}/invoke",
            json={
                "name": tool_name,
                "arguments": {"message": "hi"},
                "mcp_context": {
                    "wallet_id": wallet_id,
                    "permit_id": permit_id,
                    "idempotency_key": "rest-intent-1",
                    "intent_id": intent_id,
                },
            },
            headers=agent_headers,
        )
        assert first.status_code == 200, first.text
        first_body = first.json()
        assert first_body["receipt"]["outcome"] == "success"
        first_receipt = first_body["receipt"]["receipt_id"]
        assert executor.dispatch_count == 1

        second = await client.post(
            f"/mcp/tools/{tool_name}/invoke",
            json={
                "name": tool_name,
                "arguments": {"message": "hi"},
                "mcp_context": {
                    "wallet_id": wallet_id,
                    "permit_id": permit_id,
                    "idempotency_key": "rest-intent-2",
                    "intent_id": intent_id,
                },
            },
            headers=agent_headers,
        )
        assert second.status_code == 200, second.text
        second_body = second.json()
        assert second_body["receipt"]["receipt_id"] == first_receipt
        assert executor.dispatch_count == 1
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.usefixtures("intent_visibility")
@pytest.mark.anyio
async def test_cross_key_intent_replay_checks_governed_access(
    client, clean_database, monkeypatch
):
    """Cross-key intent replay must run governed permit/key/signature checks."""
    monkeypatch.setattr(get_settings(), "MCP_UPSTREAM_DUPLICATE_GUARD", "off")

    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    key_id = provisioned["key_id"]
    agent_headers = provisioned["agent_headers"]
    tool_name = f"test.intent.governed.{uuid4().hex[:8]}"
    intent_id = f"intent-{uuid4().hex}"

    executor = FakeUpstreamExecutor("success")
    _register_upstream(tool_name, executor)
    try:
        permit_id = await _permit(
            client, wallet_id=wallet_id, key_id=key_id, tool_name=tool_name
        )

        first = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="intent-gov-1",
                intent_id=intent_id,
            ),
            headers=agent_headers,
        )
        assert first.status_code == 200, first.text
        first_body = first.json()
        assert "error" not in first_body
        first_receipt = first_body["result"]["receipt"]["receipt_id"]

        with patch(
            "app.routers.mcp._assert_governed_replay_access",
            new_callable=AsyncMock,
        ) as governed:
            governed.return_value = None
            second = await client.post(
                "/mcp/messages",
                json=_call_body(
                    tool_name=tool_name,
                    wallet_id=wallet_id,
                    permit_id=permit_id,
                    idempotency_key="intent-gov-2",
                    intent_id=intent_id,
                ),
                headers=agent_headers,
            )
        assert second.status_code == 200, second.text
        second_body = second.json()
        assert "error" not in second_body
        assert second_body["result"]["receipt"]["receipt_id"] == first_receipt
        assert executor.dispatch_count == 1
        governed.assert_awaited()
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_key_bound_permit_wrong_api_key_cannot_read_intent_receipt(
    client, clean_database, monkeypatch
):
    """A second API key must not read a key-bound permit's intent receipt."""
    monkeypatch.setattr(get_settings(), "MCP_UPSTREAM_DUPLICATE_GUARD", "off")

    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    key_id = provisioned["key_id"]
    agent_headers = provisioned["agent_headers"]
    tool_name = f"test.intent.keybound.{uuid4().hex[:8]}"
    intent_id = f"intent-{uuid4().hex}"

    executor = FakeUpstreamExecutor("success")
    _register_upstream(tool_name, executor)
    try:
        permit_id = await _permit(
            client, wallet_id=wallet_id, key_id=key_id, tool_name=tool_name
        )

        first = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="intent-bound-1",
                intent_id=intent_id,
            ),
            headers=agent_headers,
        )
        assert first.status_code == 200, first.text
        first_body = first.json()
        assert "error" not in first_body
        first_receipt = first_body["result"]["receipt"]["receipt_id"]
        assert executor.dispatch_count == 1

        second_key_resp = await client.post(
            "/v1/api-keys",
            json={
                "wallet_id": wallet_id,
                "key_name": f"intent-wrong-key-{uuid4().hex[:8]}",
                "expires_in_days": 30,
            },
            headers=BOOTSTRAP_HEADERS,
        )
        assert second_key_resp.status_code == 201, second_key_resp.text
        wrong_headers = {"X-API-Key": second_key_resp.json()["api_key"]}

        refused = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="intent-bound-2",
                intent_id=intent_id,
            ),
            headers=wrong_headers,
        )
        assert refused.status_code == 200, refused.text
        refused_body = refused.json()
        assert "error" in refused_body
        assert refused_body["error"]["message"] == "permit_key_mismatch"
        assert (
            refused_body["error"].get("data", {}).get("receipt", {}).get("receipt_id")
            != first_receipt
        )
        assert executor.dispatch_count == 1
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.usefixtures("intent_visibility")
@pytest.mark.anyio
async def test_adopted_intent_same_key_retry_replays(
    client, clean_database, monkeypatch
):
    """After cross-key adopt-without-attempt, the new key must replay."""
    monkeypatch.setattr(get_settings(), "MCP_UPSTREAM_DUPLICATE_GUARD", "off")

    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    key_id = provisioned["key_id"]
    agent_headers = provisioned["agent_headers"]
    tool_name = f"test.intent.adopt.retry.{uuid4().hex[:8]}"
    intent_id = f"intent-{uuid4().hex}"

    executor = FakeUpstreamExecutor("success")
    _register_upstream(tool_name, executor)
    try:
        permit_id = await _permit(
            client, wallet_id=wallet_id, key_id=key_id, tool_name=tool_name
        )

        first = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="intent-adopt-1",
                intent_id=intent_id,
            ),
            headers=agent_headers,
        )
        assert first.status_code == 200, first.text
        first_body = first.json()
        assert "error" not in first_body
        first_receipt = first_body["result"]["receipt"]["receipt_id"]

        adopted = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="intent-adopt-2",
                intent_id=intent_id,
            ),
            headers=agent_headers,
        )
        assert adopted.status_code == 200, adopted.text
        adopted_body = adopted.json()
        assert "error" not in adopted_body
        assert adopted_body["result"]["receipt"]["receipt_id"] == first_receipt
        assert executor.dispatch_count == 1

        retry = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="intent-adopt-2",
                intent_id=intent_id,
            ),
            headers=agent_headers,
        )
        assert retry.status_code == 200, retry.text
        retry_body = retry.json()
        assert "error" not in retry_body
        assert retry_body["result"]["receipt"]["receipt_id"] == first_receipt
        assert executor.dispatch_count == 1
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_intent_id_denial_same_key_retry_replays(
    client, clean_database, monkeypatch
):
    """Stored denial with intent_id and no attempt must replay, not conflict."""
    monkeypatch.setattr(get_settings(), "MCP_UPSTREAM_DUPLICATE_GUARD", "off")
    monkeypatch.setattr(get_settings(), "MCP_RELEASE_EFFECT_FREE_DENIALS", False)

    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    key_id = provisioned["key_id"]
    agent_headers = provisioned["agent_headers"]
    allowed_tool = f"test.intent.denial.allowed.{uuid4().hex[:8]}"
    denied_tool = f"test.intent.denial.retry.{uuid4().hex[:8]}"
    intent_id = f"intent-{uuid4().hex}"

    allowed_executor = FakeUpstreamExecutor("success")
    denied_executor = FakeUpstreamExecutor("success")
    _register_upstream(allowed_tool, allowed_executor)
    _register_upstream(denied_tool, denied_executor)
    try:
        # Permit allows a different tool so this call is refused before any
        # dispatch attempt exists, while wallet/key identity still matches.
        permit_id = await _permit(
            client, wallet_id=wallet_id, key_id=key_id, tool_name=allowed_tool
        )

        first = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=denied_tool,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="intent-denial-1",
                intent_id=intent_id,
            ),
            headers=agent_headers,
        )
        assert first.status_code == 200, first.text
        first_body = first.json()
        assert "error" in first_body
        assert first_body["error"]["message"] == "permit_tool_not_allowed"
        first_receipt = first_body["error"]["data"]["receipt"]["receipt_id"]
        assert first_receipt
        assert denied_executor.dispatch_count == 0

        retry = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=denied_tool,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="intent-denial-1",
                intent_id=intent_id,
            ),
            headers=agent_headers,
        )
        assert retry.status_code == 200, retry.text
        retry_body = retry.json()
        assert "error" in retry_body
        assert retry_body["error"]["message"] == "permit_tool_not_allowed"
        assert retry_body["error"]["data"]["receipt"]["receipt_id"] == first_receipt
        assert "intent_id_conflict" not in retry.text
        assert denied_executor.dispatch_count == 0
    finally:
        get_service_registry().unregister_local(allowed_tool)
        get_service_registry().unregister_local(denied_tool)


def test_only_intent_unique_integrity_errors_are_remapped():
    """Unrelated IntegrityError must not be treated as an intent race."""
    duplicate = IntegrityError(
        "insert",
        {},
        Exception(
            "UNIQUE constraint failed: "
            "mcp_dispatch_attempts.wallet_id, "
            "mcp_dispatch_attempts.permit_id, "
            "mcp_dispatch_attempts.intent_id"
        ),
    )
    named = IntegrityError(
        "insert",
        {},
        Exception(
            "duplicate key value violates unique constraint "
            '"uq_dispatch_wallet_permit_intent_id"'
        ),
    )
    foreign_key = IntegrityError(
        "insert",
        {},
        Exception("FOREIGN KEY constraint failed"),
    )
    other_unique = IntegrityError(
        "insert",
        {},
        Exception("UNIQUE constraint failed: mcp_dispatch_attempts.attempt_id"),
    )
    assert _is_intent_id_unique_conflict(duplicate) is True
    assert _is_intent_id_unique_conflict(named) is True
    assert _is_intent_id_unique_conflict(foreign_key) is False
    assert _is_intent_id_unique_conflict(other_unique) is False


async def _restart_with_new_argument_key(
    client,
    *,
    intent_id: str | None,
) -> tuple[FakeUpstreamExecutor, dict[str, Any]]:
    """A caller loses its response, restarts, and mints a new key everywhere.

    The client carries its own downstream idempotency key inside the tool
    arguments (as a payment API's key often is). After the restart both that
    argument key and the gateway request key are new, so the retry is a
    different request: the duplicate guard, which compares the full request
    hash, cannot match it to the first attempt.
    """
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    tool_name = f"test.intent.restart.{uuid4().hex[:8]}"
    executor = FakeUpstreamExecutor("delivery_uncertain")
    _register_upstream(tool_name, executor)
    try:
        permit_id = await _permit(
            client,
            wallet_id=wallet_id,
            key_id=provisioned["key_id"],
            tool_name=tool_name,
        )

        def body(gateway_key: str, argument_key: str) -> dict[str, Any]:
            call = _call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key=gateway_key,
                intent_id=intent_id,
            )
            call["params"]["arguments"]["idempotency_key"] = argument_key
            return call

        first = await client.post(
            "/mcp/messages",
            json=body("restart-gateway-key-1", "restart-argument-key-1"),
            headers=provisioned["agent_headers"],
        )
        assert first.status_code == 200, first.text
        assert first.json()["error"]["message"] == "delivery_uncertain"
        assert executor.dispatch_count == 1

        executor.mode = "success"
        second = await client.post(
            "/mcp/messages",
            json=body("restart-gateway-key-2", "restart-argument-key-2"),
            headers=provisioned["agent_headers"],
        )
        assert second.status_code == 200, second.text
        return executor, second.json()
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_restart_with_new_argument_key_dispatches_again_without_intent(
    client, clean_database, monkeypatch
):
    """The gap: under the default guard, a new key in the arguments is a new request."""
    monkeypatch.setattr(get_settings(), "MCP_UPSTREAM_DUPLICATE_GUARD", "auto")

    executor, retry = await _restart_with_new_argument_key(client, intent_id=None)

    assert "error" not in retry
    assert executor.dispatch_count == 2


@pytest.mark.anyio
async def test_restart_with_new_argument_key_is_refused_under_same_intent(
    client, clean_database, monkeypatch
):
    """The documented fix: an intent_id from the business operation binds both attempts."""
    monkeypatch.setattr(get_settings(), "MCP_UPSTREAM_DUPLICATE_GUARD", "auto")

    executor, retry = await _restart_with_new_argument_key(
        client, intent_id=f"invoice-INV-4410-{uuid4().hex[:8]}"
    )

    assert retry["error"]["message"] == "intent_id_reused"
    assert executor.dispatch_count == 1
