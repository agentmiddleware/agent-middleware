"""Early MCP refusals remain visible in the correct wallet's sealed stream."""

import hashlib
import json
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.db.database import get_session_factory
from app.db.models import ControlPlaneAuditEventModel
from app.db.transparency_models import TransparencyLeaf
from app.services import preperm_reject_audit
from app.services.api_key_service import get_api_key_service
from app.services.signing_keys import sha256_hex
from tests.test_tool_diagnostics import pilot as pilot
from tests.test_trust_helpers import provision_agent_wallet

pytestmark = pytest.mark.anyio


async def _denials():
    async with get_session_factory()() as session:
        return (
            await session.execute(
                select(TransparencyLeaf, ControlPlaneAuditEventModel)
                .join(
                    ControlPlaneAuditEventModel,
                    TransparencyLeaf.record_id == ControlPlaneAuditEventModel.event_id,
                )
                .where(TransparencyLeaf.kind == "denial")
            )
        ).all()


async def test_sdk_protocol_refusal_with_http_success(pilot, monkeypatch):
    client, agent, executor, _ = pilot
    monkeypatch.setattr(get_settings(), "TRANSPARENCY_ENABLED", True)
    headers = {
        **agent["agent_headers"],
        "Accept": "application/json, text/event-stream",
    }
    rpc = {"jsonrpc": "2.0", "id": uuid4().hex}
    ping = await client.post("/mcp", headers=headers, json={**rpc, "method": "ping"})
    assert ping.status_code == 200 and "result" in ping.json()
    assert not await _denials()

    refusal = await client.post(
        "/mcp", headers=headers, json={**rpc, "method": "resources/list"}
    )
    assert refusal.status_code == 200
    assert refusal.json()["error"]["code"] == -32601
    [(leaf, event)] = await _denials()
    assert event.event == "mcp.refusal" and event.endpoint == "/mcp"
    assert event.wallet_id == leaf.wallet_key == agent["agent_wallet_id"]
    assert event.key_id == agent["key_id"]
    assert event.signature and leaf.digest == event.chain_hash
    assert rpc["id"] not in event.metadata_json
    assert not executor.calls


@pytest.mark.parametrize(
    ("path", "preperm"),
    [
        ("/mcp/messages", "enabled"),
        ("/mcp/messages", "disabled"),
        ("/mcp/messages", "write_failed"),
        ("/mcp", "enabled"),
        ("/mcp/tools/{}/invoke", "enabled"),
    ],
)
async def test_denials_preceding_governance(
    clean_database, pilot, path, preperm, monkeypatch
):
    client, agent, executor, body = pilot
    params = body["params"]
    headers = {
        **agent["agent_headers"],
        "Accept": "application/json, text/event-stream",
    }
    payload = params if "{}" in path else body
    url = path.format(params["name"])
    # Reject mismatched key sources before entering the governed pipeline.
    headers["Idempotency-Key"] = uuid4().hex
    monkeypatch.setattr(get_settings(), "TRANSPARENCY_ENABLED", True)
    monkeypatch.setattr(get_settings(), "AUDIT_PREPERM_REJECTS", preperm != "disabled")
    if preperm == "write_failed":

        async def fail_write(**kwargs):
            raise RuntimeError("injected pre-permit write failure")

        monkeypatch.setattr(preperm_reject_audit, "record_audit_event", fail_write)
    refusal = await client.post(url, headers=headers, json=payload)
    assert refusal.status_code == 400 or "error" in refusal.json()
    [(leaf, event)] = await _denials()
    assert leaf.wallet_key == agent["agent_wallet_id"]
    assert leaf.digest == event.chain_hash and event.signature
    if path == "/mcp/messages" and preperm == "enabled":
        assert event.event == "mcp.preperm_reject"
        assert event.error == "idempotency_key_conflict"
        assert leaf.action_hash == hashlib.sha256(refusal.request.content).hexdigest()
    else:
        assert event.event == "mcp.refusal"
        assert leaf.action_hash is None
    assert headers["Idempotency-Key"] not in event.metadata_json
    assert agent["agent_headers"]["X-API-Key"] not in event.metadata_json
    assert not executor.calls


@pytest.mark.parametrize("preperm", [True, False])
@pytest.mark.parametrize("path", ["/mcp/messages", "/mcp", "/mcp/tools/{}/invoke"])
async def test_allowlist_denial_retains_governed_request_hash(
    pilot, monkeypatch, preperm, path
):
    client, agent, executor, body = pilot
    monkeypatch.setattr(get_settings(), "TRANSPARENCY_ENABLED", True)
    monkeypatch.setattr(get_settings(), "AUDIT_PREPERM_REJECTS", preperm)
    key = await get_api_key_service().create_key(
        wallet_id=agent["agent_wallet_id"], allowed_tools=["other.tool.only"]
    )
    params = body["params"]
    refusal = await client.post(
        path.format(params["name"]),
        headers={
            "X-API-Key": key["api_key"],
            "Accept": "application/json, text/event-stream",
        },
        json=params if "{}" in path else body,
    )
    if "{}" in path:
        assert refusal.status_code == 403
        assert "key_tool_not_allowed" in refusal.text
    else:
        assert refusal.json()["error"]["message"] == "key_tool_not_allowed"
    [(leaf, event)] = await _denials()
    use_preperm = preperm and path == "/mcp/messages"
    assert event.event == ("mcp.preperm_reject" if use_preperm else "mcp.refusal")
    assert event.error == (
        "key_tool_not_allowed" if use_preperm else "tool_call_refused"
    )
    assert leaf.digest == event.chain_hash and event.signature
    assert leaf.wallet_key == event.wallet_id == agent["agent_wallet_id"]
    expected = sha256_hex(
        {
            "tool_name": params["name"],
            "arguments": params["arguments"],
            "wallet_id": params["mcpContext"]["wallet_id"],
            "permit_id": params["mcpContext"]["permit_id"],
        }
    )
    assert leaf.action_hash == expected
    metadata = json.loads(event.metadata_json)
    assert metadata["request_hash"] == expected
    if use_preperm:
        assert metadata["request_hash_kind"] == "governed_request"
    assert not executor.calls


async def test_failed_authentication_never_attributes_the_body_wallet(
    clean_database, pilot, monkeypatch
):
    client, agent, executor, body = pilot
    monkeypatch.setattr(get_settings(), "TRANSPARENCY_ENABLED", True)
    refusal = await client.post(
        "/mcp/messages", headers={"X-API-Key": uuid4().hex}, json=body
    )
    assert refusal.status_code in (401, 403)
    [(leaf, event)] = await _denials()
    assert leaf.wallet_key == "" and not event.wallet_id
    assert not executor.calls


async def test_foreign_wallet_rejection_commits_only_to_caller(
    clean_database, pilot, monkeypatch
):
    client, agent, executor, body = pilot
    intruder = await provision_agent_wallet(client)
    monkeypatch.setattr(get_settings(), "TRANSPARENCY_ENABLED", True)
    refusal = await client.post(
        "/mcp/messages", headers=intruder["agent_headers"], json=body
    )
    assert "error" in refusal.json()
    [(leaf, event)] = await _denials()
    assert leaf.wallet_key == intruder["agent_wallet_id"] == event.wallet_id
    assert event.error == "wallet_access_denied"
    params = body["params"]
    assert leaf.action_hash == sha256_hex(
        {
            "tool_name": params["name"],
            "arguments": params["arguments"],
            "wallet_id": agent["agent_wallet_id"],
            "permit_id": params["mcpContext"]["permit_id"],
        }
    )
    assert json.loads(event.metadata_json)["request_hash"] == leaf.action_hash
    assert not executor.calls
