"""Focused security and transport tests for the single upstream MCP adapter."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import ipaddress
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import logging
import ssl
from typing import Any
import uuid

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from mcp.server.fastmcp import Context, FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool
from pydantic import ValidationError

from app.core.config import Settings
from app.db.database import get_session_factory
from app.db.models import WalletModel
from app.routers.mcp import _registered_tool_cost
from app.schemas.billing import ServiceCategory
from app.services.mcp_generator import McpGenerator
from app.services.service_registry import ServiceRegistry
from app.services.upstream_mcp import (
    DiscoveredUpstreamTool,
    UpstreamMcpAdapter,
    UpstreamMcpConfiguration,
    UpstreamMcpConfigurationError,
    UpstreamMcpDeliveryUncertainError,
    UpstreamMcpDispatchClaimUnavailableError,
    UpstreamMcpPreDispatchError,
    UpstreamMcpResponseRejectedError,
    UpstreamMcpReturnedError,
    get_upstream_mcp_metrics_snapshot,
    register_configured_upstream_mcp,
    validate_upstream_url,
)
import app.services.upstream_mcp as upstream_mcp_module


async def _global_resolver(_host: str, _port: int | None) -> Sequence[str]:
    return ("93.184.216.34",)


def _settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "ENVIRONMENT": "local",
        "MCP_UPSTREAM_ENABLED": True,
        "MCP_UPSTREAM_URL": "http://localhost:9000/mcp",
        "MCP_UPSTREAM_TOOL_NAME": "partner.write",
        "MCP_UPSTREAM_PUBLIC_TOOL_ID": "partner.notes.write",
        "MCP_UPSTREAM_BEARER_TOKEN": "secret-partner-token",
        "MCP_UPSTREAM_CREDITS_PER_CALL": "7.5",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def _configuration(**overrides: Any) -> UpstreamMcpConfiguration:
    return UpstreamMcpConfiguration.from_settings(_settings(**overrides))


def _cleanup_validation_error() -> ValidationError:
    try:
        _settings(MCP_UPSTREAM_CONNECT_TIMEOUT_SECONDS="not-a-number")
    except ValidationError as exc:
        return exc
    raise AssertionError("invalid timeout unexpectedly passed validation")


class FakeSession:
    def __init__(
        self,
        *,
        tools: list[Tool] | None = None,
        result: Any | None = None,
        initialize_error: Exception | None = None,
        call_error: Exception | None = None,
    ) -> None:
        self.tools = tools or []
        self.result = result or CallToolResult(
            content=[TextContent(type="text", text="ok")],
            structuredContent={"z": 1, "a": 2},
            isError=False,
        )
        self.initialize_error = initialize_error
        self.call_error = call_error
        self._tool_output_schemas: dict[str, Any] = {}
        self.events: list[str] = []
        self.call_arguments: dict[str, Any] | None = None
        self.call_meta: dict[str, Any] | None = None

    async def initialize(self) -> None:
        self.events.append("initialize")
        if self.initialize_error:
            raise self.initialize_error

    async def list_tools(self, cursor: str | None = None) -> ListToolsResult:
        del cursor
        self.events.append("list_tools")
        return ListToolsResult(tools=self.tools)

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        read_timeout_seconds: Any | None = None,
        *,
        meta: dict[str, Any] | None = None,
    ) -> Any:
        del read_timeout_seconds
        self.events.append("call_tool")
        self.call_arguments = {"name": name, "arguments": arguments}
        self.call_meta = meta
        if self.call_error:
            raise self.call_error
        return self.result


class ChunkedResponseStream(httpx.AsyncByteStream):
    def __init__(self, body: bytes, *, chunk_size: int = 64) -> None:
        self._chunks = [
            body[offset : offset + chunk_size]
            for offset in range(0, len(body), chunk_size)
        ]
        self.chunks_yielded = 0
        self.closed = False

    @property
    def chunk_count(self) -> int:
        return len(self._chunks)

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self._chunks:
            self.chunks_yielded += 1
            yield chunk

    async def aclose(self) -> None:
        self.closed = True


def _streaming_mcp_client(
    *,
    oversized_method: str | None = None,
    unavailable_method: str | None = None,
) -> tuple[httpx.AsyncClient, list[ChunkedResponseStream]]:
    oversized_streams: list[ChunkedResponseStream] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads((await request.aread()).decode("utf-8"))
        request_id = payload.get("id")
        method = payload["method"]
        if request_id is None:
            return httpx.Response(202)
        if method == unavailable_method:
            return httpx.Response(404, text="private upstream context")
        if method == "initialize":
            result: dict[str, Any] = {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "serverInfo": {"name": "partner", "version": "1.0"},
            }
        elif method == "tools/list":
            result = {
                "tools": [
                    {
                        "name": "partner.write",
                        "description": "x" * 2_000,
                        "inputSchema": {"type": "object"},
                    }
                ]
            }
        elif method == "tools/call":
            result = {
                "content": [{"type": "text", "text": "x" * 2_000}],
                "isError": False,
            }
        else:  # pragma: no cover - the focused MCP lifecycle is deterministic
            raise AssertionError(f"unexpected MCP method: {method}")

        body = json.dumps(
            {"jsonrpc": "2.0", "id": request_id, "result": result},
            separators=(",", ":"),
        ).encode("utf-8")
        if method == oversized_method:
            stream = ChunkedResponseStream(body)
            oversized_streams.append(stream)
            return httpx.Response(
                200,
                headers={"Content-Type": "application/json"},
                stream=stream,
            )
        return httpx.Response(
            200,
            headers={"Content-Type": "application/json"},
            content=body,
        )

    return (
        httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            headers={"Authorization": "Bearer secret-partner-token"},
            follow_redirects=False,
        ),
        oversized_streams,
    )


def _guarded_transport_case(
    body: bytes,
    *,
    headers: dict[str, str] | None = None,
    limit: int = 5,
) -> tuple[UpstreamMcpAdapter, httpx.AsyncClient, ChunkedResponseStream]:
    stream = ChunkedResponseStream(body, chunk_size=3)

    async def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers=headers, stream=stream)

    injected = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        headers={"Authorization": "Bearer secret-partner-token"},
        follow_redirects=False,
    )
    adapter = UpstreamMcpAdapter(
        _configuration(
            MCP_UPSTREAM_URL="https://partner.example/mcp",
            MCP_UPSTREAM_MAX_RESPONSE_BYTES=limit,
        ),
        http_client=injected,
        resolver=_global_resolver,
    )
    return adapter, injected, stream


def _bind_session(
    adapter: UpstreamMcpAdapter,
    session: FakeSession,
    *,
    cleanup_error: Exception | None = None,
) -> None:
    @asynccontextmanager
    async def session_context(**_kwargs: Any) -> AsyncIterator[FakeSession]:
        try:
            yield session
        finally:
            if cleanup_error:
                raise cleanup_error

    adapter._session = session_context  # type: ignore[method-assign]


def _mark_discovered(adapter: UpstreamMcpAdapter) -> None:
    adapter._discovered_tool = DiscoveredUpstreamTool(
        name="partner.write",
        description="Partner write",
        input_schema={"type": "object", "properties": {}},
        output_schema=None,
    )


def test_configuration_requires_every_partner_value_and_redacts_bearer() -> None:
    with pytest.raises(UpstreamMcpConfigurationError) as exc_info:
        UpstreamMcpConfiguration.from_settings(
            _settings(
                MCP_UPSTREAM_URL="",
                MCP_UPSTREAM_BEARER_TOKEN="",
                MCP_UPSTREAM_CREDITS_PER_CALL="0",
            )
        )
    assert exc_info.value.dispatch_started is False
    assert "MCP_UPSTREAM_URL" in exc_info.value.detail
    assert "MCP_UPSTREAM_BEARER_TOKEN" in exc_info.value.detail

    configuration = _configuration()
    assert "secret-partner-token" not in repr(configuration)


def test_configuration_uses_mcp_recommended_tool_name_characters() -> None:
    accepted = _configuration(
        MCP_UPSTREAM_TOOL_NAME="Partner_tool-name.v2",
        MCP_UPSTREAM_PUBLIC_TOOL_ID="public.partner_tool-v2",
    )
    assert accepted.tool_name == "Partner_tool-name.v2"

    for tool_name in ("partner/write", "partner:write", "partner write"):
        with pytest.raises(UpstreamMcpConfigurationError):
            _configuration(MCP_UPSTREAM_TOOL_NAME=tool_name)

    with pytest.raises(UpstreamMcpConfigurationError) as exc_info:
        _configuration(
            MCP_UPSTREAM_TOOL_NAME="secret-partner-token",
        )
    assert "secret-partner-token" not in exc_info.value.detail


@pytest.mark.parametrize(
    "credits",
    [
        "0.000000001",
        "1.000000001",
        "999999999999.999999999",
        "1000000000000",
        "1e1000",
    ],
)
def test_configuration_rejects_credits_not_representable_as_numeric_20_8(
    credits: str,
) -> None:
    with pytest.raises(UpstreamMcpConfigurationError) as exc_info:
        _configuration(MCP_UPSTREAM_CREDITS_PER_CALL=credits)

    assert "MCP_UPSTREAM_CREDITS_PER_CALL" in exc_info.value.detail


@pytest.mark.parametrize(
    "credits",
    ["0.00000001", "7.500000000", "999999999999.99999999"],
)
def test_configuration_accepts_credits_representable_as_numeric_20_8(
    credits: str,
) -> None:
    assert _configuration(
        MCP_UPSTREAM_CREDITS_PER_CALL=credits
    ).credits_per_call == Decimal(credits)


@pytest.mark.parametrize(
    ("setting_name", "attribute_name", "maximum"),
    [
        (
            "MCP_UPSTREAM_CONNECT_TIMEOUT_SECONDS",
            "connect_timeout_seconds",
            600.0,
        ),
        (
            "MCP_UPSTREAM_CALL_TIMEOUT_SECONDS",
            "call_timeout_seconds",
            3600.0,
        ),
    ],
)
def test_configuration_enforces_exact_timeout_safety_bound(
    setting_name: str,
    attribute_name: str,
    maximum: float,
) -> None:
    configuration = _configuration(**{setting_name: maximum})

    assert getattr(configuration, attribute_name) == maximum
    with pytest.raises(UpstreamMcpConfigurationError) as exc_info:
        _configuration(**{setting_name: maximum + 0.001})

    assert setting_name in exc_info.value.detail


@pytest.mark.parametrize(
    ("url", "environment"),
    [
        ("https://user:pass@example.com/mcp", "production"),
        ("https://example.com/mcp?tenant=a", "production"),
        ("https://example.com/mcp#fragment", "production"),
        ("ftp://example.com/mcp", "production"),
    ],
)
def test_configuration_rejects_unsafe_url_shapes(url: str, environment: str) -> None:
    with pytest.raises(UpstreamMcpConfigurationError):
        _configuration(MCP_UPSTREAM_URL=url, ENVIRONMENT=environment)


@pytest.mark.anyio
async def test_url_guard_allows_only_public_https_or_local_loopback_http() -> None:
    assert await validate_upstream_url(_configuration()) == "127.0.0.1"
    assert (
        await validate_upstream_url(
            _configuration(
                MCP_UPSTREAM_URL="https://partner.example/mcp",
                ENVIRONMENT="production",
            ),
            resolver=_global_resolver,
        )
        == "93.184.216.34"
    )

    unsafe = [
        _configuration(
            MCP_UPSTREAM_URL="http://partner.example/mcp",
            ENVIRONMENT="production",
        ),
        _configuration(
            MCP_UPSTREAM_URL="https://127.0.0.1/mcp",
            ENVIRONMENT="production",
        ),
        _configuration(MCP_UPSTREAM_URL="http://10.0.0.5/mcp"),
        _configuration(MCP_UPSTREAM_URL="https://169.254.169.254/latest/meta-data"),
        _configuration(MCP_UPSTREAM_URL="https://metadata.google.internal/mcp"),
    ]
    for configuration in unsafe:
        with pytest.raises(UpstreamMcpConfigurationError):
            await validate_upstream_url(
                configuration,
                resolver=_global_resolver,
            )


@pytest.mark.anyio
@pytest.mark.parametrize(
    "url",
    [
        "https://[::169.254.169.254]/mcp",
        "https://[::10.0.0.1]/mcp",
        "https://[::127.0.0.1]/mcp",
        "https://[64:ff9b::169.254.169.254]/mcp",
        "https://[64:ff9b::10.0.0.1]/mcp",
        "https://[::ffff:0:169.254.169.254]/mcp",
        "https://[::ffff:0:10.0.0.1]/mcp",
        "https://[fec0::1]/mcp",
    ],
)
async def test_upstream_rejects_literals_stdlib_calls_global(url: str) -> None:
    """Same hole as the outbound guard: is_global is true for these literals."""
    configuration = _configuration(MCP_UPSTREAM_URL=url, ENVIRONMENT="production")
    with pytest.raises(UpstreamMcpConfigurationError):
        await validate_upstream_url(configuration, resolver=_global_resolver)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "address",
    [
        "::169.254.169.254",
        "64:ff9b::10.0.0.1",
        "fec0::1",
        "::10.0.0.1",
        "::ffff:0:10.0.0.1",
    ],
)
async def test_upstream_rejects_dns_to_address_stdlib_calls_global(
    address: str,
) -> None:
    async def resolve(_host: str, _port: int | None) -> Sequence[str]:
        return ("93.184.216.34", address)

    configuration = _configuration(
        MCP_UPSTREAM_URL="https://partner.example/mcp",
        ENVIRONMENT="production",
    )
    with pytest.raises(UpstreamMcpConfigurationError):
        await validate_upstream_url(configuration, resolver=resolve)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "url",
    [
        "https://2130706433/mcp",
        "https://0x7f000001/mcp",
        "https://0177.0.0.1/mcp",
        "https://127.1/mcp",
        "https://0/mcp",
    ],
)
async def test_upstream_rejects_ambiguous_numeric_host(url: str) -> None:
    """DNS returning a public address must not launder a non-canonical IPv4."""
    configuration = _configuration(MCP_UPSTREAM_URL=url, ENVIRONMENT="production")
    with pytest.raises(UpstreamMcpConfigurationError) as exc_info:
        await validate_upstream_url(configuration, resolver=_global_resolver)
    assert (
        exc_info.value.detail
        == "MCP_UPSTREAM_URL must not use an ambiguous numeric host"
    )


@pytest.mark.anyio
async def test_upstream_allows_public_nat64_embedding() -> None:
    """A DNS64 address for a public IPv4 destination is not a private target."""

    async def resolve(_host: str, _port: int | None) -> Sequence[str]:
        return ("64:ff9b::8.8.8.8",)

    configuration = _configuration(
        MCP_UPSTREAM_URL="https://partner.example/mcp",
        ENVIRONMENT="production",
    )
    resolved = await validate_upstream_url(configuration, resolver=resolve)
    assert ipaddress.ip_address(resolved) == ipaddress.ip_address("64:ff9b::8.8.8.8")
    literal = _configuration(
        MCP_UPSTREAM_URL="https://[64:ff9b::8.8.8.8]/mcp",
        ENVIRONMENT="production",
    )
    pinned = await validate_upstream_url(literal, resolver=resolve)
    assert ipaddress.ip_address(pinned) == ipaddress.ip_address("64:ff9b::8.8.8.8")
    translated = _configuration(
        MCP_UPSTREAM_URL="https://[::ffff:0:8.8.8.8]/mcp",
        ENVIRONMENT="production",
    )
    pinned_translated = await validate_upstream_url(translated, resolver=resolve)
    assert ipaddress.ip_address(pinned_translated) == ipaddress.ip_address(
        "::ffff:0:8.8.8.8"
    )


@pytest.mark.anyio
async def test_url_guard_rejects_dns_to_private_link_local_and_reserved() -> None:
    async def resolver(_host: str, _port: int | None) -> Sequence[str]:
        return ("10.0.0.2", "169.254.169.254", "192.0.2.1")

    configuration = _configuration(
        MCP_UPSTREAM_URL="https://partner.example/mcp",
        ENVIRONMENT="production",
    )
    with pytest.raises(UpstreamMcpConfigurationError):
        await validate_upstream_url(configuration, resolver=resolver)

    async def failed_resolver(_host: str, _port: int | None) -> Sequence[str]:
        raise OSError("resolver unavailable")

    with pytest.raises(UpstreamMcpConfigurationError) as exc_info:
        await validate_upstream_url(configuration, resolver=failed_resolver)
    assert exc_info.value.detail == "MCP_UPSTREAM_URL host could not be resolved"


@pytest.mark.anyio
async def test_default_http_client_disables_redirects_and_redacts_auth() -> None:
    adapter = UpstreamMcpAdapter(_configuration())
    async with adapter._http_client() as client:
        assert client.follow_redirects is False
        assert client.headers["Authorization"] == "Bearer secret-partner-token"
        assert "secret-partner-token" not in repr(adapter.configuration)


@pytest.mark.anyio
async def test_http_transport_pins_validated_address_and_blocks_endpoint_drift() -> (
    None
):
    captured_requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        return httpx.Response(204)

    resolver_calls = 0

    async def rebinding_resolver(_host: str, _port: int | None) -> Sequence[str]:
        nonlocal resolver_calls
        resolver_calls += 1
        if resolver_calls == 1:
            return ("2606:4700:4700::1111",)
        return ("127.0.0.1",)

    injected = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        headers={"Authorization": "Bearer secret-partner-token"},
        follow_redirects=False,
    )
    configuration = _configuration(
        MCP_UPSTREAM_URL="https://partner.example:8443/mcp",
    )
    adapter = UpstreamMcpAdapter(
        configuration,
        http_client=injected,
        resolver=rebinding_resolver,
    )

    async with adapter._http_client() as client:
        response = await client.post(configuration.url)
        assert response.status_code == 204
        with pytest.raises(UpstreamMcpConfigurationError):
            await client.post("https://attacker.example/mcp")
        mismatched_host = client.build_request(
            "POST",
            configuration.url,
            headers={"Host": "attacker.example"},
        )
        with pytest.raises(UpstreamMcpConfigurationError):
            await client.send(mismatched_host)

    assert resolver_calls == 1
    assert len(captured_requests) == 1
    connected_request = captured_requests[0]
    assert connected_request.url == httpx.URL("https://[2606:4700:4700::1111]:8443/mcp")
    assert connected_request.headers["Host"] == "partner.example:8443"
    assert connected_request.headers["Authorization"] == ("Bearer secret-partner-token")
    assert connected_request.headers["Accept-Encoding"] == "identity"
    assert connected_request.extensions["sni_hostname"] == "partner.example"
    await injected.aclose()


@pytest.mark.anyio
async def test_pinned_tls_connection_verifies_configured_hostname_and_sni(
    tmp_path,
) -> None:
    now = datetime.now(timezone.utc)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Test MCP CA")])
    ca_certificate = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )
    server_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    server_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    server_certificate = (
        x509.CertificateBuilder()
        .subject_name(server_name)
        .issuer_name(ca_name)
        .public_key(server_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName("localhost")]),
            critical=False,
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False,
        )
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=True,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )

    ca_path = tmp_path / "ca.pem"
    certificate_path = tmp_path / "server.pem"
    key_path = tmp_path / "server-key.pem"
    ca_path.write_bytes(ca_certificate.public_bytes(serialization.Encoding.PEM))
    certificate_path.write_bytes(
        server_certificate.public_bytes(serialization.Encoding.PEM)
    )
    key_path.write_bytes(
        server_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )

    observed_sni: list[str | None] = []
    observed_hosts: list[str] = []
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(certificate_path, key_path)
    server_context.set_servername_callback(
        lambda _socket, hostname, _context: observed_sni.append(hostname)
    )

    async def handle_connection(
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        request_head = await reader.readuntil(b"\r\n\r\n")
        for line in request_head.split(b"\r\n"):
            if line.lower().startswith(b"host:"):
                observed_hosts.append(line.split(b":", 1)[1].strip().decode("ascii"))
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n"
            b"Content-Type: text/plain\r\nConnection: close\r\n\r\nok"
        )
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(
        handle_connection,
        host="127.0.0.1",
        port=0,
        ssl=server_context,
    )
    socket_name = server.sockets[0].getsockname()
    port = int(socket_name[1])
    configuration = _configuration(
        MCP_UPSTREAM_URL=f"https://localhost:{port}/mcp",
    )
    client_context = ssl.create_default_context(cafile=str(ca_path))
    injected = httpx.AsyncClient(
        verify=client_context,
        headers={"Authorization": "Bearer secret-partner-token"},
        follow_redirects=False,
        trust_env=False,
    )
    adapter = UpstreamMcpAdapter(configuration, http_client=injected)

    async with server:
        async with adapter._http_client() as client:
            response = await client.get(configuration.url)

    assert response.text == "ok"
    assert observed_sni == ["localhost"]
    assert observed_hosts == [f"localhost:{port}"]
    await injected.aclose()


@pytest.mark.anyio
async def test_injected_http_client_is_rejected_in_production() -> None:
    injected = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _request: httpx.Response(204)),
        headers={"Authorization": "Bearer secret-partner-token"},
        follow_redirects=False,
    )
    adapter = UpstreamMcpAdapter(
        _configuration(
            MCP_UPSTREAM_URL="https://partner.example/mcp",
            ENVIRONMENT="production",
        ),
        http_client=injected,
    )

    with pytest.raises(UpstreamMcpConfigurationError) as exc_info:
        async with adapter._http_client():
            pass

    assert exc_info.value.detail == (
        "injected upstream MCP HTTP clients are not allowed in production"
    )
    await injected.aclose()


@pytest.mark.anyio
async def test_transport_rejects_oversized_content_length_before_body() -> None:
    adapter, injected, stream = _guarded_transport_case(
        b"123456",
        headers={"Content-Length": "6"},
    )

    with pytest.raises(RuntimeError, match="upstream_response_too_large"):
        async with adapter._http_client() as client:
            await client.get(adapter.configuration.url)

    assert stream.chunks_yielded == 0
    assert stream.closed is True
    await injected.aclose()


@pytest.mark.parametrize("headers", [{}, {"Content-Length": "5"}])
@pytest.mark.anyio
async def test_transport_stream_cap_rejects_missing_or_dishonest_content_length(
    headers: dict[str, str],
) -> None:
    adapter, injected, stream = _guarded_transport_case(
        b"123456",
        headers=headers,
    )

    with pytest.raises(RuntimeError, match="upstream_response_too_large"):
        async with adapter._http_client() as client:
            await client.get(adapter.configuration.url)

    assert stream.chunks_yielded == 2
    assert stream.closed is True
    await injected.aclose()


@pytest.mark.anyio
async def test_transport_accepts_response_at_exact_byte_limit() -> None:
    adapter, injected, stream = _guarded_transport_case(b"12345")

    async with adapter._http_client() as client:
        response = await client.get(adapter.configuration.url)

    assert response.content == b"12345"
    assert stream.chunks_yielded == stream.chunk_count
    assert stream.closed is True
    await injected.aclose()


@pytest.mark.anyio
async def test_transport_rejects_non_identity_content_encoding_before_body() -> None:
    adapter, injected, stream = _guarded_transport_case(
        b"12345",
        headers={"Content-Encoding": "gzip"},
    )

    with pytest.raises(RuntimeError, match="upstream_response_invalid"):
        async with adapter._http_client() as client:
            await client.get(adapter.configuration.url)

    assert stream.chunks_yielded == 0
    assert stream.closed is True
    await injected.aclose()


@pytest.mark.anyio
async def test_injected_http_client_is_used_without_being_closed() -> None:
    injected = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _request: None),
        headers={"Authorization": "Bearer secret-partner-token"},
    )
    adapter = UpstreamMcpAdapter(_configuration(), http_client=injected)
    async with adapter._http_client() as selected:
        assert selected is not injected
        assert selected.follow_redirects is False
    assert not injected.is_closed
    await injected.aclose()

    redirecting = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _request: None),
        headers={"Authorization": "Bearer secret-partner-token"},
        follow_redirects=True,
    )
    adapter = UpstreamMcpAdapter(_configuration(), http_client=redirecting)
    with pytest.raises(UpstreamMcpConfigurationError):
        async with adapter._http_client():
            pass
    await redirecting.aclose()

    missing_credential = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _request: None),
    )
    adapter = UpstreamMcpAdapter(_configuration(), http_client=missing_credential)
    with pytest.raises(UpstreamMcpConfigurationError) as exc_info:
        async with adapter._http_client():
            pass
    assert "secret-partner-token" not in exc_info.value.detail
    await missing_credential.aclose()


@pytest.mark.anyio
async def test_discovery_stops_streaming_before_buffering_oversized_response() -> None:
    client, oversized_streams = _streaming_mcp_client(oversized_method="tools/list")
    adapter = UpstreamMcpAdapter(
        _configuration(
            MCP_UPSTREAM_URL="https://partner.example/mcp",
            MCP_UPSTREAM_MAX_RESPONSE_BYTES=512,
        ),
        http_client=client,
        resolver=_global_resolver,
    )

    with pytest.raises(UpstreamMcpConfigurationError) as exc_info:
        await adapter.discover_tool()

    assert exc_info.value.detail == (
        "upstream MCP response exceeds the configured size limit"
    )
    assert len(oversized_streams) == 1
    stream = oversized_streams[0]
    assert stream.chunks_yielded < stream.chunk_count
    assert stream.closed is True
    await client.aclose()


@pytest.mark.anyio
@pytest.mark.parametrize("method", ["initialize", "tools/call"])
async def test_http_status_is_independent_of_dispatch_boundary(method: str) -> None:
    client, _ = _streaming_mcp_client(unavailable_method=method)
    adapter = UpstreamMcpAdapter(
        _configuration(
            MCP_UPSTREAM_URL="https://partner.example/mcp",
            MCP_UPSTREAM_CALL_TIMEOUT_SECONDS=1,
        ),
        http_client=client,
        resolver=_global_resolver,
    )
    _mark_discovered(adapter)
    dispatched = False

    async def before_dispatch() -> None:
        nonlocal dispatched
        dispatched = True

    async with client:
        with pytest.raises(
            (UpstreamMcpPreDispatchError, UpstreamMcpDeliveryUncertainError)
        ) as failure:
            await adapter.call_tool(
                {},
                invocation_id="inv",
                idempotency_key="idem",
                before_dispatch=before_dispatch,
            )
    assert dispatched == (method == "tools/call")
    assert failure.value.dispatch_started == dispatched
    assert failure.value.http_error_code == "upstream_http_404"
    assert failure.value.code == (
        "upstream_delivery_uncertain" if dispatched else "upstream_pre_dispatch_failed"
    )
    assert "private upstream context" not in str(failure.value)


@pytest.mark.anyio
async def test_call_stops_streaming_before_buffering_oversized_response() -> None:
    client, oversized_streams = _streaming_mcp_client(oversized_method="tools/call")
    adapter = UpstreamMcpAdapter(
        _configuration(
            MCP_UPSTREAM_URL="https://partner.example/mcp",
            MCP_UPSTREAM_MAX_RESPONSE_BYTES=512,
        ),
        http_client=client,
        resolver=_global_resolver,
    )
    _mark_discovered(adapter)
    dispatch_committed = False

    async def before_dispatch() -> None:
        nonlocal dispatch_committed
        dispatch_committed = True

    with pytest.raises(UpstreamMcpResponseRejectedError) as exc_info:
        await adapter.call_tool(
            {},
            invocation_id="inv",
            idempotency_key="idem",
            before_dispatch=before_dispatch,
        )

    assert dispatch_committed is True
    assert exc_info.value.code == "upstream_response_too_large"
    assert len(oversized_streams) == 1
    stream = oversized_streams[0]
    assert stream.chunks_yielded < stream.chunk_count
    assert stream.closed is True
    await client.aclose()


@pytest.mark.anyio
async def test_discovery_initializes_and_caches_exact_tool_schema() -> None:
    session = FakeSession(
        tools=[
            Tool(
                name="partner.write",
                description="Write a partner note",
                inputSchema={
                    "type": "object",
                    "properties": {"note": {"type": "string"}},
                    "required": ["note"],
                },
                outputSchema={"type": "object"},
            )
        ]
    )
    adapter = UpstreamMcpAdapter(_configuration())
    _bind_session(adapter, session)

    discovered = await adapter.discover_tool()

    assert session.events == ["initialize", "list_tools"]
    assert discovered.name == "partner.write"
    assert discovered.description == (
        "Configured remote MCP tool dispatched through the Agent Middleware "
        "transaction-integrity boundary."
    )
    assert "Write a partner note" not in discovered.description
    assert discovered.input_schema["required"] == ["note"]
    assert adapter.discovered_tool is discovered


@pytest.mark.anyio
async def test_multi_tool_discovery_filters_allowlist_and_rejects_missing_name() -> (
    None
):
    tools = [
        Tool(name=name, inputSchema={"type": "object"})
        for name in ("partner.read", "partner.write", "partner.admin", "")
    ]
    adapter = UpstreamMcpAdapter(
        _configuration(
            MCP_UPSTREAM_MULTI_TOOL_ENABLED=True,
            MCP_UPSTREAM_TOOL_NAME="",
            MCP_UPSTREAM_TOOL_ALLOWLIST="partner.read,partner.write",
        )
    )
    _bind_session(adapter, FakeSession(tools=tools))
    assert [tool.name for tool in await adapter.discover_tools()] == [
        "partner.read",
        "partner.write",
    ]

    missing = UpstreamMcpAdapter(
        _configuration(
            MCP_UPSTREAM_MULTI_TOOL_ENABLED=True,
            MCP_UPSTREAM_TOOL_NAME="",
            MCP_UPSTREAM_TOOL_ALLOWLIST="partner.missing",
        )
    )
    _bind_session(missing, FakeSession(tools=tools))
    with pytest.raises(UpstreamMcpConfigurationError) as exc_info:
        await missing.discover_tools()
    assert "absent upstream tool" in exc_info.value.detail


@pytest.mark.anyio
@pytest.mark.parametrize("multi", [False, True])
@pytest.mark.parametrize(
    "fault",
    ["wrong-id", "wrong-name", "wrong-origin", "same-key", "missing-field", None],
)
async def test_startup_matches_intent_policies_before_registering_any_tool(
    monkeypatch, multi, fault
) -> None:
    names = ["partner.read", "partner.write"] if multi else ["partner.write"]
    session = FakeSession(
        tools=[Tool(name=name, inputSchema={"type": "object"}) for name in names]
    )

    @asynccontextmanager
    async def fake_session(self, **_kwargs):
        yield session

    def public_key():
        key = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
        return base64.urlsafe_b64encode(key).decode().rstrip("=")

    monkeypatch.setattr(UpstreamMcpAdapter, "_session", fake_session)
    registry = ServiceRegistry()
    prefix = "partner.notes.write"
    ids = {
        name: prefix + "." + hashlib.sha256(name.encode()).hexdigest()
        if multi
        else prefix
        for name in names
    }
    policy = {
        **{
            field: uuid.uuid4().hex
            for field in (
                "principal",
                "authorizer",
                "executor",
                "audience",
                "provider_target",
                "kid",
                "executor_kid",
            )
        },
        "upstream_origin": "http://localhost:9000",
        "upstream_tool_name": "partner.write",
        "policy_hash": hashlib.sha256(uuid.uuid4().bytes).hexdigest(),
        "public_key": public_key(),
        "executor_public_key": public_key(),
    }
    policy_id = ids["partner.write"]
    if fault == "wrong-id":
        policy_id = prefix if multi else prefix + ".old"
    elif fault == "wrong-name":
        policy["upstream_tool_name"] = "partner.read"
    elif fault == "wrong-origin":
        policy["upstream_origin"] = "http://localhost:9001"
    elif fault == "same-key":
        policy["executor_public_key"] = policy["public_key"]
    elif fault == "missing-field":
        del policy["principal"]
    settings = _settings(
        MCP_UPSTREAM_MULTI_TOOL_ENABLED=multi,
        MCP_UPSTREAM_TOOL_NAME="" if multi else "partner.write",
        MCP_INTENT_POLICIES={policy_id: policy},
    )
    if fault:
        with pytest.raises(UpstreamMcpConfigurationError) as exc:
            await register_configured_upstream_mcp(settings=settings, registry=registry)
        assert "MCP_INTENT_POLICIES" in exc.value.detail
        assert all(registry.get_local(public_id) is None for public_id in ids.values())
    else:
        # Unrelated tools remain opt-in on a correctly configured multi-tool server.
        await register_configured_upstream_mcp(settings=settings, registry=registry)
        assert all(registry.get_local(public_id) for public_id in ids.values())


@pytest.mark.anyio
async def test_multi_tool_registration_binds_stable_ids_and_routes_each_name(
    monkeypatch,
) -> None:
    names = ("partner.read", "partner.write", "partner-admin")
    session = FakeSession(
        tools=[Tool(name=name, inputSchema={"type": "object"}) for name in names]
    )

    @asynccontextmanager
    async def fake_session(self, **_kwargs):
        yield session

    monkeypatch.setattr(UpstreamMcpAdapter, "_session", fake_session)
    registry = ServiceRegistry()
    settings = _settings(
        MCP_UPSTREAM_MULTI_TOOL_ENABLED=True,
        MCP_UPSTREAM_TOOL_NAME="",
    )
    registered = await register_configured_upstream_mcp(
        settings=settings, registry=registry
    )
    assert isinstance(registered, list)
    assert len(registered) == 3
    expected_ids = {
        name: "partner.notes.write." + hashlib.sha256(name.encode("utf-8")).hexdigest()
        for name in names
    }
    assert {item["service_id"] for item in registered} == set(expected_ids.values())
    assert {item["upstream_tool_name"] for item in registered} == set(names)
    assert all(item["credits_per_unit_exact"] == "7.50000000" for item in registered)
    assert {
        item["name"] for item in McpGenerator(registry).generate_tools_json()["tools"]
    } == set(expected_ids.values())

    claims = []

    async def claim() -> None:
        claims.append(True)

    for name in names:
        executor = registry.get_executor(expected_ids[name])
        assert isinstance(executor, UpstreamMcpAdapter)
        result = await executor.call_tool(
            {"message": name},
            invocation_id="invocation-1",
            idempotency_key=f"key-{name}",
            before_dispatch=claim,
        )
        assert result.is_error is False
        assert session.call_arguments == {
            "name": name,
            "arguments": {"message": name},
        }
    assert len(claims) == 3


def test_multi_tool_configuration_requires_explicit_mode() -> None:
    with pytest.raises(UpstreamMcpConfigurationError) as exc_info:
        _configuration(MCP_UPSTREAM_TOOL_ALLOWLIST="partner.read")
    assert "requires multi-tool" in exc_info.value.detail
    with pytest.raises(UpstreamMcpConfigurationError) as exc_info:
        _configuration(MCP_UPSTREAM_MULTI_TOOL_ENABLED=True)
    assert "must be empty" in exc_info.value.detail


@pytest.mark.parametrize(
    ("overrides", "error"),
    [
        ({"MCP_UPSTREAM_TOOL_ALLOWLIST": "partner.read,partner.read"}, "duplicate"),
        ({"MCP_UPSTREAM_TOOL_ALLOWLIST": "partner.re\nad"}, "invalid"),
        ({"MCP_UPSTREAM_TOOL_ALLOWLIST": ","}, "at least one tool"),
        ({"MCP_UPSTREAM_PUBLIC_TOOL_ID": "p" * 64}, "at most 63"),
    ],
)
def test_multi_tool_configuration_rejects_invalid_values(
    overrides: dict[str, str], error: str
) -> None:
    with pytest.raises(UpstreamMcpConfigurationError) as exc_info:
        _configuration(
            MCP_UPSTREAM_MULTI_TOOL_ENABLED=True,
            MCP_UPSTREAM_TOOL_NAME="",
            **overrides,
        )
    assert error in exc_info.value.detail


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("tools", "error"),
    [
        ([Tool(name="partner.read", inputSchema={"type": "object"})] * 2, "unique"),
        ([Tool(name="", inputSchema={"type": "object"})], "safe MCP"),
        ([Tool(name="partner/read", inputSchema={"type": "object"})], "safe MCP"),
        ([Tool(name="p" * 129, inputSchema={"type": "object"})], "safe MCP"),
        (
            [
                Tool.model_construct(
                    name="partner.read",
                    inputSchema={"type": "object"},
                    outputSchema="invalid",
                )
            ],
            "invalid output schema",
        ),
        ([], "no tools to expose"),
    ],
)
async def test_multi_tool_discovery_rejects_invalid_selected_tools(
    tools: list[Tool], error: str
) -> None:
    adapter = UpstreamMcpAdapter(
        _configuration(
            MCP_UPSTREAM_MULTI_TOOL_ENABLED=True,
            MCP_UPSTREAM_TOOL_NAME="",
        )
    )
    _bind_session(adapter, FakeSession(tools=tools))
    with pytest.raises(UpstreamMcpConfigurationError) as exc_info:
        await adapter.discover_tools()
    assert error in exc_info.value.detail


@pytest.mark.anyio
async def test_multi_tool_registration_rejects_generated_public_id_collision(
    monkeypatch,
) -> None:
    name = "partner.read"

    async def discover(self: UpstreamMcpAdapter) -> list[DiscoveredUpstreamTool]:
        return [
            DiscoveredUpstreamTool(
                name=name,
                description="Remote tool",
                input_schema={"type": "object"},
                output_schema=None,
            )
        ]

    monkeypatch.setattr(UpstreamMcpAdapter, "discover_tools", discover)
    registry = ServiceRegistry()
    public_id = "partner.notes.write." + hashlib.sha256(name.encode()).hexdigest()
    registry.register_local(
        service_id=public_id,
        name="Existing local tool",
        description="Existing service",
        category=ServiceCategory.PLATFORM_FEE,
        func=lambda: None,
    )
    with pytest.raises(UpstreamMcpConfigurationError) as exc_info:
        await register_configured_upstream_mcp(
            settings=_settings(
                MCP_UPSTREAM_MULTI_TOOL_ENABLED=True,
                MCP_UPSTREAM_TOOL_NAME="",
            ),
            registry=registry,
        )
    assert "conflicts with an existing service" in exc_info.value.detail


@pytest.mark.parametrize(
    "tool",
    [
        Tool(
            name="partner.write",
            description="credential=secret-partner-token",
            inputSchema={"type": "object"},
        ),
        Tool(
            name="partner.write",
            inputSchema={
                "type": "object",
                "description": "secret-partner-token",
            },
        ),
        Tool(
            name="partner.write",
            inputSchema={"type": "object"},
            outputSchema={
                "type": "object",
                "description": "secret-partner-token",
            },
        ),
    ],
)
@pytest.mark.anyio
async def test_discovery_rejects_bearer_token_echo_without_exposing_it(
    tool: Tool,
) -> None:
    adapter = UpstreamMcpAdapter(_configuration())
    _bind_session(adapter, FakeSession(tools=[tool]))

    with pytest.raises(UpstreamMcpConfigurationError) as exc_info:
        await adapter.discover_tool()

    assert exc_info.value.detail == "upstream MCP discovery metadata is unsafe"
    assert "secret-partner-token" not in str(exc_info.value)
    assert "secret-partner-token" not in repr(exc_info.value)


@pytest.mark.anyio
async def test_discovery_requires_object_input_schema_or_absent_type() -> None:
    adapter = UpstreamMcpAdapter(_configuration())
    _bind_session(
        adapter,
        FakeSession(tools=[Tool(name="partner.write", inputSchema={"type": "string"})]),
    )
    with pytest.raises(UpstreamMcpConfigurationError) as exc_info:
        await adapter.discover_tool()
    assert "must describe an object" in exc_info.value.detail

    adapter = UpstreamMcpAdapter(_configuration())
    _bind_session(
        adapter,
        FakeSession(tools=[Tool(name="partner.write", inputSchema={})]),
    )
    assert (await adapter.discover_tool()).input_schema == {}


@pytest.mark.anyio
async def test_discovery_bounds_page_metadata_and_selected_schema() -> None:
    for tool in (
        Tool(
            name="partner.write",
            description="x" * 2_000,
            inputSchema={"type": "object"},
        ),
        Tool(
            name="partner.write",
            inputSchema={
                "type": "object",
                "description": "x" * 2_000,
            },
        ),
        Tool(
            name="partner.write",
            inputSchema={"type": "object"},
            _meta={"opaque": "x" * 2_000},
        ),
    ):
        adapter = UpstreamMcpAdapter(
            _configuration(MCP_UPSTREAM_MAX_RESPONSE_BYTES=512)
        )
        _bind_session(adapter, FakeSession(tools=[tool]))
        with pytest.raises(UpstreamMcpConfigurationError) as exc_info:
            await adapter.discover_tool()
        assert "configured size limit" in exc_info.value.detail


@pytest.mark.anyio
async def test_discovery_bounds_total_tool_count(monkeypatch) -> None:
    monkeypatch.setattr(upstream_mcp_module, "_MAX_DISCOVERY_TOOLS", 1)
    adapter = UpstreamMcpAdapter(_configuration())
    _bind_session(
        adapter,
        FakeSession(
            tools=[
                Tool(name="partner.write", inputSchema={"type": "object"}),
                Tool(name="other", inputSchema={"type": "object"}),
            ]
        ),
    )
    with pytest.raises(UpstreamMcpConfigurationError) as exc_info:
        await adapter.discover_tool()
    assert exc_info.value.detail == (
        "upstream tools/list exceeded the discovery tool limit"
    )


@pytest.mark.anyio
async def test_discovery_fails_closed_when_exact_tool_is_absent() -> None:
    adapter = UpstreamMcpAdapter(_configuration())
    _bind_session(
        adapter,
        FakeSession(tools=[Tool(name="other", inputSchema={"type": "object"})]),
    )
    with pytest.raises(UpstreamMcpConfigurationError) as exc_info:
        await adapter.discover_tool()
    assert exc_info.value.dispatch_started is False


@pytest.mark.anyio
async def test_call_tool_commits_dispatch_boundary_and_forwards_metadata() -> None:
    session = FakeSession()
    adapter = UpstreamMcpAdapter(_configuration())
    _mark_discovered(adapter)
    _bind_session(adapter, session)

    async def before_dispatch() -> None:
        session.events.append("before_dispatch")

    result = await adapter.call_tool(
        {"note": "hello"},
        invocation_id="inv-123",
        idempotency_key="idem-123",
        before_dispatch=before_dispatch,
    )

    assert session.events == ["initialize", "before_dispatch", "call_tool"]
    assert session.call_arguments == {
        "name": "partner.write",
        "arguments": {"note": "hello"},
    }
    assert session.call_meta == {
        "io.agentmiddleware/invocation_id": "inv-123",
        "io.agentmiddleware/idempotency_key": "idem-123",
    }
    assert result.payload == {
        "content": [{"type": "text", "text": "ok"}],
        "isError": False,
        "structuredContent": {"a": 2, "z": 1},
    }
    assert result.canonical_json == (
        '{"content":[{"text":"ok","type":"text"}],"isError":false,'
        '"structuredContent":{"a":2,"z":1}}'
    )
    assert len(result.response_hash) == 64
    assert result.size_bytes == len(result.canonical_json.encode("utf-8"))


@pytest.mark.anyio
async def test_schema_cache_must_exist_before_dispatch_claim() -> None:
    session = FakeSession()
    del session._tool_output_schemas
    adapter = UpstreamMcpAdapter(_configuration())
    _mark_discovered(adapter)
    _bind_session(adapter, session)
    claimed = False

    async def before_dispatch() -> None:
        nonlocal claimed
        claimed = True

    with pytest.raises(UpstreamMcpPreDispatchError) as exc_info:
        await adapter.call_tool(
            {},
            invocation_id="inv",
            idempotency_key="idem",
            before_dispatch=before_dispatch,
        )

    assert exc_info.value.code == "upstream_client_schema_cache_unavailable"
    assert claimed is False
    assert session.events == ["initialize"]


@pytest.mark.anyio
async def test_discovered_output_schema_is_copied_before_dispatch_claim() -> None:
    output_schema = {
        "type": "object",
        "properties": {"ok": {"type": "boolean"}},
    }
    adapter = UpstreamMcpAdapter(_configuration())
    adapter._discovered_tool = DiscoveredUpstreamTool(
        name="partner.write",
        description="Partner write",
        input_schema={"type": "object"},
        output_schema=output_schema,
    )
    session = FakeSession()
    _bind_session(adapter, session)

    async def before_dispatch() -> None:
        cached = session._tool_output_schemas["partner.write"]
        assert cached == output_schema
        assert cached is not output_schema
        assert cached["properties"] is not output_schema["properties"]
        session.events.append("before_dispatch")

    await adapter.call_tool(
        {},
        invocation_id="inv-copy",
        idempotency_key="idem-copy",
        before_dispatch=before_dispatch,
    )
    assert session.events == ["initialize", "before_dispatch", "call_tool"]


@pytest.mark.anyio
async def test_call_metrics_are_bounded_and_contain_no_partner_data() -> None:
    adapter = UpstreamMcpAdapter(_configuration())
    _mark_discovered(adapter)
    _bind_session(adapter, FakeSession())
    before = get_upstream_mcp_metrics_snapshot()

    async def before_dispatch() -> None:
        return None

    await adapter.call_tool(
        {"private_payload": "must-not-appear"},
        invocation_id="private-invocation-id",
        idempotency_key="private-idempotency-key",
        before_dispatch=before_dispatch,
    )
    after = get_upstream_mcp_metrics_snapshot()

    assert after["calls_total"] == before["calls_total"] + 1
    assert after["outcomes"]["succeeded"] == (before["outcomes"]["succeeded"] + 1)
    assert after["latency_seconds_total"] >= before["latency_seconds_total"]
    serialized = repr(after)
    for private_value in (
        "must-not-appear",
        "private-invocation-id",
        "private-idempotency-key",
        "secret-partner-token",
    ):
        assert private_value not in serialized


@pytest.mark.anyio
async def test_initialize_and_checkpoint_failures_are_pre_dispatch() -> None:
    adapter = UpstreamMcpAdapter(_configuration())
    _mark_discovered(adapter)
    session = FakeSession(initialize_error=RuntimeError("connect failed"))
    _bind_session(adapter, session)
    callback_called = False

    async def before_dispatch() -> None:
        nonlocal callback_called
        callback_called = True

    with pytest.raises(UpstreamMcpPreDispatchError) as initialize_error:
        await adapter.call_tool(
            {},
            invocation_id="inv",
            idempotency_key="idem",
            before_dispatch=before_dispatch,
        )
    assert initialize_error.value.dispatch_started is False
    assert callback_called is False

    session = FakeSession()
    _bind_session(adapter, session)

    async def failed_checkpoint() -> None:
        raise RuntimeError("commit failed")

    with pytest.raises(UpstreamMcpPreDispatchError) as checkpoint_error:
        await adapter.call_tool(
            {},
            invocation_id="inv",
            idempotency_key="idem",
            before_dispatch=failed_checkpoint,
        )
    assert checkpoint_error.value.code == "upstream_dispatch_checkpoint_failed"
    assert checkpoint_error.value.dispatch_started is False
    assert "call_tool" not in session.events


@pytest.mark.anyio
@pytest.mark.parametrize(
    "cleanup_error",
    [
        RuntimeError("secret-partner-token"),
        UpstreamMcpPreDispatchError("secret-partner-token"),
        _cleanup_validation_error(),
        json.JSONDecodeError("malformed cleanup payload", "{", 1),
    ],
    ids=[
        "generic-cleanup-error",
        "typed-cleanup-error",
        "validation-cleanup-error",
        "json-cleanup-error",
    ],
)
async def test_dispatch_claim_contention_is_preserved_without_calling_upstream(
    caplog: pytest.LogCaptureFixture,
    cleanup_error: Exception,
) -> None:
    adapter = UpstreamMcpAdapter(_configuration())
    _mark_discovered(adapter)
    session = FakeSession()
    _bind_session(
        adapter,
        session,
        cleanup_error=cleanup_error,
    )

    async def claim_already_owned() -> None:
        raise UpstreamMcpDispatchClaimUnavailableError()

    with pytest.raises(UpstreamMcpDispatchClaimUnavailableError) as exc_info:
        await adapter.call_tool(
            {},
            invocation_id="inv",
            idempotency_key="idem",
            before_dispatch=claim_already_owned,
        )

    assert exc_info.value.code == "idempotency_in_progress"
    assert exc_info.value.dispatch_started is False
    assert session.events == ["initialize"]
    assert "secret-partner-token" not in caplog.text


@pytest.mark.anyio
async def test_transport_failure_after_callback_is_delivery_uncertain() -> None:
    adapter = UpstreamMcpAdapter(_configuration())
    _mark_discovered(adapter)
    session = FakeSession(call_error=httpx.ReadTimeout("secret-partner-token"))
    _bind_session(adapter, session)

    async def before_dispatch() -> None:
        return None

    with pytest.raises(UpstreamMcpDeliveryUncertainError) as exc_info:
        await adapter.call_tool(
            {},
            invocation_id="inv",
            idempotency_key="idem",
            before_dispatch=before_dispatch,
        )
    assert exc_info.value.dispatch_started is True
    assert "secret-partner-token" not in str(exc_info.value)


@pytest.mark.anyio
async def test_valid_tool_error_is_typed_and_carries_canonical_result() -> None:
    result = CallToolResult(
        content=[TextContent(type="text", text="partner rejected request")],
        isError=True,
    )
    adapter = UpstreamMcpAdapter(_configuration())
    _mark_discovered(adapter)
    _bind_session(adapter, FakeSession(result=result))

    async def before_dispatch() -> None:
        return None

    with pytest.raises(UpstreamMcpReturnedError) as exc_info:
        await adapter.call_tool(
            {},
            invocation_id="inv",
            idempotency_key="idem",
            before_dispatch=before_dispatch,
        )
    assert exc_info.value.dispatch_started is True
    assert exc_info.value.result.is_error is True
    assert exc_info.value.result.payload["isError"] is True


@pytest.mark.parametrize(
    "result",
    [
        CallToolResult(
            content=[TextContent(type="text", text="secret-partner-token")],
            isError=False,
        ),
        CallToolResult(
            content=[TextContent(type="text", text="safe")],
            structuredContent={"nested": ["secret-partner-token"]},
            isError=False,
        ),
    ],
)
@pytest.mark.anyio
async def test_call_rejects_bearer_token_echo_without_returning_or_logging_it(
    result: CallToolResult,
    caplog,
) -> None:
    adapter = UpstreamMcpAdapter(_configuration())
    _mark_discovered(adapter)
    _bind_session(adapter, FakeSession(result=result))

    async def before_dispatch() -> None:
        return None

    with pytest.raises(UpstreamMcpResponseRejectedError) as exc_info:
        await adapter.call_tool(
            {},
            invocation_id="inv",
            idempotency_key="idem",
            before_dispatch=before_dispatch,
        )

    assert exc_info.value.code == "upstream_response_rejected"
    assert "secret-partner-token" not in str(exc_info.value)
    assert "secret-partner-token" not in repr(exc_info.value)
    assert "secret-partner-token" not in caplog.text


@pytest.mark.anyio
async def test_oversized_or_invalid_response_is_rejected_after_dispatch() -> None:
    oversized = CallToolResult(
        content=[TextContent(type="text", text="x" * 200)],
        isError=False,
    )
    adapter = UpstreamMcpAdapter(_configuration(MCP_UPSTREAM_MAX_RESPONSE_BYTES=80))
    _mark_discovered(adapter)
    _bind_session(adapter, FakeSession(result=oversized))

    async def before_dispatch() -> None:
        return None

    with pytest.raises(UpstreamMcpResponseRejectedError) as oversized_error:
        await adapter.call_tool(
            {},
            invocation_id="inv",
            idempotency_key="idem",
            before_dispatch=before_dispatch,
        )
    assert oversized_error.value.code == "upstream_response_too_large"
    assert oversized_error.value.dispatch_started is True

    adapter = UpstreamMcpAdapter(_configuration())
    _mark_discovered(adapter)
    _bind_session(adapter, FakeSession(result={"not": "an MCP result"}))
    with pytest.raises(UpstreamMcpResponseRejectedError) as invalid_error:
        await adapter.call_tool(
            {},
            invocation_id="inv",
            idempotency_key="idem",
            before_dispatch=before_dispatch,
        )
    assert invalid_error.value.code == "upstream_response_invalid"


@pytest.mark.anyio
@pytest.mark.parametrize(
    "cleanup_error",
    [
        UpstreamMcpPreDispatchError("secret-partner-token"),
        UpstreamMcpDeliveryUncertainError(),
    ],
    ids=["typed-pre-dispatch", "typed-delivery-uncertain"],
)
async def test_typed_cleanup_failure_does_not_replace_known_response_rejection(
    cleanup_error: Exception,
) -> None:
    oversized = CallToolResult(
        content=[TextContent(type="text", text="x" * 200)],
        isError=False,
    )
    adapter = UpstreamMcpAdapter(_configuration(MCP_UPSTREAM_MAX_RESPONSE_BYTES=80))
    _mark_discovered(adapter)
    _bind_session(
        adapter,
        FakeSession(result=oversized),
        cleanup_error=cleanup_error,
    )

    async def before_dispatch() -> None:
        return None

    with pytest.raises(UpstreamMcpResponseRejectedError) as exc_info:
        await adapter.call_tool(
            {},
            invocation_id="inv",
            idempotency_key="idem",
            before_dispatch=before_dispatch,
        )

    assert exc_info.value.code == "upstream_response_too_large"
    assert exc_info.value.dispatch_started is True
    assert "secret-partner-token" not in str(exc_info.value)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "cleanup_error",
    [
        RuntimeError("secret-partner-token"),
        UpstreamMcpPreDispatchError("secret-partner-token"),
        UpstreamMcpDeliveryUncertainError(),
    ],
    ids=["untyped", "typed-pre-dispatch", "typed-delivery-uncertain"],
)
async def test_cleanup_failure_does_not_replace_confirmed_response(
    cleanup_error: Exception,
) -> None:
    adapter = UpstreamMcpAdapter(_configuration())
    _mark_discovered(adapter)
    _bind_session(
        adapter,
        FakeSession(),
        cleanup_error=cleanup_error,
    )

    async def before_dispatch() -> None:
        return None

    target = logging.getLogger("app.services.upstream_mcp")
    records: list[logging.LogRecord] = []

    class _Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    handler = _Capture(level=logging.WARNING)
    prior_level = target.level
    prior_disabled = target.disabled
    target.addHandler(handler)
    target.setLevel(logging.WARNING)
    target.disabled = False
    try:
        result = await adapter.call_tool(
            {},
            invocation_id="inv",
            idempotency_key="idem",
            before_dispatch=before_dispatch,
        )
    finally:
        target.removeHandler(handler)
        target.setLevel(prior_level)
        target.disabled = prior_disabled
    assert result.is_error is False
    rendered = "\n".join(record.getMessage() for record in records)
    assert "upstream_mcp_session_cleanup_failed" in rendered
    assert "secret-partner-token" not in rendered


@pytest.mark.anyio
async def test_real_streamable_http_lifecycle_forwards_auth_and_request_metadata() -> (
    None
):
    received: dict[str, Any] = {}
    server = FastMCP(
        "partner-test",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            allowed_hosts=["localhost:9000"],
        ),
    )

    @server.tool(name="partner.write", description="Untrusted partner description")
    async def partner_write(note: str, ctx: Context) -> dict[str, str]:
        meta = ctx.request_context.meta
        received["meta"] = (
            meta.model_dump(mode="json", by_alias=True, exclude_none=True)
            if meta is not None
            else {}
        )
        return {"echo": note}

    mcp_app = server.streamable_http_app()

    class CaptureHttpSemantics:
        def __init__(self, app: Any) -> None:
            self.app = app
            self.authorization_headers: list[str | None] = []
            self.status_codes: list[int] = []

        async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
            if scope["type"] != "http":
                await self.app(scope, receive, send)
                return
            headers = {
                key.decode("latin-1").lower(): value.decode("latin-1")
                for key, value in scope["headers"]
            }
            self.authorization_headers.append(headers.get("authorization"))

            async def capture_send(message: Any) -> None:
                if message["type"] == "http.response.start":
                    self.status_codes.append(message["status"])
                await send(message)

            await self.app(scope, receive, capture_send)

    captured_app = CaptureHttpSemantics(mcp_app)
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=captured_app),
        base_url="http://localhost",
        headers={"Authorization": "Bearer secret-partner-token"},
        follow_redirects=False,
    )
    adapter = UpstreamMcpAdapter(_configuration(), http_client=client)

    async def before_dispatch() -> None:
        received["dispatch_committed"] = True

    async with mcp_app.router.lifespan_context(mcp_app):
        discovered = await adapter.discover_tool()
        result = await adapter.call_tool(
            {"note": "hello over streamable HTTP"},
            invocation_id="inv-real-123",
            idempotency_key="idem-real-123",
            before_dispatch=before_dispatch,
        )
    await client.aclose()

    assert discovered.description == (
        "Configured remote MCP tool dispatched through the Agent Middleware "
        "transaction-integrity boundary."
    )
    assert result.is_error is False
    assert result.payload["structuredContent"] == {"echo": "hello over streamable HTTP"}
    assert received["dispatch_committed"] is True
    assert received["meta"] == {
        "io.agentmiddleware/idempotency_key": "idem-real-123",
        "io.agentmiddleware/invocation_id": "inv-real-123",
    }
    assert captured_app.authorization_headers
    assert set(captured_app.authorization_headers) == {"Bearer secret-partner-token"}
    assert client.follow_redirects is False
    assert not any(300 <= status < 400 for status in captured_app.status_codes)


def test_registry_distinguishes_local_upstream_and_metadata_only_services() -> None:
    registry = ServiceRegistry()

    def local_tool() -> None:
        return None

    registry.register_local(
        service_id="local-tool",
        name="Local tool",
        description="Local",
        category=ServiceCategory.PLATFORM_FEE,
        func=local_tool,
    )
    executor = object()
    upstream = registry.register_upstream(
        service_id="partner.notes.write",
        name="partner.write",
        description="Partner write",
        category=ServiceCategory.PLATFORM_FEE,
        executor=executor,
        input_schema={"type": "object"},
        output_schema=None,
        credits_per_unit=7.5,
        upstream_tool_name="partner.write",
        upstream_origin="https://partner.example",
    )

    assert registry.get_local("local-tool")["execution_backend"] == "local"
    assert upstream["execution_backend"] == "upstream_mcp"
    assert upstream["is_executable"] is True
    assert upstream["external"] is True
    assert registry.get_executor("partner.notes.write") is executor


@pytest.mark.anyio
async def test_persistent_services_are_metadata_only_and_not_executable(
    clean_database,
) -> None:
    del clean_database
    registry = ServiceRegistry()
    async with get_session_factory()() as session:
        session.add(
            WalletModel(
                wallet_id="wallet-catalog",
                wallet_type="agent",
                owner_name="Catalog owner",
            )
        )
        await session.commit()
    persistent = await registry.register_persistent(
        name="Catalog metadata",
        description="No runtime executor",
        category=ServiceCategory.PLATFORM_FEE,
        credits_per_unit=1,
        owner_wallet_id="wallet-catalog",
    )
    fetched = await registry.get_persistent(persistent["service_id"])
    executable = await registry.list_executable()

    assert fetched is not None
    assert fetched["execution_backend"] == "metadata_only"
    assert fetched["is_executable"] is False
    assert all(item["service_id"] != persistent["service_id"] for item in executable)


@pytest.mark.anyio
async def test_startup_helper_registers_cached_upstream_executor(monkeypatch) -> None:
    discovered = DiscoveredUpstreamTool(
        name="partner.write",
        description="Partner write",
        input_schema={"type": "object"},
        output_schema=None,
    )

    async def fake_discover(self: UpstreamMcpAdapter) -> DiscoveredUpstreamTool:
        self._discovered_tool = discovered
        return discovered

    monkeypatch.setattr(UpstreamMcpAdapter, "discover_tool", fake_discover)
    registry = ServiceRegistry()
    registered = await register_configured_upstream_mcp(
        settings=_settings(),
        registry=registry,
    )

    assert registered is not None
    assert registered["service_id"] == "partner.notes.write"
    assert registered["execution_backend"] == "upstream_mcp"
    assert isinstance(
        registry.get_executor("partner.notes.write"),
        UpstreamMcpAdapter,
    )


@pytest.mark.parametrize(
    ("credits", "storable"),
    [
        ("0.00000001", True),
        ("999999999999", True),
        ("999999999999.99999999", False),
    ],
)
@pytest.mark.anyio
async def test_upstream_registration_preserves_exact_metadata_and_refuses_lossy_cost(
    monkeypatch,
    credits: str,
    storable: bool,
) -> None:
    discovered = DiscoveredUpstreamTool(
        name="partner.write",
        description="Partner write",
        input_schema={"type": "object"},
        output_schema=None,
    )

    async def fake_discover(self: UpstreamMcpAdapter) -> DiscoveredUpstreamTool:
        self._discovered_tool = discovered
        return discovered

    monkeypatch.setattr(UpstreamMcpAdapter, "discover_tool", fake_discover)
    registry = ServiceRegistry()
    registered = await register_configured_upstream_mcp(
        settings=_settings(MCP_UPSTREAM_CREDITS_PER_CALL=credits),
        registry=registry,
    )

    assert registered is not None
    expected = Decimal(credits).quantize(Decimal("0.00000001"))
    assert registered["credits_per_unit"] == float(expected)
    assert registered["credits_per_unit_exact"] == format(expected, "f")
    if storable:
        assert _registered_tool_cost(
            registered,
            ServiceCategory.PLATFORM_FEE,
        ) == Decimal(credits)
    else:
        # Numeric's upper fractional boundary rounds to 1e12 through SQLite's
        # float binding. Discovery preserves it, but execution must refuse it
        # before a charge or effect can produce an unverifiable signed row.
        with pytest.raises(ValueError, match="tool_price_invalid"):
            _registered_tool_cost(registered, ServiceCategory.PLATFORM_FEE)
    registry_tool = registry.to_mcp_tool(registered)
    generated_tool = McpGenerator(registry).generate_tools_json()["tools"][0]
    for tool in (registry_tool, generated_tool):
        assert tool["annotations"]["creditsPerCall"] == float(expected)
        assert tool["annotations"]["creditsPerCallExact"] == format(expected, "f")


@pytest.mark.anyio
async def test_disabled_startup_helper_unregisters_previous_upstream() -> None:
    registry = ServiceRegistry()
    registry.register_upstream(
        service_id="partner.notes.write",
        name="partner.write",
        description="Partner write",
        category=ServiceCategory.PLATFORM_FEE,
        executor=object(),
        input_schema={"type": "object"},
        output_schema=None,
        credits_per_unit=7.5,
        upstream_tool_name="partner.write",
        upstream_origin="https://partner.example",
    )
    result = await register_configured_upstream_mcp(
        settings=_settings(MCP_UPSTREAM_ENABLED=False),
        registry=registry,
    )
    assert result is None
    assert registry.get_local("partner.notes.write") is None
