"""Offline tests for independent financial and demo registrations."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException, Request
from sqlalchemy import func, select

from app.core import health
from app.core.config import Settings
from app.db.database import get_session_factory
from app.db.models import LedgerEntryModel, McpDispatchAttemptModel
from app.routers import demo_keys
from app.schemas.billing import ServiceCategory
from app.services import service_registry, upstream_mcp
from app.services.service_registry import ServiceRegistry
from app.services import partner_echo_tool
from app.services.upstream_mcp import (
    DemoEchoFailureReason,
    UpstreamMcpAdapter,
    UpstreamMcpConfigurationError,
    demo_echo_registration_issue,
    is_demo_echo_available,
    is_demo_echo_registered,
    register_configured_upstream_mcp,
)
from tests import test_demo_auto_permit as demo_helpers

demo_client = demo_helpers.client
demo_settings = demo_helpers.demo_settings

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
                    {
                        "name": name,
                        "inputSchema": {"type": "object", "additionalProperties": True},
                    }
                    for name in tools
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


@pytest.mark.parametrize(
    ("transport", "issued", "key"),
    [
        ("jsonrpc", True, "issued"),
        ("rest", True, "issued"),
        ("jsonrpc", False, "automatic"),
        ("rest", False, None),
        ("standard", False, "automatic"),
        ("standard", False, None),
    ],
)
async def test_completed_dedicated_echo_replays_after_unregistration(
    servers,
    clean_database,
    demo_client,
    demo_settings,
    monkeypatch,
    transport,
    issued,
    key,
):
    registry, register, _, _, calls = servers
    config = settings()
    for field in config.model_fields_set:
        if field.startswith("MCP_"):
            monkeypatch.setattr(demo_settings, field, getattr(config, field))
    monkeypatch.setattr(demo_settings, "ENABLE_STANDARD_MCP_ENDPOINT", True)
    monkeypatch.setattr(service_registry, "_service_registry", registry)
    await register(demo_settings)
    assert is_demo_echo_registered(registry, settings=demo_settings)
    assert registry.get_executor(TOOL).configuration.dedicated_demo_echo
    demo = await demo_helpers._demo_key(demo_client)
    assert demo["permit_id"]

    async def invoke(request_key):
        args = dict(tool=TOOL, api_key=demo["api_key"], request_key=request_key)
        if transport == "standard":
            return await demo_helpers._standard_call(demo_client, **args)
        return await demo_helpers._call(
            demo_client,
            transport=transport,
            wallet_id=demo["wallet_id"],
            permit_id=demo["permit_id"] if issued else None,
            **args,
        )

    first = demo_helpers._result(await invoke(key), transport)
    assert first["receipt"]["outcome"] == "success"
    assert (first["receipt"]["permit_id"] == demo["permit_id"]) is issued
    assert calls == [(ECHO, TOOL)]
    assert registry.unregister_local(TOOL)
    assert not is_demo_echo_registered(registry, settings=demo_settings)
    replay = demo_helpers._result(await invoke(key), transport)
    assert replay["receipt"] == first["receipt"]
    refused = await invoke("fresh")
    if transport == "rest":
        assert refused.status_code == 404
    else:
        assert refused.json()["error"]["code"] == -32001
    assert calls == [(ECHO, TOOL)]
    assert len(await demo_helpers._permits_for(demo["wallet_id"])) == (
        0 if issued else 1
    )
    async with get_session_factory()() as session:
        attempts = await session.scalars(
            select(McpDispatchAttemptModel).where(
                McpDispatchAttemptModel.wallet_id == demo["wallet_id"]
            )
        )
        assert attempts.one().permit_id == first["receipt"]["permit_id"]
        assert (
            await session.scalar(
                select(func.count())
                .select_from(LedgerEntryModel)
                .where(
                    LedgerEntryModel.wallet_id == demo["wallet_id"],
                    LedgerEntryModel.action == "debit",
                )
            )
            == 1
        )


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
    assert report["demo_echo"] == {"enabled": True, "status": "registered"}
    assert report["demo_availability"] == {"enabled": True, "status": "registered"}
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
    assert report["demo_echo"] == {
        "enabled": True,
        "status": "unavailable",
        "reason": "registration_missing",
    }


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
async def test_existing_single_upstream_echo_remains_usable(
    servers, remote, monkeypatch
):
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
    monkeypatch.setattr(service_registry, "_service_registry", registry)
    discovery = AsyncMock()
    monkeypatch.setattr(UpstreamMcpAdapter, "discover_tool", discovery)
    assert await is_demo_echo_available(settings=config)
    discovery.assert_not_awaited()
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
    assert report["demo_echo"] == {"enabled": False, "status": "not_configured"}
    assert report["demo_availability"] == {
        "enabled": True,
        "status": "unavailable",
        "reason": "registration_missing",
    }
    config.ENABLE_DEMO_TENANT = False
    report = await health._check_upstream_mcp()
    assert report["demo_echo"] == {"enabled": False, "status": "not_configured"}
    assert report["demo_availability"] == {"enabled": False, "status": "not_configured"}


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
    assert (await health._check_upstream_mcp())["demo_availability"] == {
        "enabled": True,
        "status": "registered",
    }
    config.MCP_DEMO_ECHO_ENABLED = True
    assert not is_demo_echo_registered(registry, settings=config)
    config.MCP_DEMO_ECHO_ENABLED = False
    config.ENVIRONMENT = "staging"
    assert not is_demo_echo_registered(registry, settings=config)


def _register_opt_in_partner_echo(registry: ServiceRegistry) -> None:
    registry.register_local(
        service_id=TOOL,
        name=partner_echo_tool.PARTNER_ECHO_TOOL_NAME,
        description="Opt-in via ENABLE_PARTNER_ECHO_TOOL.",
        category=ServiceCategory.AGENT_COMMS,
        func=partner_echo_tool._echo,
        input_model=partner_echo_tool.PartnerEchoInput,
        credits_per_unit=partner_echo_tool.PARTNER_ECHO_CREDITS_PER_UNIT,
        require_permit=True,
    )


def test_opt_in_partner_echo_qualifies_in_production_like_env():
    registry = ServiceRegistry()
    _register_opt_in_partner_echo(registry)
    config = settings(
        MCP_UPSTREAM_ENABLED=False,
        MCP_DEMO_ECHO_ENABLED=False,
        ENVIRONMENT="staging",
        ENABLE_PARTNER_ECHO_TOOL=True,
    )
    assert is_demo_echo_registered(registry, settings=config)
    assert demo_echo_registration_issue(registry, settings=config) is None


def test_opt_in_partner_echo_still_checks_price_and_executor():
    registry = ServiceRegistry()
    _register_opt_in_partner_echo(registry)
    config = settings(
        MCP_UPSTREAM_ENABLED=False,
        MCP_DEMO_ECHO_ENABLED=False,
        ENVIRONMENT="staging",
        ENABLE_PARTNER_ECHO_TOOL=True,
        DEMO_MAX_PERMIT_CREDITS="0.5",
    )
    assert (
        demo_echo_registration_issue(registry, settings=config)
        == DemoEchoFailureReason.PRICE_OR_BUDGET_INVALID
    )
    config = settings(
        MCP_UPSTREAM_ENABLED=False,
        MCP_DEMO_ECHO_ENABLED=False,
        ENVIRONMENT="staging",
        ENABLE_PARTNER_ECHO_TOOL=True,
    )
    registry._func_registry.pop(TOOL)
    assert (
        demo_echo_registration_issue(registry, settings=config)
        == DemoEchoFailureReason.EXECUTOR_MISSING
    )


def test_other_local_executor_still_rejected_in_production_like_env():
    registry = ServiceRegistry()
    registry.register_local(
        service_id=TOOL,
        name="echo",
        description="local test",
        category=ServiceCategory.PLATFORM_FEE,
        func=lambda message: message,
    )
    config = settings(
        MCP_UPSTREAM_ENABLED=False,
        MCP_DEMO_ECHO_ENABLED=False,
        ENVIRONMENT="staging",
        ENABLE_PARTNER_ECHO_TOOL=True,
    )
    assert (
        demo_echo_registration_issue(registry, settings=config)
        == DemoEchoFailureReason.LOCAL_EXECUTOR_NOT_ALLOWED
    )
    assert not is_demo_echo_registered(registry, settings=config)


@pytest.fixture
async def registered_echo(servers, monkeypatch):
    registry, register, _, tools, calls = servers
    config = settings()
    await register(config)
    monkeypatch.setattr(service_registry, "_service_registry", registry)
    monkeypatch.setattr(demo_keys, "get_settings", lambda: config)
    return config, registry.get_executor(TOOL), tools, calls


async def test_echo_issuance_coalesces_probes_and_recovers(
    registered_echo, monkeypatch
):
    config, executor, tools, calls = registered_echo
    now = 100.0
    monkeypatch.setattr(upstream_mcp, "time", SimpleNamespace(monotonic=lambda: now))
    discover = UpstreamMcpAdapter.discover_tool
    probes = []

    async def track(adapter):
        assert adapter is not executor
        probes.append(adapter.configuration.url)
        return await discover(adapter)

    monkeypatch.setattr(UpstreamMcpAdapter, "discover_tool", track)

    async def burst():
        return await asyncio.gather(
            *(is_demo_echo_available(settings=config) for _ in range(10))
        )

    assert is_demo_echo_registered(settings=config)
    assert probes == []
    assert await burst() == [True] * 10
    tools.clear()
    now += 4.9
    assert await is_demo_echo_available(settings=config)
    assert probes == [ECHO]
    now += 0.2
    assert await burst() == [False] * 10
    assert is_demo_echo_registered(settings=config)
    tools.append(TOOL)
    assert not await is_demo_echo_available(settings=config)
    assert probes == [ECHO, ECHO]
    now += 5.1
    assert await burst() == [True] * 10
    assert probes == [ECHO] * 3
    assert calls == []


@pytest.mark.parametrize(
    "failure", ["timeout", "unauthorized", "schema", "boolean", "unregistered"]
)
async def test_probe_failure_blocks_issuance_before_quota_and_preserves_schema(
    registered_echo, monkeypatch, failure
):
    _, executor, _, calls = registered_echo
    original = executor.discovered_tool
    quota = AsyncMock()
    monkeypatch.setattr(demo_keys, "check_issuance_limits", quota)
    monkeypatch.setattr(upstream_mcp, "_DEMO_PROBE_TIMEOUT_SECONDS", 0.05)

    async def probe(adapter):
        if failure == "timeout":
            await asyncio.Event().wait()
        if failure == "unauthorized":
            raise httpx.HTTPStatusError(
                "unauthorized",
                request=httpx.Request("POST", ECHO),
                response=httpx.Response(401),
            )
        if failure == "boolean":
            return replace(
                original, input_schema={"type": "object", "additionalProperties": 1}
            )
        if failure == "unregistered":
            service_registry.get_service_registry().unregister_local(TOOL)
            return original
        return replace(
            original, input_schema={"type": "object", "required": ["changed"]}
        )

    monkeypatch.setattr(UpstreamMcpAdapter, "discover_tool", probe)
    with pytest.raises(HTTPException) as denied:
        async with asyncio.timeout(1):
            await demo_keys.issue_demo_key(Request({"type": "http", "headers": []}))
    assert denied.value.status_code == 503
    assert denied.value.detail["error"] == "demo_issuance_unavailable"
    quota.assert_not_awaited()
    assert executor.discovered_tool is original
    assert calls == []


async def test_warm_cache_never_authorizes_changed_binding(
    registered_echo, monkeypatch
):
    config, _, _, _ = registered_echo
    assert await is_demo_echo_available(settings=config)
    discovery = AsyncMock()
    monkeypatch.setattr(UpstreamMcpAdapter, "discover_tool", discovery)
    for changed in [
        settings(MCP_DEMO_ECHO_BEARER_TOKEN=""),
        settings(MCP_DEMO_ECHO_BEARER_TOKEN="changed"),
        settings(MCP_UPSTREAM_BEARER_TOKEN="secondary-credential"),
        settings(MCP_DEMO_ECHO_URL=PRIMARY),
        settings(MCP_DEMO_ECHO_URL=ECHO + "/changed"),
    ]:
        assert not await is_demo_echo_available(settings=changed)
    discovery.assert_not_awaited()


async def test_cancelled_probe_propagates_and_does_not_amplify_retries(
    registered_echo, monkeypatch
):
    config, _, _, _ = registered_echo
    started = asyncio.Event()

    async def wait():
        started.set()
        await asyncio.Event().wait()

    discovery = AsyncMock(side_effect=wait)
    monkeypatch.setattr(UpstreamMcpAdapter, "discover_tool", discovery)
    first = asyncio.create_task(is_demo_echo_available(settings=config))
    async with asyncio.timeout(1):
        await started.wait()
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert not await is_demo_echo_available(settings=config)
    discovery.assert_awaited_once()


@pytest.mark.parametrize("failure", ["malformed", "notification"])
async def test_echo_sdk_diagnostics_do_not_log_response_data(
    registered_echo, monkeypatch, caplog, failure
):
    config, _, _, _ = registered_echo
    received = asyncio.Event()
    release = asyncio.Event()
    original = httpx.MockTransport.handle_async_request
    sdk = logging.getLogger("mcp.client.streamable_http")

    async def respond(transport, request):
        if json.loads(await request.aread())["method"] != "tools/list":
            return await original(transport, request)
        received.set()
        await release.wait()
        logging.warning("unrelated application record")
        if failure == "malformed":
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                content=b"private-response secondary-credential",
            )
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "method": "notifications/unknown",
                "params": {"detail": "private-response secondary-credential"},
            },
        )

    monkeypatch.setattr(httpx.MockTransport, "handle_async_request", respond)
    monkeypatch.setattr(upstream_mcp, "_DEMO_PROBE_TIMEOUT_SECONDS", 0.5)
    async with asyncio.timeout(2):
        attempt = asyncio.create_task(is_demo_echo_available(settings=config))
        await received.wait()
        sdk.warning("concurrent transport record")
        release.set()
        assert not await attempt
    sdk.warning("normal transport record")
    assert "private-response" not in caplog.text
    assert "secondary-credential" not in caplog.text
    assert "unrelated application record" in caplog.text
    assert "concurrent transport record" in caplog.text
    assert "normal transport record" in caplog.text
    assert "Dedicated demo MCP diagnostic redacted" in caplog.text
