"""Opt-in degraded startup when the configured upstream tool is missing or duplicated."""

from __future__ import annotations

import logging
from typing import Any

import pytest

from app.core.config import Settings
from app.core.runtime_degradation import (
    REASON_UPSTREAM_MCP_TOOL_UNAVAILABLE,
    get_runtime_degradation,
    reset_runtime_degradation,
)
from app.services.service_registry import ServiceRegistry
from app.services.upstream_mcp import (
    DiscoveredUpstreamTool,
    UpstreamMcpAdapter,
    UpstreamMcpConfigurationError,
    UpstreamMcpToolCardinalityError,
    register_configured_upstream_mcp,
)

DETAIL = "configured upstream tool must appear exactly once in tools/list"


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


def _raise_cardinality(match_count: int):
    async def fake_discover(self: UpstreamMcpAdapter) -> DiscoveredUpstreamTool:
        raise UpstreamMcpToolCardinalityError(DETAIL, match_count=match_count)

    return fake_discover


@pytest.fixture(autouse=True)
def _reset_degradation_and_required_env(monkeypatch):
    reset_runtime_degradation()
    monkeypatch.delenv("MCP_UPSTREAM_REQUIRED", raising=False)
    yield
    reset_runtime_degradation()


def test_upstream_required_defaults_to_fail_closed() -> None:
    assert _settings().MCP_UPSTREAM_REQUIRED is True


@pytest.mark.parametrize(
    "raw", ["", "  ", "true", "1", "yes", "on", "REQUIRED", "maybe"]
)
def test_unset_empty_or_garbage_upstream_required_stays_fail_closed(
    monkeypatch, raw: str
) -> None:
    if raw == "":
        # Explicit empty string in the environment (distinct from unset).
        monkeypatch.setenv("MCP_UPSTREAM_REQUIRED", "")
    else:
        monkeypatch.setenv("MCP_UPSTREAM_REQUIRED", raw)
    assert _settings().MCP_UPSTREAM_REQUIRED is True


@pytest.mark.parametrize("raw", ["0", "false", "no", "off", "FALSE", " Off "])
def test_explicit_false_values_make_upstream_optional(monkeypatch, raw: str) -> None:
    monkeypatch.setenv("MCP_UPSTREAM_REQUIRED", raw)
    assert _settings().MCP_UPSTREAM_REQUIRED is False


def test_upstream_required_can_be_set_in_a_dotenv_file(tmp_path) -> None:
    dotenv = tmp_path / ".env"
    dotenv.write_text("MCP_UPSTREAM_REQUIRED=false\n")
    assert Settings(_env_file=dotenv).MCP_UPSTREAM_REQUIRED is False


def test_cardinality_error_is_a_configuration_error() -> None:
    exc = UpstreamMcpToolCardinalityError(DETAIL, match_count=0)
    assert isinstance(exc, UpstreamMcpConfigurationError)
    assert str(exc) == "upstream_mcp_configuration_invalid"


@pytest.mark.parametrize("match_count", [0, 2])
@pytest.mark.anyio
async def test_missing_or_duplicate_tool_still_fails_startup_by_default(
    monkeypatch, match_count: int
) -> None:
    monkeypatch.setattr(
        UpstreamMcpAdapter, "discover_tool", _raise_cardinality(match_count)
    )
    registry = ServiceRegistry()
    with pytest.raises(
        UpstreamMcpConfigurationError, match="upstream_mcp_configuration_invalid"
    ):
        await register_configured_upstream_mcp(settings=_settings(), registry=registry)
    assert registry.get_local("partner.notes.write") is None
    assert get_runtime_degradation()["upstream_mcp"]["tool_unavailable"] is False


@pytest.mark.parametrize("match_count", [0, 2])
@pytest.mark.anyio
async def test_optional_upstream_starts_degraded_when_tool_missing_or_duplicate(
    monkeypatch, caplog, match_count: int
) -> None:
    monkeypatch.setenv("MCP_UPSTREAM_REQUIRED", "false")
    monkeypatch.setattr(
        UpstreamMcpAdapter, "discover_tool", _raise_cardinality(match_count)
    )
    registry = ServiceRegistry()
    with caplog.at_level(logging.ERROR, logger="app.services.upstream_mcp"):
        result = await register_configured_upstream_mcp(
            settings=_settings(),
            registry=registry,
        )

    assert result is None
    assert registry.get_local("partner.notes.write") is None
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert any("upstream_mcp_configuration_invalid" in r.getMessage() for r in errors)
    degradation = get_runtime_degradation()
    assert degradation["degraded"] is True
    assert REASON_UPSTREAM_MCP_TOOL_UNAVAILABLE in degradation["reasons"]
    assert degradation["upstream_mcp"] == {"tool_unavailable": True, "detail": DETAIL}


@pytest.mark.anyio
async def test_optional_upstream_still_fails_on_other_configuration_errors(
    monkeypatch,
) -> None:
    monkeypatch.setenv("MCP_UPSTREAM_REQUIRED", "false")

    async def fake_discover(self: UpstreamMcpAdapter) -> DiscoveredUpstreamTool:
        raise UpstreamMcpConfigurationError(
            "upstream MCP discovery or initialization failed"
        )

    monkeypatch.setattr(UpstreamMcpAdapter, "discover_tool", fake_discover)
    with pytest.raises(UpstreamMcpConfigurationError):
        await register_configured_upstream_mcp(
            settings=_settings(),
            registry=ServiceRegistry(),
        )
    assert get_runtime_degradation()["upstream_mcp"]["tool_unavailable"] is False


@pytest.mark.anyio
async def test_successful_registration_clears_previous_degraded_flag(
    monkeypatch,
) -> None:
    monkeypatch.setenv("MCP_UPSTREAM_REQUIRED", "false")
    discovered = DiscoveredUpstreamTool(
        name="partner.write",
        description="Partner write",
        input_schema={"type": "object"},
        output_schema=None,
    )

    async def missing(self: UpstreamMcpAdapter) -> DiscoveredUpstreamTool:
        raise UpstreamMcpToolCardinalityError(DETAIL, match_count=0)

    async def found(self: UpstreamMcpAdapter) -> DiscoveredUpstreamTool:
        self._discovered_tool = discovered
        return discovered

    monkeypatch.setattr(UpstreamMcpAdapter, "discover_tool", missing)
    await register_configured_upstream_mcp(
        settings=_settings(),
        registry=ServiceRegistry(),
    )
    assert get_runtime_degradation()["upstream_mcp"]["tool_unavailable"] is True

    monkeypatch.setattr(UpstreamMcpAdapter, "discover_tool", found)
    registry = ServiceRegistry()
    registered = await register_configured_upstream_mcp(
        settings=_settings(),
        registry=registry,
    )
    assert registered is not None
    assert registered["service_id"] == "partner.notes.write"
    assert get_runtime_degradation()["upstream_mcp"]["tool_unavailable"] is False
