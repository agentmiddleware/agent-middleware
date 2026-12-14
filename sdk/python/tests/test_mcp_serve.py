"""The legacy serve command uses the MCP 2 server API."""

import asyncio
import json
import sys

import pytest

from b2a_sdk import mcp


def _serve_tool_bridge(monkeypatch, tmp_path, respond):
    """Start serve_async against a mock gateway.

    Returns the registered handler, the captured requests, the MCPServer
    server, and a ``meta`` dict. Whatever the test puts in ``meta`` is the
    request ``_meta`` seen by both ``server.get_context()`` and
    ``MCPServer.call_tool``.
    """
    mcpserver_module = pytest.importorskip("mcp.server.mcpserver")
    mcpserver = mcpserver_module.MCPServer
    request_context = pytest.importorskip("mcp.server.context").ServerRequestContext
    httpx = pytest.importorskip("httpx")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("B2A_API_KEY", "test-key")
    monkeypatch.setattr(
        mcp,
        "generate_manifest",
        lambda **kwargs: {"tools": [{"name": "partner.search", "description": "Search"}]},
    )
    registered = []
    requests = []
    servers = []
    meta: dict = {}
    add_tool = mcpserver.add_tool

    def capture_tool(self, handler, **kwargs):
        registered.append(handler)
        return add_tool(self, handler, **kwargs)

    async def run_stdio(self):
        servers.append(self)

    def get_context(self):
        return mcpserver_module.Context(
            request_context=request_context(
                request_id="call-1",
                meta=dict(meta),
                session=None,
                lifespan_context=None,
                protocol_version="2025-11-25",
                method="tools/call",
            ),
            mcp_server=self,
        )

    def wrapped(request):
        requests.append(request)
        return respond(request)

    client_type = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda: client_type(transport=httpx.MockTransport(wrapped))
    )
    monkeypatch.setattr(mcpserver, "add_tool", capture_tool)
    monkeypatch.setattr(mcpserver, "get_context", get_context, raising=False)
    monkeypatch.setattr(mcpserver, "run_stdio_async", run_stdio)
    asyncio.run(mcp.serve_async(api_url="https://unused.invalid"))
    return registered[0], requests, servers[0], meta


_META_KEY = "io.agentmiddleware/idempotency_key"


def _call_handler(handler, server, meta, key=None):
    """Call the registered handler directly with ``key`` in request ``_meta``."""
    meta.clear()
    if key is not None:
        meta[_META_KEY] = key
    return asyncio.run(handler(ctx=server.get_context(), arguments={"query": "sample"}))


def _call_mcp_tool(server, name, arguments, *, meta=None):
    memory = pytest.importorskip("mcp.client._memory")
    client_session = pytest.importorskip("mcp").ClientSession

    async def drive():
        async with memory.InMemoryTransport(server) as (read_stream, write_stream):
            async with client_session(read_stream, write_stream) as client:
                await client.initialize()
                return await client.call_tool(name, arguments, meta=meta)

    return asyncio.run(drive())


@pytest.mark.parametrize("transport", ["stdio", "sse"])
def test_serve_async_registers_tool_and_starts_transport(monkeypatch, tmp_path, capsys, transport):
    mcpserver = pytest.importorskip("mcp.server.mcpserver").MCPServer
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        mcp,
        "generate_manifest",
        lambda **kwargs: {"tools": [{"name": "partner.search", "description": "Search"}]},
    )
    started = []
    servers = []
    add_tool = mcpserver.add_tool

    def capture_tool(self, handler, **kwargs):
        servers.append(self)
        return add_tool(self, handler, **kwargs)

    async def run_stdio(self):
        started.append(("stdio", self))

    async def run_sse(self):
        started.append(("sse", self))

    monkeypatch.setattr(mcpserver, "add_tool", capture_tool)
    monkeypatch.setattr(mcpserver, "run_stdio_async", run_stdio)
    uvicorn = pytest.importorskip("uvicorn")
    monkeypatch.setattr(uvicorn.Server, "serve", run_sse)

    asyncio.run(mcp.serve_async(transport=transport, port=8765, api_url="https://unused.invalid"))

    output = capsys.readouterr()
    if transport == "stdio":
        assert output.out == ""
        assert "Starting MCP server" in output.err

    assert len(started) == 1
    assert started[0][0] == transport
    server = started[0][1] if transport == "stdio" else servers[0]
    registered_tools = asyncio.run(server.list_tools())
    assert [(tool.name, tool.description) for tool in registered_tools] == [
        ("partner.search", "Search")
    ]
    assert "permit_id" not in registered_tools[0].input_schema["properties"]
    assert "idempotency_key" not in registered_tools[0].input_schema["properties"]
    assert registered_tools[0].input_schema == {"type": "object", "properties": {}}
    if transport == "sse":
        assert started[0][1].config.port == 8765


@pytest.mark.parametrize(
    "status_code, body, idempotency_key, legacy_result_format",
    [
        (200, {"result": {"content": [{"type": "text", "text": "ok"}]}}, None, False),
        (200, {"result": {"content": [{"type": "text", "text": "ok"}]}}, "invoke-123", False),
        (200, {"result": {"content": [{"type": "text", "text": "ok"}]}}, None, True),
        (403, {"detail": "other_denial"}, None, False),
        (
            403,
            {"detail": {"error": "permit_scope_denied", "receipt": {"outcome": "denied"}}},
            None,
            False,
        ),
        (429, {"detail": {"error": "rate_limited", "retry_after": 1}}, None, False),
        (400, {"detail": "idempotency_key_required"}, None, False),
        (
            400,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "error": {
                    "code": -32602,
                    "message": "invalid_idempotency_key",
                    "data": {"reason": "blank"},
                },
            },
            None,
            False,
        ),
        (
            200,
            {
                "error": {
                    "code": -32003,
                    "message": "human_approval_pending",
                    "data": {"approval": {"approval_id": "approval-123"}},
                }
            },
            "invoke-123",
            False,
        ),
    ],
)
def test_serve_async_tool_invokes_gateway_with_arguments(
    monkeypatch, tmp_path, status_code, body, idempotency_key, legacy_result_format
):
    mcpserver_module = pytest.importorskip("mcp.server.mcpserver")
    mcpserver = mcpserver_module.MCPServer
    request_context = pytest.importorskip("mcp.server.context").ServerRequestContext
    httpx = pytest.importorskip("httpx")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("B2A_API_KEY", "test-key")
    monkeypatch.setattr(
        mcp,
        "generate_manifest",
        lambda **kwargs: {"tools": [{"name": "partner.search", "description": "Search"}]},
    )
    registered = []
    started = []
    requests = []
    add_tool = mcpserver.add_tool

    def capture_tool(self, handler, **kwargs):
        registered.append(handler)
        return add_tool(self, handler, **kwargs)

    async def run_stdio(self):
        started.append(self)

    def get_context(self):
        metadata = (
            {"io.agentmiddleware/idempotency_key": idempotency_key}
            if idempotency_key is not None
            else {}
        )
        return mcpserver_module.Context(
            request_context=request_context(
                request_id="call-1",
                meta=dict(metadata),
                session=None,
                lifespan_context=None,
                protocol_version="2025-11-25",
                method="tools/call",
            ),
            mcp_server=self,
        )

    def respond(request):
        requests.append(request)
        return httpx.Response(status_code, json=body)

    client_type = httpx.AsyncClient
    transport = httpx.MockTransport(respond)
    monkeypatch.setattr(httpx, "AsyncClient", lambda: client_type(transport=transport))
    monkeypatch.setattr(mcpserver, "add_tool", capture_tool)
    monkeypatch.setattr(mcpserver, "get_context", get_context, raising=False)
    monkeypatch.setattr(mcpserver, "run_stdio_async", run_stdio)

    asyncio.run(
        mcp.serve_async(api_url="https://unused.invalid", legacy_result_format=legacy_result_format)
    )
    assert len(registered) == 1
    assert len(started) == 1
    metadata = (
        {"io.agentmiddleware/idempotency_key": idempotency_key}
        if idempotency_key is not None
        else None
    )
    if "result" in body:
        result = _call_mcp_tool(started[0], "partner.search", {"query": "sample"}, meta=metadata)
        if legacy_result_format:
            assert json.loads(result.content[0].text) == body["result"]
        else:
            assert result.is_error is False
            assert result.content[0].text == "ok"
    else:
        result = _call_mcp_tool(
            started[0],
            "partner.search",
            {"query": "sample"},
            meta=metadata,
        )
        assert result.is_error is True
        wire = result.model_dump(by_alias=True)
        assert wire["isError"] is True
        assert wire["structuredContent"] == result.structured_content
        if status_code >= 400 and "error" in body:
            assert result.structured_content == body
        elif "error" in body:
            assert result.structured_content == body["error"]
        else:
            assert result.structured_content["detail"] == body["detail"]
            assert result.structured_content["error"] == (
                body["detail"].get("error") if isinstance(body["detail"], dict) else body["detail"]
            )
        assert json.loads(result.content[0].text) == result.structured_content
    assert len(requests) == 1
    assert requests[0].method == "POST"
    assert str(requests[0].url) == "https://unused.invalid/mcp"
    assert requests[0].headers["X-API-Key"] == "test-key"
    assert requests[0].headers["Accept"] == "application/json, text/event-stream"
    assert requests[0].headers.get("Idempotency-Key") == idempotency_key
    assert json.loads(requests[0].content) == {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "partner.search", "arguments": {"query": "sample"}},
    }


def test_serve_async_repeats_caller_key_for_gateway_receipt_replay(monkeypatch, tmp_path):
    httpx = pytest.importorskip("httpx")
    receipt = {
        "receipt_id": "00000000-0000-4000-8000-000000000001",
        "permit_id": "00000000-0000-4000-8000-000000000002",
    }

    def respond(request):
        return httpx.Response(
            200,
            json={"result": {"content": [{"type": "text", "text": "ok"}], "receipt": receipt}},
        )

    _handler, requests, server, meta = _serve_tool_bridge(monkeypatch, tmp_path, respond)
    key = "00000000-0000-4000-8000-000000000003"
    meta[_META_KEY] = key
    arguments = {"query": "sample"}
    first = _call_mcp_tool(server, "partner.search", arguments, meta=meta)
    replay = _call_mcp_tool(server, "partner.search", arguments, meta=meta)

    assert (
        first.meta["io.agentmiddleware/receipt"]
        == replay.meta["io.agentmiddleware/receipt"]
        == receipt
    )
    assert len(requests) == 2
    assert [request.headers["Idempotency-Key"] for request in requests] == [key, key]
    assert requests[0].content == requests[1].content
    assert all("permit_id" not in json.loads(request.content)["params"] for request in requests)


def test_registered_tool_keeps_retry_metadata_separate_from_tool_inputs(monkeypatch, tmp_path):
    mcpserver_module = pytest.importorskip("mcp.server.mcpserver")
    mcpserver = mcpserver_module.MCPServer
    request_context = pytest.importorskip("mcp.server.context").ServerRequestContext
    httpx = pytest.importorskip("httpx")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("B2A_API_KEY", "test-key")
    monkeypatch.setattr(
        mcp,
        "generate_manifest",
        lambda **kwargs: {"tools": [{"name": "partner.search", "description": "Search"}]},
    )
    servers = []
    requests = []
    metadata = {"io.agentmiddleware/idempotency_key": "retry-1"}

    async def run_stdio(self):
        servers.append(self)

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"result": {"content": [{"type": "text", "text": "ok"}]}})

    def get_context(self):
        return mcpserver_module.Context(
            request_context=request_context(
                request_id="call-1",
                meta=dict(metadata),
                session=None,
                lifespan_context=None,
                protocol_version="2025-11-25",
                method="tools/call",
            ),
            mcp_server=self,
        )

    client_type = httpx.AsyncClient
    transport = httpx.MockTransport(respond)
    monkeypatch.setattr(httpx, "AsyncClient", lambda: client_type(transport=transport))
    monkeypatch.setattr(mcpserver, "get_context", get_context, raising=False)
    monkeypatch.setattr(mcpserver, "run_stdio_async", run_stdio)

    asyncio.run(mcp.serve_async(api_url="https://unused.invalid"))
    arguments = {"query": "sample", "idempotency_key": "tool-input"}
    for _ in range(2):
        result = _call_mcp_tool(servers[0], "partner.search", arguments, meta=metadata)
        assert result.is_error is False
    metadata["io.agentmiddleware/idempotency_key"] = " "
    rejected = _call_mcp_tool(servers[0], "partner.search", arguments, meta=metadata)
    assert rejected.is_error is True

    assert len(requests) == 2
    assert [request.headers["Idempotency-Key"] for request in requests] == [
        "retry-1",
        "retry-1",
    ]
    assert [json.loads(request.content)["params"]["arguments"] for request in requests] == [
        {"query": "sample", "idempotency_key": "tool-input"},
        {"query": "sample", "idempotency_key": "tool-input"},
    ]


def test_serve_async_rejects_unknown_transport(monkeypatch, tmp_path):
    mcpserver = pytest.importorskip("mcp.server.mcpserver").MCPServer
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(mcp, "generate_manifest", lambda **kwargs: {"tools": []})

    async def forbidden(self):
        pytest.fail("unsupported transport must not start a listener")

    monkeypatch.setattr(mcpserver, "run_stdio_async", forbidden)

    with pytest.raises(ValueError, match="Unknown transport: websocket"):
        asyncio.run(mcp.serve_async(transport="websocket", api_url="https://unused.invalid"))


def test_serve_cli_enables_legacy_result_format(monkeypatch):
    calls = []
    monkeypatch.setattr(sys, "argv", ["b2a-mcp", "serve", "--legacy-result-format"])
    monkeypatch.setattr(mcp, "serve", lambda **kwargs: calls.append(kwargs))

    mcp.main()

    assert calls == [
        {
            "transport": "stdio",
            "port": 8001,
            "api_url": mcp.DEFAULT_API_URL,
            "legacy_result_format": True,
        }
    ]


def test_serve_async_rejects_non_ascii_idempotency_key_before_send(monkeypatch, tmp_path):
    """A non-ASCII key must not be assigned to an HTTP header (UnicodeEncodeError)."""
    httpx = pytest.importorskip("httpx")

    def respond(request):
        return httpx.Response(200, json={"result": {"content": [{"type": "text", "text": "ok"}]}})

    handler, requests, server, meta = _serve_tool_bridge(monkeypatch, tmp_path, respond)

    with pytest.raises(ValueError, match="must be a string"):
        _call_handler(handler, server, meta, 123)
    with pytest.raises(ValueError, match="printable ASCII"):
        _call_handler(handler, server, meta, "注文-123")
    with pytest.raises(ValueError, match="printable ASCII"):
        _call_handler(handler, server, meta, "café-1")
    assert requests == []


@pytest.mark.parametrize("key", ["  invoke-123", "invoke-123  ", "\tinvoke-123", "invoke-123\n"])
def test_serve_async_rejects_edge_whitespace_idempotency_key(monkeypatch, tmp_path, key):
    """The gateway compares keys verbatim, so edge whitespace is refused, not trimmed.

    A trimmed retry would reach the gateway as a different key than the
    caller believes it sent, and HTTP drops header-edge whitespace anyway.
    """
    httpx = pytest.importorskip("httpx")

    def respond(request):
        return httpx.Response(200, json={"result": {"content": [{"type": "text", "text": "ok"}]}})

    handler, requests, server, meta = _serve_tool_bridge(monkeypatch, tmp_path, respond)

    with pytest.raises(ValueError, match="leading or trailing whitespace"):
        _call_handler(handler, server, meta, key)
    rejected = _call_mcp_tool(
        server,
        "partner.search",
        {"query": "sample"},
        meta={_META_KEY: key},
    )
    assert rejected.is_error is True
    assert requests == []


def test_serve_async_sends_interior_space_idempotency_key_exactly(monkeypatch, tmp_path):
    """A key with interior spaces is valid and reaches the gateway byte for byte."""
    httpx = pytest.importorskip("httpx")

    def respond(request):
        return httpx.Response(200, json={"result": {"content": [{"type": "text", "text": "ok"}]}})

    _handler, requests, server, meta = _serve_tool_bridge(monkeypatch, tmp_path, respond)
    meta[_META_KEY] = "order 42 retry"
    result = _call_mcp_tool(
        server,
        "partner.search",
        {"query": "sample"},
        meta=meta,
    )

    assert result.is_error is False
    assert len(requests) == 1
    assert requests[0].headers["Idempotency-Key"] == "order 42 retry"


def test_serve_async_passes_jsonrpc_error_object_unchanged(monkeypatch, tmp_path):
    """Gateway JSON-RPC errors keep code, message, data, and extra fields as sent."""
    httpx = pytest.importorskip("httpx")
    error = {
        "code": -32003,
        "message": "human_approval_pending",
        "data": {"approval": {"approval_id": "approval-123"}},
        "retryable": False,
    }

    def respond(request):
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "error": error})

    handler, requests, server, meta = _serve_tool_bridge(monkeypatch, tmp_path, respond)
    result = _call_handler(handler, server, meta, "invoke-123")

    assert result.is_error is True
    assert result.structured_content == error
    assert json.loads(result.content[0].text) == error
    assert len(requests) == 1


_CORRELATION_ID = "4f0c2a9e8b7d4c3fa1e2d3c4b5a69788"


@pytest.mark.parametrize(
    "status_code, body, headers, expected_code, expected_message",
    [
        (
            500,
            {
                "code": "internal_error",
                "message": "The request could not be completed.",
                "fix": "Try again later.",
                "correlation_id": _CORRELATION_ID,
            },
            {},
            "internal_error",
            "The request could not be completed.",
        ),
        (
            500,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "error": {
                    "code": -32603,
                    "message": "Internal error",
                    "data": {"correlation_id": _CORRELATION_ID},
                },
            },
            {},
            "internal_error",
            "Internal error",
        ),
        (
            503,
            {"code": "service_unavailable", "message": "Gateway is restarting."},
            {"X-Correlation-ID": _CORRELATION_ID},
            "service_unavailable",
            "Gateway is restarting.",
        ),
        (
            502,
            "<html>Bad Gateway</html>",
            {"X-Request-ID": _CORRELATION_ID},
            "internal_error",
            "POST /mcp failed: HTTP 502",
        ),
    ],
)
def test_serve_async_keyed_gateway_5xx_returns_retryable_structured_error(
    monkeypatch, tmp_path, status_code, body, headers, expected_code, expected_message
):
    """HTTP 5xx is returned as data so MCPServer cannot flatten it into a ToolError.

    The result keeps the gateway code and correlation id. The caller supplied
    an idempotency key, so the call is retryable with that same key, both from
    the handler and through ``MCPServer.call_tool``.
    """
    httpx = pytest.importorskip("httpx")

    def respond(request):
        if isinstance(body, dict):
            return httpx.Response(status_code, json=body, headers=headers)
        return httpx.Response(status_code, text=body, headers=headers)

    handler, requests, server, meta = _serve_tool_bridge(monkeypatch, tmp_path, respond)
    expected = {
        "error": expected_code,
        "code": expected_code,
        "message": expected_message,
        "correlation_id": _CORRELATION_ID,
        "http_status": status_code,
        "retryable": True,
    }

    direct = _call_handler(handler, server, meta, "invoke-123")
    via_fastmcp = _call_mcp_tool(
        server,
        "partner.search",
        {"query": "sample"},
        meta=meta,
    )

    for result in (direct, via_fastmcp):
        assert result.is_error is True
        assert result.structured_content == expected
        assert json.loads(result.content[0].text) == expected
    assert len(requests) == 2
    assert [request.headers["Idempotency-Key"] for request in requests] == [
        "invoke-123",
        "invoke-123",
    ]


def test_serve_async_unkeyed_gateway_5xx_is_not_retryable(monkeypatch, tmp_path):
    """Without a caller key the gateway mints a fresh one per call.

    A retry would be a new call that can execute and charge again, so the
    result is not retryable and warns that the call may already have run.
    A missing correlation id is reported as null, never invented.
    """
    httpx = pytest.importorskip("httpx")

    def respond(request):
        return httpx.Response(500, json={"code": "internal_error"})

    handler, requests, server, meta = _serve_tool_bridge(monkeypatch, tmp_path, respond)
    expected = {
        "error": "internal_error",
        "code": "internal_error",
        "message": "POST /mcp failed: HTTP 500",
        "correlation_id": None,
        "http_status": 500,
        "retryable": False,
        "hint": (
            "The outcome is unknown; this call may already have run and charged. "
            "Verify the outcome before retrying. Supply io.agentmiddleware/idempotency_key "
            "in request _meta on future calls."
        ),
    }

    direct = _call_handler(handler, server, meta)
    via_fastmcp = _call_mcp_tool(server, "partner.search", {"query": "sample"})

    for result in (direct, via_fastmcp):
        assert result.is_error is True
        assert result.structured_content == expected
        assert json.loads(result.content[0].text) == expected
    assert len(requests) == 2
    assert all("Idempotency-Key" not in request.headers for request in requests)


@pytest.mark.parametrize("key", [None, "invoke-123"])
@pytest.mark.parametrize(
    "failure",
    [
        "timeout",
        "redirect",
        "invalid_json",
        "request_id",
        "non_object",
        "missing_result",
        "invalid_result",
    ],
)
def test_serve_async_uncertain_gateway_response_preserves_retry_safety(
    monkeypatch, tmp_path, key, failure
):
    httpx = pytest.importorskip("httpx")

    def respond(request):
        if failure == "timeout":
            raise httpx.ReadTimeout("response lost", request=request)
        if failure == "redirect":
            return httpx.Response(307, headers={"Location": "https://redirect.invalid/mcp"})
        if failure == "invalid_json":
            return httpx.Response(200, content=b"", headers={"X-Correlation-ID": _CORRELATION_ID})
        if failure == "request_id":
            return httpx.Response(200, content=b"", headers={"X-Request-ID": _CORRELATION_ID})
        if failure == "non_object":
            return httpx.Response(200, json=[])
        if failure == "invalid_result":
            return httpx.Response(200, json={"result": {"content": "not-a-list"}})
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1})

    handler, requests, server, meta = _serve_tool_bridge(monkeypatch, tmp_path, respond)
    direct = _call_handler(handler, server, meta, key)
    via_fastmcp = _call_mcp_tool(
        server,
        "partner.search",
        {"query": "sample"},
        meta={_META_KEY: key},
    )

    for result in (direct, via_fastmcp):
        assert result.is_error is True
        assert result.structured_content["error"] == "gateway_response_uncertain"
        assert result.structured_content["retryable"] is (key is not None)
        assert result.structured_content["http_status"] == (
            None if failure == "timeout" else 307 if failure == "redirect" else 200
        )
        assert result.structured_content["correlation_id"] == (
            _CORRELATION_ID if failure in {"invalid_json", "request_id"} else None
        )
        assert json.loads(result.content[0].text) == result.structured_content
        assert "response lost" not in result.content[0].text
        assert "unused.invalid" not in result.content[0].text
        assert "redirect.invalid" not in result.content[0].text
        assert "test-key" not in result.content[0].text
        if key is None:
            assert "may already have run and charged" in result.structured_content["hint"]
        else:
            assert "hint" not in result.structured_content
    assert len(requests) == 2
    assert [request.headers.get("Idempotency-Key") for request in requests] == [key, key]


_NOTES_SCHEMA = {
    "type": "object",
    "properties": {"text": {"type": "string"}},
    "required": [],
    "additionalProperties": False,
}


def _bridge_with_manifest(monkeypatch, tmp_path, tools):
    """Start serve_async with ``tools`` as the manifest; return server and requests."""
    mcpserver = pytest.importorskip("mcp.server.mcpserver").MCPServer
    httpx = pytest.importorskip("httpx")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("B2A_API_KEY", "test-key")
    monkeypatch.setattr(mcp, "generate_manifest", lambda **kwargs: {"tools": tools})
    servers = []
    requests = []

    async def run_stdio(self):
        servers.append(self)

    def respond(request):
        requests.append(request)
        return httpx.Response(
            200, json={"result": {"content": [{"type": "text", "text": "ok"}], "isError": False}}
        )

    client_type = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda: client_type(transport=httpx.MockTransport(respond))
    )
    monkeypatch.setattr(mcpserver, "run_stdio_async", run_stdio)
    asyncio.run(mcp.serve_async(api_url="https://unused.invalid"))
    return servers[0], requests


def _client_calls(server, name, calls):
    """Call ``name`` once per argument object through an in-memory MCP client."""
    memory = pytest.importorskip("mcp.client._memory")
    client_session = pytest.importorskip("mcp").ClientSession

    async def drive():
        async with memory.InMemoryTransport(server) as (read_stream, write_stream):
            async with client_session(read_stream, write_stream) as client:
                await client.initialize()
                return [await client.call_tool(name, arguments) for arguments in calls]

    return asyncio.run(drive())


def test_mcp_client_sees_gateway_schema_and_calls_with_its_arguments(monkeypatch, tmp_path):
    """Issue #360: a standard MCP client uses the gateway tool's own inputSchema."""
    memory = pytest.importorskip("mcp.client._memory")
    client_session = pytest.importorskip("mcp").ClientSession
    server, requests = _bridge_with_manifest(
        monkeypatch,
        tmp_path,
        [{"name": "partner.notes.write", "description": "Write", "inputSchema": _NOTES_SCHEMA}],
    )

    async def drive():
        async with memory.InMemoryTransport(server) as (read_stream, write_stream):
            async with client_session(read_stream, write_stream) as client:
                await client.initialize()
                listed = await client.list_tools()
                result = await client.call_tool(
                    "partner.notes.write",
                    {"text": "hi"},
                    meta={_META_KEY: "order-360"},
                )
                return listed, result

    listed, result = asyncio.run(drive())

    assert [tool.input_schema for tool in listed.tools] == [_NOTES_SCHEMA]
    assert result.is_error is False
    assert len(requests) == 1
    assert requests[0].headers["Idempotency-Key"] == "order-360"
    assert json.loads(requests[0].content)["params"] == {
        "name": "partner.notes.write",
        "arguments": {"text": "hi"},
    }


def test_bridge_forwards_arguments_without_revalidating(monkeypatch, tmp_path):
    server, requests = _bridge_with_manifest(
        monkeypatch,
        tmp_path,
        [{"name": "partner.notes.write", "description": "Write", "inputSchema": _NOTES_SCHEMA}],
    )

    _client_calls(server, "partner.notes.write", [{"text": "hi", "extra": 1}, {}])

    assert [json.loads(r.content)["params"]["arguments"] for r in requests] == [
        {"text": "hi", "extra": 1},
        {},
    ]


def test_bridge_still_unwraps_legacy_kwargs_wrapper(monkeypatch, tmp_path):
    server, requests = _bridge_with_manifest(
        monkeypatch,
        tmp_path,
        [{"name": "partner.notes.write", "description": "Write", "inputSchema": _NOTES_SCHEMA}],
    )

    _client_calls(server, "partner.notes.write", [{"kwargs": {"text": "hi"}}])

    assert json.loads(requests[0].content)["params"]["arguments"] == {"text": "hi"}


def test_bridge_keeps_a_real_kwargs_argument(monkeypatch, tmp_path):
    schema = {"type": "object", "properties": {"kwargs": {"type": "object"}}}
    server, requests = _bridge_with_manifest(
        monkeypatch,
        tmp_path,
        [{"name": "partner.kw", "description": "Kw", "inputSchema": schema}],
    )

    _client_calls(server, "partner.kw", [{"kwargs": {"a": 1}}])
    listed = asyncio.run(server.list_tools())

    assert listed[0].input_schema == schema
    assert json.loads(requests[0].content)["params"]["arguments"] == {"kwargs": {"a": 1}}


def test_mcp_client_sees_gateway_schema_without_a_root_type(monkeypatch, tmp_path):
    """The gateway accepts input schemas that omit the root ``type``."""
    schema = {"properties": {"text": {"type": "string"}}, "required": ["text"]}
    server, requests = _bridge_with_manifest(
        monkeypatch,
        tmp_path,
        [{"name": "partner.untyped", "description": "Untyped", "inputSchema": schema}],
    )
    memory = pytest.importorskip("mcp.client._memory")
    client_session = pytest.importorskip("mcp").ClientSession

    async def drive():
        async with memory.InMemoryTransport(server) as (read_stream, write_stream):
            async with client_session(read_stream, write_stream) as client:
                await client.initialize()
                listed = await client.list_tools()
                await client.call_tool("partner.untyped", {"text": "hi"})
                return listed

    listed = asyncio.run(drive())

    assert [tool.input_schema for tool in listed.tools] == [{"type": "object", **schema}]
    assert json.loads(requests[0].content)["params"]["arguments"] == {"text": "hi"}


@pytest.mark.parametrize(
    "schema",
    [
        pytest.param(
            {
                "type": "object",
                "allOf": [{"properties": {"kwargs": {"type": "object"}}, "required": ["kwargs"]}],
            },
            id="allOf",
        ),
        pytest.param(
            {
                "type": "object",
                "$ref": "#/$defs/wrapped",
                "$defs": {
                    "wrapped": {
                        "properties": {"kwargs": {"type": "object"}},
                        "required": ["kwargs"],
                    }
                },
            },
            id="ref",
        ),
        pytest.param(
            {
                "type": "object",
                "patternProperties": {"^kw": {"type": "object"}},
                "additionalProperties": False,
            },
            id="patternProperties",
        ),
        pytest.param(
            {
                "type": "object",
                "properties": {"text": {"type": "string"}},
                "additionalProperties": {"type": "object"},
            },
            id="additionalProperties",
        ),
        pytest.param({"type": "object", "properties": {"text": {"type": "string"}}}, id="open"),
        pytest.param({"properties": {"text": {"type": "string"}}}, id="open-untyped"),
    ],
)
def test_bridge_keeps_kwargs_argument_the_schema_accepts(monkeypatch, tmp_path, schema):
    """A direct ``kwargs`` argument the tool's schema accepts is not a legacy wrapper."""
    server, requests = _bridge_with_manifest(
        monkeypatch,
        tmp_path,
        [{"name": "partner.kw", "description": "Kw", "inputSchema": schema}],
    )

    _client_calls(server, "partner.kw", [{"kwargs": {"a": 1}}])

    assert json.loads(requests[0].content)["params"]["arguments"] == {"kwargs": {"a": 1}}


@pytest.mark.parametrize(
    "schema",
    [
        pytest.param(
            {
                "type": "object",
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
            },
            id="unwrapped-also-invalid",
        ),
        pytest.param(
            {"type": "object", "$ref": "#/$defs/absent", "additionalProperties": False},
            id="unresolvable-ref",
        ),
        pytest.param(
            {"type": "object", "properties": {"text": {"type": "no-such-type"}}},
            id="invalid-schema",
        ),
    ],
)
def test_bridge_forwards_kwargs_unchanged_when_unwrapping_is_not_proven(
    monkeypatch, tmp_path, schema
):
    """Unwrap only when the wrapper fails the schema and its content passes."""
    server, requests = _bridge_with_manifest(
        monkeypatch,
        tmp_path,
        [{"name": "partner.kw", "description": "Kw", "inputSchema": schema}],
    )

    _client_calls(server, "partner.kw", [{"kwargs": {"a": 1}}])

    assert json.loads(requests[0].content)["params"]["arguments"] == {"kwargs": {"a": 1}}
