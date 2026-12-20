"""Coordinator API, fallback HMAC, production guard, migrations, wording."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from alembic import command
from alembic.config import Config
from alembic.util import CommandError
from sqlalchemy import func, select

from slack_hub.app import create_app
from slack_hub.clock import FrozenClock
from slack_hub.db import Task, make_engine, make_session_factory
from slack_hub.fallback.client import FallbackDispatchClient
from slack_hub.fallback.signing import new_nonce, sign_fallback, verify_fallback_signature
from slack_hub.hub_errors import HubError
from slack_hub.ids import new_task_id
from slack_hub.settings import HubSettings
from tests.hub.conftest import FIXTURES, NOW, SECRET, auth_headers, hub_settings

ROOT = Path(__file__).resolve().parents[2]


def _fallback_headers(
    body: bytes, *, nonce: str, key: str, timestamp: str = "1700000000"
) -> dict[str, str]:
    secret = "TEST-ONLY-fallback-secret"
    return {
        "Content-Type": "application/json",
        "X-AMW-Hub-Key-Id": "hub-test",
        "X-AMW-Hub-Timestamp": timestamp,
        "X-AMW-Hub-Nonce": nonce,
        "Idempotency-Key": key,
        "X-AMW-Hub-Signature": sign_fallback(
            secret=secret,
            method="POST",
            path="/v1/fallback/dispatch",
            timestamp=timestamp,
            nonce=nonce,
            idempotency_key=key,
            body=body,
        ),
    }


def test_fallback_sign_and_tamper() -> None:
    secret = "TEST-ONLY-fallback-secret"
    body = b'{"kind":"worker_turn"}'
    nonce = new_nonce()
    signature = sign_fallback(
        secret=secret,
        method="POST",
        path="/v1/fallback/dispatch",
        timestamp="1700000000",
        nonce=nonce,
        idempotency_key="idem-12345678",
        body=body,
    )
    verify_fallback_signature(
        secret=secret,
        method="POST",
        path="/v1/fallback/dispatch",
        timestamp="1700000000",
        nonce=nonce,
        idempotency_key="idem-12345678",
        signature=signature,
        body=body,
        now_unix=1_700_000_000,
        window_seconds=300,
    )
    tampered = {
        "method": "GET",
        "path": "/v1/fallback/other",
        "timestamp": "1700000001",
        "nonce": new_nonce(),
        "idempotency_key": "idem-aaaaaaaa",
        "body": b'{"kind":"create"}',
    }
    for field, value in tampered.items():
        kwargs = {
            "secret": secret,
            "method": "POST",
            "path": "/v1/fallback/dispatch",
            "timestamp": "1700000000",
            "nonce": nonce,
            "idempotency_key": "idem-12345678",
            "signature": signature,
            "body": body,
            "now_unix": 1_700_000_000,
            "window_seconds": 300,
        }
        kwargs[field] = value
        with pytest.raises(HubError) as caught:
            verify_fallback_signature(**kwargs)
        assert caught.value.code in {
            "fallback_signature_invalid",
            "fallback_timestamp_out_of_window",
        }


async def test_api_idempotency_and_worker_cannot_dispatch(hub) -> None:
    body = {
        "channel_id": "C_CONNECT",
        "requester_user_id": "U_REQUESTER",
        "bot_id": "worker-bot",
        "title": "summarize",
        "input_text": "please",
        "budget_credits": "10",
        "max_turns": 4,
        "deadline_seconds": 3600,
    }
    headers = {**auth_headers(), "Idempotency-Key": "idem-create-1"}
    created = await hub.client.post("/v1/tasks", headers=headers, json=body)
    assert created.status_code == 201
    task_id = created.json()["task_id"]
    assert created.json()["state"] == "queued"
    again = await hub.client.post("/v1/tasks", headers=headers, json=body)
    assert again.status_code == 200
    assert again.json()["task_id"] == task_id
    conflict = dict(body)
    conflict["title"] = "different"
    rejected = await hub.client.post("/v1/tasks", headers=headers, json=conflict)
    assert rejected.status_code == 409
    assert rejected.json()["error"]["code"] == "idempotency_conflict"
    forbidden = await hub.client.post(
        f"/v1/tasks/{task_id}/turns",
        headers={"X-Hub-Bot-Token": "TEST-ONLY-worker-token"},
        json={"content": "nope", "dispatch": {"target": "other"}},
    )
    assert forbidden.status_code == 403
    assert forbidden.json()["error"]["code"] == "worker_dispatch_forbidden"
    from slack_hub.db import Dispatch

    async with hub.factory() as session:
        dispatches = await session.scalar(select(func.count()).select_from(Dispatch))
    assert dispatches == 1
    live = await hub.client.get("/health/live")
    assert live.status_code == 200
    ready = await hub.client.get("/health/ready")
    assert ready.status_code == 503


async def test_api_rejects_body_supplied_tenant(hub) -> None:
    """Prove that supplying slack_team_id or amw_tenant_id in body is rejected."""
    body_with_team = {
        "slack_team_id": "T_EVIL",
        "org_id": "T_TEST",
        "channel_id": "C_CONNECT",
        "requester_user_id": "U_REQUESTER",
        "bot_id": "worker-bot",
        "title": "hack",
        "input_text": "cross tenant",
        "budget_credits": "10",
    }
    headers = {**auth_headers(), "Idempotency-Key": "idem-evil-1"}
    response = await hub.client.post("/v1/tasks", headers=headers, json=body_with_team)
    assert response.status_code == 422
    assert "cannot be supplied" in response.json()["error"]["message"]

    body_with_tenant = {
        "amw_tenant_id": "tenant-evil",
        "org_id": "T_TEST",
        "channel_id": "C_CONNECT",
        "requester_user_id": "U_REQUESTER",
        "bot_id": "worker-bot",
        "title": "hack2",
        "input_text": "cross tenant",
        "budget_credits": "10",
    }
    headers2 = {**auth_headers(), "Idempotency-Key": "idem-evil-2"}
    response2 = await hub.client.post("/v1/tasks", headers=headers2, json=body_with_tenant)
    assert response2.status_code == 422
    assert "cannot be supplied" in response2.json()["error"]["message"]


async def test_worker_event_cannot_create_task(hub) -> None:
    payload = {
        "type": "event_callback",
        "team_id": "T_TEST",
        "event_id": "Ev_WORKER_TASK",
        "event": {
            "type": "message",
            "bot_id": "B_WORKER",
            "text": "task @other-bot do the work",
            "channel": "C_CONNECT",
            "ts": "1700000004.000100",
        },
    }
    raw = json.dumps(payload).encode()
    from tests.hub.conftest import signed_slack

    response = await hub.client.post("/slack/events", content=raw, headers=signed_slack(raw))

    # Wait for background tasks
    import asyncio

    while hub.deps.background_tasks:
        await asyncio.gather(*hub.deps.background_tasks, return_exceptions=True)

    assert response.status_code == 200
    assert response.json()["ok"] is True
    # Check that no task was created (worker dispatch was blocked)
    async with hub.factory() as session:
        assert await session.scalar(select(func.count()).select_from(Task)) == 0


async def _awaiting_task(hub) -> str:
    async with hub.factory() as session:
        async with session.begin():
            task = Task(
                task_id="task_waiting",
                slack_team_id="T_TEST",
                amw_tenant_id="tenant-test",
                org_id="T_TEST",
                channel_id="C_CONNECT",
                thread_ts="1700000000.000100",
                requester_user_id="U_REQUESTER",
                assigned_bot_id="worker-bot",
                title="wait",
                input_text="wait",
                state="awaiting_worker",
                requires_approval=False,
                budget_credits=Decimal("10"),
                spent_credits=Decimal("0"),
                max_turns=4,
                turn_count=1,
                deadline_at=NOW + timedelta(hours=1),
                permit_id="perm_existing",
                last_receipt_id=None,
                idempotency_key="waiting-key",
                version=1,
                created_at=NOW,
                updated_at=NOW,
            )
            session.add(task)
    return task.task_id


async def test_fallback_replay_and_no_task_create(hub) -> None:
    before = 0
    async with hub.factory() as session:
        before = await session.scalar(select(func.count()).select_from(Task))
    create_body = json.dumps({"kind": "create", "title": "nope"}, separators=(",", ":")).encode()
    create_nonce = new_nonce()
    created = await hub.client.post(
        "/v1/fallback/dispatch",
        content=create_body,
        headers=_fallback_headers(create_body, nonce=create_nonce, key="idem-create-nope"),
    )
    assert created.status_code == 403
    assert created.json()["error"]["code"] == "worker_dispatch_forbidden"
    async with hub.factory() as session:
        assert await session.scalar(select(func.count()).select_from(Task)) == before

    task_id = await _awaiting_task(hub)
    payload = {
        "kind": "worker_turn",
        "task_id": task_id,
        "content": "done: from partner",
        "final": True,
        "actor_id": "worker-bot",
    }
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
    first_nonce = new_nonce()
    first = await hub.client.post(
        "/v1/fallback/dispatch",
        content=raw,
        headers=_fallback_headers(raw, nonce=first_nonce, key="idem-turn-1"),
    )
    assert first.status_code == 201
    second = await hub.client.post(
        "/v1/fallback/dispatch",
        content=raw,
        headers=_fallback_headers(raw, nonce=new_nonce(), key="idem-turn-1"),
    )
    assert second.status_code == 201
    assert second.json()["turn"]["turn_id"] == first.json()["turn"]["turn_id"]
    other = dict(payload)
    other["content"] = "different"
    other_raw = json.dumps(other, separators=(",", ":"), sort_keys=True).encode()
    conflict = await hub.client.post(
        "/v1/fallback/dispatch",
        content=other_raw,
        headers=_fallback_headers(other_raw, nonce=new_nonce(), key="idem-turn-1"),
    )
    assert conflict.status_code == 409
    replay = await hub.client.post(
        "/v1/fallback/dispatch",
        content=raw,
        headers=_fallback_headers(raw, nonce=first_nonce, key="idem-turn-2"),
    )
    assert replay.status_code == 401
    assert replay.json()["error"]["code"] == "fallback_nonce_replayed"


async def test_fallback_client_retries() -> None:
    calls: list[httpx.Request] = []
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(503, headers={"Retry-After": "0.25"})
        return httpx.Response(200, json={"ok": True})

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    client = FallbackDispatchClient(
        "http://partner.test",
        "hub-test",
        "TEST-ONLY-fallback-secret",
        transport=httpx.MockTransport(handler),
        clock=FrozenClock(NOW),
        sleep=sleep,
        allow_insecure_for_tests=True,
    )
    response = await client.deliver({"kind": "worker_turn"}, "idem-retry-1")
    assert response.status_code == 200
    assert len(calls) == 2
    assert calls[0].headers["Idempotency-Key"] == calls[1].headers["Idempotency-Key"]
    assert calls[0].headers["X-AMW-Hub-Nonce"] != calls[1].headers["X-AMW-Hub-Nonce"]
    assert sleeps == [0.25]

    bad_calls: list[int] = []

    def bad(request: httpx.Request) -> httpx.Response:
        del request
        bad_calls.append(1)
        return httpx.Response(400, json={"error": "no"})

    bad_client = FallbackDispatchClient(
        "http://partner.test",
        "hub-test",
        "TEST-ONLY-fallback-secret",
        transport=httpx.MockTransport(bad),
        clock=FrozenClock(NOW),
        sleep=sleep,
        allow_insecure_for_tests=True,
    )
    denied = await bad_client.deliver({"kind": "worker_turn"}, "idem-retry-2")
    assert denied.status_code == 400
    assert len(bad_calls) == 1
    with pytest.raises(HubError):
        FallbackDispatchClient("http://partner.test", "hub-test", "TEST-ONLY-fallback-secret")


def test_production_guard_rejects_test_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HUB_FALLBACK_SECRET_TEST", "TEST-ONLY-fallback-secret")
    with pytest.raises(ValueError):
        HubSettings(
            hub_env="production",
            slack_signing_secret="TEST-ONLY-slack-signing-secret",
            hub_provider="grok",
            hub_fallback_base_url="https://partner.example.com",
        )
    with pytest.raises(ValueError):
        HubSettings(
            hub_env="production",
            slack_signing_secret="TEST-ONLY-real-looking-but-not",
            hub_provider="fake",
            hub_fallback_base_url="https://partner.example.com",
        )
    with pytest.raises(ValueError):
        HubSettings(
            hub_env="production",
            slack_signing_secret="TEST-ONLY-real-looking-but-not",
            hub_provider="grok",
            hub_fallback_base_url="http://partner.example.com",
        )
    loaded = HubSettings(_env_file=str(FIXTURES / "settings_test.env"))
    assert loaded.slack_signing_secret == SECRET
    assert loaded.hub_provider == "fake"
    assert loaded.hub_run_dispatcher is False


@pytest.mark.parametrize(
    ("revision", "task_columns"),
    [
        ("0001_hub_initial", ()),
        ("0001_hub_initial", ("slack_team_id",)),
        ("0001_hub_initial", ("amw_tenant_id",)),
        ("0001_hub_initial", None),
        ("0004_slack_transcript_retry", ()),
    ],
)
def test_reject_legacy_hub_without_task_tenancy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    revision: str,
    task_columns: tuple[str, ...] | None,
) -> None:
    database = tmp_path / "legacy.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{database}")
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    with closing(sqlite3.connect(database)) as db:
        db.execute("CREATE TABLE slack_hub_alembic_version (version_num TEXT PRIMARY KEY)")
        db.execute("INSERT INTO slack_hub_alembic_version VALUES (?)", (revision,))
        if task_columns is not None:
            db.execute("CREATE TABLE tasks (task_id TEXT PRIMARY KEY)")
            for column in task_columns:
                db.execute(f"ALTER TABLE tasks ADD COLUMN {column} TEXT")
            db.execute("INSERT INTO tasks (task_id) VALUES (?)", (new_task_id(),))
        db.commit()
        before = list(db.iterdump())
        with pytest.raises(CommandError, match="missing task tenancy"):
            command.upgrade(config, "head")
        assert list(db.iterdump()) == before


def test_migrations_sqlite_and_postgres_sql(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = tmp_path / "hub.db"
    url = f"sqlite+aiosqlite:///{database}"
    monkeypatch.setenv("DATABASE_URL", url)
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", url)
    command.upgrade(config, "head")
    command.downgrade(config, "base")
    command.upgrade(config, "head")

    pg = Config(str(ROOT / "alembic.ini"))
    pg.set_main_option("script_location", str(ROOT / "migrations"))
    pg.set_main_option("sqlalchemy.url", "postgresql://user:pass@localhost/hub")
    buffer: list[str] = []
    pg.output_buffer = type("Buf", (), {})()

    class _Buf:
        def write(self, text: str) -> None:
            buffer.append(text)

        def flush(self) -> None:
            return None

    pg.output_buffer = _Buf()
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:percent%25test@localhost/hub")
    command.upgrade(pg, "head", sql=True)
    sql = "".join(buffer)
    snapshot = (FIXTURES / "postgres_0001_objects.txt").read_text().split()
    for name in snapshot:
        assert name in sql

    import asyncio

    async def _ready() -> int:
        engine = make_engine(url)
        factory = make_session_factory(engine)

        # Seed installations for allowed teams
        from slack_hub.db import Installation

        clock = FrozenClock(NOW)
        async with factory() as session:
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

        settings = hub_settings()
        settings.database_url = url
        from slack_hub.app import AppDeps
        from slack_hub.limits import FixtureLimiter
        from slack_hub.providers.fake import FakeProvider
        from slack_hub.queue import PostgresQueue
        from slack_hub.slack.transcript import FakeSlackTranscript
        from tests.hub.permit_client import FakePermitClient

        deps = AppDeps(
            settings=settings,
            session_factory=factory,
            ack_session_factory=factory,
            queue=PostgresQueue(factory, clock),
            limiter=FixtureLimiter(clock=clock),
            provider=FakeProvider(),
            transcript=FakeSlackTranscript(),
            permits=FakePermitClient(),
            clock=clock,
        )
        app = create_app(settings, deps)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://hub.test") as client:
            response = await client.get("/health/ready")
            status = response.status_code
        await engine.dispose()
        return status

    assert asyncio.run(_ready()) == 200
    monkeypatch.setenv("DATABASE_URL", url)
    command.downgrade(config, "base")


@pytest.mark.asyncio
async def test_api_token_revoked_gets_401(hub) -> None:
    """Prove that a revoked token gets 401."""
    body = {
        "channel_id": "C_CONNECT",
        "requester_user_id": "U_REQUESTER",
        "bot_id": "worker-bot",
        "title": "revoked token",
        "input_text": "test",
        "budget_credits": "10",
    }
    headers = {"Authorization": "Bearer test-token-revoked", "Idempotency-Key": "revoked-1"}
    response = await hub.client.post("/v1/tasks", headers=headers, json=body)
    assert response.status_code == 401


@pytest.mark.parametrize(
    "endpoint,method",
    [
        ("/v1/tasks/{task_id}", "GET"),
        ("/v1/tasks/{task_id}/approve", "POST"),
        ("/v1/tasks/{task_id}/deny", "POST"),
        ("/v1/tasks/{task_id}/cancel", "POST"),
        ("/v1/tasks/{task_id}/audit", "GET"),
    ],
)
@pytest.mark.asyncio
async def test_tenant_token_cross_tenant_404_on_all_endpoints(hub, endpoint, method) -> None:
    """Prove tenant A token gets 404 on tenant B task for all 5 endpoints."""
    # Create task with tenant-test token
    body = {
        "channel_id": "C_CONNECT",
        "requester_user_id": "U_REQUESTER",
        "bot_id": "worker-bot",
        "title": "test",
        "input_text": "test",
        "budget_credits": "10",
    }
    headers_test = {**auth_headers(), "Idempotency-Key": f"cross-{endpoint}-{method}"}
    response = await hub.client.post("/v1/tasks", headers=headers_test, json=body)
    assert response.status_code == 201
    task_id = response.json()["task_id"]

    # Try to access with tenant-a token
    headers_a = {"Authorization": "Bearer test-token-tenant-a"}
    url = endpoint.format(task_id=task_id)
    if method == "GET":
        response = await hub.client.get(url, headers=headers_a)
    else:
        post_body = {"approver_user_id": "U_APPROVER"} if "approve" in url or "deny" in url else {}
        response = await hub.client.post(url, headers=headers_a, json=post_body)
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_api_body_org_id_rejected(hub) -> None:
    """Prove that supplying org_id in body gets 422."""
    body = {
        "org_id": "T_EVIL",
        "channel_id": "C_CONNECT",
        "requester_user_id": "U_REQUESTER",
        "bot_id": "worker-bot",
        "title": "hack",
        "input_text": "test",
        "budget_credits": "10",
    }
    headers = {**auth_headers(), "Idempotency-Key": "org-id-1"}
    response = await hub.client.post("/v1/tasks", headers=headers, json=body)
    assert response.status_code == 422
    assert "org_id" in response.json()["error"]["message"]


def test_wording_guard() -> None:
    banned = "signed receipt"
    roots = [ROOT / "src", ROOT / "README.md", ROOT / "SPEC.md"]
    hits: list[str] = []
    for root in roots:
        paths = [root] if root.is_file() else list(root.rglob("*.py"))
        if root.name == "README.md":
            paths = [root]
        for path in paths:
            if path.suffix not in {".py", ".md"} and path.name != "SPEC.md":
                continue
            for number, line in enumerate(path.read_text().splitlines(), start=1):
                lowered = line.lower()
                documents_the_ban = "never write" in lowered or "case-insensitive" in lowered
                if banned in lowered and not documents_the_ban:
                    hits.append(f"{path}:{number}")
    assert hits == []
