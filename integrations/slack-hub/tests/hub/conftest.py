"""Shared fixtures. No network. Secrets use the TEST-ONLY- prefix."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from slack_hub.app import AppDeps, create_app
from slack_hub.clock import FrozenClock
from slack_hub.db import Base, make_engine, make_session_factory
from slack_hub.limits import FixtureLimiter
from slack_hub.providers.fake import FakeProvider
from slack_hub.queue import PostgresQueue
from slack_hub.settings import HubSettings
from slack_hub.slack.signature import sign_slack_body
from slack_hub.slack.transcript import FakeSlackTranscript
from tests.hub.permit_client import FakePermitClient

FIXTURES = Path(__file__).parent / "fixtures"
SECRET = "TEST-ONLY-slack-signing-secret"
NOW = datetime.fromtimestamp(1_700_000_000, UTC)


def load_json(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


def hub_settings() -> HubSettings:
    return HubSettings(
        hub_env="test",
        database_url="sqlite+aiosqlite:///:memory:",
        slack_signing_secret=SECRET,
        slack_bot_token="TEST-ONLY-slack-bot-token",
        hub_self_bot_id="B_SELF",
        hub_allowed_teams=["T_TEST", "T123", "T_TEAM_A", "T_TEAM_B"],
        hub_allowed_channels={
            "C_CONNECT": {"org_id": "T_TEST", "slack_connect": True, "bots": ["worker-bot"]},
            "C_A": {"org_id": "T_TEAM_A", "slack_connect": True, "bots": ["worker-bot"]},
            "C_B": {"org_id": "T_TEAM_B", "slack_connect": True, "bots": ["worker-bot"]},
        },
        hub_allowed_requesters={
            "T_TEST": ["U_REQUESTER"],
            "T_TEAM_A": ["U_A"],
            "T_TEAM_B": ["U_B"],
        },
        hub_approvers={"T_TEST": ["U_APPROVER"]},
        hub_worker_bots={
            "worker-bot": {
                "slack_bot_id": "B_WORKER",
                "requires_approval": False,
                "token_env": "HUB_WORKER_TOKEN_WORKER_BOT",
                "amw_tenant_id": "tenant-test",
            }
        },
        hub_fallback_keys={"hub-test": "HUB_FALLBACK_SECRET_TEST"},
        hub_fallback_key_bindings={"hub-test": {"org_id": "T_TEST", "bot_id": "worker-bot"}},
        hub_fallback_key_tenants={"hub-test": "tenant-test"},
        hub_fallback_base_url="https://partner.example.com",
        slack_hub_base_url="https://test.example.com",
        hub_provider="fake",
        hub_limiter="fixture",
        hub_run_dispatcher=False,
        hub_default_budget_credits=100,
        amw_issuer_wallet_id="wal_test_issuer",
    )


def auth_headers() -> dict[str, str]:
    return {"Authorization": "Bearer test-token-tenant-test"}


def signed_slack(body: bytes, timestamp: str = "1700000000") -> dict[str, str]:
    return {
        "X-Slack-Request-Timestamp": timestamp,
        "X-Slack-Signature": sign_slack_body(body, timestamp, SECRET),
        "Content-Type": "application/json",
    }


@pytest.fixture
async def factory() -> async_sessionmaker[AsyncSession]:
    engine = make_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = make_session_factory(engine)

    # Seed installations for test teams (required for create_task)

    from slack_hub.db import Installation

    clock = FrozenClock(NOW)
    async with session_factory() as session:
        async with session.begin():
            session.add_all(
                [
                    Installation(
                        slack_team_id="T_TEST",
                        amw_tenant_id="tenant-test",
                        installed_at=clock.now(),
                        revoked_at=None,
                    ),
                ]
            )

    yield session_factory
    await engine.dispose()


@pytest.fixture
async def session(factory: async_sessionmaker[AsyncSession]) -> AsyncSession:
    """Provide a database session for tests."""
    async with factory() as session:
        yield session


@pytest.fixture
def test_settings() -> HubSettings:
    """Provide test settings."""
    return hub_settings()


@pytest.fixture
def fake_permits():
    """Provide fake permits for tests."""
    return FakePermitClient()


@pytest.fixture
async def hub(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HUB_WORKER_TOKEN_WORKER_BOT", "TEST-ONLY-worker-token")
    monkeypatch.setenv("HUB_FALLBACK_SECRET_TEST", "TEST-ONLY-fallback-secret")
    clock = FrozenClock(NOW)
    settings = hub_settings()
    engine = make_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = make_session_factory(engine)

    # Seed installations for test teams
    import hashlib

    from slack_hub.db import ApiToken, Installation

    async with session_factory() as session:
        async with session.begin():
            session.add_all(
                [
                    Installation(
                        slack_team_id="T_TEST",
                        amw_tenant_id="tenant-test",
                        installed_at=clock.now(),
                        revoked_at=None,
                    ),
                    Installation(
                        slack_team_id="T_TEAM_A",
                        amw_tenant_id="tenant-a",
                        installed_at=clock.now(),
                        revoked_at=None,
                    ),
                    Installation(
                        slack_team_id="T_TEAM_B",
                        amw_tenant_id="tenant-b",
                        installed_at=clock.now(),
                        revoked_at=None,
                    ),
                    Installation(
                        slack_team_id="T123",
                        amw_tenant_id="tenant-123",
                        installed_at=clock.now(),
                        revoked_at=None,
                    ),
                    ApiToken(
                        id="token-test",
                        token_sha256=hashlib.sha256(b"test-token-tenant-test").hexdigest(),
                        amw_tenant_id="tenant-test",
                        created_at=clock.now(),
                        revoked_at=None,
                    ),
                    ApiToken(
                        id="token-a",
                        token_sha256=hashlib.sha256(b"test-token-tenant-a").hexdigest(),
                        amw_tenant_id="tenant-a",
                        created_at=clock.now(),
                        revoked_at=None,
                    ),
                    ApiToken(
                        id="token-revoked",
                        token_sha256=hashlib.sha256(b"test-token-revoked").hexdigest(),
                        amw_tenant_id="tenant-test",
                        created_at=clock.now(),
                        revoked_at=clock.now(),
                    ),
                ]
            )

    provider = FakeProvider()
    transcript = FakeSlackTranscript()
    permits = FakePermitClient()
    limiter = FixtureLimiter(clock=clock)
    deps = AppDeps(
        settings=settings,
        session_factory=session_factory,
        ack_session_factory=session_factory,
        queue=PostgresQueue(session_factory, clock),
        limiter=limiter,
        provider=provider,
        transcript=transcript,
        permits=permits,
        clock=clock,
    )
    app = create_app(settings, deps)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://hub.test") as client:
        yield SimpleNamespace(
            client=client,
            settings=settings,
            clock=clock,
            provider=provider,
            transcript=transcript,
            permits=permits,
            factory=session_factory,
            deps=deps,
            limiter=limiter,
            app=app,
        )
    # Wait for background tasks before disposing engine
    import asyncio

    while deps.background_tasks:
        await asyncio.gather(*deps.background_tasks, return_exceptions=True)
    await engine.dispose()
