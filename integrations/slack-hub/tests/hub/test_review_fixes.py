"""Regression tests for the cross-engine review of the Slack hub."""

from __future__ import annotations

import json
import sys
from datetime import timedelta
from decimal import Decimal
from urllib.parse import urlencode

import pytest
from sqlalchemy import func, select

from slack_hub.app import (
    _MAX_PROCESSING_ATTEMPTS,
    _process_event_from_persistence,
    _process_interaction_from_persistence,
)
from slack_hub.db import AuditEvent, PersistentEvent, PersistentInteraction, Task
from slack_hub.fallback.signing import new_nonce, sign_fallback
from slack_hub.hub_errors import HubError
from slack_hub.limits import load_limiter
from slack_hub.settings import HubSettings
from tests.hub.conftest import NOW, auth_headers, hub_settings, signed_slack


async def _task(factory, **overrides) -> str:
    task_id = str(overrides.pop("task_id", "task-review"))
    values = {
        "task_id": task_id,
        "slack_team_id": "T_TEST",
        "amw_tenant_id": "tenant-test",
        "org_id": "T_TEST",
        "channel_id": "C_UNKNOWN",
        "thread_ts": None,
        "requester_user_id": "U_REQUESTER",
        "assigned_bot_id": "worker-bot",
        "title": "review",
        "input_text": "review",
        "state": "pending_approval",
        "requires_approval": True,
        "budget_credits": Decimal("10"),
        "spent_credits": Decimal("0"),
        "max_turns": 4,
        "turn_count": 0,
        "deadline_at": NOW + timedelta(hours=1),
        "permit_id": None,
        "last_receipt_id": None,
        "idempotency_key": f"idem-{task_id}",
        "version": 1,
        "created_at": NOW,
        "updated_at": NOW,
    }
    values.update(overrides)
    async with factory() as session:
        async with session.begin():
            session.add(Task(**values))
    return task_id


async def _interaction(factory, task_id: str, action_ts: str) -> None:
    payload = {
        "type": "block_actions",
        "team": {"id": "T_TEST"},
        "user": {"id": "U_APPROVER"},
        "actions": [{"action_id": "approve", "value": task_id, "action_ts": action_ts}],
    }
    async with factory() as session:
        async with session.begin():
            session.add(
                PersistentInteraction(
                    team_id="T_TEST",
                    action_ts=action_ts,
                    user_id="U_APPROVER",
                    action_value=task_id,
                    received_at=NOW - timedelta(seconds=120),
                    status="received",
                    payload=payload,
                    task_id=task_id,
                    action="approve",
                    processed_at=None,
                    error=None,
                )
            )


def _fallback_headers(body: bytes, *, nonce: str, key: str) -> dict[str, str]:
    secret = "TEST-ONLY-fallback-secret"
    timestamp = "1700000000"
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


@pytest.mark.asyncio
async def test_denied_interaction_is_terminal_and_keeps_audit(hub) -> None:
    """A policy denial must commit its audit and must not stay recoverable."""
    await _task(hub.factory)
    await _interaction(hub.factory, "task-review", "1700000000.100")

    await _process_interaction_from_persistence(
        hub.deps, "T_TEST", "1700000000.100", "U_APPROVER", "task-review"
    )

    async with hub.factory() as session:
        row = await session.get(
            PersistentInteraction,
            {
                "team_id": "T_TEST",
                "action_ts": "1700000000.100",
                "user_id": "U_APPROVER",
                "action_value": "task-review",
            },
        )
        assert row is not None
        assert row.status == "denied"
        task = await session.get(Task, "task-review")
        assert task is not None
        assert task.state == "pending_approval"
        audits = (await session.scalars(select(AuditEvent))).all()
        assert any(item.decision == "deny" for item in audits)


@pytest.mark.asyncio
async def test_interaction_retries_stop_at_attempt_cap(
    hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unexpected errors are retried, then marked failed so recovery stops."""
    monkeypatch.setattr("slack_hub.app._MAX_PROCESSING_ATTEMPTS", 2)
    await _task(hub.factory, task_id="task-retry", channel_id="C_CONNECT")
    await _interaction(hub.factory, "task-retry", "1700000000.200")

    async def explode(*_args, **_kwargs):
        raise RuntimeError("injected")

    monkeypatch.setattr("slack_hub.slack.interactions.handle_interaction", explode)

    for _ in range(2):
        await _process_interaction_from_persistence(
            hub.deps, "T_TEST", "1700000000.200", "U_APPROVER", "task-retry"
        )

    async with hub.factory() as session:
        row = await session.get(
            PersistentInteraction,
            {
                "team_id": "T_TEST",
                "action_ts": "1700000000.200",
                "user_id": "U_APPROVER",
                "action_value": "task-retry",
            },
        )
        assert row is not None
        assert row.attempts == 2
        assert row.status == "failed"

    await _process_interaction_from_persistence(
        hub.deps, "T_TEST", "1700000000.200", "U_APPROVER", "task-retry"
    )
    async with hub.factory() as session:
        row = await session.get(
            PersistentInteraction,
            {
                "team_id": "T_TEST",
                "action_ts": "1700000000.200",
                "user_id": "U_APPROVER",
                "action_value": "task-retry",
            },
        )
        assert row is not None
        assert row.attempts == 2
        assert row.status == "failed"
    assert _MAX_PROCESSING_ATTEMPTS == 5


@pytest.mark.asyncio
async def test_event_conflict_is_not_recovered_forever(
    hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with hub.factory() as session:
        async with session.begin():
            session.add(
                PersistentEvent(
                    team_id="T_TEST",
                    event_id="Ev_conflict",
                    received_at=NOW - timedelta(seconds=120),
                    status="received",
                    payload={"event_id": "Ev_conflict", "team_id": "T_TEST"},
                )
            )

    async def conflict(*_args, **_kwargs):
        raise HubError("thread_already_bound", detail="thread already bound")

    monkeypatch.setattr("slack_hub.app.handle_event_callback", conflict)
    await _process_event_from_persistence(hub.deps, "Ev_conflict", "T_TEST")
    await _process_event_from_persistence(hub.deps, "Ev_conflict", "T_TEST")

    async with hub.factory() as session:
        row = await session.get(PersistentEvent, {"team_id": "T_TEST", "event_id": "Ev_conflict"})
        assert row is not None
        assert row.status == "denied"
        assert row.attempts == 1


@pytest.mark.asyncio
async def test_duplicate_interaction_acks_without_second_process(
    hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    async def spy(*_args, **_kwargs):
        calls.append("process")

    monkeypatch.setattr("slack_hub.app._process_interaction_from_persistence", spy)
    payload = {
        "type": "block_actions",
        "team": {"id": "T_TEST"},
        "user": {"id": "U_APPROVER"},
        "actions": [{"action_id": "approve", "value": "task-dup", "action_ts": "1700000000.300"}],
    }
    body = urlencode({"payload": json.dumps(payload)}).encode()
    headers = signed_slack(body)
    first = await hub.client.post("/slack/interactions", content=body, headers=headers)
    second = await hub.client.post("/slack/interactions", content=body, headers=headers)
    assert first.status_code == 200
    assert second.status_code == 200
    assert calls == ["process"]
    async with hub.factory() as session:
        count = await session.scalar(select(func.count()).select_from(PersistentInteraction))
        assert count == 1


@pytest.mark.asyncio
async def test_task_numeric_fields_return_422(hub) -> None:
    base = {
        "channel_id": "C_CONNECT",
        "requester_user_id": "U_REQUESTER",
        "bot_id": "worker-bot",
        "title": "numbers",
        "input_text": "work",
    }
    bad_budget = await hub.client.post(
        "/v1/tasks",
        headers={**auth_headers(), "Idempotency-Key": "bad-budget-1"},
        json={**base, "budget_credits": "not-a-number"},
    )
    assert bad_budget.status_code == 422
    assert bad_budget.json()["error"]["code"] == "validation_error"
    bad_turns = await hub.client.post(
        "/v1/tasks",
        headers={**auth_headers(), "Idempotency-Key": "bad-turns-01"},
        json={**base, "budget_credits": "10", "max_turns": "many"},
    )
    assert bad_turns.status_code == 422
    assert bad_turns.json()["error"]["code"] == "validation_error"


@pytest.mark.asyncio
async def test_fallback_auth_before_task_lookup(hub) -> None:
    task_id = await _task(hub.factory, task_id="task-fallback", state="awaiting_worker")
    real = json.dumps(
        {
            "kind": "worker_turn",
            "task_id": task_id,
            "content": "done",
            "final": True,
            "actor_id": "worker-bot",
        }
    ).encode()
    bad = await hub.client.post(
        "/v1/fallback/dispatch",
        content=real,
        headers={
            **_fallback_headers(real, nonce=new_nonce(), key="idem-bad-sig"),
            "X-AMW-Hub-Signature": "v1=00",
        },
    )
    assert bad.status_code == 401
    missing_body = json.dumps(
        {
            "kind": "worker_turn",
            "task_id": "task-missing",
            "content": "done",
            "final": True,
            "actor_id": "worker-bot",
        }
    ).encode()
    missing = await hub.client.post(
        "/v1/fallback/dispatch",
        content=missing_body,
        headers=_fallback_headers(missing_body, nonce=new_nonce(), key="idem-missing"),
    )
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "not_found"
    other = json.dumps(
        {
            "kind": "worker_turn",
            "task_id": task_id,
            "content": "done",
            "final": True,
            "actor_id": "other-bot",
        }
    ).encode()
    wrong_actor = await hub.client.post(
        "/v1/fallback/dispatch",
        content=other,
        headers=_fallback_headers(other, nonce=new_nonce(), key="idem-actor"),
    )
    assert wrong_actor.status_code == 404
    assert wrong_actor.json() == missing.json()

    await _task(
        hub.factory,
        task_id="task-other-tenant",
        amw_tenant_id="tenant-b",
        slack_team_id="T_TEAM_B",
        org_id="T_TEAM_B",
        idempotency_key="idem-other-tenant",
    )
    foreign = json.dumps(
        {
            "kind": "worker_turn",
            "task_id": "task-other-tenant",
            "content": "done",
            "final": True,
            "actor_id": "worker-bot",
        }
    ).encode()
    hidden = await hub.client.post(
        "/v1/fallback/dispatch",
        content=foreign,
        headers=_fallback_headers(foreign, nonce=new_nonce(), key="idem-foreign"),
    )
    assert hidden.status_code == 404
    assert hidden.json() == missing.json()


def test_production_rejects_fixture_limiter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HUB_FALLBACK_SECRET_TEST", "live-fallback-secret")
    common = {
        "hub_env": "production",
        "database_url": "postgresql://localhost/amw_fixture",
        "slack_signing_secret": "live-signing-secret",
        "slack_bot_token": "live-bot-token",
        "grok_api_key": "live-grok-key",
        "amw_api_key": "live-amw-key",
        "hub_idempotency_hmac_key": "live-hmac-key",
        "hub_provider": "grok",
        "hub_fallback_base_url": "https://partner.example.com",
        "amw_gateway_url": "https://gateway.example.com",
        "amw_issuer_wallet_id": hub_settings().amw_issuer_wallet_id,
        "hub_fallback_keys": {"hub-test": "HUB_FALLBACK_SECRET_TEST"},
        "hub_fallback_key_bindings": {"hub-test": {"org_id": "T_TEST", "bot_id": "worker-bot"}},
        "hub_fallback_key_tenants": {"hub-test": "tenant-test"},
    }
    with pytest.raises(ValueError, match="fixture limiter"):
        HubSettings(**common, hub_limiter="fixture")
    configured = HubSettings(**common)
    assert configured.hub_limiter == "perf"
    from slack_hub.permits import SdkPermitClient, build_permit_client

    assert isinstance(build_permit_client(configured), SdkPermitClient)
    for field in ("amw_gateway_url", "amw_issuer_wallet_id"):
        for value in ("", "  "):
            with pytest.raises(ValueError, match="AMW"):
                HubSettings(**{**common, field: value})
    with pytest.raises(ValueError, match="fixture limiter"):
        HubSettings(**common, hub_limiter="slack_hub.limits.FixtureLimiter")
    with pytest.raises(ValueError, match="PostgreSQL"):
        HubSettings(**{**common, "database_url": "sqlite+aiosqlite:///:memory:"})
    with pytest.raises(ValueError, match="configured secrets"):
        HubSettings(**{**common, "hub_idempotency_hmac_key": " "})
    with pytest.raises(ValueError, match="organization and bot binding"):
        HubSettings(**{**common, "hub_fallback_key_bindings": {}})
    monkeypatch.setattr("slack_hub.settings._perf_limiter_importable", lambda: False)
    with pytest.raises(ValueError, match="fixture limiter"):
        HubSettings(**common)
    unbound = dict(common)
    unbound["hub_limiter"] = "custom.Limiter"
    unbound["hub_fallback_key_tenants"] = {}
    with pytest.raises(ValueError, match="bound to a tenant"):
        HubSettings(**unbound)

    settings = hub_settings()
    settings.hub_env = "production"
    with pytest.raises(RuntimeError, match="fixture limiter"):
        load_limiter(settings)
    settings.hub_limiter = "perf"
    monkeypatch.setitem(sys.modules, "slack_hub.limiter", None)
    with pytest.raises(RuntimeError, match="fixture limiter"):
        load_limiter(settings, session_factory=object())
