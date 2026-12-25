"""Cross-key duplicate guard for local-backend tools.

The upstream guard (PR #563) reads dispatch attempts. Local calls write no
attempt rows, so PermitService.authorize_and_reserve applies the same guard
reading prior executions back from their receipts. These tests mirror
test_duplicate_guard_effective_mode.py for the local path: same default
mode (auto), same denial reason, same permit opt-out.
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
from app.schemas.billing import ServiceCategory
from app.services.service_registry import get_service_registry
from app.services.upstream_mcp import (
    UpstreamMcpDeliveryUncertainError,
    UpstreamMcpPreDispatchError,
    UpstreamMcpResult,
)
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
    """An attempt-linked receipt blocks only when the attempt dispatched.

    A charged upstream call that fails before dispatch finalizes a
    failed_refunded receipt carrying its ledger entry and its attempt
    id, with the attempt's dispatched_at unset. After the same tool is
    registered as local, a fresh-key repeat must run. An upstream call
    that did dispatch (here it ends delivery_uncertain) blocks the
    fresh-key local repeat.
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
