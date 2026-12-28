"""Multi-upstream support: named MCP_UPSTREAMS entries beside the legacy slot.

The legacy ``MCP_UPSTREAM_*`` slot keeps its exact behavior; each named
entry registers under its own public tool ID namespace so a second
upstream (for example E2B) can coexist with the finance fleet instead of
replacing it.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool
from pydantic import SecretStr, ValidationError
from pydantic_settings.exceptions import SettingsError

from app.core.config import McpUpstreamSettings, Settings
from app.core.health import _check_upstream_mcp
from app.services.mcp_generator import McpGenerator
from app.services.service_registry import ServiceRegistry, get_service_registry
from app.services.upstream_mcp import (
    UpstreamMcpAdapter,
    UpstreamMcpConfiguration,
    UpstreamMcpConfigurationError,
    build_upstream_configurations,
    configured_upstream_configurations,
    configured_upstreams,
    register_configured_upstream_mcp,
    register_configured_upstream_mcps,
    register_upstream_mcp,
)


class FakeSession:
    """Minimal stand-in for one upstream server's MCP session."""

    def __init__(self, *, tools: list[Tool]) -> None:
        self.tools = tools
        self._tool_output_schemas: dict[str, Any] = {}
        self.calls: list[dict[str, Any]] = []

    async def initialize(self) -> None:
        return None

    async def list_tools(self, cursor: str | None = None) -> ListToolsResult:
        del cursor
        return ListToolsResult(tools=self.tools)

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        read_timeout_seconds: Any | None = None,
        *,
        meta: dict[str, Any] | None = None,
    ) -> CallToolResult:
        del read_timeout_seconds, meta
        self.calls.append({"name": name, "arguments": arguments})
        return CallToolResult(
            content=[TextContent(type="text", text="ok")],
            isError=False,
        )


def _install_fake_sessions(
    monkeypatch: pytest.MonkeyPatch, sessions_by_url: dict[str, FakeSession]
) -> None:
    @asynccontextmanager
    async def fake_session(
        self: UpstreamMcpAdapter, **_kwargs: Any
    ) -> AsyncIterator[FakeSession]:
        yield sessions_by_url[self.configuration.url]

    monkeypatch.setattr(UpstreamMcpAdapter, "_session", fake_session)


def _finance_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "ENVIRONMENT": "local",
        "MCP_UPSTREAM_ENABLED": True,
        "MCP_UPSTREAM_URL": "http://localhost:9000/mcp",
        "MCP_UPSTREAM_TOOL_NAME": "",
        "MCP_UPSTREAM_PUBLIC_TOOL_ID": "finance",
        "MCP_UPSTREAM_MULTI_TOOL_ENABLED": True,
        "MCP_UPSTREAM_BEARER_TOKEN": "secret-finance-token",
        "MCP_UPSTREAM_CREDITS_PER_CALL": "1",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def _e2b_spec(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "name": "e2b",
        "url": "http://localhost:9100/mcp",
        "public_tool_id": "e2b",
        "multi_tool_enabled": True,
        "bearer_token": "secret-e2b-token",
        "credits_per_call": "2",
    }
    values.update(overrides)
    return values


def _tool_id(prefix: str, upstream_name: str) -> str:
    digest = hashlib.sha256(upstream_name.encode("utf-8")).hexdigest()
    return f"{prefix}.{digest}"


def test_named_configuration_uses_legacy_validation_with_own_labels() -> None:
    spec = McpUpstreamSettings(
        **_e2b_spec(tool_name="sandbox.create", multi_tool_enabled=False)
    )
    configuration = UpstreamMcpConfiguration.from_named_settings(
        spec, environment="local"
    )
    assert configuration.name == "e2b"
    assert configuration.origin == "http://localhost:9100"
    assert configuration.public_tool_id == "e2b"
    assert configuration.url_label == "upstream 'e2b' url"

    with pytest.raises(UpstreamMcpConfigurationError) as exc_info:
        UpstreamMcpConfiguration.from_named_settings(
            McpUpstreamSettings(**_e2b_spec(bearer_token="")),
            environment="local",
        )
    assert "upstream 'e2b' bearer_token" in exc_info.value.detail

    with pytest.raises(UpstreamMcpConfigurationError) as exc_info:
        UpstreamMcpConfiguration.from_named_settings(
            McpUpstreamSettings(**_e2b_spec(credits_per_call="0")),
            environment="local",
        )
    assert "upstream 'e2b' credits_per_call" in exc_info.value.detail

    with pytest.raises(UpstreamMcpConfigurationError) as exc_info:
        UpstreamMcpConfiguration.from_named_settings(
            McpUpstreamSettings(**_e2b_spec(url="ftp://example.com/mcp")),
            environment="local",
        )
    assert "upstream 'e2b' url must use http or https" in exc_info.value.detail


def test_legacy_configuration_error_labels_are_unchanged() -> None:
    with pytest.raises(UpstreamMcpConfigurationError) as exc_info:
        UpstreamMcpConfiguration.from_settings(
            _finance_settings(MCP_UPSTREAM_BEARER_TOKEN="")
        )
    assert "MCP_UPSTREAM_BEARER_TOKEN" in exc_info.value.detail


def test_mcp_upstreams_defaults_to_empty_and_parses_env_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert Settings(_env_file=None).MCP_UPSTREAMS == []

    monkeypatch.setenv("MCP_UPSTREAMS", json.dumps([_e2b_spec()]))
    settings = Settings(_env_file=None)
    # Entries are stored raw; per-entry schema validation happens in
    # build_upstream_configurations, not at Settings construction.
    assert settings.MCP_UPSTREAMS == [_e2b_spec()]
    configurations, failures = build_upstream_configurations(settings)
    assert failures == []
    assert configurations[0].name == "e2b"
    assert configurations[0].bearer_token.get_secret_value() == "secret-e2b-token"

    # An unknown key no longer aborts Settings construction; the entry
    # fails on its own when configurations are built.
    monkeypatch.setenv("MCP_UPSTREAMS", json.dumps([_e2b_spec(bearer_tokn="typo")]))
    settings = Settings(_env_file=None)
    configurations, failures = build_upstream_configurations(settings)
    assert configurations == []
    assert len(failures) == 1
    assert failures[0].name == "e2b"
    assert "bearer_tokn" in failures[0].detail


@pytest.mark.parametrize(
    "name",
    ["E2B", "1e2b", "e 2b", "e" * 33, "", "e2b.io"],
)
def test_configured_configurations_rejects_invalid_names(name: str) -> None:
    settings = _finance_settings(MCP_UPSTREAMS=[_e2b_spec(name=name)])
    with pytest.raises(UpstreamMcpConfigurationError) as exc_info:
        configured_upstream_configurations(settings)
    assert "MCP_UPSTREAMS names must start with a lowercase letter" in (
        exc_info.value.detail
    )


def test_configured_configurations_rejects_duplicate_names() -> None:
    settings = _finance_settings(
        MCP_UPSTREAMS=[_e2b_spec(), _e2b_spec(public_tool_id="e2b-copy")]
    )
    with pytest.raises(UpstreamMcpConfigurationError) as exc_info:
        configured_upstream_configurations(settings)
    assert "duplicate upstream name: e2b" in exc_info.value.detail


def test_configured_configurations_rejects_namespace_collisions() -> None:
    against_legacy = _finance_settings(
        MCP_UPSTREAMS=[_e2b_spec(public_tool_id="finance")]
    )
    with pytest.raises(UpstreamMcpConfigurationError) as exc_info:
        configured_upstream_configurations(against_legacy)
    assert "already used by the legacy MCP_UPSTREAM_* slot" in exc_info.value.detail

    between_named = _finance_settings(
        MCP_UPSTREAMS=[
            _e2b_spec(),
            _e2b_spec(name="other", url="http://localhost:9200/mcp"),
        ]
    )
    with pytest.raises(UpstreamMcpConfigurationError) as exc_info:
        configured_upstream_configurations(between_named)
    assert "already used by upstream 'e2b'" in exc_info.value.detail


@pytest.mark.anyio
async def test_plural_registration_coexists_and_routes_per_upstream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    finance_session = FakeSession(
        tools=[
            Tool(name=name, inputSchema={"type": "object"})
            for name in ("balance", "transfer")
        ]
    )
    e2b_session = FakeSession(
        tools=[
            Tool(name=name, inputSchema={"type": "object"})
            for name in ("sandbox.create", "sandbox.exec")
        ]
    )
    _install_fake_sessions(
        monkeypatch,
        {
            "http://localhost:9000/mcp": finance_session,
            "http://localhost:9100/mcp": e2b_session,
        },
    )
    registry = ServiceRegistry()
    settings = _finance_settings(MCP_UPSTREAMS=[_e2b_spec()])
    registered = await register_configured_upstream_mcps(
        settings=settings, registry=registry
    )

    expected_ids = {
        _tool_id("finance", "balance"),
        _tool_id("finance", "transfer"),
        _tool_id("e2b", "sandbox.create"),
        _tool_id("e2b", "sandbox.exec"),
    }
    assert {item["service_id"] for item in registered} == expected_ids
    assert {
        item["name"] for item in McpGenerator(registry).generate_tools_json()["tools"]
    } == expected_ids
    by_id = {item["service_id"]: item for item in registered}
    assert by_id[_tool_id("finance", "balance")]["credits_per_unit_exact"] == (
        "1.00000000"
    )
    assert by_id[_tool_id("e2b", "sandbox.exec")]["credits_per_unit_exact"] == (
        "2.00000000"
    )
    assert by_id[_tool_id("e2b", "sandbox.exec")]["upstream_origin"] == (
        "http://localhost:9100"
    )

    async def claim() -> None:
        return None

    finance_executor = registry.get_executor(_tool_id("finance", "transfer"))
    assert isinstance(finance_executor, UpstreamMcpAdapter)
    assert finance_executor.configuration.name == ""
    result = await finance_executor.call_tool(
        {"amount": "5"},
        invocation_id="inv-finance",
        idempotency_key="key-finance",
        before_dispatch=claim,
    )
    assert result.is_error is False
    assert finance_session.calls == [{"name": "transfer", "arguments": {"amount": "5"}}]
    assert e2b_session.calls == []

    e2b_executor = registry.get_executor(_tool_id("e2b", "sandbox.create"))
    assert isinstance(e2b_executor, UpstreamMcpAdapter)
    assert e2b_executor.configuration.name == "e2b"
    result = await e2b_executor.call_tool(
        {"template": "amw-test-v1"},
        invocation_id="inv-e2b",
        idempotency_key="key-e2b",
        before_dispatch=claim,
    )
    assert result.is_error is False
    assert e2b_session.calls == [
        {"name": "sandbox.create", "arguments": {"template": "amw-test-v1"}}
    ]
    assert len(finance_session.calls) == 1


@pytest.mark.anyio
async def test_plural_registration_with_legacy_only_matches_singular(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = FakeSession(
        tools=[
            Tool(name=name, inputSchema={"type": "object"})
            for name in ("balance", "transfer")
        ]
    )
    _install_fake_sessions(monkeypatch, {"http://localhost:9000/mcp": session})
    settings = _finance_settings()

    singular_registry = ServiceRegistry()
    singular = await register_configured_upstream_mcp(
        settings=settings, registry=singular_registry
    )
    plural_registry = ServiceRegistry()
    plural = await register_configured_upstream_mcps(
        settings=settings, registry=plural_registry
    )

    assert isinstance(singular, list)
    assert {item["service_id"] for item in plural} == {
        item["service_id"] for item in singular
    }
    for key in (
        "name",
        "upstream_tool_name",
        "upstream_origin",
        "credits_per_unit_exact",
        "execution_backend",
    ):
        assert {item[key] for item in plural} == {item[key] for item in singular}


@pytest.mark.anyio
async def test_plural_registration_named_only_without_legacy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    e2b_session = FakeSession(
        tools=[Tool(name="sandbox.create", inputSchema={"type": "object"})]
    )
    _install_fake_sessions(monkeypatch, {"http://localhost:9100/mcp": e2b_session})
    registry = ServiceRegistry()
    settings = _finance_settings(
        MCP_UPSTREAM_ENABLED=False, MCP_UPSTREAMS=[_e2b_spec()]
    )
    registered = await register_configured_upstream_mcps(
        settings=settings, registry=registry
    )
    assert [item["service_id"] for item in registered] == [
        _tool_id("e2b", "sandbox.create")
    ]


@pytest.mark.anyio
async def test_plural_registration_generated_id_collision_fails_only_that_upstream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # G10a: a named upstream whose generated tool ID collides with an
    # already-registered service fails alone; the legacy upstream's
    # registration is untouched and startup does not abort.
    finance_session = FakeSession(
        tools=[Tool(name="balance", inputSchema={"type": "object"})]
    )
    squatter_session = FakeSession(
        tools=[Tool(name="sandbox.create", inputSchema={"type": "object"})]
    )
    _install_fake_sessions(
        monkeypatch,
        {
            "http://localhost:9000/mcp": finance_session,
            "http://localhost:9100/mcp": squatter_session,
        },
    )
    registry = ServiceRegistry()
    finance_configuration = configured_upstream_configurations(_finance_settings())[0]
    await register_upstream_mcp(finance_configuration, registry=registry)
    finance_executor = registry.get_executor(_tool_id("finance", "balance"))
    assert finance_executor is not None

    # Registering the squatter on its own fails on the binding conflict,
    # and its scoped sweep — keyed on the very ID the finance tool owns —
    # must not deregister the finance tool: ownership is checked against
    # the registered adapter, not the namespace shape alone.
    squatter_configuration = UpstreamMcpConfiguration.from_named_settings(
        McpUpstreamSettings(
            **_e2b_spec(
                public_tool_id=_tool_id("finance", "balance"),
                multi_tool_enabled=False,
                tool_name="sandbox.create",
            )
        ),
        environment="local",
    )
    with pytest.raises(UpstreamMcpConfigurationError) as exc_info:
        await register_upstream_mcp(squatter_configuration, registry=registry)
    assert "conflicts with an existing service" in exc_info.value.detail
    assert registry.get_local(_tool_id("finance", "balance")) is not None
    assert registry.get_executor(_tool_id("finance", "balance")) is finance_executor

    # Through the plural registrar the same squatter is skipped with a
    # warning while the legacy upstream registers normally.
    settings = _finance_settings(
        MCP_UPSTREAMS=[
            _e2b_spec(
                public_tool_id=_tool_id("finance", "balance"),
                multi_tool_enabled=False,
                tool_name="sandbox.create",
            )
        ]
    )
    registered = await register_configured_upstream_mcps(
        settings=settings, registry=registry
    )
    assert [item["service_id"] for item in registered] == [
        _tool_id("finance", "balance")
    ]
    assert registry.get_local(_tool_id("finance", "balance")) is not None


@pytest.mark.anyio
async def test_plural_registration_isolates_invalid_named_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # G12: a semantically malformed named entry fails that upstream only.
    # The legacy slot still registers; the invalid entry is reported by
    # the builder and never reaches discovery.
    finance_session = FakeSession(
        tools=[Tool(name="balance", inputSchema={"type": "object"})]
    )
    _install_fake_sessions(monkeypatch, {"http://localhost:9000/mcp": finance_session})
    registry = ServiceRegistry()
    settings = _finance_settings(MCP_UPSTREAMS=[_e2b_spec(bearer_token="")])
    registered = await register_configured_upstream_mcps(
        settings=settings, registry=registry
    )
    assert [item["service_id"] for item in registered] == [
        _tool_id("finance", "balance")
    ]
    assert registry.get_local(_tool_id("finance", "balance")) is not None

    from app.services.upstream_mcp import build_upstream_configurations

    configurations, failures = build_upstream_configurations(settings)
    assert [configuration.name for configuration in configurations] == [""]
    assert len(failures) == 1
    assert failures[0].name == "e2b"
    assert "upstream 'e2b' bearer_token" in failures[0].detail


@pytest.mark.anyio
async def test_health_reports_each_configured_upstream(clean_database) -> None:
    from app.core.config import get_settings

    settings = get_settings()
    saved = {
        field: getattr(settings, field)
        for field in (
            "MCP_UPSTREAM_ENABLED",
            "MCP_UPSTREAM_MULTI_TOOL_ENABLED",
            "MCP_UPSTREAM_PUBLIC_TOOL_ID",
            "MCP_UPSTREAMS",
        )
    }
    registry = get_service_registry()
    registry.unregister_execution_backend("upstream_mcp")

    def _register(service_id: str, name: str, origin: str, owner: str) -> None:
        from app.schemas.billing import ServiceCategory

        # Health verifies registered-adapter ownership, so the executor
        # must be a real adapter whose configuration names the owning
        # upstream and carries the derived per-tool public ID.
        configuration = UpstreamMcpConfiguration(
            url=f"{origin}/mcp",
            origin=origin,
            tool_name=name,
            public_tool_id=service_id,
            bearer_token=SecretStr("health-test-token"),
            credits_per_call=Decimal("1"),
            connect_timeout_seconds=5.0,
            call_timeout_seconds=30.0,
            max_response_bytes=1024,
            environment="local",
            multi_tool_enabled=True,
            name=owner,
        )
        registry.register_upstream(
            service_id=service_id,
            name=name,
            description="Gateway-owned upstream tool",
            category=ServiceCategory.PLATFORM_FEE,
            executor=UpstreamMcpAdapter(configuration),
            input_schema={"type": "object"},
            output_schema=None,
            credits_per_unit=1.0,
            upstream_tool_name=name,
            upstream_origin=origin,
        )

    try:
        settings.MCP_UPSTREAM_ENABLED = True
        settings.MCP_UPSTREAM_MULTI_TOOL_ENABLED = True
        settings.MCP_UPSTREAM_PUBLIC_TOOL_ID = "finance"
        settings.MCP_UPSTREAMS = [McpUpstreamSettings(**_e2b_spec())]
        _register("finance.balance", "balance", "http://localhost:9000", "")
        _register("finance.transfer", "transfer", "http://localhost:9000", "")
        _register(
            "e2b.sandbox.create", "sandbox.create", "http://localhost:9100", "e2b"
        )

        result = await _check_upstream_mcp()
        assert result["status"] == "up"
        # The top-level count describes the primary (legacy) upstream
        # only; the aggregate lives in the per-upstream entries.
        assert result["upstream_tool_count"] == 2
        entries = {entry["name"]: entry for entry in result["upstreams"]}
        assert entries["legacy"]["upstream_tool_count"] == 2
        assert entries["e2b"]["upstream_tool_count"] == 1
        assert entries["e2b"]["status"] == "up"
        assert entries["e2b"]["public_tool_id"] == "e2b"

        registry.unregister_execution_backend("upstream_mcp")
        _register("finance.balance", "balance", "http://localhost:9000", "")
        result = await _check_upstream_mcp()
        # D6: a named upstream being down degrades the check but never
        # flips the legacy (primary) health signal to "down".
        assert result["status"] == "degraded"
        entries = {entry["name"]: entry for entry in result["upstreams"]}
        assert entries["legacy"]["status"] == "up"
        assert entries["e2b"]["status"] == "down"
    finally:
        registry.unregister_execution_backend("upstream_mcp")
        for field, value in saved.items():
            setattr(settings, field, value)


# ---------------------------------------------------------------------------
# Contract-checklist regression tests (G6-G12 of the multi-upstream
# contract checklist). The checklist's G1-G5 are the pre-existing suites
# (governed, demo echo, generator, dispatch, lifespan); G13 is an
# operator-run post-deploy staging check, not a CI test.
# ---------------------------------------------------------------------------


async def _record_dispatch() -> None:
    return None


def _golden_tools() -> list[Tool]:
    """The exact tool set the golden manifest fixture was generated from."""
    return [
        Tool(
            name="balance",
            description="Check the balance",
            inputSchema={
                "type": "object",
                "properties": {"account_id": {"type": "string"}},
                "required": ["account_id"],
            },
        ),
        Tool(
            name="transfer",
            inputSchema={
                "type": "object",
                "properties": {"amount": {"type": "number"}},
                "required": ["amount"],
            },
            outputSchema={
                "type": "object",
                "properties": {"transfer_id": {"type": "string"}},
            },
        ),
        Tool(name="refund", inputSchema={"type": "object"}),
    ]


@pytest.mark.anyio
async def test_plural_legacy_only_manifest_matches_pre_change_golden(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # G6: the golden fixture was generated by running the PRE-EXISTING
    # singular registrar (register_configured_upstream_mcp on origin/main)
    # against this fixed fake upstream. The plural path in legacy-only
    # mode must reproduce it field-for-field, order included.
    finance_session = FakeSession(tools=_golden_tools())
    e2b_session = FakeSession(
        tools=[Tool(name="sandbox.create", inputSchema={"type": "object"})]
    )
    _install_fake_sessions(monkeypatch, {"http://localhost:9000/mcp": finance_session})
    registry = ServiceRegistry()
    await register_configured_upstream_mcps(
        settings=_finance_settings(), registry=registry
    )
    manifest = McpGenerator(registry).generate_tools_json()
    manifest.pop("generated_at")
    golden = json.loads(
        (
            Path(__file__).parent / "fixtures" / "upstream_multi_golden_manifest.json"
        ).read_text(encoding="utf-8")
    )
    assert manifest == golden

    # Adding a second upstream appends after the finance entries and
    # leaves every finance entry identical.
    _install_fake_sessions(
        monkeypatch,
        {
            "http://localhost:9000/mcp": finance_session,
            "http://localhost:9100/mcp": e2b_session,
        },
    )
    combined = ServiceRegistry()
    await register_configured_upstream_mcps(
        settings=_finance_settings(MCP_UPSTREAMS=[_e2b_spec()]),
        registry=combined,
    )
    combined_manifest = McpGenerator(combined).generate_tools_json()
    assert combined_manifest["tools"][: len(golden["tools"])] == golden["tools"]
    assert [
        tool["name"] for tool in combined_manifest["tools"][len(golden["tools"]) :]
    ] == [_tool_id("e2b", "sandbox.create")]


@pytest.mark.anyio
async def test_register_one_upstream_never_deregisters_another(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # G7 / D1: registration and re-registration are scoped per upstream.
    finance_session = FakeSession(
        tools=[
            Tool(name="balance", inputSchema={"type": "object"}),
            Tool(name="transfer", inputSchema={"type": "object"}),
        ]
    )
    e2b_session = FakeSession(
        tools=[Tool(name="sandbox.create", inputSchema={"type": "object"})]
    )
    _install_fake_sessions(
        monkeypatch,
        {
            "http://localhost:9000/mcp": finance_session,
            "http://localhost:9100/mcp": e2b_session,
        },
    )
    registry = ServiceRegistry()
    configurations, failures = build_upstream_configurations(
        _finance_settings(MCP_UPSTREAMS=[_e2b_spec()])
    )
    assert failures == []
    finance_configuration, e2b_configuration = configurations

    await register_upstream_mcp(finance_configuration, registry=registry)
    finance_ids = [_tool_id("finance", "balance"), _tool_id("finance", "transfer")]
    records_before = {sid: registry.get_local(sid) for sid in finance_ids}
    executors_before = {sid: registry.get_executor(sid) for sid in finance_ids}
    assert all(record is not None for record in records_before.values())
    assert all(executor is not None for executor in executors_before.values())

    await register_upstream_mcp(e2b_configuration, registry=registry)
    await register_upstream_mcp(e2b_configuration, registry=registry)

    for service_id in finance_ids:
        assert registry.get_local(service_id) == records_before[service_id]
        assert registry.get_executor(service_id) is executors_before[service_id]
    assert registry.get_local(_tool_id("e2b", "sandbox.create")) is not None


class _FailingSession(FakeSession):
    """A session whose tools/list raises the configured exception."""

    def __init__(self, exc: Exception) -> None:
        super().__init__(tools=[])
        self._exc = exc

    async def list_tools(self, cursor: str | None = None) -> ListToolsResult:
        del cursor
        raise self._exc


class _SleepingSession(FakeSession):
    """A session whose tools/list never answers within the call timeout."""

    async def list_tools(self, cursor: str | None = None) -> ListToolsResult:
        del cursor
        await asyncio.sleep(30)
        return ListToolsResult(tools=self.tools)


@pytest.mark.anyio
@pytest.mark.parametrize("failure", ["raise", "timeout"])
async def test_named_upstream_discovery_failure_is_isolated(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    # G8 / D2: a named upstream that cannot be discovered (connection
    # error or timeout) is skipped; the legacy upstream registers, stays
    # invocable, and startup does not abort.
    finance_session = FakeSession(
        tools=[Tool(name="balance", inputSchema={"type": "object"})]
    )
    if failure == "raise":
        bad_session: FakeSession = _FailingSession(
            httpx.ConnectError(
                "connection refused",
                request=httpx.Request("POST", "http://localhost:9100/mcp"),
            )
        )
        spec = _e2b_spec()
    else:
        bad_session = _SleepingSession(
            tools=[Tool(name="sandbox.create", inputSchema={"type": "object"})]
        )
        spec = _e2b_spec(call_timeout_seconds=0.05)
    _install_fake_sessions(
        monkeypatch,
        {
            "http://localhost:9000/mcp": finance_session,
            "http://localhost:9100/mcp": bad_session,
        },
    )
    registry = ServiceRegistry()
    registered = await register_configured_upstream_mcps(
        settings=_finance_settings(MCP_UPSTREAMS=[spec]), registry=registry
    )
    assert [item["service_id"] for item in registered] == [
        _tool_id("finance", "balance")
    ]
    assert registry.get_local(_tool_id("e2b", "sandbox.create")) is None

    adapter = registry.get_executor(_tool_id("finance", "balance"))
    assert adapter is not None
    result = await adapter.call_tool(
        {},
        invocation_id="inv-g8",
        idempotency_key="key-g8",
        before_dispatch=_record_dispatch,
    )
    assert result.is_error is False
    assert [call["name"] for call in finance_session.calls] == ["balance"]


@pytest.mark.anyio
async def test_legacy_discovery_failure_still_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # G8 inverse / D2: the legacy slot keeps fail-closed boot semantics.
    bad_session = _FailingSession(
        httpx.ConnectError(
            "connection refused",
            request=httpx.Request("POST", "http://localhost:9000/mcp"),
        )
    )
    _install_fake_sessions(monkeypatch, {"http://localhost:9000/mcp": bad_session})
    registry = ServiceRegistry()
    with pytest.raises(UpstreamMcpConfigurationError):
        await register_configured_upstream_mcps(
            settings=_finance_settings(), registry=registry
        )


@pytest.mark.anyio
async def test_each_upstream_session_uses_its_own_url_and_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # G9: per-upstream routing — each session is opened with its own
    # configuration's URL and bearer token, and each upstream's tools are
    # called only on its own session.
    sessions = {
        "http://localhost:9000/mcp": FakeSession(
            tools=[Tool(name="balance", inputSchema={"type": "object"})]
        ),
        "http://localhost:9100/mcp": FakeSession(
            tools=[Tool(name="sandbox.create", inputSchema={"type": "object"})]
        ),
    }
    opened: list[tuple[str, str]] = []

    @asynccontextmanager
    async def recording_session(
        self: UpstreamMcpAdapter, **_kwargs: Any
    ) -> AsyncIterator[FakeSession]:
        opened.append(
            (
                self.configuration.url,
                self.configuration.bearer_token.get_secret_value(),
            )
        )
        yield sessions[self.configuration.url]

    monkeypatch.setattr(UpstreamMcpAdapter, "_session", recording_session)
    registry = ServiceRegistry()
    await register_configured_upstream_mcps(
        settings=_finance_settings(MCP_UPSTREAMS=[_e2b_spec()]),
        registry=registry,
    )
    assert ("http://localhost:9000/mcp", "secret-finance-token") in opened
    assert ("http://localhost:9100/mcp", "secret-e2b-token") in opened

    finance_adapter = registry.get_executor(_tool_id("finance", "balance"))
    e2b_adapter = registry.get_executor(_tool_id("e2b", "sandbox.create"))
    assert finance_adapter is not None and e2b_adapter is not None
    await finance_adapter.call_tool(
        {},
        invocation_id="inv-g9-finance",
        idempotency_key="key-g9-finance",
        before_dispatch=_record_dispatch,
    )
    await e2b_adapter.call_tool(
        {},
        invocation_id="inv-g9-e2b",
        idempotency_key="key-g9-e2b",
        before_dispatch=_record_dispatch,
    )
    assert [call["name"] for call in sessions["http://localhost:9000/mcp"].calls] == [
        "balance"
    ]
    assert [call["name"] for call in sessions["http://localhost:9100/mcp"].calls] == [
        "sandbox.create"
    ]


@pytest.mark.anyio
async def test_duplicate_tool_names_inside_one_upstream_fail_only_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # G10b: duplicate tool names within the named upstream's own
    # tools/list fail that upstream only.
    finance_session = FakeSession(
        tools=[Tool(name="balance", inputSchema={"type": "object"})]
    )
    duplicate_session = FakeSession(
        tools=[
            Tool(name="sandbox.create", inputSchema={"type": "object"}),
            Tool(
                name="sandbox.create",
                inputSchema={
                    "type": "object",
                    "properties": {"other": {"type": "string"}},
                },
            ),
        ]
    )
    _install_fake_sessions(
        monkeypatch,
        {
            "http://localhost:9000/mcp": finance_session,
            "http://localhost:9100/mcp": duplicate_session,
        },
    )
    registry = ServiceRegistry()
    registered = await register_configured_upstream_mcps(
        settings=_finance_settings(MCP_UPSTREAMS=[_e2b_spec()]),
        registry=registry,
    )
    assert [item["service_id"] for item in registered] == [
        _tool_id("finance", "balance")
    ]
    assert registry.get_local(_tool_id("e2b", "sandbox.create")) is None


def test_two_upstreams_never_share_a_sanitized_origin() -> None:
    # G10c / E5: dispatch status lookups are keyed by sanitized origin, so
    # a named upstream on the legacy origin (different path, same
    # host:port) is rejected at build time for that upstream only.
    settings = _finance_settings(
        MCP_UPSTREAMS=[_e2b_spec(url="http://localhost:9000/other")]
    )
    configurations, failures = build_upstream_configurations(settings)
    assert [configuration.name for configuration in configurations] == [""]
    assert len(failures) == 1
    assert failures[0].name == "e2b"
    assert "origin http://localhost:9000" in failures[0].detail
    with pytest.raises(UpstreamMcpConfigurationError):
        configured_upstream_configurations(settings)


def test_mcp_upstreams_env_matrix(monkeypatch: pytest.MonkeyPatch) -> None:
    # G12: the env surface — legacy only, legacy + named JSON, and a JSON
    # syntax error failing Settings construction.
    legacy_kwargs: dict[str, Any] = {
        "ENVIRONMENT": "local",
        "MCP_UPSTREAM_ENABLED": True,
        "MCP_UPSTREAM_URL": "http://localhost:9000/mcp",
        "MCP_UPSTREAM_TOOL_NAME": "",
        "MCP_UPSTREAM_PUBLIC_TOOL_ID": "finance",
        "MCP_UPSTREAM_MULTI_TOOL_ENABLED": True,
        "MCP_UPSTREAM_BEARER_TOKEN": "secret-finance-token",
        "MCP_UPSTREAM_CREDITS_PER_CALL": "1",
    }
    monkeypatch.delenv("MCP_UPSTREAMS", raising=False)
    configurations, failures = build_upstream_configurations(
        Settings(_env_file=None, **legacy_kwargs)
    )
    assert [configuration.name for configuration in configurations] == [""]
    assert failures == []

    monkeypatch.setenv("MCP_UPSTREAMS", json.dumps([_e2b_spec()]))
    configurations, failures = build_upstream_configurations(
        Settings(_env_file=None, **legacy_kwargs)
    )
    assert [configuration.name for configuration in configurations] == ["", "e2b"]
    assert failures == []
    # Peer screening is attached once more than one upstream is configured.
    assert configurations[0].peer_bearer_tokens
    assert (
        configurations[0].peer_bearer_tokens[0].get_secret_value() == "secret-e2b-token"
    )
    assert (
        configurations[1].peer_bearer_tokens[0].get_secret_value()
        == "secret-finance-token"
    )

    monkeypatch.setenv("MCP_UPSTREAMS", "[{not json")
    with pytest.raises(SettingsError):
        Settings(_env_file=None, **legacy_kwargs)


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    from app.main import app

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as test_client:
        yield test_client


_FINANCE_TOOL_NAMES = [
    "accounts.list",
    "accounts.get",
    "balance.get",
    "payments.create",
    "payments.get",
    "payments.list",
    "transfers.create",
    "transfers.get",
    "cards.list",
    "cards.get",
    "payouts.create",
    "payouts.get",
    "refunds.create",
]


@pytest.mark.anyio
async def test_preissued_permit_survives_second_upstream_registration(
    client: AsyncClient,
    clean_database: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # G11: a permit issued against the legacy-only registration keeps
    # authorizing after a second upstream registers; replaying the first
    # call's idempotency key returns the recorded receipt with no second
    # dispatch and no second charge, and the same permit still authorizes
    # a fresh call to another of its tools.
    from tests.test_trust_helpers import BOOTSTRAP_HEADERS, provision_agent_wallet

    finance_session = FakeSession(
        tools=[
            Tool(name=name, inputSchema={"type": "object"})
            for name in _FINANCE_TOOL_NAMES
        ]
    )
    e2b_session = FakeSession(
        tools=[Tool(name="sandbox.create", inputSchema={"type": "object"})]
    )
    _install_fake_sessions(
        monkeypatch,
        {
            "http://localhost:9000/mcp": finance_session,
            "http://localhost:9100/mcp": e2b_session,
        },
    )
    registry = get_service_registry()
    finance_ids = [_tool_id("finance", name) for name in _FINANCE_TOOL_NAMES]
    e2b_id = _tool_id("e2b", "sandbox.create")

    async def wallet_balance(wallet_id: str) -> float:
        response = await client.get(
            f"/v1/billing/wallets/{wallet_id}", headers=BOOTSTRAP_HEADERS
        )
        assert response.status_code == 200
        return float(response.json()["balance"])

    try:
        # Phase 1: legacy-only registration, exactly as production runs
        # today, then a permit naming all thirteen finance-style IDs.
        await register_configured_upstream_mcps(
            settings=_finance_settings(), registry=registry
        )
        provisioned = await provision_agent_wallet(client)
        wallet_id = provisioned["agent_wallet_id"]
        balance_before = await wallet_balance(wallet_id)
        permit_response = await client.post(
            "/v1/permits",
            json={
                "issuer_wallet_id": wallet_id,
                "subject_wallet_id": wallet_id,
                "subject_key_id": provisioned["key_id"],
                "allowed_tools": finance_ids,
                "scopes": [f"tool:{tool_id}:invoke" for tool_id in finance_ids]
                + ["billing:charge"],
                "max_credits": balance_before,
                "requires_human_approval": False,
                "expires_at": (
                    datetime.now(timezone.utc) + timedelta(minutes=30)
                ).isoformat(),
            },
            headers={**BOOTSTRAP_HEADERS, "Idempotency-Key": "g11-permit"},
        )
        assert permit_response.status_code == 201
        permit_id = permit_response.json()["permit_id"]

        def call_body(tool_id: str, key: str) -> dict[str, Any]:
            return {
                "jsonrpc": "2.0",
                "id": f"call-{key}",
                "method": "tools/call",
                "params": {
                    "name": tool_id,
                    "arguments": {},
                    "mcpContext": {
                        "wallet_id": wallet_id,
                        "permit_id": permit_id,
                        "idempotency_key": key,
                    },
                },
            }

        first = await client.post(
            "/mcp/messages",
            json=call_body(finance_ids[0], "g11-call-1"),
            headers=provisioned["agent_headers"],
        )
        assert first.status_code == 200
        assert first.json()["result"]["isError"] is False
        receipt_id = first.json()["result"]["receipt"]["receipt_id"]
        balance_after_first = await wallet_balance(wallet_id)
        assert balance_before - balance_after_first == pytest.approx(1.0)
        assert [call["name"] for call in finance_session.calls] == [
            _FINANCE_TOOL_NAMES[0]
        ]

        # Phase 2: the second upstream registers; everything re-registers.
        await register_configured_upstream_mcps(
            settings=_finance_settings(MCP_UPSTREAMS=[_e2b_spec()]),
            registry=registry,
        )
        assert registry.get_local(e2b_id) is not None

        replay = await client.post(
            "/mcp/messages",
            json=call_body(finance_ids[0], "g11-call-1"),
            headers=provisioned["agent_headers"],
        )
        assert replay.status_code == 200
        assert replay.json()["result"]["receipt"]["receipt_id"] == receipt_id
        assert [call["name"] for call in finance_session.calls] == [
            _FINANCE_TOOL_NAMES[0]
        ]
        assert await wallet_balance(wallet_id) == balance_after_first

        second = await client.post(
            "/mcp/messages",
            json=call_body(finance_ids[1], "g11-call-2"),
            headers=provisioned["agent_headers"],
        )
        assert second.status_code == 200
        assert second.json()["result"]["isError"] is False
        assert [call["name"] for call in finance_session.calls] == [
            _FINANCE_TOOL_NAMES[0],
            _FINANCE_TOOL_NAMES[1],
        ]
    finally:
        for service_id in [*finance_ids, e2b_id]:
            registry.unregister_local(service_id)


# ---------------------------------------------------------------------------
# PR #677 review-triage regression tests. Each test names the triage
# finding it pins; the four findings triaged NOT-REAL (#3, #5, #14, #17)
# are deliberate contract decisions and intentionally have no test here.
# ---------------------------------------------------------------------------


def test_schema_malformed_entries_fail_only_themselves(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Triage #1: a schema-malformed MCP_UPSTREAMS entry (missing field,
    # wrong type, not an object) fails that entry only. Settings
    # construction and the legacy upstream are unaffected.
    monkeypatch.setenv(
        "MCP_UPSTREAMS",
        json.dumps(
            [
                {
                    "name": "broken",
                    "public_tool_id": "broken",
                    "bearer_token": "tok-broken-value",
                },
                {
                    "name": 42,
                    "url": "http://localhost:9200/mcp",
                    "public_tool_id": "wrong-type",
                },
                "not-an-object",
                _e2b_spec(),
            ]
        ),
    )
    settings = _finance_settings()
    configurations, failures = build_upstream_configurations(settings)
    assert [configuration.name for configuration in configurations] == ["", "e2b"]
    assert [failure.name for failure in failures] == ["broken", "entry 2", "entry 3"]
    assert "url" in failures[0].detail
    # Failure text names fields and error kinds only, never entry values.
    for failure in failures:
        assert "tok-broken-value" not in failure.detail
    with pytest.raises(UpstreamMcpConfigurationError):
        configured_upstream_configurations(settings)


def test_settings_validation_errors_hide_input_values() -> None:
    # Triage #10: a failed Settings validation must not embed the raw
    # input (which may be a credential) in the error text.
    with pytest.raises(ValidationError) as exc_info:
        Settings(_env_file=None, PORT="not-a-port-value")
    assert "not-a-port-value" not in str(exc_info.value)


def test_build_rejects_dot_prefix_related_public_tool_ids() -> None:
    # Triage #4: namespace separation covers dot-prefix relations in
    # either direction, not just exact equality.
    inside_legacy = _finance_settings(
        MCP_UPSTREAMS=[_e2b_spec(public_tool_id="finance.balance")]
    )
    configurations, failures = build_upstream_configurations(inside_legacy)
    assert [configuration.name for configuration in configurations] == [""]
    assert len(failures) == 1
    assert "namespace" in failures[0].detail

    inside_named = _finance_settings(
        MCP_UPSTREAMS=[
            _e2b_spec(),
            _e2b_spec(
                name="extra",
                url="http://localhost:9200/mcp",
                public_tool_id="e2b.extra",
            ),
        ]
    )
    configurations, failures = build_upstream_configurations(inside_named)
    assert [configuration.name for configuration in configurations] == ["", "e2b"]
    assert len(failures) == 1
    assert failures[0].name == "extra"

    prefix_of_named = _finance_settings(
        MCP_UPSTREAMS=[
            _e2b_spec(
                name="extra",
                url="http://localhost:9200/mcp",
                public_tool_id="e2b.extra",
            ),
            _e2b_spec(),
        ]
    )
    configurations, failures = build_upstream_configurations(prefix_of_named)
    assert [configuration.name for configuration in configurations] == ["", "extra"]
    assert len(failures) == 1
    assert failures[0].name == "e2b"

    # A merely similar ID with no dot relation is not a namespace clash.
    unrelated = _finance_settings(MCP_UPSTREAMS=[_e2b_spec(public_tool_id="e2")])
    configurations, failures = build_upstream_configurations(unrelated)
    assert failures == []


def test_configured_upstreams_scrubs_bearer_tokens() -> None:
    # Triage #13: descriptors are served on the unauthenticated health
    # endpoint, so no configured bearer token value may appear in any
    # descriptor field, whether the entry is accepted or rejected.
    settings = _finance_settings(
        MCP_UPSTREAMS=[
            _e2b_spec(
                name="e2b-secret-e2b-token",
                public_tool_id="e2b.secret-e2b-token",
            ),
            {
                "name": "broken",
                "public_tool_id": "leak.secret-broken-token",
                "bearer_token": "secret-broken-token",
            },
        ]
    )
    descriptors = configured_upstreams(settings)
    for descriptor in descriptors:
        assert "secret-e2b-token" not in descriptor.name
        assert "secret-e2b-token" not in descriptor.public_tool_id
        assert "secret-broken-token" not in descriptor.name
        assert "secret-broken-token" not in descriptor.public_tool_id
    assert descriptors[1].name == "e2b-***"
    assert descriptors[1].public_tool_id == "e2b.***"
    # The schema-invalid entry degrades to a generic descriptor with
    # none of its raw fields.
    assert descriptors[2].name == "invalid"
    assert descriptors[2].public_tool_id == ""


@pytest.mark.anyio
async def test_health_rejected_upstream_does_not_borrow_legacy_status(
    clean_database,
) -> None:
    # Triage #8/#11: a named entry rejected for reusing the legacy
    # public_tool_id keeps its descriptor, but health must not attribute
    # the legacy upstream's registrations to it.
    from app.core.config import get_settings

    settings = get_settings()
    saved = {
        field: getattr(settings, field)
        for field in (
            "MCP_UPSTREAM_ENABLED",
            "MCP_UPSTREAM_MULTI_TOOL_ENABLED",
            "MCP_UPSTREAM_PUBLIC_TOOL_ID",
            "MCP_UPSTREAMS",
        )
    }
    registry = get_service_registry()
    registry.unregister_execution_backend("upstream_mcp")

    def _register_legacy_tool() -> None:
        from app.schemas.billing import ServiceCategory

        configuration = UpstreamMcpConfiguration(
            url="http://localhost:9000/mcp",
            origin="http://localhost:9000",
            tool_name="balance",
            public_tool_id="finance.balance",
            bearer_token=SecretStr("health-test-token"),
            credits_per_call=Decimal("1"),
            connect_timeout_seconds=5.0,
            call_timeout_seconds=30.0,
            max_response_bytes=1024,
            environment="local",
            multi_tool_enabled=True,
            name="",
        )
        registry.register_upstream(
            service_id="finance.balance",
            name="balance",
            description="Gateway-owned upstream tool",
            category=ServiceCategory.PLATFORM_FEE,
            executor=UpstreamMcpAdapter(configuration),
            input_schema={"type": "object"},
            output_schema=None,
            credits_per_unit=1.0,
            upstream_tool_name="balance",
            upstream_origin="http://localhost:9000",
        )

    try:
        settings.MCP_UPSTREAM_ENABLED = True
        settings.MCP_UPSTREAM_MULTI_TOOL_ENABLED = True
        settings.MCP_UPSTREAM_PUBLIC_TOOL_ID = "finance"
        settings.MCP_UPSTREAMS = [_e2b_spec(public_tool_id="finance")]
        _register_legacy_tool()

        result = await _check_upstream_mcp()
        assert result["status"] == "degraded"
        entries = {entry["name"]: entry for entry in result["upstreams"]}
        assert entries["legacy"]["status"] == "up"
        assert entries["e2b"]["status"] == "down"
        assert entries["e2b"]["upstream_tool_count"] == 0
    finally:
        registry.unregister_execution_backend("upstream_mcp")
        for field, value in saved.items():
            setattr(settings, field, value)


class _CountingSession(FakeSession):
    """FakeSession that records how often tools/list was requested."""

    def __init__(self, *, tools: list[Tool]) -> None:
        super().__init__(tools=tools)
        self.list_calls = 0

    async def list_tools(self, cursor: str | None = None) -> ListToolsResult:
        self.list_calls += 1
        return await super().list_tools(cursor)


def _demo_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "ENABLE_DEMO_TENANT": True,
        "DEMO_ALLOWED_TOOLS": "partner.echo",
        "MCP_DEMO_ECHO_ENABLED": True,
        "MCP_DEMO_ECHO_URL": "http://localhost:9001/mcp",
        "MCP_DEMO_ECHO_BEARER_TOKEN": "secret-demo-token",
        "MCP_DEMO_ECHO_CREDITS_PER_CALL": "0.25",
    }
    values.update(overrides)
    return _finance_settings(**values)


@pytest.mark.anyio
async def test_plural_startup_preserves_ordinary_partner_echo_upstream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Triage #9/#15/#16: partner.echo is a supported ordinary upstream
    # ID. With the demo echo also enabled, plural startup must not
    # remove the ordinary upstream as if it were the demo record, must
    # not skip over it on re-registration, and the demo registration
    # reports its tool ID conflict instead of taking the ID over.
    settings = _demo_settings(
        MCP_UPSTREAM_URL="http://localhost:9000/mcp",
        MCP_UPSTREAM_PUBLIC_TOOL_ID="partner.echo",
        MCP_UPSTREAM_MULTI_TOOL_ENABLED=False,
        MCP_UPSTREAM_TOOL_NAME="echo",
    )
    ordinary_session = _CountingSession(
        tools=[Tool(name="echo", inputSchema={"type": "object"})]
    )
    demo_session = _CountingSession(
        tools=[Tool(name="partner.echo", inputSchema={"type": "object"})]
    )
    _install_fake_sessions(
        monkeypatch,
        {
            "http://localhost:9000/mcp": ordinary_session,
            "http://localhost:9001/mcp": demo_session,
        },
    )
    registry = ServiceRegistry()
    await register_configured_upstream_mcps(settings=settings, registry=registry)
    executor = registry.get_executor("partner.echo")
    assert isinstance(executor, UpstreamMcpAdapter)
    assert executor.configuration.dedicated_demo_echo is False
    assert demo_session.list_calls == 0

    # Re-registration replaces the ordinary upstream; it is never
    # treated as the demo record and left stale.
    await register_configured_upstream_mcps(settings=settings, registry=registry)
    replacement = registry.get_executor("partner.echo")
    assert isinstance(replacement, UpstreamMcpAdapter)
    assert replacement is not executor
    assert replacement.configuration.dedicated_demo_echo is False
    assert demo_session.list_calls == 0


@pytest.mark.anyio
async def test_demo_echo_rejected_when_origin_matches_named_upstream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Triage #6: the demo echo's dedicated-binding check covers every
    # governed upstream, not just the legacy primary. Here the demo URL
    # shares the named e2b upstream's sanitized origin.
    settings = _demo_settings(
        MCP_UPSTREAMS=[_e2b_spec()],
        MCP_DEMO_ECHO_URL="http://localhost:9100/demo",
    )
    finance_session = FakeSession(
        tools=[Tool(name="balance", inputSchema={"type": "object"})]
    )
    e2b_session = FakeSession(
        tools=[Tool(name="sandbox.create", inputSchema={"type": "object"})]
    )
    demo_session = _CountingSession(
        tools=[Tool(name="partner.echo", inputSchema={"type": "object"})]
    )
    _install_fake_sessions(
        monkeypatch,
        {
            "http://localhost:9000/mcp": finance_session,
            "http://localhost:9100/mcp": e2b_session,
            "http://localhost:9100/demo": demo_session,
        },
    )
    registry = ServiceRegistry()
    registered = await register_configured_upstream_mcps(
        settings=settings, registry=registry
    )
    assert {item["service_id"] for item in registered} == {
        _tool_id("finance", "balance"),
        _tool_id("e2b", "sandbox.create"),
    }
    assert registry.get_local("partner.echo") is None
    assert demo_session.list_calls == 0


@pytest.mark.anyio
async def test_demo_echo_peer_token_screening_is_symmetric(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Triage #7: with the demo echo enabled, governed adapters screen
    # the demo token as a peer secret, and the demo adapter screens
    # every governed token.
    settings = _demo_settings(MCP_UPSTREAMS=[_e2b_spec()])
    finance_session = FakeSession(
        tools=[Tool(name="balance", inputSchema={"type": "object"})]
    )
    e2b_session = FakeSession(
        tools=[Tool(name="sandbox.create", inputSchema={"type": "object"})]
    )
    demo_session = FakeSession(
        tools=[Tool(name="partner.echo", inputSchema={"type": "object"})]
    )
    _install_fake_sessions(
        monkeypatch,
        {
            "http://localhost:9000/mcp": finance_session,
            "http://localhost:9100/mcp": e2b_session,
            "http://localhost:9001/mcp": demo_session,
        },
    )
    registry = ServiceRegistry()
    await register_configured_upstream_mcps(settings=settings, registry=registry)

    def peer_values(service_id: str) -> set[str]:
        executor = registry.get_executor(service_id)
        assert isinstance(executor, UpstreamMcpAdapter)
        return {
            token.get_secret_value()
            for token in executor.configuration.peer_bearer_tokens
        }

    assert peer_values(_tool_id("finance", "balance")) == {
        "secret-e2b-token",
        "secret-demo-token",
    }
    assert peer_values(_tool_id("e2b", "sandbox.create")) == {
        "secret-finance-token",
        "secret-demo-token",
    }
    demo_executor = registry.get_executor("partner.echo")
    assert isinstance(demo_executor, UpstreamMcpAdapter)
    assert demo_executor.configuration.dedicated_demo_echo is True
    assert peer_values("partner.echo") == {
        "secret-finance-token",
        "secret-e2b-token",
    }


class _ChargedFailureReached(RuntimeError):
    pass


def _router_dispatch_fakes(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Any, list[dict[str, Any]]]:
    """Fake the durable dispatch boundary for router completion tests."""
    from app.routers import mcp as mcp_router
    from app.services.mcp_dispatch_attempts import DispatchResultTooLargeError

    completed: list[dict[str, Any]] = []

    class DispatchService:
        async def claim_dispatch(self, _attempt_id: str) -> None:
            return None

        async def complete(self, **kwargs: Any) -> Any:
            from types import SimpleNamespace

            result_payload = kwargs.get("result_payload")
            size = (
                len(json.dumps(result_payload).encode("utf-8"))
                if result_payload is not None
                else 0
            )
            if size > kwargs["max_result_bytes"]:
                raise DispatchResultTooLargeError("dispatch_result_too_large")
            completed.append(kwargs)
            return SimpleNamespace(
                attempt_id=kwargs["attempt_id"],
                state=kwargs["state"],
                upstream_tool_name="sandbox.create",
                upstream_origin="http://localhost:9100",
                response_hash="response-hash",
            )

    async def fake_audit(**_kwargs: Any) -> Any:
        from types import SimpleNamespace

        return SimpleNamespace(event_id="event-1")

    class ReceiptService:
        async def create_receipt(self, **_kwargs: Any) -> Any:
            from types import SimpleNamespace

            return SimpleNamespace(receipt_id="receipt-1")

    monkeypatch.setattr(mcp_router, "_audit_mcp_invocation", fake_audit)
    monkeypatch.setattr(mcp_router, "get_receipt_service", lambda: ReceiptService())
    monkeypatch.setattr(
        mcp_router,
        "_receipt_response_payload",
        lambda receipt: {"receipt_id": receipt.receipt_id},
    )
    monkeypatch.setattr(mcp_router, "_permit_constraints_snapshot", lambda _p: {})
    return DispatchService(), completed


async def _run_router_dispatch(executor: Any, dispatch_service: Any) -> dict[str, Any]:
    from types import SimpleNamespace

    from app.routers import mcp as mcp_router

    class Idempotency:
        async def complete(self, **_kwargs: Any) -> None:
            return None

    return await mcp_router._execute_upstream_after_charge(
        executor=executor,
        dispatch_service=dispatch_service,
        dispatch_attempt=SimpleNamespace(
            attempt_id="attempt-1",
            updated_at=datetime(2026, 12, 27, tzinfo=timezone.utc),
        ),
        decision=object(),
        money=object(),
        idem=Idempotency(),
        permit_model=SimpleNamespace(permit_id="permit-1"),
        wallet_id="wallet-1",
        key_id="key-1",
        endpoint="/mcp/messages",
        idempotency_endpoint="/mcp/messages",
        transport="jsonrpc",
        idempotency_key="idem-1",
        idempotency_record_id="record-1",
        tool_name="e2b.sandbox",
        request_payload={"method": "tools/call"},
        arguments={},
        registered_cost=Decimal("1"),
        credits_charged=Decimal("1"),
        ledger_entry_id="ledger-1",
        description="router byte limit test",
        policy_metadata={},
        approval_check=None,
    )


@pytest.mark.anyio
async def test_dispatch_completion_uses_executing_adapter_byte_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Triage #2: durable dispatch completion bounds stored results by
    # the executing adapter's own max_response_bytes. A result the named
    # upstream's adapter accepted (larger than the legacy limit) must be
    # stored, not rejected after the charged dispatch.
    from app.routers import mcp as mcp_router
    from app.services.upstream_mcp import UpstreamMcpResult

    monkeypatch.setattr(mcp_router.settings, "MCP_UPSTREAM_MAX_RESPONSE_BYTES", 64)
    payload = {"content": "x" * 200}
    dispatch_service, completed = _router_dispatch_fakes(monkeypatch)

    class AdapterExecutor:
        configuration = UpstreamMcpConfiguration(
            url="http://localhost:9100/mcp",
            origin="http://localhost:9100",
            tool_name="sandbox.create",
            public_tool_id="e2b",
            bearer_token=SecretStr("secret-e2b-token"),
            credits_per_call=Decimal("1"),
            connect_timeout_seconds=5.0,
            call_timeout_seconds=30.0,
            max_response_bytes=4096,
            environment="local",
            name="e2b",
        )

        async def call_tool(
            self,
            _arguments: dict[str, Any],
            *,
            before_dispatch: Any,
            **_kwargs: Any,
        ) -> UpstreamMcpResult:
            await before_dispatch()
            canonical = json.dumps(payload)
            return UpstreamMcpResult(
                payload=payload,
                canonical_json=canonical,
                response_hash="response-hash",
                size_bytes=len(canonical.encode("utf-8")),
                is_error=False,
            )

    result = await _run_router_dispatch(AdapterExecutor(), dispatch_service)
    assert result["receipt"] == {"receipt_id": "receipt-1"}
    assert len(completed) == 1
    assert completed[0]["state"] == "succeeded"
    assert completed[0]["max_result_bytes"] == 4096


@pytest.mark.anyio
async def test_dispatch_completion_falls_back_to_legacy_byte_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Triage #2 fallback: an executor without an upstream configuration
    # keeps the legacy MCP_UPSTREAM_MAX_RESPONSE_BYTES bound, so an
    # oversized result is still rejected at persistence time.
    from app.routers import mcp as mcp_router
    from app.services.upstream_mcp import UpstreamMcpResult

    monkeypatch.setattr(mcp_router.settings, "MCP_UPSTREAM_MAX_RESPONSE_BYTES", 64)
    payload = {"content": "x" * 200}
    dispatch_service, completed = _router_dispatch_fakes(monkeypatch)

    class BareExecutor:
        async def call_tool(
            self,
            _arguments: dict[str, Any],
            *,
            before_dispatch: Any,
            **_kwargs: Any,
        ) -> UpstreamMcpResult:
            await before_dispatch()
            canonical = json.dumps(payload)
            return UpstreamMcpResult(
                payload=payload,
                canonical_json=canonical,
                response_hash="response-hash",
                size_bytes=len(canonical.encode("utf-8")),
                is_error=False,
            )

    async def charged_failure(**_kwargs: Any) -> None:
        raise _ChargedFailureReached

    monkeypatch.setattr(mcp_router, "_raise_charged_upstream_failure", charged_failure)
    with pytest.raises(_ChargedFailureReached):
        await _run_router_dispatch(BareExecutor(), dispatch_service)
    # The only stored completion is the small response_rejected payload,
    # bounded by the legacy limit.
    assert [entry["state"] for entry in completed] == ["response_rejected"]
    assert completed[0]["max_result_bytes"] == 64


def test_build_rejects_peer_token_in_public_fields() -> None:
    # N1 (round 2): per-configuration validation rejects only an
    # upstream's OWN token in its own public fields. A peer token inside
    # a public field - here the legacy token inside a named entry's
    # public_tool_id, which multi-tool mode would publish as a prefix -
    # must reject the later configuration.
    settings = _finance_settings(
        MCP_UPSTREAMS=[_e2b_spec(public_tool_id="e2b.secret-finance-token")]
    )
    configurations, failures = build_upstream_configurations(settings)
    assert [configuration.name for configuration in configurations] == [""]
    assert len(failures) == 1
    assert failures[0].name == "e2b"
    assert "bearer token" in failures[0].detail
    assert "secret-finance-token" not in failures[0].detail
    assert "secret-e2b-token" not in failures[0].detail

    # The other direction: the named entry's token inside the legacy
    # slot's public fields rejects the named entry, not the legacy slot.
    settings = _finance_settings(MCP_UPSTREAMS=[_e2b_spec(bearer_token="finance")])
    configurations, failures = build_upstream_configurations(settings)
    assert [configuration.name for configuration in configurations] == [""]
    assert len(failures) == 1
    assert failures[0].name == "e2b"


def test_configured_upstreams_scrubs_longest_token_first() -> None:
    # N3 (round 2): one configured token is a substring of another.
    # Scrubbing in configuration order would replace the shorter legacy
    # token first and leave the longer token's suffix ("-plus") in the
    # descriptor; longest-first replacement removes it whole.
    settings = _finance_settings(
        MCP_UPSTREAM_BEARER_TOKEN="secret-e2b-token",
        MCP_UPSTREAMS=[
            _e2b_spec(
                name="e2b-secret-e2b-token-plus",
                bearer_token="secret-e2b-token-plus",
            )
        ],
    )
    descriptors = configured_upstreams(settings)
    assert descriptors[1].name == "e2b-***"
    assert "-plus" not in descriptors[1].name
    assert "secret" not in descriptors[1].name


def test_configured_upstreams_degrades_duplicate_entries() -> None:
    # N4 (round 2): an exact duplicate entry is rejected at registration
    # for reusing the winner's name, so its descriptor must not keep the
    # winner's identity either - health ownership matching could not
    # tell them apart and the duplicate would borrow the winner's
    # registrations. It degrades to the generic descriptor instead.
    settings = _finance_settings(MCP_UPSTREAMS=[_e2b_spec(), _e2b_spec()])
    descriptors = configured_upstreams(settings)
    assert descriptors[1].name == "e2b"
    assert descriptors[1].public_tool_id == "e2b"
    assert descriptors[2].name == "invalid"
    assert descriptors[2].public_tool_id == ""
    assert descriptors[2].raw_name == ""
    assert descriptors[2].raw_public_tool_id == ""

    # A duplicate name with a different public tool ID degrades too:
    # registration rejects on the name alone.
    settings = _finance_settings(
        MCP_UPSTREAMS=[
            _e2b_spec(),
            _e2b_spec(url="http://localhost:9200/mcp", public_tool_id="e2b2"),
        ]
    )
    descriptors = configured_upstreams(settings)
    assert descriptors[2].name == "invalid"
    assert descriptors[2].public_tool_id == ""


@pytest.mark.anyio
async def test_health_matches_raw_identity_for_token_bearing_tool_id(
    clean_database,
) -> None:
    # N2 (round 2): a registered upstream whose raw public_tool_id
    # contains another configured token is displayed scrubbed on the
    # health endpoint, but health matching must use the raw identity -
    # otherwise the entry reports down while registered and healthy.
    from app.core.config import get_settings

    settings = get_settings()
    saved = {
        field: getattr(settings, field)
        for field in (
            "MCP_UPSTREAM_ENABLED",
            "MCP_UPSTREAM_MULTI_TOOL_ENABLED",
            "MCP_UPSTREAM_PUBLIC_TOOL_ID",
            "MCP_UPSTREAMS",
        )
    }
    registry = get_service_registry()
    registry.unregister_execution_backend("upstream_mcp")

    def _register_tool(service_id: str, name: str, public_tool_id: str) -> None:
        from app.schemas.billing import ServiceCategory

        configuration = UpstreamMcpConfiguration(
            url="http://localhost:9000/mcp",
            origin="http://localhost:9000",
            tool_name="balance",
            public_tool_id=public_tool_id,
            bearer_token=SecretStr("health-test-token"),
            credits_per_call=Decimal("1"),
            connect_timeout_seconds=5.0,
            call_timeout_seconds=30.0,
            max_response_bytes=1024,
            environment="local",
            multi_tool_enabled=False,
            name=name,
        )
        registry.register_upstream(
            service_id=service_id,
            name="balance",
            description="Gateway-owned upstream tool",
            category=ServiceCategory.PLATFORM_FEE,
            executor=UpstreamMcpAdapter(configuration),
            input_schema={"type": "object"},
            output_schema=None,
            credits_per_unit=1.0,
            upstream_tool_name="balance",
            upstream_origin="http://localhost:9000",
        )

    try:
        settings.MCP_UPSTREAM_ENABLED = True
        settings.MCP_UPSTREAM_MULTI_TOOL_ENABLED = False
        settings.MCP_UPSTREAM_PUBLIC_TOOL_ID = "finance"
        settings.MCP_UPSTREAMS = [
            _e2b_spec(
                public_tool_id="e2b.secret-e2b-token",
                multi_tool_enabled=False,
                tool_name="balance",
            )
        ]
        _register_tool("finance", "", "finance")
        _register_tool("e2b.secret-e2b-token", "e2b", "e2b.secret-e2b-token")

        result = await _check_upstream_mcp()
        entries = {entry["name"]: entry for entry in result["upstreams"]}
        # The token-bearing upstream is up, matched on its raw identity,
        # while the rendered entry stays scrubbed.
        assert entries["e2b"]["status"] == "up"
        assert entries["e2b"]["public_tool_id"] == "e2b.***"
        assert "secret-e2b-token" not in entries["e2b"]["public_tool_id"]
    finally:
        registry.unregister_execution_backend("upstream_mcp")
        for field, value in saved.items():
            setattr(settings, field, value)
