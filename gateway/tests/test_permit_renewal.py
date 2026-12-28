"""Same-ID permit renewal (``POST /v1/permits/{id}/renew``).

Issue #666: the live API must extend and re-sign an existing permit under the
same ``permit_id`` so request fingerprints stay valid and A7 Case 2 /
customer renewals work without direct database writes for the renewal step.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.time import utc_now
from app.db.database import get_session_factory
from app.db.models import PermitModel, SigningKeyModel
from app.main import app
from app.schemas.billing import ServiceCategory
from app.services.service_registry import get_service_registry
from app.services.signing_keys import get_signing_key_service
from tests.test_trust_helpers import (
    BOOTSTRAP_HEADERS,
    create_tool_permit,
    provision_agent_wallet,
    resign_permit_model,
)

TOOL_NAME = "permit-renewal-tool"
TOOL_COST = 2.0


@pytest.fixture
async def client() -> AsyncClient:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as value:
        yield value


class _Counter:
    def __init__(self) -> None:
        self.runs = 0
        counter = self

        def echo(message: str = "ok") -> dict[str, Any]:
            counter.runs += 1
            return {"message": message, "run": counter.runs}

        self.func = echo


def _register_tool(counter: _Counter) -> None:
    get_service_registry().register_local(
        service_id=TOOL_NAME,
        name="Permit renewal tool",
        description="Counted local tool for permit renewal tests",
        category=ServiceCategory.AGENT_COMMS,
        func=counter.func,
        credits_per_unit=TOOL_COST,
        unit_name="call",
    )


async def _set_permit_expiry(permit_id: str, *, minutes: float) -> None:
    """Test-only: put a permit past (or ahead of) expiry without the renew API."""
    async with get_session_factory()() as session:
        model = await session.get(PermitModel, permit_id)
        assert model is not None
        model.expires_at = utc_now() + timedelta(minutes=minutes)
        await resign_permit_model(model)
        await session.commit()


async def _set_key_status(key_id: str, status: str) -> None:
    async with get_session_factory()() as session:
        row = await session.get(SigningKeyModel, key_id)
        assert row is not None
        row.status = status
        session.add(row)
        await session.commit()


def _future_expires(*, minutes: float = 60) -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()


def _past_expires(*, minutes: float = 5) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()


async def _invoke(
    client: AsyncClient, provisioned: dict, *, permit_id: str, key: str
) -> dict:
    body = {
        "jsonrpc": "2.0",
        "id": f"call-{key}",
        "method": "tools/call",
        "params": {
            "name": TOOL_NAME,
            "arguments": {"message": key},
            "mcpContext": {
                "wallet_id": provisioned["agent_wallet_id"],
                "permit_id": permit_id,
                "idempotency_key": key,
            },
        },
    }
    resp = await client.post(
        "/mcp/messages", json=body, headers=provisioned["agent_headers"]
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _receipt_of(data: dict) -> dict | None:
    result = data.get("result")
    if isinstance(result, dict) and isinstance(result.get("receipt"), dict):
        return result["receipt"]
    error = data.get("error")
    if isinstance(error, dict):
        nested = error.get("data")
        if isinstance(nested, dict) and isinstance(nested.get("receipt"), dict):
            return nested["receipt"]
    return None


@pytest.mark.anyio
async def test_renew_active_permit_preserves_id_and_spent_credits(
    client: AsyncClient, clean_database: None
) -> None:
    counter = _Counter()
    _register_tool(counter)
    try:
        provisioned = await provision_agent_wallet(client)
        permit = await create_tool_permit(
            client,
            wallet_id=provisioned["agent_wallet_id"],
            key_id=provisioned["key_id"],
            tool_name=TOOL_NAME,
            max_credits=10,
            idem_key="renew-active-mint",
        )
        spent = await _invoke(
            client, provisioned, permit_id=permit["permit_id"], key="renew-spend-1"
        )
        receipt = _receipt_of(spent)
        assert receipt is not None and receipt["outcome"] == "success", spent
        assert counter.runs == 1

        before = await client.get(
            f"/v1/permits/{permit['permit_id']}", headers=provisioned["agent_headers"]
        )
        assert before.status_code == 200, before.text
        before_body = before.json()
        assert Decimal(str(before_body["spent_credits"])) == Decimal(str(TOOL_COST))
        original_signature = before_body["signature"]
        original_constraints = {
            "scopes": before_body["scopes"],
            "allowed_tools": before_body["allowed_tools"],
            "max_credits": before_body["max_credits"],
            "nonce": before_body["nonce"],
            "issued_at": before_body["issued_at"],
            "max_calls_per_tool": before_body["max_calls_per_tool"],
            "aggregate_value_cap": before_body["aggregate_value_cap"],
            "forbidden_fields": before_body["forbidden_fields"],
            "recipient_domain": before_body["recipient_domain"],
        }

        renewed = await client.post(
            f"/v1/permits/{permit['permit_id']}/renew",
            json={"expires_at": _future_expires(minutes=120)},
            headers=provisioned["agent_headers"],
        )
        assert renewed.status_code == 200, renewed.text
        body = renewed.json()
        assert body["permit_id"] == permit["permit_id"]
        assert body["status"] == "active"
        assert Decimal(str(body["spent_credits"])) == Decimal(str(TOOL_COST))
        assert body["signature"] != original_signature
        assert {
            "scopes": body["scopes"],
            "allowed_tools": body["allowed_tools"],
            "max_credits": body["max_credits"],
            "nonce": body["nonce"],
            "issued_at": body["issued_at"],
            "max_calls_per_tool": body["max_calls_per_tool"],
            "aggregate_value_cap": body["aggregate_value_cap"],
            "forbidden_fields": body["forbidden_fields"],
            "recipient_domain": body["recipient_domain"],
        } == original_constraints

        verified = await client.post(
            "/v1/permits/verify",
            json={
                "permit_id": body["permit_id"],
                "wallet_id": provisioned["agent_wallet_id"],
                "tool": TOOL_NAME,
                "estimated_credits": TOOL_COST,
            },
            headers=provisioned["agent_headers"],
        )
        assert verified.status_code == 200, verified.text
        assert verified.json()["valid"] is True, verified.text
    finally:
        get_service_registry().unregister_local(TOOL_NAME)


@pytest.mark.anyio
async def test_renew_expired_permit_restores_active_validity(
    client: AsyncClient, clean_database: None
) -> None:
    counter = _Counter()
    _register_tool(counter)
    try:
        provisioned = await provision_agent_wallet(client)
        permit = await create_tool_permit(
            client,
            wallet_id=provisioned["agent_wallet_id"],
            key_id=provisioned["key_id"],
            tool_name=TOOL_NAME,
            idem_key="renew-expired-mint",
        )
        await _set_permit_expiry(permit["permit_id"], minutes=-1)

        refused = await client.post(
            "/v1/permits/verify",
            json={
                "permit_id": permit["permit_id"],
                "wallet_id": provisioned["agent_wallet_id"],
                "tool": TOOL_NAME,
                "estimated_credits": TOOL_COST,
            },
            headers=provisioned["agent_headers"],
        )
        assert refused.status_code == 200, refused.text
        assert refused.json()["valid"] is False
        assert refused.json()["reason"] == "permit_expired"

        renewed = await client.post(
            f"/v1/permits/{permit['permit_id']}/renew",
            json={"expires_at": _future_expires(minutes=45)},
            headers=provisioned["agent_headers"],
        )
        assert renewed.status_code == 200, renewed.text
        assert renewed.json()["permit_id"] == permit["permit_id"]
        assert renewed.json()["status"] == "active"

        verified = await client.post(
            "/v1/permits/verify",
            json={
                "permit_id": permit["permit_id"],
                "wallet_id": provisioned["agent_wallet_id"],
                "tool": TOOL_NAME,
                "estimated_credits": TOOL_COST,
            },
            headers=provisioned["agent_headers"],
        )
        assert verified.status_code == 200, verified.text
        assert verified.json()["valid"] is True, verified.text
    finally:
        get_service_registry().unregister_local(TOOL_NAME)


@pytest.mark.anyio
async def test_a7_renewal_flow_via_http_api_without_db_renewal_write(
    client: AsyncClient, clean_database: None
) -> None:
    """A7 Case 2: expired denial then same-ID HTTP renew, then same-key success."""
    counter = _Counter()
    _register_tool(counter)
    try:
        provisioned = await provision_agent_wallet(client)
        permit = await create_tool_permit(
            client,
            wallet_id=provisioned["agent_wallet_id"],
            key_id=provisioned["key_id"],
            tool_name=TOOL_NAME,
            idem_key="a7-http-renew-permit",
        )
        key = "a7-http-renew-key"

        await _set_permit_expiry(permit["permit_id"], minutes=-1)
        refused = await _invoke(
            client, provisioned, permit_id=permit["permit_id"], key=key
        )
        receipt = _receipt_of(refused)
        assert receipt is not None and receipt["outcome"] == "denied", refused
        assert receipt["reason_code"] == "permit_expired", refused
        assert counter.runs == 0

        renewed = await client.post(
            f"/v1/permits/{permit['permit_id']}/renew",
            json={"expires_at": _future_expires(minutes=30)},
            headers=provisioned["agent_headers"],
        )
        assert renewed.status_code == 200, renewed.text
        assert renewed.json()["permit_id"] == permit["permit_id"]

        good = await _invoke(
            client, provisioned, permit_id=permit["permit_id"], key=key
        )
        success = _receipt_of(good)
        assert success is not None and success["outcome"] == "success", good
        assert counter.runs == 1
    finally:
        get_service_registry().unregister_local(TOOL_NAME)


@pytest.mark.anyio
async def test_renew_rejects_non_issuer_non_ancestor(
    client: AsyncClient, clean_database: None
) -> None:
    owner = await provision_agent_wallet(client)
    stranger = await provision_agent_wallet(client)
    permit = await create_tool_permit(
        client,
        wallet_id=owner["agent_wallet_id"],
        key_id=owner["key_id"],
        tool_name="x",
        idem_key="renew-authz-owner",
    )

    refused = await client.post(
        f"/v1/permits/{permit['permit_id']}/renew",
        json={"expires_at": _future_expires()},
        headers=stranger["agent_headers"],
    )
    assert refused.status_code == 403, refused.text


@pytest.mark.anyio
async def test_renew_rejects_revoked_permit(
    client: AsyncClient, clean_database: None
) -> None:
    provisioned = await provision_agent_wallet(client)
    permit = await create_tool_permit(
        client,
        wallet_id=provisioned["agent_wallet_id"],
        key_id=provisioned["key_id"],
        tool_name="x",
        idem_key="renew-revoked-mint",
    )
    revoked = await client.post(
        f"/v1/permits/{permit['permit_id']}/revoke",
        headers=provisioned["agent_headers"],
    )
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["status"] == "revoked"

    before = await client.get(
        f"/v1/permits/{permit['permit_id']}", headers=provisioned["agent_headers"]
    )
    assert before.status_code == 200
    before_body = before.json()

    refused = await client.post(
        f"/v1/permits/{permit['permit_id']}/renew",
        json={"expires_at": _future_expires()},
        headers=provisioned["agent_headers"],
    )
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == "permit_revoked"

    after = await client.get(
        f"/v1/permits/{permit['permit_id']}", headers=provisioned["agent_headers"]
    )
    assert after.status_code == 200
    after_body = after.json()
    assert after_body["status"] == "revoked"
    assert after_body["signature"] == before_body["signature"]
    assert after_body["expires_at"] == before_body["expires_at"]


@pytest.mark.anyio
async def test_renew_rejects_past_expires_at(
    client: AsyncClient, clean_database: None
) -> None:
    provisioned = await provision_agent_wallet(client)
    permit = await create_tool_permit(
        client,
        wallet_id=provisioned["agent_wallet_id"],
        key_id=provisioned["key_id"],
        tool_name="x",
        idem_key="renew-past-expiry-mint",
    )
    before = (
        await client.get(
            f"/v1/permits/{permit['permit_id']}", headers=provisioned["agent_headers"]
        )
    ).json()

    refused = await client.post(
        f"/v1/permits/{permit['permit_id']}/renew",
        json={"expires_at": _past_expires()},
        headers=provisioned["agent_headers"],
    )
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == "permit_expires_at_not_in_future"

    after = (
        await client.get(
            f"/v1/permits/{permit['permit_id']}", headers=provisioned["agent_headers"]
        )
    ).json()
    assert after["signature"] == before["signature"]
    assert after["expires_at"] == before["expires_at"]


@pytest.mark.anyio
@pytest.mark.parametrize("status", ["retired", "disabled"])
async def test_renew_answers_typed_503_and_leaves_permit_intact(
    client: AsyncClient, status: str, clean_database: None
) -> None:
    provisioned = await provision_agent_wallet(client)
    permit = await create_tool_permit(
        client,
        wallet_id=provisioned["agent_wallet_id"],
        key_id=provisioned["key_id"],
        tool_name="x",
        idem_key=f"renew-signing-{status}",
    )
    before = (
        await client.get(
            f"/v1/permits/{permit['permit_id']}", headers=provisioned["agent_headers"]
        )
    ).json()
    signing_key = await get_signing_key_service().ensure_active_key()
    await _set_key_status(signing_key.key_id, status)

    refused = await client.post(
        f"/v1/permits/{permit['permit_id']}/renew",
        json={"expires_at": _future_expires()},
        headers=provisioned["agent_headers"],
    )
    assert refused.status_code == 503, refused.text
    assert refused.json()["detail"] == {"error": "signing_key_unavailable"}

    after = (
        await client.get(
            f"/v1/permits/{permit['permit_id']}", headers=BOOTSTRAP_HEADERS
        )
    ).json()
    assert after["signature"] == before["signature"]
    assert after["expires_at"] == before["expires_at"]
    assert after["key_id"] == before["key_id"]
    assert after["spent_credits"] == before["spent_credits"]


@pytest.mark.anyio
async def test_renew_answers_typed_503_when_key_lost_after_ready_check(
    client: AsyncClient, clean_database: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    provisioned = await provision_agent_wallet(client)
    permit = await create_tool_permit(
        client,
        wallet_id=provisioned["agent_wallet_id"],
        key_id=provisioned["key_id"],
        tool_name="x",
        idem_key="renew-signing-race",
    )
    before = (
        await client.get(
            f"/v1/permits/{permit['permit_id']}", headers=provisioned["agent_headers"]
        )
    ).json()
    signing_key = await get_signing_key_service().ensure_active_key()
    service = get_signing_key_service()
    real_check = service.assert_ready_to_sign

    async def check_then_retire() -> None:
        await real_check()
        await _set_key_status(signing_key.key_id, "retired")

    monkeypatch.setattr(service, "assert_ready_to_sign", check_then_retire)

    refused = await client.post(
        f"/v1/permits/{permit['permit_id']}/renew",
        json={"expires_at": _future_expires()},
        headers=provisioned["agent_headers"],
    )
    assert refused.status_code == 503, refused.text
    assert refused.json()["detail"] == {"error": "signing_key_unavailable"}

    after = (
        await client.get(
            f"/v1/permits/{permit['permit_id']}", headers=BOOTSTRAP_HEADERS
        )
    ).json()
    assert after["signature"] == before["signature"]
    assert after["expires_at"] == before["expires_at"]


@pytest.mark.anyio
async def test_sponsor_may_renew_descendant_permit(
    client: AsyncClient, clean_database: None
) -> None:
    provisioned = await provision_agent_wallet(client)
    permit = await create_tool_permit(
        client,
        wallet_id=provisioned["agent_wallet_id"],
        key_id=provisioned["key_id"],
        tool_name="x",
        idem_key="renew-sponsor-mint",
    )
    sponsor_key = await client.post(
        "/v1/api-keys",
        json={"wallet_id": provisioned["sponsor_wallet_id"], "key_name": "sponsor"},
        headers=BOOTSTRAP_HEADERS,
    )
    assert sponsor_key.status_code == 201, sponsor_key.text
    sponsor_headers = {"X-API-Key": sponsor_key.json()["api_key"]}

    renewed = await client.post(
        f"/v1/permits/{permit['permit_id']}/renew",
        json={"expires_at": _future_expires(minutes=90)},
        headers=sponsor_headers,
    )
    assert renewed.status_code == 200, renewed.text
    assert renewed.json()["permit_id"] == permit["permit_id"]
    assert renewed.json()["status"] == "active"


@pytest.mark.anyio
async def test_renew_unknown_permit_is_404(
    client: AsyncClient, clean_database: None
) -> None:
    provisioned = await provision_agent_wallet(client)
    refused = await client.post(
        "/v1/permits/permit-does-not-exist/renew",
        json={"expires_at": _future_expires()},
        headers=provisioned["agent_headers"],
    )
    assert refused.status_code == 404, refused.text
    assert refused.json()["detail"] == "permit_not_found"


@pytest.mark.anyio
async def test_renew_rejects_extra_body_fields(
    client: AsyncClient, clean_database: None
) -> None:
    """Renewal must not accept silent widening of immutable terms."""
    provisioned = await provision_agent_wallet(client)
    permit = await create_tool_permit(
        client,
        wallet_id=provisioned["agent_wallet_id"],
        key_id=provisioned["key_id"],
        tool_name="x",
        idem_key="renew-forbid-extra",
    )
    refused = await client.post(
        f"/v1/permits/{permit['permit_id']}/renew",
        json={
            "expires_at": _future_expires(),
            "max_credits": 999,
            "allowed_tools": ["*"],
        },
        headers=provisioned["agent_headers"],
    )
    assert refused.status_code == 422, refused.text
