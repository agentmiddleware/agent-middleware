"""Opt-in partner echo tool: ENABLE_PARTNER_ECHO_TOOL gates partner.echo."""

from __future__ import annotations

import os

import pytest

from app.core.config import get_settings
from app.schemas.billing import ServiceCategory
from app.services.partner_echo_tool import (
    PARTNER_ECHO_MAX_MESSAGE_CHARS,
    PARTNER_ECHO_TOOL_ID,
    sync_partner_echo_tool_registration,
)
from app.services.service_registry import get_service_registry
from app.services.upstream_mcp import UpstreamMcpConfigurationError


@pytest.fixture
def echo_flag(monkeypatch):
    """Drive ENABLE_PARTNER_ECHO_TOOL through the real settings loader."""

    saved = os.environ.get("ENABLE_PARTNER_ECHO_TOOL")

    def _set(value: bool) -> None:
        monkeypatch.setenv("ENABLE_PARTNER_ECHO_TOOL", "true" if value else "false")
        get_settings.cache_clear()
        assert get_settings().ENABLE_PARTNER_ECHO_TOOL is value
        sync_partner_echo_tool_registration()

    yield _set

    if saved is None:
        monkeypatch.delenv("ENABLE_PARTNER_ECHO_TOOL", raising=False)
    else:
        monkeypatch.setenv("ENABLE_PARTNER_ECHO_TOOL", saved)
    get_settings.cache_clear()
    sync_partner_echo_tool_registration()


def test_partner_echo_absent_when_flag_off(echo_flag):
    echo_flag(False)
    assert get_service_registry().get_local(PARTNER_ECHO_TOOL_ID) is None


def test_partner_echo_registered_when_flag_on(echo_flag):
    echo_flag(True)
    registry = get_service_registry()
    record = registry.get_local(PARTNER_ECHO_TOOL_ID)
    assert record is not None
    assert record["is_executable"] is True
    assert record["execution_backend"] == "local"
    assert record["require_permit"] is True
    assert record["credits_per_unit"] == 1.0

    input_schema = record["input_schema"]
    message_schema = input_schema["properties"]["message"]
    assert message_schema["maxLength"] == PARTNER_ECHO_MAX_MESSAGE_CHARS

    func = registry.get_local_func(PARTNER_ECHO_TOOL_ID)
    assert func is not None
    assert func(message="hello") == {
        "echo": "hello",
        "invocation_id": None,
        "idempotency_key": None,
    }
    with pytest.raises(ValueError, match="exceeds max length"):
        func(message="x" * (PARTNER_ECHO_MAX_MESSAGE_CHARS + 1))


def test_partner_echo_removed_when_flag_flips_off(echo_flag):
    echo_flag(True)
    assert get_service_registry().get_local(PARTNER_ECHO_TOOL_ID) is not None
    echo_flag(False)
    assert get_service_registry().get_local(PARTNER_ECHO_TOOL_ID) is None


def test_partner_echo_yields_to_dedicated_demo_echo(echo_flag, monkeypatch):
    echo_flag(False)
    settings = get_settings()
    monkeypatch.setattr(settings, "ENABLE_PARTNER_ECHO_TOOL", True)
    monkeypatch.setattr(settings, "MCP_DEMO_ECHO_ENABLED", True)
    sync_partner_echo_tool_registration()
    assert get_service_registry().get_local(PARTNER_ECHO_TOOL_ID) is None


def test_dedicated_demo_echo_unregisters_an_already_registered_local_echo(
    echo_flag, monkeypatch
):
    echo_flag(True)
    assert get_service_registry().get_local(PARTNER_ECHO_TOOL_ID) is not None
    settings = get_settings()
    monkeypatch.setattr(settings, "ENABLE_PARTNER_ECHO_TOOL", True)
    monkeypatch.setattr(settings, "MCP_DEMO_ECHO_ENABLED", True)
    sync_partner_echo_tool_registration()
    assert get_service_registry().get_local(PARTNER_ECHO_TOOL_ID) is None


def test_flag_off_leaves_an_independently_registered_partner_echo(echo_flag):
    echo_flag(False)
    registry = get_service_registry()
    registry.register_local(
        service_id=PARTNER_ECHO_TOOL_ID,
        name="partner.echo",
        description="Independent test registration",
        category=ServiceCategory.AGENT_COMMS,
        func=lambda message: message,
    )
    try:
        sync_partner_echo_tool_registration()
        assert registry.get_local(PARTNER_ECHO_TOOL_ID) is not None
    finally:
        registry.unregister_local(PARTNER_ECHO_TOOL_ID)


def test_partner_echo_single_tool_conflict_names_both_settings(echo_flag, monkeypatch):
    echo_flag(False)
    settings = get_settings()
    monkeypatch.setattr(settings, "ENABLE_PARTNER_ECHO_TOOL", True)
    monkeypatch.setattr(settings, "MCP_DEMO_ECHO_ENABLED", False)
    monkeypatch.setattr(settings, "MCP_UPSTREAM_ENABLED", True)
    monkeypatch.setattr(settings, "MCP_UPSTREAM_MULTI_TOOL_ENABLED", False)
    monkeypatch.setattr(settings, "MCP_UPSTREAM_PUBLIC_TOOL_ID", PARTNER_ECHO_TOOL_ID)
    with pytest.raises(UpstreamMcpConfigurationError) as exc_info:
        sync_partner_echo_tool_registration()
    assert "ENABLE_PARTNER_ECHO_TOOL" in exc_info.value.detail
    assert "MCP_UPSTREAM_PUBLIC_TOOL_ID" in exc_info.value.detail
    assert "MCP_UPSTREAM_MULTI_TOOL_ENABLED" in exc_info.value.detail
    assert get_service_registry().get_local(PARTNER_ECHO_TOOL_ID) is None


def test_partner_echo_registers_when_upstream_disabled_despite_retained_public_id(
    echo_flag, monkeypatch
):
    echo_flag(False)
    settings = get_settings()
    monkeypatch.setattr(settings, "ENABLE_PARTNER_ECHO_TOOL", True)
    monkeypatch.setattr(settings, "MCP_DEMO_ECHO_ENABLED", False)
    monkeypatch.setattr(settings, "MCP_UPSTREAM_ENABLED", False)
    monkeypatch.setattr(settings, "MCP_UPSTREAM_MULTI_TOOL_ENABLED", False)
    monkeypatch.setattr(settings, "MCP_UPSTREAM_PUBLIC_TOOL_ID", PARTNER_ECHO_TOOL_ID)
    sync_partner_echo_tool_registration()
    record = get_service_registry().get_local(PARTNER_ECHO_TOOL_ID)
    assert record is not None
    assert record["execution_backend"] == "local"
    assert record["is_executable"] is True
