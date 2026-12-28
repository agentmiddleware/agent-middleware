"""Sync wrapper tests run as plain blocking code: no event loop here."""

from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import httpx
import pytest

from b2a_sdk import PermitRequest, SyncAgentMiddlewareClient, request_key
from b2a_sdk.errors import APIError


def _outcome_payload(receipt_id: str = "receipt-success", *, sequence: int = 1) -> dict:
    return {
        "version": "outcome-v1",
        "receipt_id": receipt_id,
        "sequence": sequence,
        "signing_input": '{"version":"outcome-v1"}',
        "signature": "outcome-signature",
        "outcome": "confirmed_success",
        "observation_trust": "trusted_provider",
        "kid": "signing-key-1",
    }


def _permit_payload() -> dict:
    now = datetime.now(timezone.utc)
    return {
        "permit_id": "permit-1",
        "issuer_wallet_id": "wallet-1",
        "subject_wallet_id": "wallet-1",
        "subject_key_id": "key-1",
        "scopes": ["tool:partner.search:invoke", "billing:charge"],
        "allowed_tools": ["partner.search"],
        "max_credits": "25",
        "spent_credits": "2",
        "expires_at": (now + timedelta(minutes=30)).isoformat(),
        "nonce": "nonce-1",
        "status": "active",
        "signature": "permit-signature",
        "key_id": "signing-key-1",
        "issued_at": now.isoformat(),
        "revoked_at": None,
    }


def _receipt_payload() -> dict:
    return {
        "receipt_id": "receipt-success",
        "permit_id": "permit-1",
        "wallet_id": "wallet-1",
        "key_id": "key-1",
        "tool": "partner.search",
        "request_hash": "request-hash",
        "response_hash": "response-hash",
        "ledger_entry_id": "ledger-1",
        "dispatch_attempt_id": "dispatch-1",
        "credits_authorized": "2",
        "credits_charged": "2",
        "outcome": "success",
        "audit_event_id": "audit-1",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "signature": "receipt-signature",
        "signature_key_id": "signing-key-1",
    }


def test_sync_default_base_url_is_localhost() -> None:
    client = SyncAgentMiddlewareClient(api_key="test-key")
    try:
        assert client.base_url == "http://localhost:8000"
    finally:
        client.close()


def test_sync_discover_tools_needs_no_event_loop() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/mcp/tools.json"
        return httpx.Response(
            200,
            json={
                "tools": [
                    {
                        "name": "partner.search",
                        "description": "Search partner data",
                        "inputSchema": {"type": "object"},
                    }
                ]
            },
        )

    with SyncAgentMiddlewareClient(
        api_key="test-key",
        base_url="http://test",
        transport=httpx.MockTransport(handler),
    ) as client:
        tools = client.discover_tools()

    assert [tool.name for tool in tools] == ["partner.search"]


def test_sync_permit_and_invoke_round_trip() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/permits":
            assert request.headers["idempotency-key"] == "permit-key-1"
            return httpx.Response(201, json=_permit_payload())
        assert request.url.path == "/mcp/messages"
        body = json.loads(request.content)
        assert body["params"]["mcpContext"]["idempotency_key"] == "invoke-key-1"
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": "invoke-key-1",
                "result": {
                    "content": [{"type": "text", "text": '{"ok": true}'}],
                    "isError": False,
                    "receipt": _receipt_payload(),
                },
            },
        )

    with SyncAgentMiddlewareClient(
        api_key="test-key",
        base_url="http://test",
        transport=httpx.MockTransport(handler),
    ) as client:
        permit = client.create_permit(
            PermitRequest(
                issuer_wallet_id="wallet-1",
                subject_wallet_id="wallet-1",
                subject_key_id="key-1",
                scopes=["tool:partner.search:invoke", "billing:charge"],
                allowed_tools=["partner.search"],
                max_credits=Decimal("25"),
                expires_at=datetime.now(timezone.utc) + timedelta(minutes=30),
            ),
            idempotency_key="permit-key-1",
        )
        result = client.invoke_tool(
            "partner.search",
            {"query": "risk"},
            wallet_id="wallet-1",
            permit_id=permit.permit_id,
            idempotency_key="invoke-key-1",
        )

    assert permit.permit_id == "permit-1"
    assert result.receipt.receipt_id == "receipt-success"

    assert client.api_key == "test-key"


def test_sync_calls_reuse_pooled_connections_across_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sequential calls over a real keep-alive socket must all succeed.

    ``asyncio.run`` per call closed the loop that owned the pooled
    connection, so the second call raised ``Event loop is closed``.
    ``MockTransport`` has no pool and cannot show this; a real server can.
    """
    # The client trusts proxy environment variables (httpx default). A
    # sandbox proxy would intercept this loopback server and return a
    # non-JSON error page, so pin loopback bypass for this test only.
    for name in ("NO_PROXY", "no_proxy"):
        existing = os.environ.get(name, "")
        entries = [entry.strip() for entry in existing.split(",") if entry.strip()]
        for host in ("127.0.0.1", "localhost"):
            if host not in entries:
                entries.append(host)
        monkeypatch.setenv(name, ",".join(entries))
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self) -> None:  # noqa: N802
            body = json.dumps({"tools": []}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        client = SyncAgentMiddlewareClient(
            api_key="test-key",
            base_url=f"http://127.0.0.1:{server.server_address[1]}",
        )
        assert client.discover_tools() == []
        assert client.discover_tools() == []
        assert client.discover_tools() == []
        client.close()
        client.close()  # idempotent
        with pytest.raises(RuntimeError, match="closed"):
            client.discover_tools()
    finally:
        server.shutdown()
        server.server_close()


def test_sync_client_refuses_to_run_inside_an_event_loop() -> None:
    client = SyncAgentMiddlewareClient(api_key="test-key")

    async def inside() -> None:
        with pytest.raises(RuntimeError, match="inside an event loop"):
            client.discover_tools()

    try:
        asyncio.run(inside())
    finally:
        client.close()


def test_sync_client_close_inside_event_loop_can_be_retried() -> None:
    client = SyncAgentMiddlewareClient(
        api_key="test-key",
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"tools": []})),
    )
    owned_loop = client._loop

    async def inside() -> None:
        with pytest.raises(RuntimeError, match="inside an event loop"):
            client.close()

    try:
        asyncio.run(inside())
        assert client._loop is owned_loop
        assert owned_loop is not None and not owned_loop.is_closed()
        assert not client._client._client.is_closed
        assert client.discover_tools() == []
    finally:
        client.close()

    assert client._client._client.is_closed
    assert owned_loop is not None and owned_loop.is_closed()
    assert client._loop is None
    client.close()  # idempotent after a successful retry

    async def inside_closed() -> None:
        client.close()  # idempotent even inside a running event loop

    asyncio.run(inside_closed())


def test_sync_preflight_and_audit_reject_unbound_responses() -> None:
    """Transport fault injection must not turn an empty response into a grant."""
    paths = []

    async def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.url.path == "/v1/tools/preflight":
            assert request.headers["idempotency-key"] == "client-request"
            assert request.headers["X-AMW-Intent"] == "invalid"
            assert "intent" not in json.loads(request.content)
        return httpx.Response(200, json={})

    with SyncAgentMiddlewareClient(
        api_key="test-key",
        base_url="http://test",
        transport=httpx.MockTransport(handler),
    ) as client:
        with pytest.raises(APIError, match="invalid_tool_preflight"):
            client.preflight_tool(
                "partner.search",
                {},
                wallet_id="missing",
                permit_id="missing",
                idempotency_key="client-request",
                intent="invalid",
            )
        with pytest.raises(APIError, match="invalid_invocation_audit"):
            client.get_invocation_audit("missing")
    assert paths == ["/v1/tools/preflight", "/v1/audit/invocations/missing"]


def test_sync_stable_operation_across_restart_with_intent_outcome_and_evidence() -> None:
    identity = {
        "principal": "wallet:owner",
        "provider_target": "stripe:test-refund",
        "business_operation_id": "op.sync-stable-1",
    }
    key = request_key.for_operation(**identity)
    signed_intent = "signed-intent-grant"
    evidence_body = {
        "schema_version": "amw-evidence-v0.1",
        "observation_source": "agent_self_report",
        "verdict": "NO_EVIDENCE",
    }

    async def invoke_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["idempotency-key"] == key
        assert request.headers["X-AMW-Intent"] == signed_intent
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": key,
                "result": {
                    "content": [{"type": "text", "text": '{"ok": true}'}],
                    "structuredContent": {"ok": True},
                    "isError": False,
                    "receipt": _receipt_payload(),
                },
            },
        )

    with SyncAgentMiddlewareClient(
        api_key="test-key",
        base_url="http://test",
        transport=httpx.MockTransport(invoke_handler),
    ) as client:
        first = client.invoke_tool(
            "partner.search",
            {"query": "before-restart"},
            wallet_id="wallet-1",
            permit_id="permit-1",
            idempotency_key=key,
            intent=signed_intent,
        )
    assert first.receipt.receipt_id == "receipt-success"
    assert request_key.for_operation(**identity) == key

    async def recovery_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json=_outcome_payload())
        assert json.loads(request.content) == evidence_body
        return httpx.Response(200, json=_outcome_payload(sequence=2))

    with SyncAgentMiddlewareClient(
        api_key="test-key",
        base_url="http://test",
        transport=httpx.MockTransport(recovery_handler),
    ) as client:
        outcome = client.get_outcome("receipt-success")
        revised = client.submit_evidence("receipt-success", evidence_body)

    assert outcome["sequence"] == 1
    assert revised["sequence"] == 2


def test_sync_outcome_apis_report_feature_disabled() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"detail": "outcomes_disabled"})

    with SyncAgentMiddlewareClient(
        api_key="test-key",
        base_url="http://test",
        transport=httpx.MockTransport(handler),
    ) as client:
        with pytest.raises(APIError, match="outcomes_disabled") as get_exc:
            client.get_outcome("receipt-success")
        with pytest.raises(APIError, match="outcomes_disabled") as post_exc:
            client.submit_evidence(
                "receipt-success",
                {"schema_version": "amw-evidence-v0.1", "observation_source": "agent_self_report"},
            )

    assert get_exc.value.status_code == 404
    assert post_exc.value.status_code == 404
