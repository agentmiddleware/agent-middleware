"""Cross-key duplicate guard for local-backend tools.

The upstream guard (PR #563) reads dispatch attempts. Local calls write no
attempt rows, so PermitService.authorize_and_reserve applies the same guard
reading prior executions back from their receipts. These tests mirror
test_duplicate_guard_effective_mode.py for the local path: same default
mode (auto), same denial reason, same permit opt-out.

A receipt blocks only when it shows the tool ran. The last tests here cover
failed calls: one whose tool ran still blocks, and one the gateway stopped
before anything was sent does not, whether or not its refund went through.
Calls that have no receipt yet are covered in
test_duplicate_guard_local_unreceipted.py.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlmodel import col

from app.core.config import DuplicateGuardMode, get_settings
from app.core.time import utc_now
from app.db.database import get_session_factory
from app.db.models import (
    LedgerEntryModel,
    McpDispatchAttemptModel,
    ReceiptModel,
)
from app.main import app
from app.services.mcp_dispatch_attempts import (
    DispatchPrepareRolledBackError,
    McpDispatchAttemptService,
    governed_tool_is_read_only,
)
from app.services.mcp_dispatch_reconciliation import (
    McpDispatchReconciliationService,
)
from app.schemas.billing import ServiceCategory
from app.services.agent_money import AgentMoney
from app.services.service_registry import get_service_registry
from app.services.upstream_mcp import (
    UpstreamMcpDeliveryUncertainError,
    UpstreamMcpPreDispatchError,
    UpstreamMcpResponseRejectedError,
    UpstreamMcpResult,
)
from tests.test_trust_helpers import BOOTSTRAP_HEADERS, provision_agent_wallet
from tests.test_upstream_retry_cap_enforcement import (
    FakeUpstreamExecutor,
    _call_body,
    _permit_slot_state,
    _register_upstream as _register_fake_upstream,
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
    fails: bool = False,
) -> dict[str, int]:
    """Register a local tool whose body counts how many times it ran."""
    runs = {"count": 0}

    def _handler(message: str = "") -> dict[str, Any]:
        runs["count"] += 1
        if fails:
            raise RuntimeError("injected tool failure")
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
    max_credits: float = 100,
) -> str:
    response = await client.post(
        "/v1/permits",
        json={
            "issuer_wallet_id": wallet_id,
            "subject_wallet_id": wallet_id,
            "subject_key_id": key_id,
            "allowed_tools": [tool_name],
            "scopes": [f"tool:{tool_name}:invoke", "billing:charge"],
            "max_credits": max_credits,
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


async def _receipt_reasons(permit_id: str) -> list[tuple[str, str | None]]:
    """Each receipt the gateway wrote for the permit: (outcome, reason_code)."""
    factory = get_session_factory()
    async with factory() as session:
        result = await session.execute(
            select(ReceiptModel.outcome, ReceiptModel.reason_code)
            .where(ReceiptModel.permit_id == permit_id)
            .order_by(ReceiptModel.created_at)
        )
        return [(outcome, reason) for outcome, reason in result.all()]


async def _receipt_is_charged(permit_id: str) -> list[bool]:
    """Whether each of the permit's receipts names a ledger entry, oldest first."""
    factory = get_session_factory()
    async with factory() as session:
        rows = await session.execute(
            select(ReceiptModel.ledger_entry_id)
            .where(ReceiptModel.permit_id == permit_id)
            .order_by(ReceiptModel.created_at)
        )
        return [entry is not None for entry in rows.scalars().all()]


async def _same_action(
    client: AsyncClient,
    provisioned: dict[str, Any],
    *,
    tool_name: str,
    permit_id: str,
    key: str,
):
    return await client.post(
        "/mcp/messages",
        json=_call_body(
            tool_name=tool_name,
            wallet_id=provisioned["agent_wallet_id"],
            permit_id=permit_id,
            idempotency_key=key,
            message="same-action",
        ),
        headers=provisioned["agent_headers"],
    )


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
        assert (
            error["data"]["details"]["prior_receipt_id"]
            == first.json()["result"]["receipt"]["receipt_id"]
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


@dataclass
class _GuardUpstreamExecutor:
    """Upstream executor double that can die at a chosen boundary.

    Mirrors the production call_tool contract: ``before_dispatch`` is the
    durable checkpoint written immediately before the network send.
    Failing before calling it is provably non-delivered; failing after
    it is inherently ambiguous.
    """

    mode: str  # "success" | "delivery_uncertain" | "pre_dispatch_failure"
    dispatch_count: int = 0

    async def call_tool(
        self,
        arguments: dict[str, Any],
        *,
        invocation_id: str,
        idempotency_key: str,
        before_dispatch: Callable[[], Awaitable[None]],
    ) -> UpstreamMcpResult:
        if self.mode == "pre_dispatch_failure":
            raise UpstreamMcpPreDispatchError("upstream_connection_failed")
        await before_dispatch()
        self.dispatch_count += 1
        if self.mode == "delivery_uncertain":
            raise UpstreamMcpDeliveryUncertainError()
        payload = {
            "content": [{"type": "text", "text": "partner ok"}],
            "isError": False,
        }
        canonical = json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        )
        return UpstreamMcpResult(
            payload=payload,
            canonical_json=canonical,
            response_hash=hashlib.sha256(canonical.encode()).hexdigest(),
            size_bytes=len(canonical.encode()),
            is_error=False,
        )


def _register_upstream(tool_name: str, executor: _GuardUpstreamExecutor) -> None:
    get_service_registry().register_upstream(
        service_id=tool_name,
        name="Guard Upstream Tool",
        description="Controlled remote MCP test tool",
        category=ServiceCategory.AGENT_COMMS,
        executor=executor,
        input_schema={
            "type": "object",
            "properties": {"message": {"type": "string"}},
            "required": ["message"],
            "additionalProperties": False,
        },
        output_schema={"type": "object"},
        credits_per_unit=2.0,
        upstream_tool_name="partner.echo",
        upstream_origin="https://partner.example",
    )


@pytest.mark.anyio
async def test_local_pre_dispatch_failure_receipt_does_not_block(
    client, clean_database, monkeypatch
):
    """A receipt written before dispatch must not block a local repeat.

    An upstream call whose dispatch prepare rolls back finalizes a
    failed_refunded receipt with no ledger entry: nothing was charged
    and nothing was dispatched. When the same public tool is later
    registered as a local tool, a fresh-key call with identical
    arguments must run. A charged local failure, by contrast, still
    blocks its fresh-key repeat.
    """
    _use_default_guard(monkeypatch)
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    tool_name = "guard.switch.prepare"
    executor = _GuardUpstreamExecutor(mode="success")
    _register_upstream(tool_name, executor)
    try:
        permit_id = await _permit(
            client,
            wallet_id=wallet_id,
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            idem_key="permit-guard-switch-prepare",
        )

        async def _rolled_back(_self: Any, **_kwargs: Any) -> None:
            raise DispatchPrepareRolledBackError("dispatch_prepare_rolled_back")

        # A scoped patch: undoing the shared monkeypatch fixture here
        # would also drop the pinned guard mode set above.
        with monkeypatch.context() as scoped:
            scoped.setattr(
                McpDispatchAttemptService,
                "authorize_reserve_and_prepare",
                _rolled_back,
            )
            failed = await client.post(
                "/mcp/messages",
                json=_call_body(
                    tool_name=tool_name,
                    wallet_id=wallet_id,
                    permit_id=permit_id,
                    idempotency_key="guard-switch-prepare-1",
                    message="same-action",
                ),
                headers=provisioned["agent_headers"],
            )
        assert failed.status_code == 200, failed.text
        error = failed.json()["error"]
        assert error["message"] == "upstream_prepare_failed"
        prepare_receipt = error["data"]["receipt"]
        assert prepare_receipt["outcome"] == "failed_refunded"
        assert prepare_receipt["ledger_entry_id"] is None

        # The same public tool is now registered as a local tool. The
        # pre-dispatch receipt must not block the fresh-key call.
        runs = _register_local(tool_name, read_only=False)
        local_call = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="guard-switch-prepare-2",
                message="same-action",
            ),
            headers=provisioned["agent_headers"],
        )
        assert local_call.status_code == 200, local_call.text
        assert local_call.json()["result"]["receipt"]["outcome"] == "success"
        assert runs["count"] == 1
    finally:
        get_service_registry().unregister_local(tool_name)

    # A charged local failure still blocks: the handler ran, the wallet
    # was charged, and the failure receipt carries the ledger entry.
    failing_tool = "guard.local.charged.failure"
    failing_runs = {"count": 0}

    def _failing_handler(message: str) -> dict[str, Any]:
        failing_runs["count"] += 1
        raise RuntimeError("tool exploded")

    get_service_registry().register_local(
        service_id=failing_tool,
        name="Failing Local Tool",
        description="Test local tool that always raises",
        category=ServiceCategory.AGENT_COMMS,
        func=_failing_handler,
        credits_per_unit=2.0,
        unit_name="call",
        read_only=False,
    )
    try:
        permit_id = await _permit(
            client,
            wallet_id=wallet_id,
            key_id=provisioned["key_id"],
            tool_name=failing_tool,
            idem_key="permit-guard-local-charged-failure",
        )
        first_failure = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=failing_tool,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="guard-local-charged-1",
                message="boom",
            ),
            headers=provisioned["agent_headers"],
        )
        assert first_failure.status_code == 200, first_failure.text
        failure_error = first_failure.json()["error"]
        assert failure_error["message"] == "tool_execution_failed"
        assert failure_error["data"]["receipt"]["ledger_entry_id"] is not None
        assert failing_runs["count"] == 1

        repeat = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=failing_tool,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="guard-local-charged-2",
                message="boom",
            ),
            headers=provisioned["agent_headers"],
        )
        assert repeat.status_code == 200, repeat.text
        assert repeat.json()["error"]["message"] == "duplicate_request_new_key"
        assert failing_runs["count"] == 1
    finally:
        get_service_registry().unregister_local(failing_tool)


@pytest.mark.anyio
async def test_local_attempt_linked_receipt_blocks_only_when_dispatched(
    client, clean_database, monkeypatch
):
    """A failed receipt is exempt only when its attempt returned before dispatch.

    A charged upstream call that fails before dispatch finalizes a
    failed_refunded receipt carrying its ledger entry and its attempt
    id. The attempt is in state returned_error with dispatched_at unset.
    After the same tool is registered as local, a fresh-key repeat must
    run. A receipt whose attempt is in any other state blocks: an
    upstream call that did dispatch (here it ends delivery_uncertain)
    blocks the fresh-key local repeat.
    """
    _use_default_guard(monkeypatch)
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    factory = get_session_factory()

    async def _latest_receipt(permit_id: str, tool_name: str) -> ReceiptModel:
        async with factory() as session:
            receipt = (
                (
                    await session.execute(
                        select(ReceiptModel)
                        .where(
                            ReceiptModel.permit_id == permit_id,
                            ReceiptModel.tool == tool_name,
                        )
                        .order_by(col(ReceiptModel.created_at).desc())
                    )
                )
                .scalars()
                .first()
            )
        assert receipt is not None
        return receipt

    # Charged but never dispatched: must not block.
    tool_name = "guard.switch.undispatched"
    executor = _GuardUpstreamExecutor(mode="pre_dispatch_failure")
    _register_upstream(tool_name, executor)
    try:
        permit_id = await _permit(
            client,
            wallet_id=wallet_id,
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            idem_key="permit-guard-switch-undispatched",
        )
        failed = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="guard-switch-undispatched-1",
                message="charged-not-dispatched",
            ),
            headers=provisioned["agent_headers"],
        )
        assert failed.status_code == 200, failed.text
        assert "error" in failed.json()
        receipt = await _latest_receipt(permit_id, tool_name)
        assert receipt.outcome == "failed_refunded"
        assert receipt.ledger_entry_id is not None
        assert receipt.dispatch_attempt_id is not None
        async with factory() as session:
            attempt = await session.get(
                McpDispatchAttemptModel, receipt.dispatch_attempt_id
            )
        assert attempt is not None
        assert attempt.state == "returned_error"
        assert attempt.dispatched_at is None

        runs = _register_local(tool_name, read_only=False)
        local_call = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="guard-switch-undispatched-2",
                message="charged-not-dispatched",
            ),
            headers=provisioned["agent_headers"],
        )
        assert local_call.status_code == 200, local_call.text
        assert local_call.json()["result"]["receipt"]["outcome"] == "success"
        assert runs["count"] == 1
    finally:
        get_service_registry().unregister_local(tool_name)

    # Dispatched, outcome unresolved: must block.
    tool_name = "guard.switch.dispatched"
    executor = _GuardUpstreamExecutor(mode="delivery_uncertain")
    _register_upstream(tool_name, executor)
    try:
        permit_id = await _permit(
            client,
            wallet_id=wallet_id,
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            idem_key="permit-guard-switch-dispatched",
        )
        uncertain = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="guard-switch-dispatched-1",
                message="dispatched-uncertain",
            ),
            headers=provisioned["agent_headers"],
        )
        assert uncertain.status_code == 200, uncertain.text
        receipt = await _latest_receipt(permit_id, tool_name)
        assert receipt.outcome == "delivery_uncertain"
        assert receipt.dispatch_attempt_id is not None
        async with factory() as session:
            attempt = await session.get(
                McpDispatchAttemptModel, receipt.dispatch_attempt_id
            )
        assert attempt is not None
        assert attempt.state == "delivery_uncertain"
        assert attempt.dispatched_at is not None

        runs = _register_local(tool_name, read_only=False)
        repeat = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="guard-switch-dispatched-2",
                message="dispatched-uncertain",
            ),
            headers=provisioned["agent_headers"],
        )
        assert repeat.status_code == 200, repeat.text
        assert repeat.json()["error"]["message"] == "duplicate_request_new_key"
        assert runs["count"] == 0
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_local_mutating_handler_repeat_is_still_denied(
    client, clean_database, monkeypatch
):
    """A handler that mutates its arguments cannot defeat the guard.

    Local receipts carry the hash of the admitted request, computed
    before execution. A handler that mutates a nested argument (here it
    appends to the list it was given) must not change the stored hash:
    a fresh-key repeat with the original arguments is still a duplicate.
    """
    _use_default_guard(monkeypatch)
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    tool_name = "guard.local.mutating"
    runs = {"count": 0}

    def _mutating_handler(items: list[str]) -> dict[str, Any]:
        runs["count"] += 1
        items.append("mutated")
        return {"items": items}

    get_service_registry().register_local(
        service_id=tool_name,
        name="Mutating Local Tool",
        description="Test local tool whose handler mutates its arguments",
        category=ServiceCategory.AGENT_COMMS,
        func=_mutating_handler,
        credits_per_unit=2.0,
        unit_name="call",
        read_only=False,
    )
    try:
        permit_id = await _permit(
            client,
            wallet_id=wallet_id,
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            idem_key="permit-guard-local-mutating",
        )

        def _body(idempotency_key: str) -> dict[str, Any]:
            return {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": tool_name,
                    "arguments": {"items": ["A"]},
                    "mcpContext": {
                        "wallet_id": wallet_id,
                        "permit_id": permit_id,
                        "idempotency_key": idempotency_key,
                    },
                },
            }

        first = await client.post(
            "/mcp/messages",
            json=_body("guard-local-mutating-1"),
            headers=provisioned["agent_headers"],
        )
        assert first.status_code == 200, first.text
        first_receipt = first.json()["result"]["receipt"]
        assert first_receipt["outcome"] == "success"
        assert runs["count"] == 1

        # The receipt's evidence must verify: the audit event linked to
        # the receipt carries the same admitted request hash, even though
        # the handler mutated the arguments after admission.
        evidence = await client.get(
            f"/v1/receipts/{first_receipt['receipt_id']}/evidence",
            headers=provisioned["agent_headers"],
        )
        assert evidence.status_code == 200, evidence.text
        evidence_body = evidence.json()
        assert evidence_body["valid"] is True
        checks = {check["name"]: check for check in evidence_body["checks"]}
        assert checks["request_hash"]["status"] == "passed"

        duplicate = await client.post(
            "/mcp/messages",
            json=_body("guard-local-mutating-2"),
            headers=provisioned["agent_headers"],
        )
        assert duplicate.status_code == 200, duplicate.text
        error = duplicate.json()["error"]
        assert error["message"] == "duplicate_request_new_key"
        assert (
            error["data"]["receipt"]["request_hash"]
            == first.json()["result"]["receipt"]["request_hash"]
        )
        assert runs["count"] == 1
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_local_tool_failure_refund_still_blocks_a_fresh_key(
    client, clean_database, monkeypatch
):
    """The tool ran and failed. A refund does not make a repeat safe."""
    _use_default_guard(monkeypatch)
    provisioned = await provision_agent_wallet(client)
    tool_name = "guard.local.raised"
    runs = _register_local(tool_name, fails=True)
    try:
        permit_id = await _permit(
            client,
            wallet_id=provisioned["agent_wallet_id"],
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            idem_key="permit-guard-local-raised",
        )
        first = await _same_action(
            client,
            provisioned,
            tool_name=tool_name,
            permit_id=permit_id,
            key="guard-local-raised-1",
        )
        failed = first.json()["error"]["data"]["receipt"]
        assert failed["outcome"] == "failed_refunded"
        assert failed["reason_code"] == "tool_execution_failed"
        assert runs["count"] == 1

        duplicate = await _same_action(
            client,
            provisioned,
            tool_name=tool_name,
            permit_id=permit_id,
            key="guard-local-raised-2",
        )
        error = duplicate.json()["error"]
        assert error["message"] == "duplicate_request_new_key"
        assert error["data"]["details"]["prior_receipt_id"] == failed["receipt_id"]
        assert runs["count"] == 1
        assert await _receipt_reasons(permit_id) == [
            ("failed_refunded", "tool_execution_failed"),
            ("denied", "duplicate_request_new_key"),
        ]
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("cause", "outcome", "reason_code", "charged"),
    [
        ("pre_dispatch", "failed_refunded", "upstream_pre_dispatch_failed", True),
        ("prepare", "failed_refunded", "upstream_prepare_failed", False),
        ("unfunded", "failed_refunded", "insufficient_funds", False),
        ("refund_fails", "failed_unrefunded", "refund_failed", True),
    ],
)
async def test_failure_before_dispatch_does_not_block_the_local_tool(
    client, clean_database, monkeypatch, cause, outcome, reason_code, charged
):
    """A call the gateway stopped before sending anything proves no run.

    The receipt lookup has no backend filter, so a tool id that an upstream
    served and a local tool now serves shares its receipts. Each variant makes
    a real upstream call stop before dispatch, then registers the same tool id
    locally and repeats the request under a new key. In the last variant the
    refund of that call fails too, which changes the receipt's outcome and
    not what was sent.

    A call that was never charged leaves a receipt with no ledger entry. A
    call that was charged and then stopped leaves a receipt that names its
    charge, so the ledger entry alone does not show that anything was sent.
    """
    _use_default_guard(monkeypatch)
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    tool_name = f"guard.stopped.{cause}"
    drain_tool = f"guard.stopped.{cause}.drain"
    executor = FakeUpstreamExecutor(
        mode=(
            "pre_dispatch_failure"
            if cause in ("pre_dispatch", "refund_fails")
            else "success"
        )
    )
    price = 2.0
    max_credits = 100.0
    if cause == "unfunded":
        # Price the upstream call at the wallet's whole balance, issue the
        # permit while the wallet can cover it, then spend a little through
        # another tool so the gateway refuses the upstream charge.
        wallet = await client.get(
            f"/v1/billing/wallets/{wallet_id}", headers=BOOTSTRAP_HEADERS
        )
        assert wallet.status_code == 200, wallet.text
        price = float(wallet.json()["balance"])
        max_credits = price
    _register_fake_upstream(tool_name, executor, credits_per_call=price)
    try:
        permit_id = await _permit(
            client,
            wallet_id=wallet_id,
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            idem_key=f"permit-guard-stopped-{cause}",
            max_credits=max_credits,
        )
        if cause == "unfunded":
            _register_local(drain_tool)
            drain_permit = await _permit(
                client,
                wallet_id=wallet_id,
                key_id=provisioned["key_id"],
                tool_name=drain_tool,
                idem_key=f"permit-guard-stopped-{cause}-drain",
                max_credits=2,
            )
            drained = await _same_action(
                client,
                provisioned,
                tool_name=drain_tool,
                permit_id=drain_permit,
                key=f"guard-stopped-{cause}-drain",
            )
            assert drained.json()["result"]["receipt"]["outcome"] == "success"
        with monkeypatch.context() as fault:
            if cause == "prepare":

                async def _rolled_back(*_args: Any, **_kwargs: Any) -> None:
                    raise DispatchPrepareRolledBackError("dispatch_prepare_rolled_back")

                fault.setattr(
                    McpDispatchAttemptService,
                    "authorize_reserve_and_prepare",
                    _rolled_back,
                )
            if cause == "refund_fails":

                async def _refund_store_down(*_args: Any, **_kwargs: Any) -> None:
                    raise RuntimeError("injected refund failure")

                fault.setattr(AgentMoney, "refund_charge", _refund_store_down)
            first = await _same_action(
                client,
                provisioned,
                tool_name=tool_name,
                permit_id=permit_id,
                key=f"guard-stopped-{cause}-1",
            )
        assert first.status_code == 200, first.text
        refunded = first.json()["error"]["data"]["receipt"]
        assert refunded["outcome"] == outcome
        assert refunded["reason_code"] == reason_code
        # The gateway reached the upstream only in the variants where the
        # upstream itself stopped the call, and nothing was dispatched.
        assert len(executor.calls) == (
            1 if cause in ("pre_dispatch", "refund_fails") else 0
        )
        assert executor.dispatch_count == 0
        assert await _receipt_is_charged(permit_id) == [charged]

        get_service_registry().unregister_local(tool_name)
        runs = _register_local(tool_name)
        second = await _same_action(
            client,
            provisioned,
            tool_name=tool_name,
            permit_id=permit_id,
            key=f"guard-stopped-{cause}-2",
        )
        assert second.status_code == 200, second.text
        assert "error" not in second.json(), second.text
        success = second.json()["result"]["receipt"]
        assert success["outcome"] == "success"
        assert success["request_hash"] == refunded["request_hash"]
        assert runs["count"] == 1
        assert await _receipt_reasons(permit_id) == [
            (outcome, reason_code),
            ("success", None),
        ]
    finally:
        get_service_registry().unregister_local(tool_name)
        get_service_registry().unregister_local(drain_tool)


@pytest.mark.anyio
async def test_upstream_error_after_dispatch_still_blocks_the_local_tool(
    client, clean_database, monkeypatch
):
    """The upstream was called and returned an error, so the repeat is refused."""
    _use_default_guard(monkeypatch)
    provisioned = await provision_agent_wallet(client)
    tool_name = "guard.switch.returned"
    executor = FakeUpstreamExecutor(mode="returned_error")
    _register_fake_upstream(tool_name, executor)
    try:
        permit_id = await _permit(
            client,
            wallet_id=provisioned["agent_wallet_id"],
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            idem_key="permit-guard-switch-returned",
        )
        first = await _same_action(
            client,
            provisioned,
            tool_name=tool_name,
            permit_id=permit_id,
            key="guard-switch-returned-1",
        )
        failed = first.json()["error"]["data"]["receipt"]
        assert failed["outcome"] == "failed_refunded"
        assert failed["reason_code"] == "upstream_returned_error"
        assert executor.dispatch_count == 1

        get_service_registry().unregister_local(tool_name)
        runs = _register_local(tool_name)
        duplicate = await _same_action(
            client,
            provisioned,
            tool_name=tool_name,
            permit_id=permit_id,
            key="guard-switch-returned-2",
        )
        assert duplicate.json()["error"]["message"] == "duplicate_request_new_key"
        assert runs["count"] == 0
        assert await _receipt_reasons(permit_id) == [
            ("failed_refunded", "upstream_returned_error"),
            ("denied", "duplicate_request_new_key"),
        ]
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_refund_before_dispatch_does_not_hide_an_older_execution(
    client, clean_database, monkeypatch
):
    """The exemption filters rows before the latest one is chosen.

    An upstream call succeeds, then an identical call under a second key is
    refunded before dispatch (log mode, so the guard lets it through). The
    newer refund must neither block nor hide the older success.
    """
    settings = get_settings()
    monkeypatch.setattr(
        settings, "MCP_UPSTREAM_DUPLICATE_GUARD", DuplicateGuardMode.LOG
    )
    monkeypatch.setattr(settings, "MCP_UPSTREAM_DUPLICATE_GUARD_OVERRIDES", "")
    provisioned = await provision_agent_wallet(client)
    tool_name = "guard.switch.older"
    executor = FakeUpstreamExecutor(mode="success")
    _register_fake_upstream(tool_name, executor)
    try:
        permit_id = await _permit(
            client,
            wallet_id=provisioned["agent_wallet_id"],
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            idem_key="permit-guard-switch-older",
        )
        ran = await _same_action(
            client,
            provisioned,
            tool_name=tool_name,
            permit_id=permit_id,
            key="guard-switch-older-1",
        )
        success = ran.json()["result"]["receipt"]
        assert success["outcome"] == "success"
        assert executor.dispatch_count == 1
        executor.mode = "pre_dispatch_failure"
        refunded = await _same_action(
            client,
            provisioned,
            tool_name=tool_name,
            permit_id=permit_id,
            key="guard-switch-older-2",
        )
        assert (
            refunded.json()["error"]["data"]["receipt"]["reason_code"]
            == "upstream_pre_dispatch_failed"
        )
        # The second call reached the upstream and was not dispatched.
        assert len(executor.calls) == 2
        assert executor.dispatch_count == 1

        monkeypatch.setattr(
            settings, "MCP_UPSTREAM_DUPLICATE_GUARD", DuplicateGuardMode.AUTO
        )
        get_service_registry().unregister_local(tool_name)
        runs = _register_local(tool_name)
        duplicate = await _same_action(
            client,
            provisioned,
            tool_name=tool_name,
            permit_id=permit_id,
            key="guard-switch-older-3",
        )
        error = duplicate.json()["error"]
        assert error["message"] == "duplicate_request_new_key"
        assert error["data"]["details"]["prior_receipt_id"] == success["receipt_id"]
        assert error["data"]["details"]["prior_outcome"] == "success"
        assert runs["count"] == 0
    finally:
        get_service_registry().unregister_local(tool_name)


@dataclass
class _RejectedResponseExecutor(FakeUpstreamExecutor):
    """Upstream double that dispatches and then cannot keep the response."""

    async def call_tool(
        self,
        arguments: dict[str, Any],
        *,
        invocation_id: str,
        idempotency_key: str,
        before_dispatch: Callable[[], Awaitable[None]],
    ) -> UpstreamMcpResult:
        await before_dispatch()
        self.dispatch_count += 1
        raise UpstreamMcpResponseRejectedError("upstream_response_invalid")


@pytest.mark.anyio
@pytest.mark.parametrize(
    "mode", [DuplicateGuardMode.AUTO, DuplicateGuardMode.PROTECT_PENDING]
)
@pytest.mark.parametrize("outcome", ["delivery_uncertain", "response_rejected"])
async def test_an_unresolved_upstream_receipt_blocks_the_local_tool(
    client, clean_database, monkeypatch, mode, outcome
):
    """An upstream call that may have run blocks the tool id served locally.

    A local call records neither delivery_uncertain nor response_rejected, so
    these receipts reach the local lookup only when a tool id moves from an
    upstream to a local backend. They are the only receipts protect_pending
    matches, and auto, which enforces for a write tool, matches them too.
    """
    settings = get_settings()
    monkeypatch.setattr(settings, "MCP_UPSTREAM_DUPLICATE_GUARD", mode)
    monkeypatch.setattr(settings, "MCP_UPSTREAM_DUPLICATE_GUARD_OVERRIDES", "")
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    tool_name = f"guard.moved.{outcome}.{mode.value}"
    executor = (
        FakeUpstreamExecutor(mode="delivery_uncertain")
        if outcome == "delivery_uncertain"
        else _RejectedResponseExecutor()
    )
    _register_fake_upstream(tool_name, executor)
    try:
        permit_id = await _permit(
            client,
            wallet_id=wallet_id,
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            idem_key=f"permit-{tool_name}",
        )
        first = await _same_action(
            client,
            provisioned,
            tool_name=tool_name,
            permit_id=permit_id,
            key=f"{tool_name}-1",
        )
        assert first.status_code == 200, first.text
        unresolved = first.json()["error"]["data"]["receipt"]
        assert unresolved["outcome"] == outcome
        assert executor.dispatch_count == 1

        get_service_registry().unregister_local(tool_name)
        runs = _register_local(tool_name)
        ledger_before_repeat = await _ledger_count(wallet_id)
        repeat = await _same_action(
            client,
            provisioned,
            tool_name=tool_name,
            permit_id=permit_id,
            key=f"{tool_name}-2",
        )
        assert repeat.status_code == 200, repeat.text
        answer = repeat.json()
        assert "error" in answer, answer
        error = answer["error"]
        assert error["message"] == "duplicate_request_new_key"
        assert error["data"]["details"]["prior_receipt_id"] == unresolved["receipt_id"]
        assert error["data"]["details"]["prior_outcome"] == outcome
        assert runs["count"] == 0
        assert await _ledger_count(wallet_id) == ledger_before_repeat
    finally:
        get_service_registry().unregister_local(tool_name)


@dataclass
class _StoppedWorkerExecutor(FakeUpstreamExecutor):
    """Upstream double whose worker stops without reporting an outcome.

    The gateway sees a plain exception, records no terminal state for the
    attempt, and leaves it for the dispatch reconciler. ``claimed`` chooses
    whether the durable dispatch claim was written before the worker stopped.
    """

    claimed: bool = False

    async def call_tool(
        self,
        arguments: dict[str, Any],
        *,
        invocation_id: str,
        idempotency_key: str,
        before_dispatch: Callable[[], Awaitable[None]],
    ) -> UpstreamMcpResult:
        if self.claimed:
            await before_dispatch()
            self.dispatch_count += 1
        raise RuntimeError("injected worker stop")


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("claimed", "attempt_state", "outcome"),
    [
        (False, "returned_error", "failed_refunded"),
        (True, "delivery_uncertain", "delivery_uncertain"),
    ],
)
async def test_a_receipt_the_dispatch_reconciler_wrote_follows_the_same_rule(
    client, clean_database, monkeypatch, claimed, attempt_state, outcome
):
    """The reconciler writes both receipts that the exemption tells apart.

    A worker that stops in the middle of an upstream call leaves its attempt
    for the dispatch reconciler. If it stopped before the dispatch claim,
    nothing was sent: the reconciler refunds the charge and signs a failed
    receipt for an attempt that returned its error before dispatch, and the
    same tool id served locally runs under a new key. If it stopped after the
    claim, the request may have been sent: the reconciler signs a
    delivery_uncertain receipt, and the local repeat is refused.
    """
    _use_default_guard(monkeypatch)
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    tool_name = f"guard.switch.reconciled.{'claimed' if claimed else 'prepared'}"
    executor = _StoppedWorkerExecutor(claimed=claimed)
    _register_fake_upstream(tool_name, executor)
    factory = get_session_factory()
    try:
        permit_id = await _permit(
            client,
            wallet_id=wallet_id,
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            idem_key=f"permit-{tool_name}",
        )
        first = await _same_action(
            client,
            provisioned,
            tool_name=tool_name,
            permit_id=permit_id,
            key=f"{tool_name}-1",
        )
        assert first.status_code == 200, first.text
        assert "error" in first.json()
        assert await _receipt_outcomes(permit_id) == []

        swept = await McpDispatchReconciliationService(max_result_bytes=4096).reconcile(
            idle_seconds=0
        )
        assert swept.failed_attempt_ids == ()
        assert (swept.prepared_finalized, swept.dispatched_uncertain) == (
            (0, 1) if claimed else (1, 0)
        )
        async with factory() as session:
            receipt = (
                await session.execute(
                    select(ReceiptModel).where(col(ReceiptModel.permit_id) == permit_id)
                )
            ).scalar_one()
            assert receipt.dispatch_attempt_id is not None
            attempt = await session.get(
                McpDispatchAttemptModel, receipt.dispatch_attempt_id
            )
        assert attempt is not None
        assert receipt.outcome == outcome
        assert receipt.ledger_entry_id is not None
        assert attempt.state == attempt_state
        assert (attempt.dispatched_at is not None) is claimed
        assert executor.dispatch_count == (1 if claimed else 0)

        get_service_registry().unregister_local(tool_name)
        runs = _register_local(tool_name)
        ledger_before_repeat = await _ledger_count(wallet_id)
        repeat = await _same_action(
            client,
            provisioned,
            tool_name=tool_name,
            permit_id=permit_id,
            key=f"{tool_name}-2",
        )
        assert repeat.status_code == 200, repeat.text
        answer = repeat.json()
        if claimed:
            assert "error" in answer, answer
            error = answer["error"]
            assert error["message"] == "duplicate_request_new_key"
            assert error["data"]["details"]["prior_receipt_id"] == receipt.receipt_id
            assert runs["count"] == 0
            assert await _ledger_count(wallet_id) == ledger_before_repeat
        else:
            assert "result" in answer, answer
            assert answer["result"]["receipt"]["outcome"] == "success"
            assert runs["count"] == 1
    finally:
        get_service_registry().unregister_local(tool_name)
