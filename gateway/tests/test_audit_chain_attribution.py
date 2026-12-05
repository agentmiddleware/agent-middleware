"""Audit chain attribution for wallet denials and permit_required digests.

Caller A must not append ``wallet_access_denied`` onto wallet B's chain.
That holds for MCP ``mcp.invoke`` and for governed billing
(``record_governed_action``). A caller with no wallet appends the denial
to the gateway stream (empty wallet key). ``permit_required`` stores a
keyed digest of the idempotency key. Each MCP refusal leaves one
``mcp.invoke`` audit event and no receipt. ``mcp.preperm_reject`` is not
on this tree (it is added by an open pull request); these tests assert
that event is absent.
"""

from __future__ import annotations

import base64
import hashlib
import json
import string
import uuid
from dataclasses import dataclass

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
)
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.audit.idempotency_digest import idempotency_key_audit_digest
from app.core.auth import AuthContext
from app.db.database import get_session_factory
from app.db.models import (
    AuditChainHeadModel,
    ControlPlaneAuditEventModel,
    ReceiptModel,
)
from app.main import app
from app.routers import mcp as mcp_router
from app.schemas.billing import ServiceCategory
from app.services.api_key_service import pepper_for_keyed_digest
from app.services.governance import record_governed_action
from app.services.service_registry import get_service_registry
from app.services.signing_keys import get_signing_key_service
from tests.test_trust_helpers import provision_agent_wallet


def _assert_absent(haystack: str, needle: str) -> None:
    """Fail without echoing ``needle`` (it may be a key or secret)."""
    if needle and needle in haystack:
        raise AssertionError("audit event contains forbidden material")


def _jsonrpc_body(
    *,
    tool_name: str,
    wallet_id: str,
    request_id: str,
    idempotency_key: str | None = None,
) -> dict:
    mcp_context: dict[str, str] = {"wallet_id": wallet_id}
    if idempotency_key is not None:
        mcp_context["idempotency_key"] = idempotency_key
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "tools/call",
        "params": {
            "name": tool_name,
            "arguments": {"message": "hello"},
            "mcpContext": mcp_context,
        },
    }


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture
def strict_trust_mode(monkeypatch):
    raw_private_key = Ed25519PrivateKey.generate().private_bytes(
        Encoding.Raw,
        PrivateFormat.Raw,
        NoEncryption(),
    )
    monkeypatch.setattr(mcp_router.settings, "TRUST_MODE_ENABLED", True)
    monkeypatch.setattr(mcp_router.settings, "ALLOW_LEGACY_UNPERMITTED_MCP", False)
    monkeypatch.setattr(
        mcp_router.settings,
        "TRUST_SIGNING_PRIVATE_KEY_B64",
        base64.b64encode(raw_private_key).decode(),
    )
    signing_keys = get_signing_key_service()
    signing_keys._private_key = None


def _register_echo(tool_name: str) -> None:
    registry = get_service_registry()

    def echo(message: str = "ok") -> dict:
        return {"message": message}

    registry.register_local(
        service_id=tool_name,
        name=tool_name,
        description="Audit chain attribution test tool",
        category=ServiceCategory.AGENT_COMMS,
        func=echo,
        credits_per_unit=1.0,
        unit_name="call",
    )


async def _chain_seq(wallet_id: str) -> int | None:
    factory = get_session_factory()
    async with factory() as session:
        head = await session.get(AuditChainHeadModel, wallet_id)
    if head is None:
        return None
    return head.last_seq


@dataclass(frozen=True)
class _AuditRow:
    event: str
    error: str | None
    wallet_id: str | None
    key_id: str | None
    metadata_json: str | None


async def _events_for_request(request_id: str) -> list[_AuditRow]:
    factory = get_session_factory()
    async with factory() as session:
        result = await session.execute(
            select(ControlPlaneAuditEventModel).where(
                ControlPlaneAuditEventModel.request_id == request_id
            )
        )
        return [
            _AuditRow(
                event=row.event,
                error=row.error,
                wallet_id=row.wallet_id,
                key_id=row.key_id,
                metadata_json=row.metadata_json,
            )
            for row in result.scalars().all()
        ]


async def _record_billing_wallet_denial(
    *,
    auth: AuthContext,
    requested_wallet_id: str,
    request_id: str,
) -> None:
    """Same arguments the billing router passes for a denied charge."""
    await record_governed_action(
        event="billing.charge",
        auth=auth,
        wallet_id=requested_wallet_id,
        target="billing",
        endpoint="/v1/billing/charge",
        request_id=request_id,
        allowed=False,
        reason="wallet_access_denied",
        ok=False,
        error="wallet_access_denied",
    )


def _assert_chain_advanced(before: int | None, after: int | None) -> None:
    if before is None:
        assert after == 1
    else:
        assert after == before + 1


async def _receipt_count(tool_name: str) -> int:
    factory = get_session_factory()
    async with factory() as session:
        count = await session.scalar(
            select(func.count())
            .select_from(ReceiptModel)
            .where(ReceiptModel.tool == tool_name)
        )
    return int(count or 0)


@pytest.mark.anyio
async def test_caller_cannot_append_wallet_access_denied_to_other_chain(
    client, clean_database
):
    caller = await provision_agent_wallet(client)
    victim = await provision_agent_wallet(client)
    caller_wallet_id = caller["agent_wallet_id"]
    victim_wallet_id = victim["agent_wallet_id"]
    tool_name = f"chain-deny-{uuid.uuid4().hex}"
    request_id = f"deny-{uuid.uuid4().hex}"
    _register_echo(tool_name)
    caller_before = await _chain_seq(caller_wallet_id)
    victim_before = await _chain_seq(victim_wallet_id)
    try:
        response = await client.post(
            "/mcp/messages",
            json=_jsonrpc_body(
                tool_name=tool_name,
                wallet_id=victim_wallet_id,
                request_id=request_id,
            ),
            headers=caller["agent_headers"],
        )
    finally:
        get_service_registry().unregister_local(tool_name)

    assert response.status_code == 200
    error = response.json()["error"]
    assert error["message"] == "wallet_access_denied"
    assert "receipt" not in error
    data = error.get("data")
    assert not isinstance(data, dict) or "receipt" not in data

    assert await _chain_seq(victim_wallet_id) == victim_before
    _assert_chain_advanced(caller_before, await _chain_seq(caller_wallet_id))

    events = await _events_for_request(request_id)
    assert len(events) == 1
    event = events[0]
    assert event.event == "mcp.invoke"
    assert event.error == "wallet_access_denied"
    assert event.wallet_id == caller_wallet_id
    assert event.wallet_id != victim_wallet_id
    metadata = event.metadata_json or ""
    assert victim_wallet_id in metadata
    assert '"requested_wallet_id"' in metadata
    assert await _receipt_count(tool_name) == 0
    preperm = [row for row in events if row.event == "mcp.preperm_reject"]
    assert preperm == []


@pytest.mark.anyio
async def test_governed_billing_denial_chains_to_caller_not_requested_wallet(
    client, clean_database
):
    """A billing denial must extend caller A's chain, not wallet B's."""
    caller = await provision_agent_wallet(client)
    victim = await provision_agent_wallet(client)
    caller_wallet_id = caller["agent_wallet_id"]
    victim_wallet_id = victim["agent_wallet_id"]
    request_id = f"bill-deny-{uuid.uuid4().hex}"
    caller_before = await _chain_seq(caller_wallet_id)
    victim_before = await _chain_seq(victim_wallet_id)

    await _record_billing_wallet_denial(
        auth=AuthContext(
            source="db",
            raw_key="runtime-key",
            key_id=caller["key_id"],
            wallet_id=caller_wallet_id,
        ),
        requested_wallet_id=victim_wallet_id,
        request_id=request_id,
    )

    assert await _chain_seq(victim_wallet_id) == victim_before
    _assert_chain_advanced(caller_before, await _chain_seq(caller_wallet_id))

    events = await _events_for_request(request_id)
    assert len(events) == 1
    event = events[0]
    assert event.event == "billing.charge"
    assert event.error == "wallet_access_denied"
    assert event.wallet_id == caller_wallet_id
    metadata = json.loads(event.metadata_json or "{}")
    assert metadata["requested_wallet_id"] == victim_wallet_id


@pytest.mark.anyio
async def test_governed_billing_denial_without_caller_wallet_uses_gateway_stream(
    client, clean_database
):
    """A caller with no wallet appends the denial to the empty-key chain."""
    victim = await provision_agent_wallet(client)
    victim_wallet_id = victim["agent_wallet_id"]
    request_id = f"bill-gateway-{uuid.uuid4().hex}"
    victim_before = await _chain_seq(victim_wallet_id)
    gateway_before = await _chain_seq("")

    await _record_billing_wallet_denial(
        auth=AuthContext(source="db", raw_key="runtime-key", wallet_id=None),
        requested_wallet_id=victim_wallet_id,
        request_id=request_id,
    )

    assert await _chain_seq(victim_wallet_id) == victim_before
    _assert_chain_advanced(gateway_before, await _chain_seq(""))

    events = await _events_for_request(request_id)
    assert len(events) == 1
    event = events[0]
    assert event.event == "billing.charge"
    assert event.error == "wallet_access_denied"
    assert event.wallet_id == ""
    metadata = json.loads(event.metadata_json or "{}")
    assert metadata["requested_wallet_id"] == victim_wallet_id


@pytest.mark.anyio
async def test_permit_required_stores_idempotency_digest_not_raw_key(
    client, clean_database, strict_trust_mode
):
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    api_key = provisioned["agent_headers"]["X-API-Key"]
    # A non-hex token cannot be a substring of the hex digest.
    idempotency_key = f"IdemProbe.{uuid.uuid4().hex}"
    tool_name = f"permit-digest-{uuid.uuid4().hex}"
    request_id = f"permit-{uuid.uuid4().hex}"
    _register_echo(tool_name)
    try:
        response = await client.post(
            "/mcp/messages",
            json=_jsonrpc_body(
                tool_name=tool_name,
                wallet_id=wallet_id,
                request_id=request_id,
                idempotency_key=idempotency_key,
            ),
            headers=provisioned["agent_headers"],
        )
    finally:
        get_service_registry().unregister_local(tool_name)

    assert response.status_code == 200
    error = response.json()["error"]
    assert error["message"] == "permit_required"
    assert "receipt" not in error

    events = await _events_for_request(request_id)
    assert len(events) == 1
    event = events[0]
    assert event.event == "mcp.invoke"
    assert event.error == "permit_required"
    assert event.wallet_id == wallet_id
    assert await _receipt_count(tool_name) == 0

    blob = " ".join(
        str(value)
        for value in (
            event.metadata_json,
            event.error,
            event.event,
            event.wallet_id,
            event.key_id,
        )
    )
    _assert_absent(blob, idempotency_key)
    _assert_absent(blob, api_key)
    pepper = pepper_for_keyed_digest()
    if pepper is not None:
        _assert_absent(blob, pepper.decode("utf-8"))

    metadata = json.loads(event.metadata_json or "{}")
    assert "idempotency_key" not in metadata
    stored = metadata.get("idempotency_key_hmac")
    if not (
        isinstance(stored, str)
        and len(stored) == 64
        and all(character in string.hexdigits for character in stored)
    ):
        raise AssertionError("idempotency digest is not 64 hex chars")
    if stored != idempotency_key_audit_digest(idempotency_key):
        raise AssertionError("permit_required idempotency digest mismatch")
    bare = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()
    if stored == bare:
        raise AssertionError("idempotency digest is a bare SHA-256 of the key")
