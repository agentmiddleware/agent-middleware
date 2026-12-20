"""Offline tests for independent financial and demo registrations."""

from __future__ import annotations

import hashlib
import json

import httpx
import pytest

from app.core import health
from app.core.config import Settings
from app.schemas.billing import ServiceCategory
from app.services import service_registry
from app.services.service_registry import ServiceRegistry
from app.services.upstream_mcp import (
    UpstreamMcpConfigurationError,
    is_demo_echo_registered,
    register_configured_upstream_mcp,
)

PRIMARY = "http://localhost:9000/mcp"
ECHO = "http://localhost:9001/mcp"
TOOL = "partner.echo"


def settings(**overrides):
    values = {
        "ENVIRONMENT": "test",
        "ENABLE_DEMO_TENANT": True,
        "DEMO_ALLOWED_TOOLS": TOOL,
        "MCP_UPSTREAM_ENABLED": True,
        "MCP_UPSTREAM_URL": PRIMARY,
        "MCP_UPSTREAM_PUBLIC_TOOL_ID": "finance.lookup",
        "MCP_UPSTREAM_TOOL_NAME": "lookup",
        "MCP_UPSTREAM_BEARER_TOKEN": "primary-credential",
        "MCP_UPSTREAM_CREDITS_PER_CALL": "9.5",
        "MCP_DEMO_ECHO_ENABLED": True,
        "MCP_DEMO_ECHO_URL": ECHO,
        "MCP_DEMO_ECHO_BEARER_TOKEN": "secondary-credential",
        "MCP_DEMO_ECHO_CREDITS_PER_CALL": "0.25",
    }
    return Settings(_env_file=None, **(values | overrides))


def endpoint(url, token, tools, calls):
    """Reject wrong destinations or credentials at the transport boundary."""

    async def serve(request):
        assert request.url == httpx.URL(url).copy_with(host="127.0.0.1")
        assert request.headers["host"] == httpx.URL(url).netloc.decode()
        assert request.headers["Authorization"] == f"Bearer {token}"
        payload = json.loads(await request.aread())
        if "id" not in payload:
            return httpx.Response(202)
        method = payload["method"]
        if method == "initialize":
            result = {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "serverInfo": {"name": "test", "version": "1.0"},
            }
        elif method == "tools/list":
            result = {
                "tools": [
                    {"name": name, "inputSchema": {"type": "object"}} for name in tools
                ]
            }
        else:
            assert method == "tools/call"
            calls.append((url, payload["params"]["name"]))
            result = {"content": [{"type": "text", "text": "ok"}], "isError": False}
        return httpx.Response(
            200, json={"jsonrpc": "2.0", "id": payload["id"], "result": result}
        )

    return httpx.AsyncClient(
        transport=httpx.MockTransport(serve),
        headers={"Authorization": f"Bearer {token}"},
    )


@pytest.fixture
async def servers():
    registry = ServiceRegistry()
    primary_tools = ["lookup"]
    demo_tools = [TOOL, "irrelevant"]
    calls = []
    async with (
        endpoint(PRIMARY, "primary-credential", primary_tools, calls) as first,
        endpoint(ECHO, "secondary-credential", demo_tools, calls) as second,
    ):

        async def register(config):
            return await register_configured_upstream_mcp(
                settings=config,
                registry=registry,
                http_client=first,
                echo_http_client=second,
            )

        yield registry, register, primary_tools, demo_tools, calls


@pytest.mark.parametrize("multi", [False, True])
async def test_isolated_dispatch_and_registration_health(
    servers, clean_database, monkeypatch, multi
):
    registry, register, _, demo_tools, calls = servers
    config = settings()
    primary = "finance.lookup"
    if multi:
        config.MCP_UPSTREAM_MULTI_TOOL_ENABLED = True
        config.MCP_UPSTREAM_PUBLIC_TOOL_ID = "partner"
        config.MCP_UPSTREAM_TOOL_NAME = ""
        primary = "partner." + hashlib.sha256(b"lookup").hexdigest()
    monkeypatch.setattr(health, "get_settings", lambda: config)
    monkeypatch.setattr(service_registry, "get_service_registry", lambda: registry)
    registered = await register(config)
    assert (registered[0] if multi else registered)["service_id"] == primary
    assert registry.get_local(primary)["credits_per_unit_exact"] == "9.50000000"
    assert registry.get_local(TOOL)["credits_per_unit_exact"] == "0.25000000"
    assert registry.get_local("irrelevant") is None
    assert is_demo_echo_registered(registry, settings=config)
    report = await health._check_upstream_mcp()
    assert report["status"] == "up"
    assert report["upstream_tool_count"] == 1
    assert report["demo_echo"] == {"status": "registered"}
    assert "credential" not in json.dumps(report)
    assert ECHO not in json.dumps(report)
    claims = []

    async def claim():
        claims.append(True)

    for tool in (primary, TOOL):
        await registry.get_executor(tool).call_tool(
            {"message": "hello"},
            invocation_id="invocation",
            idempotency_key=tool,
            before_dispatch=claim,
        )
    assert len(claims) == 2
    assert calls == [(PRIMARY, "lookup"), (ECHO, TOOL)]

    # On a refresh the secondary disappears. No stale executor or false
    # primary health failure, even when the primary prefix is "partner".
    demo_tools.clear()
    await register(config)
    assert registry.get_executor(TOOL) is None
    assert registry.get_executor(primary) is not None
    report = await health._check_upstream_mcp()
    assert report["status"] == "up"
    assert report["demo_echo"] == {"status": "unavailable"}


@pytest.mark.parametrize(
    "overrides",
    [
        {"MCP_DEMO_ECHO_ENABLED": False},
        {"ENABLE_DEMO_TENANT": False},
        {"DEMO_ALLOWED_TOOLS": ""},
        {"DEMO_ALLOWED_TOOLS": "partner.echo,finance.lookup"},
        {"MCP_DEMO_ECHO_BEARER_TOKEN": ""},
        {"MCP_DEMO_ECHO_BEARER_TOKEN": "primary-credential"},
        {"MCP_DEMO_ECHO_URL": PRIMARY + "/another-path"},
        {"MCP_DEMO_ECHO_URL": ECHO + "?token=hidden"},
        {"MCP_DEMO_ECHO_CREDITS_PER_CALL": "0"},
        {"MCP_DEMO_ECHO_CREDITS_PER_CALL": "invalid"},
        {"MCP_DEMO_ECHO_CREDITS_PER_CALL": "0.000000001"},
        {"MCP_DEMO_ECHO_CREDITS_PER_CALL": "6"},
        {"DEMO_MAX_PERMIT_CREDITS": "0.1"},
        {"DEMO_WALLET_DAILY_LIMIT": "0.1"},
        {"DEMO_WALLET_CREDITS": "0.1"},
    ],
)
async def test_optional_misconfiguration_preserves_primary(servers, overrides, caplog):
    registry, register, _, _, _ = servers
    config = settings(**overrides)
    await register(config)
    assert registry.get_executor("finance.lookup") is not None
    assert not is_demo_echo_registered(registry, settings=config)
    assert registry.get_local(TOOL) is None
    assert "credential" not in caplog.text and "token=hidden" not in caplog.text


async def test_echo_never_shadows_the_primary_or_masks_its_failure(servers):
    registry, register, primary_tools, _, _ = servers
    config = settings(MCP_UPSTREAM_PUBLIC_TOOL_ID=TOOL)
    await register(config)
    assert registry.get_local(TOOL)["upstream_tool_name"] == "lookup"
    assert not is_demo_echo_registered(registry, settings=config)
    primary_tools.clear()
    with pytest.raises(UpstreamMcpConfigurationError):
        await register(config)
    assert registry.get_executor(TOOL) is None


@pytest.mark.parametrize("remote", ["echo", TOOL])
async def test_existing_single_upstream_echo_remains_usable(servers, remote):
    registry, register, primary_tools, _, _ = servers
    primary_tools[:] = [remote]
    config = settings(
        MCP_UPSTREAM_PUBLIC_TOOL_ID=TOOL,
        MCP_UPSTREAM_TOOL_NAME=remote,
        MCP_UPSTREAM_CREDITS_PER_CALL="1",
        MCP_DEMO_ECHO_ENABLED=False,
    )
    await register(config)
    assert is_demo_echo_registered(registry, settings=config)
    await register(settings(MCP_UPSTREAM_ENABLED=False))
    assert registry.get_executor(TOOL) is None


async def test_advertised_demo_without_optional_binding_reports_unavailable(
    servers, clean_database, monkeypatch
):
    registry, register, _, _, _ = servers
    config = settings(MCP_DEMO_ECHO_ENABLED=False)
    monkeypatch.setattr(health, "get_settings", lambda: config)
    monkeypatch.setattr(service_registry, "get_service_registry", lambda: registry)
    await register(config)
    report = await health._check_upstream_mcp()
    assert report["status"] == "up"
    assert report["demo_echo"] == {"status": "unavailable"}
    config.ENABLE_DEMO_TENANT = False
    assert "demo_echo" not in await health._check_upstream_mcp()


async def test_optional_connection_error_does_not_disable_primary(caplog):
    registry = ServiceRegistry()

    async def offline(request):
        raise httpx.ConnectError("private upstream context", request=request)

    async with (
        endpoint(PRIMARY, "primary-credential", ["lookup"], []) as first,
        httpx.AsyncClient(
            transport=httpx.MockTransport(offline),
            headers={"Authorization": "Bearer secondary-credential"},
        ) as second,
    ):
        await register_configured_upstream_mcp(
            settings=settings(),
            registry=registry,
            http_client=first,
            echo_http_client=second,
        )
    assert registry.get_executor("finance.lookup") is not None
    assert registry.get_executor(TOOL) is None
    assert "private upstream context" not in caplog.text


async def test_local_callable_only_qualifies_for_legacy_local_demo(monkeypatch):
    registry = ServiceRegistry()
    registry.register_local(
        service_id=TOOL,
        name="echo",
        description="local test",
        category=ServiceCategory.PLATFORM_FEE,
        func=lambda message: message,
    )
    config = settings(MCP_UPSTREAM_ENABLED=False, MCP_DEMO_ECHO_ENABLED=False)
    monkeypatch.setattr(health, "get_settings", lambda: config)
    monkeypatch.setattr(service_registry, "get_service_registry", lambda: registry)
    assert (await health._check_upstream_mcp())["demo_echo"]["status"] == "registered"
    config.MCP_DEMO_ECHO_ENABLED = True
    assert not is_demo_echo_registered(registry, settings=config)
    config.MCP_DEMO_ECHO_ENABLED = False
    config.ENVIRONMENT = "staging"
    assert not is_demo_echo_registered(registry, settings=config)
