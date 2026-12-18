"""F-1: the public dependency report must not publish upstream MCP internals.

The unauthenticated ``/health/dependencies`` projection filtered only the
top-level dependency keys, so the ``upstream_mcp`` entry reached anonymous
callers whole: the upstream origin (an internal service address), the
upstream tool name and id, the tool mode and count, and the call and
dispatch counters. This was confirmed live in production on 2026-12-18.
The MQTT probe in the same module has always been projected onto
``{status, reason, error, latency_ms}`` for exactly this reason; the
upstream MCP entry now gets the same treatment.

Both dependency report paths project the ``upstream_mcp`` entry; the other
public entries (postgres, redis, signing key) carry no internal addressing or
traffic detail. The top-level public contract (version, commit SHA, posture)
is pinned by ``test_health_public_projection.py`` and stays.
"""

from __future__ import annotations

import copy
import json
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import get_settings
from app.core.health import build_public_dependency_report, gather_dependency_report
from app.main import app
from app.schemas.billing import ServiceCategory
from app.services.mcp_dispatch_attempts import McpDispatchAttemptService
from app.services.service_registry import get_service_registry

# Synthetic values shaped like the ones the live production payload
# published before this fix. Tests supply their own inputs; nothing here
# is recorded state.
_UPSTREAM_ORIGIN = "https://internal-upstream.example.invalid"
_PUBLIC_TOOL_ID = "finance.0123456789abcdef"
_TOOL_NAME = "stripe_live_charge"
_CALLS_TOTAL = 987_654
_DISPATCH_SUCCEEDED = 987_655


def _full_report() -> dict:
    return {
        "status": "healthy",
        "version": "1.3.0",
        "commit_sha": "66d2bf2722886ead047330e0884156b224c0c005",
        "build_provenance": "stamped",
        "environment": "production",
        "production_like": True,
        "dependencies": {
            "postgres": {"status": "up", "error": None, "latency_ms": 1.5},
            "redis": {"status": "up", "error": None, "latency_ms": 2.5},
            "upstream_mcp": {
                "status": "up",
                "enabled": True,
                "public_tool_id": _PUBLIC_TOOL_ID,
                "upstream_tool_mode": "single_tool",
                "upstream_tool_count": 1,
                "upstream_tool_name": _TOOL_NAME,
                "upstream_origin": _UPSTREAM_ORIGIN,
                "call_metrics": {
                    "calls_total": _CALLS_TOTAL,
                    "outcomes": {"succeeded": _CALLS_TOTAL},
                },
                "dispatch_metrics": {
                    "state_counts": {"succeeded": _DISPATCH_SUCCEEDED},
                    "failures": 1,
                    "uncertainty_count": 0,
                },
                "error": None,
                "latency_ms": 3.5,
            },
            "signing_key": {
                "status": "up",
                "state": "loaded",
                "error": None,
                "latency_ms": 1.0,
            },
        },
        "simulation_modes": {"iot_bridge": True},
        "enable_proof_surfaces": False,
        "enable_dogfood_tool": False,
        "enable_dogfood_second_tool": False,
        "runtime_degradation": {"degraded": False, "reasons": []},
        "metric_scopes": {},
        "unhealthy": [],
    }


def test_public_upstream_mcp_entry_is_projected_to_monitor_fields():
    public = build_public_dependency_report(_full_report())

    entry = public["dependencies"]["upstream_mcp"]
    # Exactly the fields a monitor needs, mirroring the MQTT projection:
    # the verdict, the sanitized error, and the probe latency.
    assert entry == {"status": "up", "error": None, "latency_ms": 3.5}


def test_public_payload_contains_no_upstream_internals():
    public = build_public_dependency_report(_full_report())

    rendered = json.dumps(public["dependencies"]["upstream_mcp"])
    for leaked in (
        _UPSTREAM_ORIGIN,
        "internal-upstream",
        _PUBLIC_TOOL_ID,
        _TOOL_NAME,
        "upstream_origin",
        "upstream_tool_name",
        "upstream_tool_mode",
        "upstream_tool_count",
        "public_tool_id",
        "call_metrics",
        "dispatch_metrics",
        str(_CALLS_TOTAL),
        str(_DISPATCH_SUCCEEDED),
    ):
        assert leaked not in rendered


def test_public_projection_does_not_mutate_the_full_report():
    full = _full_report()
    snapshot = copy.deepcopy(full)

    build_public_dependency_report(full)

    assert full == snapshot


def test_public_projection_leaves_other_public_entries_whole():
    full = _full_report()

    public = build_public_dependency_report(full)

    # postgres / redis / signing_key entries carry no internal addressing
    # or traffic detail; the F-1 projection does not touch them, and the
    # top-level public contract pinned by the existing projection tests
    # (version, commit SHA, posture) is preserved.
    for name in ("postgres", "redis", "signing_key"):
        assert public["dependencies"][name] == full["dependencies"][name]
    assert public["version"] == full["version"]
    assert public["commit_sha"] == full["commit_sha"]
    assert public["production_like"] is True


def test_public_upstream_mcp_down_entry_keeps_only_the_sanitized_error():
    full = _full_report()
    full["dependencies"]["upstream_mcp"] = {
        "status": "down",
        "enabled": True,
        "public_tool_id": _PUBLIC_TOOL_ID,
        "upstream_tool_mode": "single_tool",
        "error": "configured upstream tool is not registered",
        "latency_ms": 0.5,
    }
    full["status"] = "degraded"
    full["unhealthy"] = ["upstream_mcp"]

    public = build_public_dependency_report(full)

    assert public["dependencies"]["upstream_mcp"] == {
        "status": "down",
        "error": "configured upstream tool is not registered",
        "latency_ms": 0.5,
    }
    # The verdict recomputation still sees the failure through the
    # projected entry.
    assert public["status"] == "degraded"
    assert public["unhealthy"] == ["upstream_mcp"]


@pytest.fixture
async def client(clean_database):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.mark.anyio
async def test_gather_projects_upstream_mcp_with_proof_surfaces_enabled(
    clean_database, monkeypatch
):
    settings = get_settings()
    monkeypatch.setattr(settings, "ENABLE_PROOF_SURFACES", True)

    report = await gather_dependency_report()

    entry = report["dependencies"]["upstream_mcp"]
    assert set(entry) <= {"status", "error", "latency_ms"}


@pytest.mark.anyio
@pytest.mark.parametrize("proof_surfaces", [False, True])
@pytest.mark.parametrize("multi_tool", [False, True])
async def test_http_upstream_health_skips_dispatch_summary(
    client, monkeypatch, proof_surfaces, multi_tool
):
    settings = get_settings()
    monkeypatch.setattr(settings, "ENABLE_PROOF_SURFACES", proof_surfaces)
    monkeypatch.setattr(settings, "MCP_UPSTREAM_ENABLED", True)
    monkeypatch.setattr(settings, "MCP_UPSTREAM_MULTI_TOOL_ENABLED", multi_tool)
    monkeypatch.setattr(settings, "MCP_UPSTREAM_PUBLIC_TOOL_ID", "partner.lookup")
    summary = AsyncMock(side_effect=AssertionError("health must not query metrics"))
    monkeypatch.setattr(McpDispatchAttemptService, "summarize", summary)

    registry = get_service_registry()
    registry.unregister_execution_backend("upstream_mcp")
    registry.register_upstream(
        service_id="partner.lookup.read" if multi_tool else "partner.lookup",
        name="partner_lookup",
        description="Partner tool",
        category=ServiceCategory.PLATFORM_FEE,
        executor=object(),
        input_schema={"type": "object"},
        output_schema=None,
        credits_per_unit=1.0,
        upstream_tool_name="partner_lookup",
        upstream_origin="https://partner.example",
    )
    try:
        response = await client.get("/health/dependencies")
    finally:
        registry.unregister_execution_backend("upstream_mcp")

    assert response.status_code == 200
    entry = response.json()["dependencies"]["upstream_mcp"]
    assert entry["status"] == "up"
    assert set(entry) <= {"status", "error", "latency_ms"}
    summary.assert_not_awaited()


@pytest.mark.anyio
async def test_http_public_upstream_mcp_entry_has_no_operator_fields(client):
    resp = await client.get("/health/dependencies")
    assert resp.status_code == 200

    entry = resp.json()["dependencies"]["upstream_mcp"]
    assert set(entry) <= {"status", "error", "latency_ms"}
    assert "enabled" not in entry
    # The leaked keys and values are gone from the entry itself. (The
    # top-level metric_scopes map, a separate pre-existing public
    # contract element, names the metric scopes without values; it is
    # not part of this entry and not changed here.)
    assert "upstream_origin" not in entry
    assert "upstream_tool_name" not in entry
    assert "dispatch_metrics" not in entry
    assert "call_metrics" not in entry
