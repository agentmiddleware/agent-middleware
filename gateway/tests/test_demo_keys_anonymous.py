"""Anonymous POST /v1/demo/keys returns a partner.echo-only permit and is rate limited."""

from __future__ import annotations

import base64
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
)
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import select

from app.core.config import get_settings
from app.db.database import get_session_factory
from app.db.models import APIKeyModel, PermitModel
from app.main import app
from app.routers import demo_keys
from app.schemas.billing import ServiceCategory
from app.services import service_registry
from app.services.demo_tenant import _memory_counters, count_live_demo_keys
from app.services.permits import PermitCreationRejectedError, get_permit_service
from app.services.signing_keys import get_signing_key_service
from app.services import partner_echo_tool
from app.services.upstream_mcp import (
    DiscoveredUpstreamTool,
    UpstreamMcpAdapter,
    is_demo_echo_registered,
    register_configured_upstream_mcp,
)

RATE_LIMIT_HEADERS = ("X-RateLimit-Limit", "X-RateLimit-Remaining", "X-RateLimit-Reset")


def _client(host: str) -> AsyncClient:
    transport = ASGITransport(app=app, client=(host, 443))
    return AsyncClient(transport=transport, base_url="http://test")


@pytest.fixture
def demo_registry(monkeypatch: pytest.MonkeyPatch):
    registry = service_registry.ServiceRegistry()
    monkeypatch.setattr(service_registry, "_service_registry", registry)

    def echo(message: str) -> str:
        return message

    registry.register_local(
        service_id="partner.echo",
        name="partner.echo",
        description="Local demo echo",
        category=ServiceCategory.AGENT_COMMS,
        func=echo,
    )
    return registry


@pytest.fixture
def demo_settings(monkeypatch: pytest.MonkeyPatch, demo_registry):
    settings = get_settings()
    signing_key = base64.b64encode(
        Ed25519PrivateKey.generate().private_bytes(
            Encoding.Raw, PrivateFormat.Raw, NoEncryption()
        )
    ).decode()
    _memory_counters.clear()
    for name, value in {
        "ENVIRONMENT": "local",
        "REDIS_URL": "",
        "ENABLE_DEMO_TENANT": True,
        "MCP_DEMO_ECHO_ENABLED": False,
        "DEMO_ALLOWED_TOOLS": "partner.echo",
        "DEMO_KEY_TTL_DAYS": 1,
        "DEMO_KEY_MAX_USES": None,
        "DEMO_WALLET_CREDITS": Decimal("10"),
        "DEMO_WALLET_DAILY_LIMIT": None,
        "DEMO_MAX_PERMIT_CREDITS": Decimal("3"),
        "DEMO_MAX_PERMIT_TTL_MINUTES": 3,
        "DEMO_ISSUE_PER_IP_PER_DAY": 10,
        "DEMO_ISSUE_GLOBAL_PER_HOUR": 100,
        "DEMO_ISSUE_GLOBAL_PER_DAY": 100,
        "DEMO_MAX_LIVE_KEYS": 100,
        "TRUST_SIGNING_PRIVATE_KEY_B64": signing_key,
    }.items():
        monkeypatch.setattr(settings, name, value)
    monkeypatch.setattr(get_signing_key_service(), "_private_key", None)
    try:
        yield settings
    finally:
        _memory_counters.clear()


def _parse(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


async def _permit(permit_id: str) -> PermitModel:
    async with get_session_factory()() as session:
        permit = await session.get(PermitModel, permit_id)
    assert permit is not None
    return permit


@pytest.mark.anyio
@pytest.mark.parametrize(
    "failure",
    ["missing", "inactive", "no_callable", "hosted_local", "over_budget", "bad_price"],
)
async def test_demo_key_requires_usable_echo_before_quota_or_wallet(
    clean_database,
    demo_settings,
    demo_registry,
    monkeypatch: pytest.MonkeyPatch,
    failure,
) -> None:
    if failure == "missing":
        demo_registry.unregister_local("partner.echo")
    elif failure == "inactive":
        demo_registry.get_local("partner.echo")["is_active"] = False
    elif failure == "no_callable":
        demo_registry._func_registry.pop("partner.echo")
    elif failure == "over_budget":
        monkeypatch.setattr(demo_settings, "DEMO_MAX_PERMIT_CREDITS", Decimal("0.99"))
    elif failure == "bad_price":
        demo_registry.get_local("partner.echo")["credits_per_unit"] = "invalid"
    else:
        monkeypatch.setattr(demo_settings, "ENVIRONMENT", "production")
    limits = AsyncMock(return_value=(None, None, None))
    mint = AsyncMock(wraps=demo_keys.mint_demo_keypair)
    monkeypatch.setattr(demo_keys, "check_issuance_limits", limits)
    monkeypatch.setattr(demo_keys, "mint_demo_keypair", mint)
    async with _client("203.0.113.235") as client:
        response = await client.post("/v1/demo/keys", json={})
    assert response.status_code == 503
    assert response.json()["detail"]["error"] == "demo_issuance_unavailable"
    assert "api_key" not in response.text
    limits.assert_not_awaited()
    mint.assert_not_awaited()
    assert await count_live_demo_keys() == 0


@pytest.mark.parametrize("backend", ["local", "offline_judge"])
@pytest.mark.parametrize(
    ("exact", "available"),
    [
        ("1.00000000", True),
        ("1.00000001", False),
        ("invalid", False),
        ("NaN", False),
        ("0", False),
    ],
)
def test_demo_echo_registration_checks_exact_price_before_issuance(
    demo_registry, demo_settings, monkeypatch, backend, exact, available
):
    monkeypatch.setattr(demo_settings, "DEMO_MAX_PERMIT_CREDITS", Decimal("1"))
    if backend == "offline_judge":
        demo_registry.unregister_local("partner.echo")
        demo_registry.register_upstream(
            service_id="partner.echo",
            name="partner.echo",
            description="In-process demo echo",
            category=ServiceCategory.AGENT_COMMS,
            executor=AsyncMock(),
            input_schema={"type": "object"},
            output_schema=None,
            credits_per_unit=1.0,
            upstream_tool_name="partner.echo",
            upstream_origin="https://partner.invalid",
            credits_per_unit_exact=exact,
        )
    else:
        demo_registry.get_local("partner.echo")["credits_per_unit_exact"] = exact
    assert is_demo_echo_registered(demo_registry, settings=demo_settings) is available


@pytest.mark.anyio
@pytest.mark.parametrize(
    "allowlist", ["", "partner.other", "partner.echo,partner.other", "partner.echo"]
)
async def test_dedicated_echo_never_issues_for_wrong_scope_or_local_substitute(
    clean_database, demo_settings, monkeypatch: pytest.MonkeyPatch, allowlist
) -> None:
    monkeypatch.setattr(demo_settings, "MCP_DEMO_ECHO_ENABLED", True)
    monkeypatch.setattr(demo_settings, "DEMO_ALLOWED_TOOLS", allowlist)
    async with _client("203.0.113.237") as client:
        response = await client.post("/v1/demo/keys", json={})
    assert response.status_code == 503
    assert response.json()["detail"]["error"] == "demo_issuance_unavailable"
    assert not _memory_counters
    assert await count_live_demo_keys() == 0


@pytest.mark.anyio
async def test_echo_recovery_restores_issuance_without_charging_failed_requests(
    clean_database, demo_settings, demo_registry, monkeypatch: pytest.MonkeyPatch
) -> None:
    demo_registry.unregister_local("partner.echo")
    monkeypatch.setattr(demo_settings, "DEMO_ISSUE_PER_IP_PER_DAY", 1)

    async def discover(adapter):
        return DiscoveredUpstreamTool(
            name=adapter.configuration.tool_name,
            description="Offline demo tool",
            input_schema={"type": "object"},
            output_schema=None,
        )

    monkeypatch.setattr(UpstreamMcpAdapter, "discover_tool", discover)
    async with _client("203.0.113.238") as client:
        for public_id, remote_name in (
            ("partner.other", "other"),
            ("partner.echo", "other"),
            ("partner.echo", "echo"),
        ):
            configured = demo_settings.model_copy(
                update={
                    "MCP_UPSTREAM_ENABLED": True,
                    "MCP_UPSTREAM_MULTI_TOOL_ENABLED": False,
                    "MCP_UPSTREAM_URL": "http://localhost:9000/mcp",
                    "MCP_UPSTREAM_TOOL_NAME": remote_name,
                    "MCP_UPSTREAM_PUBLIC_TOOL_ID": public_id,
                    "MCP_UPSTREAM_BEARER_TOKEN": SecretStr("offline-test-only"),
                    "MCP_UPSTREAM_CREDITS_PER_CALL": Decimal("1"),
                }
            )
            await register_configured_upstream_mcp(
                settings=configured, registry=demo_registry
            )
            response = await client.post("/v1/demo/keys", json={})
            if remote_name == "echo":
                assert response.status_code == 201
                assert response.json()["permit_id"]
            else:
                assert response.status_code == 503
                assert not _memory_counters
                assert await count_live_demo_keys() == 0
        assert (await client.post("/v1/demo/keys", json={})).status_code == 429


@pytest.mark.anyio
async def test_missing_echo_keeps_disabled_origin_and_custom_scope_behavior(
    clean_database, demo_settings, demo_registry, monkeypatch: pytest.MonkeyPatch
) -> None:
    demo_registry.unregister_local("partner.echo")
    async with _client("203.0.113.236") as client:
        blocked = await client.post(
            "/v1/demo/keys", json={}, headers={"Origin": "https://untrusted.invalid"}
        )
        assert blocked.status_code == 403
        monkeypatch.setattr(demo_settings, "ENABLE_DEMO_TENANT", False)
        assert (await client.post("/v1/demo/keys", json={})).status_code == 404
        monkeypatch.setattr(demo_settings, "ENABLE_DEMO_TENANT", True)
        monkeypatch.setattr(demo_settings, "DEMO_ALLOWED_TOOLS", "partner.other")
        issued = await client.post("/v1/demo/keys", json={})
        assert issued.status_code == 201
        assert issued.json()["permit_id"] is None


@pytest.mark.anyio
async def test_staging_opt_in_partner_echo_allows_demo_key_issuance(
    clean_database, demo_settings, demo_registry, monkeypatch: pytest.MonkeyPatch
) -> None:
    demo_registry.unregister_local("partner.echo")
    demo_registry.register_local(
        service_id="partner.echo",
        name=partner_echo_tool.PARTNER_ECHO_TOOL_NAME,
        description="Opt-in via ENABLE_PARTNER_ECHO_TOOL.",
        category=ServiceCategory.AGENT_COMMS,
        func=partner_echo_tool._echo,
        input_model=partner_echo_tool.PartnerEchoInput,
        credits_per_unit=partner_echo_tool.PARTNER_ECHO_CREDITS_PER_UNIT,
        require_permit=True,
    )
    monkeypatch.setattr(demo_settings, "ENVIRONMENT", "staging")
    monkeypatch.setattr(demo_settings, "ENABLE_PARTNER_ECHO_TOOL", True)
    # Staging issuance counters require Redis in production-like envs; the
    # readiness gate under test runs before quota, so stub only the quota.
    monkeypatch.setattr(
        demo_keys, "check_issuance_limits", AsyncMock(return_value=(None, None, None))
    )
    async with _client("203.0.113.239") as client:
        response = await client.post("/v1/demo/keys", json={})
    assert response.status_code == 201, response.text
    assert response.json()["permit_id"]


@pytest.mark.anyio
async def test_demo_key_returns_partner_echo_permit(
    clean_database, demo_settings
) -> None:
    async with _client("203.0.113.240") as client:
        response = await client.post("/v1/demo/keys", json={})
    assert response.status_code == 201, response.text
    body = response.json()
    now = datetime.now(timezone.utc)

    # Existing fields are kept.
    for field in ("api_key", "key_id", "wallet_id", "sponsor_wallet_id", "note"):
        assert body[field]
    assert body["tenant"] == "demo"
    assert body["allowed_tools"] == ["partner.echo"]
    assert _parse(body["expires_at"]) > now

    assert body["demo_tool"] == "partner.echo"
    assert body["permit_id"]
    permit_expires_at = _parse(body["permit_expires_at"])
    assert (
        now
        < permit_expires_at
        <= now + timedelta(seconds=demo_settings.DEMO_AUTO_PERMIT_TTL_SECONDS + 5)
    )
    for header in RATE_LIMIT_HEADERS:
        assert header in response.headers

    permit = await _permit(body["permit_id"])
    assert json.loads(permit.allowed_tools_json) == ["partner.echo"]
    assert set(json.loads(permit.scopes_json)) == {
        "tool:partner.echo:invoke",
        "billing:charge",
    }
    assert permit.issuer_wallet_id == body["wallet_id"]
    assert permit.subject_wallet_id == body["wallet_id"]
    assert permit.subject_key_id == body["key_id"]
    assert permit.status == "active"
    assert Decimal("0") < permit.max_credits <= demo_settings.DEMO_MAX_PERMIT_CREDITS
    assert permit.max_credits <= demo_settings.DEMO_AUTO_PERMIT_MAX_CREDITS
    assert permit.expires_at - permit.issued_at <= timedelta(
        seconds=demo_settings.DEMO_AUTO_PERMIT_TTL_SECONDS
    )


@pytest.mark.anyio
async def test_demo_key_never_leaks_valid_api_keys_or_wider_scope(
    clean_database, demo_settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Distinct client-chosen values so a leak would be visible in the body.
    admin_keys = ["amw-admin-key-not-for-demo-a", "amw-admin-key-not-for-demo-b"]
    monkeypatch.setattr(demo_settings, "VALID_API_KEYS", ",".join(admin_keys))
    async with _client("203.0.113.241") as client:
        response = await client.post("/v1/demo/keys", json={})
    assert response.status_code == 201, response.text
    for key in admin_keys:
        assert key not in response.text
        assert key not in str(response.headers)
    body = response.json()
    assert body["api_key"] not in admin_keys
    assert body["tenant"] == "demo"
    assert body["allowed_tools"] == ["partner.echo"]
    assert "scopes" not in body
    permit = await _permit(body["permit_id"])
    assert json.loads(permit.allowed_tools_json) == ["partner.echo"]
    assert not any(
        scope.startswith(("admin", "wallet:", "keys:", "permit:"))
        or (scope.startswith("tool:") and scope != "tool:partner.echo:invoke")
        for scope in json.loads(permit.scopes_json)
    )


@pytest.mark.anyio
async def test_demo_key_without_partner_echo_in_allowlist_mints_no_permit(
    clean_database, demo_settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(demo_settings, "DEMO_ALLOWED_TOOLS", "partner.other")
    async with _client("203.0.113.242") as client:
        response = await client.post("/v1/demo/keys", json={})
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["permit_id"] is None
    assert body["permit_expires_at"] is None
    assert body["demo_tool"] == "partner.echo"


@pytest.mark.anyio
async def test_demo_key_anonymous_per_ip_rate_limit(
    clean_database, demo_settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(demo_settings, "DEMO_ISSUE_PER_IP_PER_DAY", 1)
    async with _client("203.0.113.243") as client:
        first = await client.post("/v1/demo/keys", json={})
        second = await client.post("/v1/demo/keys", json={})
    assert first.status_code == 201, first.text
    assert second.status_code == 429, second.text
    assert second.json()["detail"] == {
        "error": "demo_issuance_rate_limited",
        "scope": "ip",
    }
    assert int(second.headers["Retry-After"]) > 0
    for header in RATE_LIMIT_HEADERS:
        assert header in second.headers
    assert "api_key" not in second.text

    # The limit is per client address, not global.
    async with _client("203.0.113.244") as other:
        third = await other.post("/v1/demo/keys", json={})
    assert third.status_code == 201, third.text


@pytest.mark.anyio
async def test_demo_key_permit_credits_bounded_by_wallet_funding(
    clean_database, demo_settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Wallet funding below the permit cap must shrink the permit, not 503.
    monkeypatch.setattr(demo_settings, "DEMO_WALLET_CREDITS", Decimal("1"))
    monkeypatch.setattr(demo_settings, "DEMO_MAX_PERMIT_CREDITS", Decimal("3"))
    async with _client("203.0.113.245") as client:
        response = await client.post("/v1/demo/keys", json={})
    assert response.status_code == 201, response.text
    body = response.json()
    assert Decimal(str(body["budget_credits"])) == Decimal("1")
    permit = await _permit(body["permit_id"])
    assert permit.max_credits == Decimal("1")
    assert permit.status == "active"


@pytest.mark.anyio
async def test_demo_key_permit_failure_revokes_key_and_frees_live_slot(
    clean_database, demo_settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(demo_settings, "DEMO_MAX_LIVE_KEYS", 1)
    service = get_permit_service()
    real_create_permit = service.create_permit

    async def failing_create_permit(*args, **kwargs):
        raise PermitCreationRejectedError("injected_permit_failure")

    monkeypatch.setattr(service, "create_permit", failing_create_permit)
    async with _client("203.0.113.246") as client:
        failed = await client.post("/v1/demo/keys", json={})
    assert failed.status_code == 503, failed.text
    assert failed.json()["detail"]["error"] == "demo_issuance_unavailable"
    assert "api_key" not in failed.text

    # The key minted before the permit failure is revoked, not left live.
    async with get_session_factory()() as session:
        keys = (
            (
                await session.execute(
                    select(APIKeyModel).where(APIKeyModel.tenant == "demo")
                )
            )
            .scalars()
            .all()
        )
    assert len(keys) == 1
    assert keys[0].status == "revoked"
    assert keys[0].revoked_at is not None
    assert keys[0].revoke_reason == "demo_issue_permit_failed"
    assert await count_live_demo_keys() == 0

    # With DEMO_MAX_LIVE_KEYS=1 the failed issuance must not block the next one.
    monkeypatch.setattr(service, "create_permit", real_create_permit)
    async with _client("203.0.113.246") as client:
        retry = await client.post("/v1/demo/keys", json={})
    assert retry.status_code == 201, retry.text
    assert retry.json()["permit_id"]


@pytest.mark.anyio
async def test_demo_key_unexpected_permit_error_revokes_key_without_leaking(
    clean_database,
    demo_settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # A signing or database failure is not a PermitError; it must still revoke
    # the just-minted key and answer 503 without echoing the error text.
    monkeypatch.setattr(demo_settings, "DEMO_MAX_LIVE_KEYS", 1)
    service = get_permit_service()
    real_create_permit = service.create_permit
    fault_message = "injected-signing-fault-do-not-leak"

    async def failing_create_permit(*args, **kwargs):
        raise RuntimeError(fault_message)

    monkeypatch.setattr(service, "create_permit", failing_create_permit)
    caplog.set_level("INFO")
    async with _client("203.0.113.247") as client:
        failed = await client.post("/v1/demo/keys", json={})
    assert failed.status_code == 503, failed.text
    assert failed.json()["detail"]["error"] == "demo_issuance_unavailable"
    assert "api_key" not in failed.text
    assert fault_message not in failed.text
    assert fault_message not in caplog.text
    assert "reason=unexpected:RuntimeError" in caplog.text

    async with get_session_factory()() as session:
        keys = (
            (
                await session.execute(
                    select(APIKeyModel).where(APIKeyModel.tenant == "demo")
                )
            )
            .scalars()
            .all()
        )
    assert len(keys) == 1
    assert keys[0].status == "revoked"
    assert keys[0].revoke_reason == "demo_issue_permit_failed"
    assert await count_live_demo_keys() == 0

    monkeypatch.setattr(service, "create_permit", real_create_permit)
    async with _client("203.0.113.247") as client:
        retry = await client.post("/v1/demo/keys", json={})
    assert retry.status_code == 201, retry.text
    assert retry.json()["permit_id"]
