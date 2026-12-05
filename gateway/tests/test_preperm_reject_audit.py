"""Durable ``mcp.preperm_reject`` audit events for pre-permit refusals.

Covers WS1 item 4 / design-spec tests 15-22 plus helper unit checks.
Uses the default SQLite test DB; no Postgres required.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
from decimal import Decimal
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
)
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.core.auth import AuthContext
from app.core.config import get_settings
from app.db.database import get_session_factory
from app.db.models import (
    ControlPlaneAuditEventModel,
    IdempotencyRecordModel,
    ReceiptModel,
)
from app.main import app
from app.routers import mcp as mcp_router
from app.schemas.billing import ServiceCategory
from app.services.api_key_service import get_api_key_service
from app.services.audit_log import list_audit_events
from app.services.demo_tenant import _memory_counters
from app.services.preperm_reject_audit import (
    auth_reject_reason_code,
    build_preperm_reject_metadata,
    record_preperm_reject,
)
from app.services.service_registry import get_service_registry
from app.services.signing_keys import get_signing_key_service
from fastapi import HTTPException
from tests.test_trust_helpers import create_tool_permit, provision_agent_wallet

# Obviously fake fixture secrets for the secrets-scan assertions (RFC 5737 /
# documentation-style placeholders, not product data).
FAKE_API_KEY = "amw_test_preperm_api_key_DO_NOT_USE"
FAKE_BEARER = "eyJhbGciOiJFZERTQSJ9.e30.preperm-reject-audit-fake-bearer"
FAKE_SIGNATURE = "sig=:dGVzdC1zaWduYXR1cmUtYnl0ZXMtZm9yLXByZXBlcm0="
FAKE_IDEMPOTENCY_KEY = "preperm-raw-idem-key-SHOULD-NOT-APPEAR"
FAKE_ARG_VALUE = "preperm-secret-argument-value"


@pytest.fixture
async def client():
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture
def preperm_flags(monkeypatch: pytest.MonkeyPatch):
    """Default-on preperm rejects; auth-failure auditing off (product default)."""
    settings = get_settings()
    monkeypatch.setattr(settings, "AUDIT_PREPERM_REJECTS", True)
    monkeypatch.setattr(settings, "AUDIT_PREPERM_REJECT_UNAUTHENTICATED", False)
    return settings


@pytest.fixture
def strict_trust_mode(monkeypatch: pytest.MonkeyPatch):
    raw_private_key = Ed25519PrivateKey.generate().private_bytes(
        Encoding.Raw, PrivateFormat.Raw, NoEncryption()
    )
    signing_key = base64.b64encode(raw_private_key).decode()
    monkeypatch.setattr(mcp_router.settings, "TRUST_MODE_ENABLED", True)
    monkeypatch.setattr(mcp_router.settings, "ALLOW_LEGACY_UNPERMITTED_MCP", False)
    monkeypatch.setattr(
        mcp_router.settings, "TRUST_SIGNING_PRIVATE_KEY_B64", signing_key
    )
    get_signing_key_service()._private_key = None


@pytest.fixture
def demo_settings(monkeypatch: pytest.MonkeyPatch):
    settings = get_settings()
    raw_private_key = Ed25519PrivateKey.generate().private_bytes(
        Encoding.Raw, PrivateFormat.Raw, NoEncryption()
    )
    signing_key = base64.b64encode(raw_private_key).decode()
    _memory_counters.clear()
    for name, value in {
        "ENVIRONMENT": "local",
        "REDIS_URL": "",
        "ENABLE_DEMO_TENANT": True,
        "DEMO_ALLOWED_TOOLS": "partner.echo",
        "DEMO_KEY_MAX_USES": None,
        "DEMO_WALLET_CREDITS": Decimal("10"),
        "DEMO_WALLET_DAILY_LIMIT": None,
        "DEMO_MAX_PERMIT_CREDITS": Decimal("3"),
        "DEMO_MAX_PERMIT_TTL_MINUTES": 3,
        "STANDARD_MCP_PERMIT_TTL_SECONDS": 120,
        "DEMO_ISSUE_PER_IP_PER_DAY": 10,
        "DEMO_ISSUE_GLOBAL_PER_HOUR": 100,
        "DEMO_ISSUE_GLOBAL_PER_DAY": 100,
        "DEMO_MAX_LIVE_KEYS": 100,
        "TRUST_SIGNING_PRIVATE_KEY_B64": signing_key,
        "AUDIT_PREPERM_REJECTS": True,
    }.items():
        monkeypatch.setattr(settings, name, value)
    monkeypatch.setattr(mcp_router.settings, "TRUST_MODE_ENABLED", True)
    monkeypatch.setattr(mcp_router.settings, "ALLOW_LEGACY_UNPERMITTED_MCP", False)
    monkeypatch.setattr(
        mcp_router.settings, "TRUST_SIGNING_PRIVATE_KEY_B64", signing_key
    )
    monkeypatch.setattr(mcp_router.settings, "DEMO_ALLOWED_TOOLS", "partner.echo")
    get_signing_key_service()._private_key = None
    try:
        yield settings
    finally:
        _memory_counters.clear()


def _register_tool(name: str) -> None:
    registry = get_service_registry()

    def _echo(message: str = "ok") -> dict[str, str]:
        return {"message": message}

    registry.register_local(
        service_id=name,
        name=name,
        description="preperm reject audit test tool",
        category=ServiceCategory.AGENT_COMMS,
        func=_echo,
        credits_per_unit=1.0,
        unit_name="call",
    )


def _tools_call(
    *,
    tool: str,
    wallet_id: str,
    request_id: str = "1",
    arguments: dict[str, Any] | None = None,
    idempotency_key: Any = None,
    permit_id: str | None = None,
) -> dict[str, Any]:
    mcp_context: dict[str, Any] = {"wallet_id": wallet_id}
    if idempotency_key is not None:
        mcp_context["idempotency_key"] = idempotency_key
    if permit_id is not None:
        mcp_context["permit_id"] = permit_id
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "tools/call",
        "params": {
            "name": tool,
            "arguments": arguments if arguments is not None else {"message": "hello"},
            "mcpContext": mcp_context,
        },
    }


async def _count_events(event: str, *, wallet_id: str | None = None) -> int:
    events = await list_audit_events(event=event, wallet_id=wallet_id, limit=1000)
    return len(events)


async def _load_preperm_rows() -> list[ControlPlaneAuditEventModel]:
    async with get_session_factory()() as session:
        rows = (
            (
                await session.execute(
                    select(ControlPlaneAuditEventModel).where(
                        ControlPlaneAuditEventModel.event == "mcp.preperm_reject"
                    )
                )
            )
            .scalars()
            .all()
        )
        return list(rows)


async def _dump_event_text(row: ControlPlaneAuditEventModel) -> str:
    return json.dumps(
        {
            "event_id": row.event_id,
            "created_at": str(row.created_at),
            "seq": row.seq,
            "event": row.event,
            "wallet_id": row.wallet_id,
            "tool": row.tool,
            "endpoint": row.endpoint,
            "auth_source": row.auth_source,
            "key_id": row.key_id,
            "policy_decision_id": row.policy_decision_id,
            "request_id": row.request_id,
            "ok": row.ok,
            "error": row.error,
            "metadata_json": row.metadata_json,
            "payload_hash": row.payload_hash,
            "previous_hash": row.previous_hash,
            "chain_hash": row.chain_hash,
            "signature": row.signature,
            "signature_key_id": row.signature_key_id,
        },
        default=str,
    )


async def _receipt_count() -> int:
    async with get_session_factory()() as session:
        return int(
            (
                await session.execute(select(func.count()).select_from(ReceiptModel))
            ).scalar_one()
        )


async def _idempotency_count() -> int:
    async with get_session_factory()() as session:
        return int(
            (
                await session.execute(
                    select(func.count()).select_from(IdempotencyRecordModel)
                )
            ).scalar_one()
        )


def _assert_no_secrets(blob: str, *secrets: str) -> None:
    for secret in secrets:
        assert secret not in blob, f"secret leaked into audit dump: {secret!r}"


# --- Helper unit tests -------------------------------------------------------


def test_build_metadata_allowlist_drops_unknown_keys():
    meta = build_preperm_reject_metadata(
        reject_stage="origin",
        transport="jsonrpc",
        extra={"api_key": "secret", "Authorization": "Bearer x", "foo": 1},
    )
    assert set(meta) <= {
        "reject_stage",
        "transport",
        "claimed_wallet_id",
        "key_thumbprint",
        "signature_base_sha256",
        "request_hash",
        "request_hash_kind",
        "gateway_build",
    }
    assert "api_key" not in meta
    assert "Authorization" not in meta
    assert "foo" not in meta
    assert meta["reject_stage"] == "origin"
    assert meta["transport"] == "jsonrpc"


def test_build_metadata_validates_thumbprint_and_signature_base():
    good_thumb = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    assert len(good_thumb) == 43
    good_sig = "a" * 64
    meta = build_preperm_reject_metadata(
        reject_stage="origin",
        transport="jsonrpc",
        key_thumbprint=good_thumb,
        signature_base_sha256=good_sig,
    )
    assert meta["key_thumbprint"] == good_thumb
    assert meta["signature_base_sha256"] == good_sig

    dropped = build_preperm_reject_metadata(
        reject_stage="origin",
        transport="jsonrpc",
        key_thumbprint="too-short",
        signature_base_sha256="NOT-LOWERCASE-HEX" + ("0" * 48),
    )
    assert "key_thumbprint" not in dropped
    assert "signature_base_sha256" not in dropped


def test_build_metadata_raw_body_hash_and_origin_stage_shape():
    body = b'{"jsonrpc":"2.0","method":"tools/call"}'
    meta = build_preperm_reject_metadata(
        reject_stage="origin",
        transport="jsonrpc",
        raw_body=body,
        key_thumbprint="BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB",
        signature_base_sha256="b" * 64,
    )
    assert meta["reject_stage"] == "origin"
    assert meta["request_hash_kind"] == "raw_body"
    assert len(meta["request_hash"]) == 64
    assert meta["key_thumbprint"].startswith("BBB")
    assert meta["signature_base_sha256"] == "b" * 64


def test_auth_reject_reason_code_mapping():
    assert (
        auth_reject_reason_code(
            HTTPException(status_code=401, detail={"error": "missing_credentials"})
        )
        == "auth_missing"
    )
    assert (
        auth_reject_reason_code(
            HTTPException(status_code=401, detail={"error": "invalid_token"})
        )
        == "auth_malformed"
    )
    assert (
        auth_reject_reason_code(
            HTTPException(status_code=403, detail={"error": "invalid_api_key"})
        )
        == "auth_invalid"
    )


@pytest.mark.anyio
async def test_helper_never_creates_receipt_or_idempotency(
    clean_database, preperm_flags
):
    before_receipts = await _receipt_count()
    before_idem = await _idempotency_count()
    await record_preperm_reject(
        reason_code="origin_signature_invalid",
        reject_stage="origin",
        auth=AuthContext(source="db", raw_key="x", wallet_id="w1", key_id="k1"),
        transport="jsonrpc",
        endpoint="/mcp/messages",
        request_id="req-origin",
        key_thumbprint="CCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCC",
        signature_base_sha256="c" * 64,
    )
    assert await _count_events("mcp.preperm_reject") == 1
    assert await _receipt_count() == before_receipts
    assert await _idempotency_count() == before_idem


# --- Spec tests 15-22 --------------------------------------------------------


@pytest.mark.anyio
async def test_15_auth_failure_unauthenticated_flag(
    client, clean_database, preperm_flags, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(preperm_flags, "AUDIT_PREPERM_REJECT_UNAUTHENTICATED", True)
    resp = await client.post(
        "/mcp/messages",
        content=b'{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}',
        headers={"Content-Type": "application/json"},
    )
    assert resp.status_code == 401
    body_on = resp.content
    rows = await _load_preperm_rows()
    assert len(rows) == 1
    assert rows[0].wallet_id is None
    assert rows[0].error in {"auth_missing", "auth_invalid"}
    assert await _receipt_count() == 0

    monkeypatch.setattr(preperm_flags, "AUDIT_PREPERM_REJECT_UNAUTHENTICATED", False)
    # Clear prior event by counting only new ones after a second call with flag off.
    before = len(await _load_preperm_rows())
    resp_off = await client.post(
        "/mcp/messages",
        content=b'{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}',
        headers={"Content-Type": "application/json"},
    )
    assert resp_off.status_code == 401
    assert resp_off.content == body_on
    assert len(await _load_preperm_rows()) == before


@pytest.mark.anyio
async def test_16_shape_and_idempotency_refusals(client, clean_database, preperm_flags):
    provisioned = await provision_agent_wallet(client)
    headers = {
        **provisioned["agent_headers"],
        "Content-Type": "application/json",
        "Idempotency-Key": FAKE_IDEMPOTENCY_KEY,
    }

    bad_json = await client.post(
        "/mcp/messages",
        content=b"{not-json",
        headers=headers,
    )
    assert bad_json.status_code == 400, bad_json.text
    assert bad_json.json()["detail"] == "Invalid JSON"

    blank_key = await client.post(
        "/mcp/messages",
        json=_tools_call(
            tool="preperm.shape.tool",
            wallet_id=provisioned["agent_wallet_id"],
            idempotency_key="   ",
            arguments={"message": FAKE_ARG_VALUE},
        ),
        headers=provisioned["agent_headers"],
    )
    assert blank_key.status_code == 200
    assert blank_key.json()["error"]["code"] == -32602

    rows = await _load_preperm_rows()
    assert len(rows) == 2
    for row in rows:
        meta = json.loads(row.metadata_json or "{}")
        assert meta["reject_stage"] == "request_shape"
        assert meta["request_hash_kind"] == "raw_body"
        assert row.wallet_id == provisioned["agent_wallet_id"]
        _assert_no_secrets(
            await _dump_event_text(row),
            provisioned["agent_headers"]["X-API-Key"],
            FAKE_IDEMPOTENCY_KEY,
            FAKE_ARG_VALUE,
            FAKE_SIGNATURE,
            FAKE_BEARER,
        )
    assert await _idempotency_count() == 0
    assert await _receipt_count() == 0


@pytest.mark.anyio
async def test_17_key_and_demo_tool_not_allowed(
    client, clean_database, preperm_flags, demo_settings, strict_trust_mode
):
    # key_tool_not_allowed via a DB key with a tight allowlist.
    provisioned = await provision_agent_wallet(client)
    tool_name = "preperm.key.denied"
    _register_tool(tool_name)
    try:
        key = await get_api_key_service().create_key(
            wallet_id=provisioned["agent_wallet_id"],
            allowed_tools=["other.tool.only"],
        )
        before_receipts = await _receipt_count()
        resp = await client.post(
            "/mcp/messages",
            json=_tools_call(
                tool=tool_name,
                wallet_id=provisioned["agent_wallet_id"],
                arguments={"message": FAKE_ARG_VALUE},
            ),
            headers={
                "X-API-Key": key["api_key"],
                "Signature": FAKE_SIGNATURE,
            },
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["error"]["message"] == "key_tool_not_allowed", resp.text
        rows = await _load_preperm_rows()
        assert len(rows) == 1
        assert rows[0].error == "key_tool_not_allowed"
        assert rows[0].wallet_id == provisioned["agent_wallet_id"]
        assert rows[0].key_id == key["key_id"]
        meta = json.loads(rows[0].metadata_json or "{}")
        assert meta["reject_stage"] == "tool_allowlist"
        _assert_no_secrets(
            await _dump_event_text(rows[0]),
            key["api_key"],
            FAKE_ARG_VALUE,
            FAKE_SIGNATURE,
        )
        # Helper adds no receipt; existing denial-receipt paths may still run
        # when a permit_id is present, so compare flag-off for the no-permit case.
        assert await _receipt_count() == before_receipts
    finally:
        get_service_registry().unregister_local(tool_name)

    # demo_tool_not_allowed
    demo = await client.post("/v1/demo/keys", json={})
    assert demo.status_code == 201, demo.text
    demo_body = demo.json()
    other = "partner.other"
    _register_tool(other)
    try:
        before = len(await _load_preperm_rows())
        before_receipts = await _receipt_count()
        denied = await client.post(
            "/mcp/messages",
            json=_tools_call(
                tool=other,
                wallet_id=demo_body["wallet_id"],
                arguments={"message": FAKE_ARG_VALUE},
            ),
            headers={"X-API-Key": demo_body["api_key"]},
        )
        assert denied.status_code == 200, denied.text
        assert denied.json()["error"]["message"] == "demo_tool_not_allowed"
        rows = await _load_preperm_rows()
        assert len(rows) == before + 1
        latest = rows[-1]
        assert latest.error == "demo_tool_not_allowed"
        assert latest.wallet_id == demo_body["wallet_id"]
        assert latest.key_id == demo_body["key_id"]
        _assert_no_secrets(
            await _dump_event_text(latest),
            demo_body["api_key"],
            FAKE_ARG_VALUE,
        )
        assert await _receipt_count() == before_receipts
    finally:
        get_service_registry().unregister_local(other)


@pytest.mark.anyio
async def test_18_existing_paths_stay_mcp_invoke_only(
    client, clean_database, preperm_flags, strict_trust_mode
):
    a = await provision_agent_wallet(client)
    b = await provision_agent_wallet(client)
    tool_name = "preperm.existing.paths"
    _register_tool(tool_name)
    try:
        # wallet_access_denied: authenticated as A, claim B's wallet.
        denied = await client.post(
            "/mcp/messages",
            json=_tools_call(tool=tool_name, wallet_id=b["agent_wallet_id"]),
            headers=a["agent_headers"],
        )
        assert denied.status_code == 200, denied.text
        assert denied.json()["error"]["message"] == "wallet_access_denied", denied.text

        # permit_required: own wallet, no permit, trust mode on.
        required = await client.post(
            "/mcp/messages",
            json=_tools_call(
                tool=tool_name,
                wallet_id=a["agent_wallet_id"],
                idempotency_key="preperm-permit-required-1",
            ),
            headers=a["agent_headers"],
        )
        assert required.status_code == 200
        assert required.json()["error"]["message"] == "permit_required"

        assert await _count_events("mcp.preperm_reject") == 0
        invoke_a = await list_audit_events(
            event="mcp.invoke", wallet_id=a["agent_wallet_id"], limit=50
        )
        # wallet_access_denied is attributed to the claimed wallet today.
        invoke_b = await list_audit_events(
            event="mcp.invoke", wallet_id=b["agent_wallet_id"], limit=50
        )
        assert sum(1 for e in invoke_b if e.error == "wallet_access_denied") == 1
        assert sum(1 for e in invoke_a if e.error == "permit_required") == 1
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_19_secrets_absent_across_rejects(
    client, clean_database, preperm_flags, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(preperm_flags, "AUDIT_PREPERM_REJECT_UNAUTHENTICATED", True)
    provisioned = await provision_agent_wallet(client)

    await client.post(
        "/mcp/messages",
        content=b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}',
        headers={
            "Authorization": f"Bearer {FAKE_BEARER}",
            "Signature": FAKE_SIGNATURE,
            "Content-Type": "application/json",
        },
    )
    await client.post(
        "/mcp/messages",
        json=_tools_call(
            tool="x",
            wallet_id=provisioned["agent_wallet_id"],
            idempotency_key=FAKE_IDEMPOTENCY_KEY + "\x00",
            arguments={"secret": FAKE_ARG_VALUE},
        ),
        headers={
            **provisioned["agent_headers"],
            "Signature": FAKE_SIGNATURE,
        },
    )
    for row in await _load_preperm_rows():
        _assert_no_secrets(
            await _dump_event_text(row),
            FAKE_BEARER,
            FAKE_SIGNATURE,
            FAKE_IDEMPOTENCY_KEY,
            FAKE_ARG_VALUE,
            provisioned["agent_headers"]["X-API-Key"],
            FAKE_API_KEY,
        )


@pytest.mark.anyio
async def test_20_audit_chain_verifies_on_authenticated_wallet(
    client, clean_database, preperm_flags
):
    provisioned = await provision_agent_wallet(client)
    other = await provision_agent_wallet(client)
    headers = provisioned["agent_headers"]

    await client.post(
        "/mcp/messages",
        content=b"{bad",
        headers={**headers, "Content-Type": "application/json"},
    )
    await client.post(
        "/mcp/messages",
        json=_tools_call(
            tool="t",
            wallet_id=provisioned["agent_wallet_id"],
            idempotency_key="",
        ),
        headers=headers,
    )
    await client.post(
        "/mcp/messages",
        json={"jsonrpc": "1.0", "id": 2, "method": "tools/list", "params": {}},
        headers=headers,
    )

    rows = await _load_preperm_rows()
    assert len(rows) >= 2
    for row in rows:
        assert row.wallet_id == provisioned["agent_wallet_id"]
        assert row.wallet_id != other["agent_wallet_id"]

    verify = await client.post(
        "/v1/audit/verify-chain",
        json={"wallet_id": provisioned["agent_wallet_id"]},
        headers=headers,
    )
    assert verify.status_code == 200, verify.text
    assert verify.json()["valid"] is True


@pytest.mark.anyio
async def test_21_audit_write_failure_preserves_refusal(
    client, clean_database, preperm_flags, monkeypatch: pytest.MonkeyPatch, caplog
):
    provisioned = await provision_agent_wallet(client)

    async def _boom(**kwargs):
        raise RuntimeError("forced_audit_write_failure")

    monkeypatch.setattr("app.services.preperm_reject_audit.record_audit_event", _boom)
    before_receipts = await _receipt_count()
    before_idem = await _idempotency_count()
    with caplog.at_level(logging.INFO, logger="agent_middleware.audit"):
        resp = await client.post(
            "/mcp/messages",
            content=b"{bad",
            headers={
                **provisioned["agent_headers"],
                "Content-Type": "application/json",
            },
        )
    assert resp.status_code == 400
    assert resp.json()["detail"] == "Invalid JSON"
    assert await _count_events("mcp.preperm_reject") == 0
    assert await _receipt_count() == before_receipts
    assert await _idempotency_count() == before_idem
    assert any(
        "mcp.preperm_reject_write_failed" in r.getMessage() for r in caplog.records
    ), [r.getMessage() for r in caplog.records]


@pytest.mark.anyio
async def test_22_flag_off_identical_to_base(
    client, clean_database, monkeypatch: pytest.MonkeyPatch
):
    settings = get_settings()
    monkeypatch.setattr(settings, "AUDIT_PREPERM_REJECTS", False)
    monkeypatch.setattr(settings, "AUDIT_PREPERM_REJECT_UNAUTHENTICATED", True)
    provisioned = await provision_agent_wallet(client)

    auth = await client.post(
        "/mcp/messages",
        content=b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}',
        headers={"Content-Type": "application/json"},
    )
    shape = await client.post(
        "/mcp/messages",
        content=b"{bad",
        headers={
            **provisioned["agent_headers"],
            "Content-Type": "application/json",
        },
    )
    assert auth.status_code == 401
    assert shape.status_code == 400
    assert shape.json()["detail"] == "Invalid JSON"
    assert await _count_events("mcp.preperm_reject") == 0


def _audit_request_id_digest(request_id: str) -> str:
    """The audit-only stand-in for an id the VARCHAR(100) column cannot store."""
    return "sha256:" + hashlib.sha256(request_id.encode("utf-8")).hexdigest()


@pytest.mark.anyio
async def test_oversized_jsonrpc_id_is_digested_and_response_id_kept(
    client, clean_database, preperm_flags
):
    """A 101-character id must not drop the durable rejection row.

    ``control_plane_audit_events.request_id`` is VARCHAR(100). PostgreSQL
    rejects the insert; the helper swallows that error. The JSON-RPC response
    still echoes the caller's id.
    """
    provisioned = await provision_agent_wallet(client)
    long_id = "a" * 101
    resp = await client.post(
        "/mcp/messages",
        json={
            "jsonrpc": "1.0",
            "id": long_id,
            "method": "tools/list",
            "params": {},
        },
        headers=provisioned["agent_headers"],
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["id"] == long_id
    assert body["error"]["code"] == -32600
    rows = await _load_preperm_rows()
    assert len(rows) == 1
    stored = rows[0].request_id
    assert stored == _audit_request_id_digest(long_id)
    assert stored is not None
    assert len(stored) <= 100
    assert "\x00" not in stored
    assert long_id not in (rows[0].metadata_json or "")


@pytest.mark.anyio
async def test_nul_jsonrpc_id_is_digested_and_response_id_kept(
    client, clean_database, preperm_flags
):
    """An embedded NUL must not drop the durable rejection row.

    PostgreSQL rejects NUL in a string column. The response still echoes it.
    """
    provisioned = await provision_agent_wallet(client)
    nul_id = "pre\x00perm"
    resp = await client.post(
        "/mcp/messages",
        json={
            "jsonrpc": "1.0",
            "id": nul_id,
            "method": "tools/list",
            "params": {},
        },
        headers=provisioned["agent_headers"],
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["id"] == nul_id
    rows = await _load_preperm_rows()
    assert len(rows) == 1
    stored = rows[0].request_id
    assert stored == _audit_request_id_digest(nul_id)
    assert stored is not None
    assert "\x00" not in stored
    assert "\x00" not in (rows[0].metadata_json or "")


@pytest.mark.anyio
async def test_hundred_char_jsonrpc_id_is_stored_unchanged(
    client, clean_database, preperm_flags
):
    provisioned = await provision_agent_wallet(client)
    exact_id = "b" * 100
    resp = await client.post(
        "/mcp/messages",
        json={
            "jsonrpc": "1.0",
            "id": exact_id,
            "method": "tools/list",
            "params": {},
        },
        headers=provisioned["agent_headers"],
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["id"] == exact_id
    rows = await _load_preperm_rows()
    assert len(rows) == 1
    assert rows[0].request_id == exact_id


@pytest.mark.anyio
@pytest.mark.parametrize("key_mode", ("absent", "null"))
async def test_missing_required_idempotency_key_records_one_preperm_reject(
    client, clean_database, preperm_flags, strict_trust_mode, key_mode: str
):
    """Absent and JSON-null keys pass shape validation, then refuse later.

    That refusal must still write exactly one ``mcp.preperm_reject`` with
    ``reject_stage=request_shape``, and the JSON-RPC body stays the same.
    """
    provisioned = await provision_agent_wallet(client)
    tool_name = f"preperm.missing.idem.{key_mode}"
    _register_tool(tool_name)
    try:
        permit = await create_tool_permit(
            client,
            wallet_id=provisioned["agent_wallet_id"],
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            idem_key=f"permit-{key_mode}",
        )
        request_id = f"missing-{key_mode}"
        body = _tools_call(
            tool=tool_name,
            wallet_id=provisioned["agent_wallet_id"],
            request_id=request_id,
            permit_id=permit["permit_id"],
        )
        if key_mode == "null":
            body["params"]["mcpContext"]["idempotency_key"] = None
        before_receipts = await _receipt_count()
        before_idem = await _idempotency_count()
        resp = await client.post(
            "/mcp/messages",
            json=body,
            headers=provisioned["agent_headers"],
        )
        assert resp.status_code == 200, resp.text
        payload = resp.json()
        assert payload["id"] == request_id
        assert payload["error"]["code"] == -32003
        assert payload["error"]["message"] == "idempotency_key_required"
        rows = await _load_preperm_rows()
        assert len(rows) == 1
        assert rows[0].error == "idempotency_key_required"
        assert rows[0].wallet_id == provisioned["agent_wallet_id"]
        assert rows[0].request_id == request_id
        meta = json.loads(rows[0].metadata_json or "{}")
        assert meta["reject_stage"] == "request_shape"
        assert await _receipt_count() == before_receipts
        assert await _idempotency_count() == before_idem
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_demo_auto_permit_missing_key_records_one_preperm_reject(
    client,
    clean_database,
    preperm_flags,
    demo_settings,
    monkeypatch: pytest.MonkeyPatch,
):
    """No retry slot and no client key on the demo auto-permit path.

    That raise used to record neither ``mcp.invoke`` nor ``mcp.preperm_reject``.
    """
    monkeypatch.setattr(demo_settings, "MCP_UNKEYED_RETRY_WINDOW_SECONDS", 0)
    registry = get_service_registry()
    existed = registry.get_local("partner.echo") is not None
    if not existed:
        _register_tool("partner.echo")
    try:
        demo = await client.post("/v1/demo/keys", json={})
        assert demo.status_code == 201, demo.text
        demo_body = demo.json()
        before = len(await _load_preperm_rows())
        before_receipts = await _receipt_count()
        request_id = "demo-missing-key"
        resp = await client.post(
            "/mcp/messages",
            json=_tools_call(
                tool="partner.echo",
                wallet_id=demo_body["wallet_id"],
                request_id=request_id,
            ),
            headers={"X-API-Key": demo_body["api_key"]},
        )
        assert resp.status_code == 200, resp.text
        payload = resp.json()
        assert payload["id"] == request_id
        assert payload["error"]["message"] == "idempotency_key_required"
        rows = await _load_preperm_rows()
        assert len(rows) == before + 1
        latest = rows[-1]
        assert latest.error == "idempotency_key_required"
        assert latest.wallet_id == demo_body["wallet_id"]
        meta = json.loads(latest.metadata_json or "{}")
        assert meta["reject_stage"] == "request_shape"
        invoke_events = await list_audit_events(
            event="mcp.invoke",
            wallet_id=demo_body["wallet_id"],
            limit=50,
        )
        assert all(event.error != "idempotency_key_required" for event in invoke_events)
        assert await _receipt_count() == before_receipts
    finally:
        if not existed:
            registry.unregister_local("partner.echo")
