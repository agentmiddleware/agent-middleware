"""Registration health must distinguish configuration from demo capability."""

import json

import httpx
import pytest

from app.core import health
from app.schemas.billing import ServiceCategory
from app.services import service_registry, upstream_mcp
from app.services.service_registry import ServiceRegistry
from tests import test_demo_echo_upstream as helpers

servers = helpers.servers


@pytest.mark.parametrize("dedicated", [False, True])
@pytest.mark.parametrize("advertised", [False, True])
async def test_missing_registration_reports_configuration_and_capability(
    monkeypatch, dedicated, advertised
):
    config = helpers.settings(
        MCP_UPSTREAM_ENABLED=False,
        MCP_DEMO_ECHO_ENABLED=dedicated,
        ENABLE_DEMO_TENANT=advertised,
    )
    registry = ServiceRegistry()
    monkeypatch.setattr(health, "get_settings", lambda: config)
    monkeypatch.setattr(service_registry, "get_service_registry", lambda: registry)
    report = await health._check_upstream_mcp()
    for field, enabled in (
        ("demo_echo", dedicated),
        ("demo_availability", advertised),
    ):
        expected = {"enabled": enabled, "status": "not_configured"}
        if enabled:
            expected |= {"status": "unavailable", "reason": "registration_missing"}
        assert report[field] == expected
    assert report["status"] == "not_configured"


async def test_local_echo_is_not_a_dedicated_registration(monkeypatch):
    config = helpers.settings(MCP_UPSTREAM_ENABLED=False, MCP_DEMO_ECHO_ENABLED=False)
    registry = ServiceRegistry()
    registry.register_local(
        service_id=helpers.TOOL,
        name="echo",
        description="Local echo",
        category=ServiceCategory.PLATFORM_FEE,
        func=lambda message: message,
    )
    monkeypatch.setattr(health, "get_settings", lambda: config)
    monkeypatch.setattr(service_registry, "get_service_registry", lambda: registry)
    report = await health._check_upstream_mcp()
    assert report["demo_echo"] == {"enabled": False, "status": "not_configured"}
    assert report["demo_availability"] == {"enabled": True, "status": "registered"}
    config.ENVIRONMENT = "production"
    report = await health._check_upstream_mcp()
    assert report["demo_availability"] == {
        "enabled": True,
        "status": "unavailable",
        "reason": "local_executor_not_allowed",
    }
    assert not upstream_mcp.is_demo_echo_registered(registry, settings=config)


@pytest.mark.parametrize("dedicated", [False, True])
async def test_valid_echo_health_never_starts_discovery(
    servers, clean_database, monkeypatch, dedicated
):
    registry, register, primary_tools, _, _ = servers
    overrides = {"MCP_DEMO_ECHO_ENABLED": dedicated}
    if not dedicated:
        primary_tools[:] = [helpers.TOOL]
        overrides |= {
            "MCP_UPSTREAM_PUBLIC_TOOL_ID": helpers.TOOL,
            "MCP_UPSTREAM_TOOL_NAME": helpers.TOOL,
            "MCP_UPSTREAM_CREDITS_PER_CALL": "0.25",
        }
    config = helpers.settings(**overrides)
    await register(config)
    monkeypatch.setattr(health, "get_settings", lambda: config)
    monkeypatch.setattr(service_registry, "get_service_registry", lambda: registry)

    async def unexpected(*args, **kwargs):
        raise AssertionError("Registration health must not contact an upstream")

    monkeypatch.setattr(upstream_mcp.UpstreamMcpAdapter, "discover_tool", unexpected)
    monkeypatch.setattr(upstream_mcp.UpstreamMcpAdapter, "check_demo_echo", unexpected)
    report = await health._check_upstream_mcp()
    assert report["status"] == "up"
    assert report["demo_echo"] == {
        "enabled": dedicated,
        "status": "registered" if dedicated else "not_configured",
    }
    assert report["demo_availability"] == {"enabled": True, "status": "registered"}
    assert "credential" not in json.dumps(report)
    assert helpers.ECHO not in json.dumps(report)


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"ENABLE_DEMO_TENANT": False}, "echo_only_allowlist_required"),
        ({"MCP_DEMO_ECHO_BEARER_TOKEN": ""}, "invalid_configuration"),
        ({"MCP_DEMO_ECHO_URL": helpers.PRIMARY}, "invalid_dedicated_binding"),
        ({"MCP_DEMO_ECHO_CREDITS_PER_CALL": "6"}, "budget_exceeded"),
    ],
)
async def test_optional_startup_logs_fixed_reason_without_private_details(
    servers, caplog, overrides, reason
):
    registry, register, _, _, _ = servers
    await register(helpers.settings(**overrides))
    assert registry.get_executor("finance.lookup") is not None
    records = [
        record
        for record in caplog.records
        if record.getMessage().startswith("optional demo echo registration unavailable")
    ]
    assert len(records) == 1
    assert records[0].reason_code == reason
    assert reason in records[0].getMessage()
    assert "credential" not in caplog.text
    assert helpers.ECHO not in caplog.text


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        ("timeout", "startup_timeout"),
        ("discovery", "discovery_failed"),
        ("conflict", "tool_id_conflict"),
        ("disabled", "primary_upstream_disabled"),
    ],
)
async def test_failed_optional_startup_preserves_primary_and_safe_diagnostics(
    servers, caplog, monkeypatch, failure, reason
):
    registry, register, _, _, _ = servers
    original = upstream_mcp.UpstreamMcpAdapter.discover_tool

    async def discover(adapter):
        if adapter.configuration.dedicated_demo_echo:
            if failure == "timeout":
                raise TimeoutError("private response details")
            if failure == "discovery":
                raise upstream_mcp.UpstreamMcpConfigurationError(
                    "private response details"
                )
        return await original(adapter)

    monkeypatch.setattr(upstream_mcp.UpstreamMcpAdapter, "discover_tool", discover)
    overrides = {}
    if failure == "conflict":
        overrides["MCP_UPSTREAM_PUBLIC_TOOL_ID"] = helpers.TOOL
    elif failure == "disabled":
        overrides["MCP_UPSTREAM_ENABLED"] = False
    await register(helpers.settings(**overrides))
    if failure != "disabled":
        primary_id = helpers.TOOL if failure == "conflict" else "finance.lookup"
        assert registry.get_executor(primary_id) is not None
    assert reason in caplog.text
    assert "private response details" not in caplog.text
    assert "credential" not in caplog.text


async def test_disabled_demo_does_not_inspect_unused_registration(monkeypatch):
    config = helpers.settings(
        MCP_UPSTREAM_ENABLED=False,
        MCP_DEMO_ECHO_ENABLED=False,
        ENABLE_DEMO_TENANT=False,
    )
    registry = ServiceRegistry()

    def unexpected(*args):
        raise AssertionError("Disabled demo registration is not required")

    monkeypatch.setattr(registry, "get_local", unexpected)
    monkeypatch.setattr(health, "get_settings", lambda: config)
    monkeypatch.setattr(service_registry, "get_service_registry", lambda: registry)
    report = await health._check_upstream_mcp()
    assert report["demo_echo"] == {"enabled": False, "status": "not_configured"}
    assert report["demo_availability"] == {"enabled": False, "status": "not_configured"}


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        (httpx.ReadTimeout("private response details"), "discovery_timeout"),
        (TimeoutError("private response details"), "discovery_timeout"),
        (
            ExceptionGroup(
                "private group details",
                [httpx.ReadTimeout("private response details")],
            ),
            "discovery_timeout",
        ),
        (RuntimeError("private response details"), "discovery_failed"),
    ],
)
async def test_discovery_exception_conversion_preserves_safe_timeout_reason(
    servers, caplog, monkeypatch, failure, reason
):
    registry, register, _, _, calls = servers
    original = upstream_mcp.UpstreamMcpAdapter._initialize_session

    async def initialize(adapter, session, *, response_guard):
        if adapter.configuration.dedicated_demo_echo:
            raise failure
        return await original(adapter, session, response_guard=response_guard)

    monkeypatch.setattr(
        upstream_mcp.UpstreamMcpAdapter, "_initialize_session", initialize
    )
    await register(helpers.settings())
    assert registry.get_executor("finance.lookup") is not None
    assert registry.get_executor(helpers.TOOL) is None
    assert calls == []
    records = [
        record
        for record in caplog.records
        if record.getMessage().startswith("optional demo echo registration unavailable")
    ]
    assert len(records) == 1
    assert records[0].reason_code == reason
    assert reason in records[0].getMessage()
    assert "private response details" not in caplog.text
    assert "private group details" not in caplog.text
    assert "credential" not in caplog.text
    assert helpers.ECHO not in caplog.text


@pytest.mark.parametrize(
    ("mutate", "reason"),
    [
        ("inactive", "registration_inactive"),
        ("not_executable", "not_executable"),
        ("invalid_binding", "invalid_dedicated_binding"),
        ("budget_exceeded", "budget_exceeded"),
    ],
)
async def test_stale_dedicated_registration_reports_unavailable_reason(
    servers, clean_database, monkeypatch, mutate, reason
):
    """A leftover registration must not keep health or issuance marked ready."""
    registry, register, _, _, calls = servers
    config = helpers.settings()
    await register(config)
    monkeypatch.setattr(health, "get_settings", lambda: config)
    monkeypatch.setattr(service_registry, "get_service_registry", lambda: registry)
    assert upstream_mcp.is_demo_echo_registered(registry, settings=config)

    record = registry.get_local(helpers.TOOL)
    assert record is not None
    if mutate == "inactive":
        record["is_active"] = False
    elif mutate == "not_executable":
        record["is_executable"] = False
    elif mutate == "invalid_binding":
        record["upstream_origin"] = "http://localhost:9000"
    elif mutate == "budget_exceeded":
        config.DEMO_MAX_PERMIT_CREDITS = helpers.settings(
            DEMO_MAX_PERMIT_CREDITS="0.1"
        ).DEMO_MAX_PERMIT_CREDITS
    else:
        raise AssertionError(mutate)

    report = await health._check_upstream_mcp()
    expected = {"enabled": True, "status": "unavailable", "reason": reason}
    assert report["status"] == "up"
    assert report["demo_echo"] == expected
    assert report["demo_availability"] == expected
    assert not upstream_mcp.is_demo_echo_registered(registry, settings=config)
    assert registry.get_executor("finance.lookup") is not None
    assert calls == []
    assert "credential" not in json.dumps(report)
    assert helpers.ECHO not in json.dumps(report)
