"""Cross-key duplicate guard for local-backend tools.

The upstream guard (PR #563) reads dispatch attempts. Local calls write no
attempt rows, so PermitService.authorize_and_reserve applies the same guard
reading prior executions back from their receipts. These tests mirror
test_duplicate_guard_effective_mode.py for the local path: same default
mode (auto), same denial reason, same permit opt-out.
"""

from __future__ import annotations

import hashlib
import logging
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.core.config import DuplicateGuardMode, get_settings
from app.core.time import utc_now
from app.db.database import get_session_factory
from app.db.models import LedgerEntryModel, PermitModel, ReceiptModel
from app.main import app
from app.services.mcp_dispatch_attempts import governed_tool_is_read_only
from app.services.permits import find_blocking_duplicate_receipt
from app.schemas.billing import ServiceCategory
from app.services.service_registry import get_service_registry
from tests.test_trust_helpers import BOOTSTRAP_HEADERS, provision_agent_wallet
from tests.test_upstream_retry_cap_enforcement import (
    _call_body,
    _permit_slot_state,
)


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def _use_default_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the live settings object to the configured default (auto)."""
    settings = get_settings()
    monkeypatch.setattr(
        settings, "MCP_UPSTREAM_DUPLICATE_GUARD", DuplicateGuardMode.AUTO
    )
    monkeypatch.setattr(settings, "MCP_UPSTREAM_DUPLICATE_GUARD_OVERRIDES", "")


def _register_local(
    tool_name: str,
    *,
    read_only: bool = False,
    credits_per_unit: float = 2.0,
) -> dict[str, int]:
    """Register a local tool whose body counts how many times it ran."""
    runs = {"count": 0}

    def _handler(message: str = "") -> dict[str, Any]:
        runs["count"] += 1
        return {"message": message}

    get_service_registry().register_local(
        service_id=tool_name,
        name="Test Local Tool",
        description="Test local tool for the cross-key duplicate guard",
        category=ServiceCategory.AGENT_COMMS,
        func=_handler,
        credits_per_unit=credits_per_unit,
        unit_name="call",
        read_only=read_only,
    )
    return runs


async def _permit(
    client: AsyncClient,
    *,
    wallet_id: str,
    key_id: str,
    tool_name: str,
    idem_key: str,
    allow_identical_repeats: bool = False,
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
            "allow_identical_repeats": allow_identical_repeats,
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


async def _receipt_outcomes(permit_id: str) -> list[str]:
    factory = get_session_factory()
    async with factory() as session:
        result = await session.execute(
            select(ReceiptModel.outcome)
            .where(ReceiptModel.permit_id == permit_id)
            .order_by(ReceiptModel.created_at)
        )
        return list(result.scalars().all())


@pytest.mark.anyio
async def test_local_write_tool_duplicate_across_keys_is_rejected_by_default(
    client, clean_database, monkeypatch, caplog
):
    """A local write tool refuses a new key with the same arguments."""
    _use_default_guard(monkeypatch)
    caplog.set_level(logging.INFO, logger="app.services.permits")
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    tool_name = "guard.local.write.default"
    runs = _register_local(tool_name, read_only=False)
    try:
        permit_id = await _permit(
            client,
            wallet_id=wallet_id,
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            idem_key="permit-guard-local-write-default",
        )
        first = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="guard-local-write-1",
                message="same-action",
            ),
            headers=provisioned["agent_headers"],
        )
        assert first.status_code == 200, first.text
        assert first.json()["result"]["receipt"]["outcome"] == "success"
        assert runs["count"] == 1
        counts, spent = await _permit_slot_state(permit_id)
        ledger_after_first = await _ledger_count(wallet_id)

        duplicate = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="guard-local-write-2",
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
        # The denial details name the prior execution it duplicates.
        assert (
            receipt["request_hash"] == first.json()["result"]["receipt"]["request_hash"]
        )
        assert runs["count"] == 1
        counts_after, spent_after = await _permit_slot_state(permit_id)
        assert counts_after == counts
        assert spent_after == spent
        assert await _ledger_count(wallet_id) == ledger_after_first
        assert await _receipt_outcomes(permit_id) == ["success", "denied"]
        assert any(
            "Duplicate request detected" in record.getMessage()
            and "effective_mode=enforce" in record.getMessage()
            for record in caplog.records
        )
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_local_duplicate_with_changed_payload_is_allowed(
    client, clean_database, monkeypatch
):
    """A new key with different arguments is a different request hash."""
    _use_default_guard(monkeypatch)
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    tool_name = "guard.local.changed"
    runs = _register_local(tool_name, read_only=False)
    try:
        permit_id = await _permit(
            client,
            wallet_id=wallet_id,
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            idem_key="permit-guard-local-changed",
        )
        for key, message in (
            ("guard-local-changed-1", "first-action"),
            ("guard-local-changed-2", "second-action"),
        ):
            response = await client.post(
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
            assert response.status_code == 200, response.text
            assert response.json()["result"]["receipt"]["outcome"] == "success"
        assert runs["count"] == 2
        assert await _receipt_outcomes(permit_id) == ["success", "success"]
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_local_duplicate_detection_opt_out(client, clean_database, monkeypatch):
    """A permit with allow_identical_repeats=true bypasses the local guard."""
    _use_default_guard(monkeypatch)
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    tool_name = "guard.local.optout"
    runs = _register_local(tool_name, read_only=False)
    try:
        permit_id = await _permit(
            client,
            wallet_id=wallet_id,
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            idem_key="permit-guard-local-optout",
            allow_identical_repeats=True,
        )
        for key in ("guard-local-optout-1", "guard-local-optout-2"):
            response = await client.post(
                "/mcp/messages",
                json=_call_body(
                    tool_name=tool_name,
                    wallet_id=wallet_id,
                    permit_id=permit_id,
                    idempotency_key=key,
                    message="repeat-me",
                ),
                headers=provisioned["agent_headers"],
            )
            assert response.status_code == 200, response.text
            assert response.json()["result"]["receipt"]["outcome"] == "success"
        assert runs["count"] == 2
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_local_read_only_tool_duplicate_is_only_logged(
    client, clean_database, monkeypatch, caplog
):
    """An operator-declared read-only local tool still dispatches under auto."""
    _use_default_guard(monkeypatch)
    caplog.set_level(logging.WARNING, logger="app.services.permits")
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    tool_name = "guard.local.read.default"
    runs = _register_local(tool_name, read_only=True)
    try:
        assert governed_tool_is_read_only(tool_name) is True
        permit_id = await _permit(
            client,
            wallet_id=wallet_id,
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            idem_key="permit-guard-local-read-default",
        )
        for key in ("guard-local-read-1", "guard-local-read-2"):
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
        assert runs["count"] == 2
        assert any(
            "allowing in observe mode" in record.getMessage()
            and "effective_mode=log" in record.getMessage()
            for record in caplog.records
        )
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_local_pre_dispatch_failure_receipt_does_not_block(
    client, clean_database, monkeypatch
):
    """A failed_refunded receipt with no ledger entry must not block.

    The upstream prepare path finalizes a failed_refunded receipt when
    nothing was dispatched; that receipt carries no ledger entry. The
    local lookup mirrors the dispatch-attempt rule that a pre-dispatch
    error cannot block, so it counts only receipts carrying a ledger
    entry. A charged failure (a ledger entry exists) still blocks, and
    so does a success.
    """
    _use_default_guard(monkeypatch)
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    tool_name = "guard.local.prepare.failure"
    runs = _register_local(tool_name, read_only=False)
    try:
        permit_id = await _permit(
            client,
            wallet_id=wallet_id,
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            idem_key="permit-guard-local-prepare-failure",
        )
        first = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="guard-local-prepare-1",
                message="charged-call",
            ),
            headers=provisioned["agent_headers"],
        )
        assert first.status_code == 200, first.text
        assert runs["count"] == 1

        factory = get_session_factory()
        async with factory() as session:
            permit_model = await session.get(PermitModel, permit_id)
            assert permit_model is not None
            success_receipt = (
                await session.execute(
                    select(ReceiptModel).where(
                        ReceiptModel.permit_id == permit_id,
                        ReceiptModel.outcome == "success",
                    )
                )
            ).scalar_one()
            assert success_receipt.ledger_entry_id is not None
            uncharged_hash = hashlib.sha256(b"prepare-failure-seed").hexdigest()
            charged_hash = hashlib.sha256(b"charged-failure-seed").hexdigest()
            session.add(
                ReceiptModel(
                    receipt_id="rcpt-prepare-failure-seed",
                    permit_id=permit_id,
                    wallet_id=wallet_id,
                    key_id=provisioned["key_id"],
                    tool=tool_name,
                    request_hash=uncharged_hash,
                    response_hash=None,
                    ledger_entry_id=None,
                    credits_authorized=Decimal("2"),
                    credits_charged=Decimal("0"),
                    outcome="failed_refunded",
                    reason_code="upstream_prepare_failed",
                    signature=success_receipt.signature,
                    signature_key_id=success_receipt.signature_key_id,
                )
            )
            session.add(
                ReceiptModel(
                    receipt_id="rcpt-charged-failure-seed",
                    permit_id=permit_id,
                    wallet_id=wallet_id,
                    key_id=provisioned["key_id"],
                    tool=tool_name,
                    request_hash=charged_hash,
                    response_hash=None,
                    ledger_entry_id=success_receipt.ledger_entry_id,
                    credits_authorized=Decimal("2"),
                    credits_charged=Decimal("0"),
                    outcome="failed_refunded",
                    reason_code="tool_execution_failed",
                    signature=success_receipt.signature,
                    signature_key_id=success_receipt.signature_key_id,
                )
            )
            await session.commit()

            # The pre-dispatch failure receipt does not block.
            assert (
                await find_blocking_duplicate_receipt(
                    session, permit_model, tool_name, uncharged_hash
                )
            ) is None
            # A charged failure still blocks.
            charged_block = await find_blocking_duplicate_receipt(
                session, permit_model, tool_name, charged_hash
            )
            assert charged_block is not None
            assert charged_block.receipt_id == "rcpt-charged-failure-seed"
            # And the real success still blocks: the filter's main case.
            success_block = await find_blocking_duplicate_receipt(
                session,
                permit_model,
                tool_name,
                success_receipt.request_hash,
            )
            assert success_block is not None
            assert success_block.receipt_id == success_receipt.receipt_id
    finally:
        get_service_registry().unregister_local(tool_name)
