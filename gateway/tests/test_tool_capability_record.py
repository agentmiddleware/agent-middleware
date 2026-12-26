"""Upstream tool capability snapshot on attempts and receipts (SEL-863).

Proves that declared contract fields are snapshotted at prepare, signed into
receipts only when known, and that honors_idempotency_key=False escalates soft
duplicate-guard modes so a cross-key retry does not take a second debit.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core.config import DuplicateGuardMode, get_settings
from app.core.time import utc_now
from app.db.database import get_session_factory
from app.db.models import McpDispatchAttemptModel, ReceiptModel
from app.main import app
from app.schemas.billing import ServiceCategory
from app.services.mcp_dispatch_attempts import (
    effective_duplicate_guard_mode,
)
from app.services.idempotency import get_idempotency_service
from app.services.receipts import (
    ReceiptService,
    capability_fields_from_attempt,
    get_receipt_service,
)
from app.services.service_registry import get_service_registry
from app.services.upstream_mcp import UpstreamMcpResult
from tests.test_trust_helpers import BOOTSTRAP_HEADERS, provision_agent_wallet


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def _upstream_result(payload: dict[str, Any]) -> UpstreamMcpResult:
    canonical = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return UpstreamMcpResult(
        payload=payload,
        canonical_json=canonical,
        response_hash=hashlib.sha256(canonical.encode()).hexdigest(),
        size_bytes=len(canonical.encode()),
        is_error=bool(payload.get("isError")),
    )


@dataclass
class FakeUpstreamExecutor:
    mode: str = "success"
    calls: list[dict[str, Any]] = field(default_factory=list)
    dispatch_count: int = 0

    async def call_tool(
        self,
        arguments: dict[str, Any],
        *,
        invocation_id: str,
        idempotency_key: str,
        before_dispatch: Callable[[], Awaitable[None]],
        before_send: Callable[[], Awaitable[None]] | None = None,
        **_kwargs: Any,
    ) -> UpstreamMcpResult:
        self.calls.append(
            {
                "arguments": arguments,
                "invocation_id": invocation_id,
                "idempotency_key": idempotency_key,
            }
        )
        await before_dispatch()
        if before_send is not None:
            await before_send()
        self.dispatch_count += 1
        return _upstream_result(
            {"content": [{"type": "text", "text": "ok"}], "isError": False}
        )


def _register_upstream(
    tool_name: str,
    executor: FakeUpstreamExecutor,
    *,
    honors_idempotency_key: bool | None = None,
    status_endpoint: str | None = None,
) -> None:
    get_service_registry().register_upstream(
        service_id=tool_name,
        name="Capability Test Upstream",
        description="Upstream tool for capability snapshot tests",
        category=ServiceCategory.AGENT_COMMS,
        executor=executor,
        input_schema={
            "type": "object",
            "properties": {"message": {"type": "string"}},
        },
        output_schema={"type": "object"},
        credits_per_unit=2.0,
        upstream_tool_name=tool_name,
        upstream_origin="https://capability.example",
        honors_idempotency_key=honors_idempotency_key,
        status_endpoint=status_endpoint,
    )


def _call_body(
    *,
    tool_name: str,
    wallet_id: str,
    permit_id: str,
    idempotency_key: str,
    message: str = "capability",
) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": tool_name,
            "arguments": {"message": message},
            "mcpContext": {
                "wallet_id": wallet_id,
                "permit_id": permit_id,
                "idempotency_key": idempotency_key,
            },
        },
    }


def test_capability_fields_from_attempt_never_invent_true() -> None:
    honors, status = capability_fields_from_attempt(
        honors_idempotency_key=None, status_endpoint=None
    )
    assert honors is None
    assert status is None

    honors, status = capability_fields_from_attempt(
        honors_idempotency_key=False, status_endpoint="/status"
    )
    assert honors is False
    assert status is True

    honors, status = capability_fields_from_attempt(
        honors_idempotency_key=True, status_endpoint=""
    )
    assert honors is True
    assert status is None


def test_effective_duplicate_guard_escalates_only_when_honors_false() -> None:
    assert (
        effective_duplicate_guard_mode(DuplicateGuardMode.LOG, False)
        == DuplicateGuardMode.ENFORCE
    )
    assert (
        effective_duplicate_guard_mode(DuplicateGuardMode.OFF, False)
        == DuplicateGuardMode.ENFORCE
    )
    assert (
        effective_duplicate_guard_mode(DuplicateGuardMode.LOG, None)
        == DuplicateGuardMode.LOG
    )
    assert (
        effective_duplicate_guard_mode(DuplicateGuardMode.LOG, True)
        == DuplicateGuardMode.LOG
    )
    assert (
        effective_duplicate_guard_mode(DuplicateGuardMode.PROTECT_PENDING, False)
        == DuplicateGuardMode.PROTECT_PENDING
    )
    assert (
        effective_duplicate_guard_mode(DuplicateGuardMode.ENFORCE, False)
        == DuplicateGuardMode.ENFORCE
    )
    # auto is resolved after the soft-mode escalation check, so read_only
    # keeps auto+honors=False at log rather than escalating to enforce.
    assert (
        effective_duplicate_guard_mode(DuplicateGuardMode.AUTO, False, read_only=True)
        == DuplicateGuardMode.LOG
    )
    assert (
        effective_duplicate_guard_mode(DuplicateGuardMode.AUTO, False, read_only=False)
        == DuplicateGuardMode.ENFORCE
    )


@pytest.mark.anyio
async def test_receipt_includes_capability_when_declared(
    client, clean_database, monkeypatch
):
    monkeypatch.setattr(
        get_settings(), "MCP_UPSTREAM_DUPLICATE_GUARD", DuplicateGuardMode.ENFORCE
    )
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    key_id = provisioned["key_id"]
    agent_headers = provisioned["agent_headers"]
    tool_name = "test.capability.declared"

    executor = FakeUpstreamExecutor()
    _register_upstream(
        tool_name,
        executor,
        honors_idempotency_key=False,
        status_endpoint="/amw/dispatch-status/{invocation_id}",
    )
    try:
        permit_resp = await client.post(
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
            headers={**BOOTSTRAP_HEADERS, "Idempotency-Key": "permit-cap-declared"},
        )
        assert permit_resp.status_code == 201
        permit_id = permit_resp.json()["permit_id"]

        response = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="cap-declared-1",
            ),
            headers=agent_headers,
        )
        assert response.status_code == 200
        body = response.json()
        assert "result" in body
        receipt = body["result"]["receipt"]
        assert receipt["upstream_honors_idempotency_key"] is False
        assert receipt["upstream_status_check_supported"] is True

        async with get_session_factory()() as session:
            attempt = (
                await session.execute(
                    select(McpDispatchAttemptModel).where(
                        McpDispatchAttemptModel.public_tool_id == tool_name
                    )
                )
            ).scalar_one()
            assert attempt.honors_idempotency_key is False
            assert attempt.status_endpoint == "/amw/dispatch-status/{invocation_id}"
            stored = await session.get(ReceiptModel, receipt["receipt_id"])
            assert stored is not None
            assert stored.upstream_honors_idempotency_key is False
            assert stored.upstream_status_check_supported is True
            payload = ReceiptService._verification_payload(stored, include_linkage=True)
            assert payload["upstream_honors_idempotency_key"] is False
            assert payload["upstream_status_check_supported"] is True
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_receipt_omits_capability_when_unknown(
    client, clean_database, monkeypatch
):
    monkeypatch.setattr(
        get_settings(), "MCP_UPSTREAM_DUPLICATE_GUARD", DuplicateGuardMode.ENFORCE
    )
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    key_id = provisioned["key_id"]
    agent_headers = provisioned["agent_headers"]
    tool_name = "test.capability.unknown"

    executor = FakeUpstreamExecutor()
    _register_upstream(tool_name, executor)
    try:
        permit_resp = await client.post(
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
            headers={**BOOTSTRAP_HEADERS, "Idempotency-Key": "permit-cap-unknown"},
        )
        assert permit_resp.status_code == 201
        permit_id = permit_resp.json()["permit_id"]

        response = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="cap-unknown-1",
            ),
            headers=agent_headers,
        )
        assert response.status_code == 200
        receipt = response.json()["result"]["receipt"]
        assert receipt.get("upstream_honors_idempotency_key") is None
        assert receipt.get("upstream_status_check_supported") is None

        async with get_session_factory()() as session:
            attempt = (
                await session.execute(
                    select(McpDispatchAttemptModel).where(
                        McpDispatchAttemptModel.public_tool_id == tool_name
                    )
                )
            ).scalar_one()
            assert attempt.honors_idempotency_key is None
            assert attempt.status_endpoint is None
            stored = await session.get(ReceiptModel, receipt["receipt_id"])
            assert stored is not None
            payload = ReceiptService._verification_payload(stored, include_linkage=True)
            assert "upstream_honors_idempotency_key" not in payload
            assert "upstream_status_check_supported" not in payload
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_honors_false_escalates_log_mode_no_second_debit(
    client, clean_database, monkeypatch
):
    """honors=False under global log refuses a cross-key duplicate (no second debit)."""
    settings = get_settings()
    monkeypatch.setattr(
        settings, "MCP_UPSTREAM_DUPLICATE_GUARD", DuplicateGuardMode.LOG
    )

    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    key_id = provisioned["key_id"]
    agent_headers = provisioned["agent_headers"]
    tool_name = "test.capability.honors-false"

    executor = FakeUpstreamExecutor()
    _register_upstream(tool_name, executor, honors_idempotency_key=False)
    try:
        permit_resp = await client.post(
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
            headers={**BOOTSTRAP_HEADERS, "Idempotency-Key": "permit-cap-false"},
        )
        assert permit_resp.status_code == 201
        permit_id = permit_resp.json()["permit_id"]

        first = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="cap-false-1",
                message="same-args",
            ),
            headers=agent_headers,
        )
        assert first.status_code == 200
        first_body = first.json()
        assert "result" in first_body
        first_receipt = first_body["result"]["receipt"]
        assert first_receipt["outcome"] == "success"
        assert first_receipt["credits_charged"] == "2.00000000"
        assert executor.dispatch_count == 1

        second = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="cap-false-2",
                message="same-args",
            ),
            headers=agent_headers,
        )
        assert second.status_code == 200
        second_body = second.json()
        assert "error" in second_body
        assert second_body["error"]["message"] == "duplicate_request_new_key"
        assert executor.dispatch_count == 1
        denial = second_body["error"]["data"]["receipt"]
        assert denial["outcome"] == "denied"
        assert denial["credits_charged"] == "0"
        assert denial["upstream_honors_idempotency_key"] is False
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_unknown_honors_keeps_log_mode_allow(client, clean_database, monkeypatch):
    """Unknown honors does not escalate; global log still allows a second debit."""
    settings = get_settings()
    monkeypatch.setattr(
        settings, "MCP_UPSTREAM_DUPLICATE_GUARD", DuplicateGuardMode.LOG
    )

    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    key_id = provisioned["key_id"]
    agent_headers = provisioned["agent_headers"]
    tool_name = "test.capability.honors-unknown"

    executor = FakeUpstreamExecutor()
    _register_upstream(tool_name, executor)
    try:
        permit_resp = await client.post(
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
            headers={**BOOTSTRAP_HEADERS, "Idempotency-Key": "permit-cap-unk-log"},
        )
        assert permit_resp.status_code == 201
        permit_id = permit_resp.json()["permit_id"]

        first = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="cap-unk-1",
                message="log-allow",
            ),
            headers=agent_headers,
        )
        assert first.status_code == 200
        assert "result" in first.json()
        assert executor.dispatch_count == 1

        second = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="cap-unk-2",
                message="log-allow",
            ),
            headers=agent_headers,
        )
        assert second.status_code == 200
        second_body = second.json()
        assert "result" in second_body
        assert second_body["result"]["receipt"]["outcome"] == "success"
        assert second_body["result"]["receipt"]["credits_charged"] == "2.00000000"
        assert executor.dispatch_count == 2
        assert (
            second_body["result"]["receipt"].get("upstream_honors_idempotency_key")
            is None
        )
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_unknown_attempt_snapshot_not_replaced_by_live_contract(
    client, clean_database, monkeypatch
):
    """Prepare-time unknown stays unknown even after the live contract changes."""
    monkeypatch.setattr(
        get_settings(), "MCP_UPSTREAM_DUPLICATE_GUARD", DuplicateGuardMode.ENFORCE
    )
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    key_id = provisioned["key_id"]
    agent_headers = provisioned["agent_headers"]
    tool_name = "test.capability.snapshot-sticky"

    executor = FakeUpstreamExecutor()
    _register_upstream(tool_name, executor)
    try:
        permit_resp = await client.post(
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
            headers={**BOOTSTRAP_HEADERS, "Idempotency-Key": "permit-cap-sticky"},
        )
        assert permit_resp.status_code == 201
        permit_id = permit_resp.json()["permit_id"]

        first = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="cap-sticky-1",
            ),
            headers=agent_headers,
        )
        assert first.status_code == 200
        first_receipt = first.json()["result"]["receipt"]
        assert first_receipt.get("upstream_honors_idempotency_key") is None
        attempt_id = first_receipt["dispatch_attempt_id"]

        async with get_session_factory()() as session:
            source = await session.get(McpDispatchAttemptModel, attempt_id)
            assert source is not None
            assert source.honors_idempotency_key is None
            assert source.status_endpoint is None
            # Free the unique attempt link so a later receipt can reuse it.
            stored = await session.get(ReceiptModel, first_receipt["receipt_id"])
            assert stored is not None
            stored.dispatch_attempt_id = None
            session.add(stored)
            await session.commit()

        get_service_registry().unregister_local(tool_name)
        _register_upstream(
            tool_name,
            FakeUpstreamExecutor(),
            honors_idempotency_key=True,
            status_endpoint="/amw/dispatch-status/{invocation_id}",
        )

        later = await get_receipt_service().create_receipt(
            permit_id=permit_id,
            wallet_id=wallet_id,
            key_id=key_id,
            tool=tool_name,
            request_payload={"message": "sticky-replay"},
            response_payload=None,
            ledger_entry_id=None,
            credits_authorized=Decimal("2"),
            credits_charged=Decimal("0"),
            outcome="denied",
            reason_code="permit_tool_not_allowed",
            audit_event_id=None,
            dispatch_attempt_id=attempt_id,
            # Explicit caller values must not override the prepare snapshot.
            upstream_honors_idempotency_key=True,
            upstream_status_check_supported=True,
        )
        assert later.upstream_honors_idempotency_key is None
        assert later.upstream_status_check_supported is None
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_pre_attempt_capability_replay_adopts_signed_receipt(
    client, clean_database, monkeypatch
):
    """Live contract drift must not conflict an idempotent pre-attempt denial."""
    monkeypatch.setattr(
        get_settings(), "MCP_UPSTREAM_DUPLICATE_GUARD", DuplicateGuardMode.ENFORCE
    )
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    key_id = provisioned["key_id"]
    tool_name = "test.capability.pre-attempt-replay"

    _register_upstream(
        tool_name,
        FakeUpstreamExecutor(),
        honors_idempotency_key=False,
        status_endpoint="/amw/dispatch-status/{invocation_id}",
    )
    try:
        permit_resp = await client.post(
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
            headers={**BOOTSTRAP_HEADERS, "Idempotency-Key": "permit-cap-pre"},
        )
        assert permit_resp.status_code == 201
        permit_id = permit_resp.json()["permit_id"]

        request_payload = {"message": "pre-attempt"}
        begun = await get_idempotency_service().begin_with_record(
            wallet_id=wallet_id,
            endpoint="/mcp/messages",
            idempotency_key="cap-pre-attempt-1",
            request_payload=request_payload,
        )
        assert begun.replay is None

        first = await get_receipt_service().create_receipt(
            permit_id=permit_id,
            wallet_id=wallet_id,
            key_id=key_id,
            tool=tool_name,
            request_payload=request_payload,
            response_payload=None,
            ledger_entry_id=None,
            credits_authorized=Decimal("2"),
            credits_charged=Decimal("0"),
            outcome="denied",
            reason_code="permit_tool_not_allowed",
            audit_event_id=None,
            idempotency_record_id=begun.record_id,
        )
        assert first.upstream_honors_idempotency_key is False
        assert first.upstream_status_check_supported is True

        get_service_registry().unregister_local(tool_name)
        _register_upstream(
            tool_name,
            FakeUpstreamExecutor(),
            honors_idempotency_key=True,
            status_endpoint=None,
        )

        replay = await get_receipt_service().create_receipt(
            permit_id=permit_id,
            wallet_id=wallet_id,
            key_id=key_id,
            tool=tool_name,
            request_payload=request_payload,
            response_payload=None,
            ledger_entry_id=None,
            credits_authorized=Decimal("2"),
            credits_charged=Decimal("0"),
            outcome="denied",
            reason_code="permit_tool_not_allowed",
            audit_event_id=None,
            idempotency_record_id=begun.record_id,
        )
        assert replay.receipt_id == first.receipt_id
        assert replay.upstream_honors_idempotency_key is False
        assert replay.upstream_status_check_supported is True
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_local_receipt_does_not_sign_upstream_capability(
    client, clean_database, monkeypatch
):
    """Local tools must not sign upstream_* capability fields from the live contract."""
    monkeypatch.setattr(
        get_settings(), "MCP_UPSTREAM_DUPLICATE_GUARD", DuplicateGuardMode.ENFORCE
    )
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    key_id = provisioned["key_id"]
    agent_headers = provisioned["agent_headers"]
    tool_name = "test.capability.local-no-upstream"

    def _local_echo(message: str = "hi") -> dict[str, str]:
        return {"echo": message}

    get_service_registry().register_local(
        service_id=tool_name,
        name="Local Capability Echo",
        description="Local tool that declares a contract",
        category=ServiceCategory.AGENT_COMMS,
        func=_local_echo,
        credits_per_unit=1.0,
        require_permit=True,
        honors_idempotency_key=True,
        status_endpoint="/local/status/{invocation_id}",
    )
    try:
        permit_resp = await client.post(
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
            headers={**BOOTSTRAP_HEADERS, "Idempotency-Key": "permit-cap-local"},
        )
        assert permit_resp.status_code == 201
        permit_id = permit_resp.json()["permit_id"]

        response = await client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                permit_id=permit_id,
                idempotency_key="cap-local-1",
            ),
            headers=agent_headers,
        )
        assert response.status_code == 200
        body = response.json()
        assert "result" in body
        receipt = body["result"]["receipt"]
        assert receipt.get("upstream_honors_idempotency_key") is None
        assert receipt.get("upstream_status_check_supported") is None
        assert receipt.get("dispatch_attempt_id") is None

        later = await get_receipt_service().create_receipt(
            permit_id=permit_id,
            wallet_id=wallet_id,
            key_id=key_id,
            tool=tool_name,
            request_payload={"message": "local-denial"},
            response_payload=None,
            ledger_entry_id=None,
            credits_authorized=Decimal("1"),
            credits_charged=Decimal("0"),
            outcome="denied",
            reason_code="permit_tool_not_allowed",
            audit_event_id=None,
        )
        assert later.upstream_honors_idempotency_key is None
        assert later.upstream_status_check_supported is None
    finally:
        get_service_registry().unregister_local(tool_name)
