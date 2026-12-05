"""Effective duplicate-guard mode: auto by tool class, plus per-tool overrides.

The configured default is ``auto``. Operator ``read_only`` on the registry
selects log; everything else, including a missing record, is enforce.
"""

from __future__ import annotations

import logging
from datetime import timedelta

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.core.config import DuplicateGuardMode, get_settings
from app.core.time import utc_now
from app.db.database import get_session_factory
from app.db.models import LedgerEntryModel, McpDispatchAttemptModel
from app.main import app
from app.services.mcp_dispatch_attempts import governed_tool_is_read_only
from app.services.service_registry import get_service_registry
from tests.test_trust_helpers import BOOTSTRAP_HEADERS, provision_agent_wallet
from tests.test_upstream_retry_cap_enforcement import (
    FakeUpstreamExecutor,
    _call_body,
    _permit_slot_state,
    _register_upstream,
)


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def _use_default_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the live settings object to the configured default.

    ``auto`` with an empty override map is what an unset deployment runs.
    """
    settings = get_settings()
    monkeypatch.setattr(
        settings, "MCP_UPSTREAM_DUPLICATE_GUARD", DuplicateGuardMode.AUTO
    )
    monkeypatch.setattr(settings, "MCP_UPSTREAM_DUPLICATE_GUARD_OVERRIDES", "")


async def _permit(
    client: AsyncClient,
    *,
    wallet_id: str,
    key_id: str,
    tool_name: str,
    idem_key: str,
) -> str:
    response = await client.post(
        "/v1/permits",
        json={
            "issuer_wallet_id": wallet_id,
            "subject_wallet_id": wallet_id,
            "subject_key_id": key_id,
            "allowed_tools": [tool_name],
            "scopes": [f"tool:{tool_name}:invoke", "billing:charge"],
            "max_credits": 100,
            "expires_at": (utc_now() + timedelta(hours=1)).isoformat(),
        },
        headers={**BOOTSTRAP_HEADERS, "Idempotency-Key": idem_key},
    )
    assert response.status_code == 201, response.text
    return response.json()["permit_id"]


async def _ledger_count(wallet_id: str) -> int:
    factory = get_session_factory()
    async with factory() as session:
        result = await session.execute(
            select(func.count())
            .select_from(LedgerEntryModel)
            .where(LedgerEntryModel.wallet_id == wallet_id)
        )
        return int(result.scalar_one())


def test_unknown_tool_is_not_read_only():
    """No registry row, and a row without the flag, both fail safe."""
    assert governed_tool_is_read_only("missing.tool") is False
    executor = FakeUpstreamExecutor()
    tool_name = "guard.unannotated"
    _register_upstream(tool_name, executor)
    try:
        assert governed_tool_is_read_only(tool_name) is False
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_write_tool_duplicate_across_keys_is_rejected_by_default(
    client, clean_database, monkeypatch, caplog
):
    """A non-read-only tool refuses a new key with the same arguments."""
    _use_default_guard(monkeypatch)
    caplog.set_level(logging.INFO, logger="app.services.mcp_dispatch_attempts")
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    tool_name = "guard.write.default"
    executor = FakeUpstreamExecutor("success")
    _register_upstream(tool_name, executor, read_only=False)
    try:
        permit_id = await _permit(
            client,
            wallet_id=wallet_id,
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            idem_key="permit-guard-write-default",
        )
        first = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="guard-write-1",
                message="same-action",
            ),
            headers=provisioned["agent_headers"],
        )
        assert first.status_code == 200, first.text
        assert first.json()["result"]["receipt"]["outcome"] == "success"
        assert executor.dispatch_count == 1
        _, spent = await _permit_slot_state(permit_id)
        ledger_after_first = await _ledger_count(wallet_id)

        duplicate = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="guard-write-2",
                message="same-action",
            ),
            headers=provisioned["agent_headers"],
        )
        assert duplicate.status_code == 200, duplicate.text
        error = duplicate.json()["error"]
        assert error["message"] == "duplicate_request_new_key"
        receipt = error["data"]["receipt"]
        assert receipt["outcome"] == "denied"
        assert receipt["reason_code"] == "duplicate_request_new_key"
        assert receipt["receipt_id"]
        assert receipt["audit_event_id"]
        assert executor.dispatch_count == 1
        _, spent_after = await _permit_slot_state(permit_id)
        assert spent_after == spent
        assert await _ledger_count(wallet_id) == ledger_after_first
        factory = get_session_factory()
        async with factory() as session:
            attempts = (
                (
                    await session.execute(
                        select(McpDispatchAttemptModel).where(
                            McpDispatchAttemptModel.permit_id == permit_id
                        )
                    )
                )
                .scalars()
                .all()
            )
        assert len(attempts) == 1
        assert any(
            "Duplicate request detected" in record.getMessage()
            and "effective_mode=enforce" in record.getMessage()
            for record in caplog.records
        )
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_read_only_tool_duplicate_is_only_logged(
    client, clean_database, monkeypatch, caplog
):
    """An operator-declared read-only tool still dispatches under auto."""
    _use_default_guard(monkeypatch)
    caplog.set_level(logging.INFO, logger="app.services.mcp_dispatch_attempts")
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    tool_name = "guard.read.default"
    executor = FakeUpstreamExecutor("success")
    _register_upstream(tool_name, executor, read_only=True)
    try:
        assert governed_tool_is_read_only(tool_name) is True
        permit_id = await _permit(
            client,
            wallet_id=wallet_id,
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            idem_key="permit-guard-read-default",
        )
        for key in ("guard-read-1", "guard-read-2"):
            response = await client.post(
                "/mcp/messages",
                json=_call_body(
                    tool_name=tool_name,
                    wallet_id=wallet_id,
                    permit_id=permit_id,
                    idempotency_key=key,
                    message="same-read",
                ),
                headers=provisioned["agent_headers"],
            )
            assert response.status_code == 200, response.text
            assert response.json()["result"]["receipt"]["outcome"] == "success"
        assert executor.dispatch_count == 2
        assert any(
            "allowing in observe mode" in record.getMessage()
            and "effective_mode=log" in record.getMessage()
            for record in caplog.records
        )
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_refunded_returned_error_blocks_identical_new_key(
    client, clean_database, monkeypatch
):
    """A post-dispatch tool error still blocks the same arguments.

    Replaying the original key returns the stored error and does not dispatch.
    A new key with those arguments is ``duplicate_request_new_key``. Changing
    the arguments reaches the upstream again. That is the recovery the denial
    text describes.
    """
    _use_default_guard(monkeypatch)
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    tool_name = "guard.returned.error"
    executor = FakeUpstreamExecutor("returned_error")
    _register_upstream(tool_name, executor, read_only=False)
    try:
        permit_id = await _permit(
            client,
            wallet_id=wallet_id,
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            idem_key="permit-guard-returned-error",
        )

        async def call(key: str, message: str):
            return await client.post(
                "/mcp/messages",
                json=_call_body(
                    tool_name=tool_name,
                    wallet_id=wallet_id,
                    permit_id=permit_id,
                    idempotency_key=key,
                    message=message,
                ),
                headers=provisioned["agent_headers"],
            )

        first = await call("returned-1", "same-action")
        assert first.status_code == 200, first.text
        assert first.json()["error"]["message"] == "upstream_returned_error"
        assert executor.dispatch_count == 1

        replay = await call("returned-1", "same-action")
        assert replay.status_code == 200, replay.text
        assert replay.json()["error"]["message"] == "upstream_returned_error"
        assert executor.dispatch_count == 1

        blocked = await call("returned-2", "same-action")
        assert blocked.status_code == 200, blocked.text
        assert blocked.json()["error"]["message"] == "duplicate_request_new_key"
        assert executor.dispatch_count == 1

        executor.mode = "success"
        changed = await call("returned-3", "fixed-action")
        assert changed.status_code == 200, changed.text
        assert changed.json()["result"]["receipt"]["outcome"] == "success"
        assert executor.dispatch_count == 2
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_per_tool_override_log_and_enforce(client, clean_database, monkeypatch):
    """An override can log a write tool and enforce a read-only tool."""
    settings = get_settings()
    monkeypatch.setattr(
        settings, "MCP_UPSTREAM_DUPLICATE_GUARD", DuplicateGuardMode.AUTO
    )
    write_tool = "guard.write.override"
    read_tool = "guard.read.override"
    monkeypatch.setattr(
        settings,
        "MCP_UPSTREAM_DUPLICATE_GUARD_OVERRIDES",
        f'{{"{write_tool}": "log", "{read_tool}": "enforce"}}',
    )
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    write_executor = FakeUpstreamExecutor("success")
    read_executor = FakeUpstreamExecutor("success")
    _register_upstream(write_tool, write_executor, read_only=False)
    _register_upstream(read_tool, read_executor, read_only=True)
    try:
        write_permit = await _permit(
            client,
            wallet_id=wallet_id,
            key_id=provisioned["key_id"],
            tool_name=write_tool,
            idem_key="permit-guard-write-override",
        )
        read_permit = await _permit(
            client,
            wallet_id=wallet_id,
            key_id=provisioned["key_id"],
            tool_name=read_tool,
            idem_key="permit-guard-read-override",
        )
        for key in ("guard-override-write-1", "guard-override-write-2"):
            response = await client.post(
                "/mcp/messages",
                json=_call_body(
                    tool_name=write_tool,
                    wallet_id=wallet_id,
                    permit_id=write_permit,
                    idempotency_key=key,
                    message="override-write",
                ),
                headers=provisioned["agent_headers"],
            )
            assert response.status_code == 200, response.text
            assert response.json()["result"]["receipt"]["outcome"] == "success"
        assert write_executor.dispatch_count == 2

        first_read = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=read_tool,
                wallet_id=wallet_id,
                permit_id=read_permit,
                idempotency_key="guard-override-read-1",
                message="override-read",
            ),
            headers=provisioned["agent_headers"],
        )
        assert first_read.status_code == 200, first_read.text
        assert read_executor.dispatch_count == 1
        denied = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=read_tool,
                wallet_id=wallet_id,
                permit_id=read_permit,
                idempotency_key="guard-override-read-2",
                message="override-read",
            ),
            headers=provisioned["agent_headers"],
        )
        assert denied.json()["error"]["message"] == "duplicate_request_new_key"
        assert read_executor.dispatch_count == 1
    finally:
        get_service_registry().unregister_local(write_tool)
        get_service_registry().unregister_local(read_tool)


@pytest.mark.anyio
async def test_same_key_replay_is_unaffected_by_duplicate_guard(
    client, clean_database, monkeypatch
):
    """Replaying the original idempotency key returns the same receipt id."""
    _use_default_guard(monkeypatch)
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    tool_name = "guard.write.replay"
    executor = FakeUpstreamExecutor("success")
    _register_upstream(tool_name, executor, read_only=False)
    try:
        permit_id = await _permit(
            client,
            wallet_id=wallet_id,
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            idem_key="permit-guard-replay",
        )
        body = _call_body(
            tool_name=tool_name,
            wallet_id=wallet_id,
            permit_id=permit_id,
            idempotency_key="guard-replay-same",
            message="replay-me",
        )
        first = await client.post(
            "/mcp/messages", json=body, headers=provisioned["agent_headers"]
        )
        assert first.status_code == 200, first.text
        replay = await client.post(
            "/mcp/messages", json=body, headers=provisioned["agent_headers"]
        )
        assert replay.status_code == 200, replay.text
        assert replay.json()["result"] == first.json()["result"]
        assert (
            replay.json()["result"]["receipt"]["receipt_id"]
            == first.json()["result"]["receipt"]["receipt_id"]
        )
        assert executor.dispatch_count == 1
    finally:
        get_service_registry().unregister_local(tool_name)
