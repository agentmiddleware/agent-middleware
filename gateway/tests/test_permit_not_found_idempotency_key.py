"""A permit_not_found refusal must not burn the caller's idempotency key.

Regression coverage for the burned-key defect found by the rigorous
exactly-once battery (Dec 7, 2026):

* A governed ``POST /mcp/messages`` call whose ``permit_id`` names no permit
  row was refused ``permit_not_found``, correctly, but the gateway first
  claimed the idempotency record and then *completed* it with the denial.
  The request fingerprint covers ``permit_id``, so the caller's corrected
  retry (same key, the real permit) changed the fingerprint and was refused
  ``idempotency_key_reused`` even though nothing had executed and nothing
  was charged. The only recovery was minting a new key, and the error text
  ("different arguments") pointed at the wrong cause.

Stored-error semantics (the Stripe v1 rule): a refusal that is a validation
error about the request itself (here, a permit row that does not exist)
is not stored as the key's final answer. The gateway now releases the
just-claimed record on this path instead of completing it, so the corrected
retry executes as the first call. Denials bound to an existing permit keep
their signed, replayable denial receipts; this test pins only the
no-permit-row case.
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.core.time import utc_now
from app.db.database import get_session_factory
from app.db.models import IdempotencyRecordModel, PermitModel
from app.main import app
from app.schemas.billing import ServiceCategory
from app.services.idempotency import get_idempotency_service
from app.services.service_registry import get_service_registry
from tests.test_trust_helpers import (
    create_tool_permit,
    provision_agent_wallet,
    resign_permit_model,
)

TOOL_NAME = "f1-key-burn-tool"
TOOL_COST = 2.0


@pytest.fixture
async def client() -> AsyncClient:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as value:
        yield value


class _Counter:
    """Local governed tool with an execution counter (ground truth)."""

    def __init__(self) -> None:
        self.runs = 0
        counter = self

        def echo(message: str = "ok") -> dict[str, Any]:
            counter.runs += 1
            return {"message": message, "run": counter.runs}

        self.func = echo


def _call_body(*, wallet_id: str, permit_id: str, key: str, message: str) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": f"call-{key}",
        "method": "tools/call",
        "params": {
            "name": TOOL_NAME,
            "arguments": {"message": message},
            "mcpContext": {
                "wallet_id": wallet_id,
                "permit_id": permit_id,
                "idempotency_key": key,
            },
        },
    }


async def _post(client: AsyncClient, provisioned: dict, body: dict) -> dict:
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
    if isinstance(error, dict) and isinstance(error.get("data"), dict):
        receipt = error["data"].get("receipt")
        if isinstance(receipt, dict):
            return receipt
    return None


async def _ledger_split(client: AsyncClient, provisioned: dict) -> tuple[int, int]:
    wallet_id = provisioned["agent_wallet_id"]
    resp = await client.get(
        f"/v1/billing/ledger/{wallet_id}", headers=provisioned["agent_headers"]
    )
    assert resp.status_code == 200, resp.text
    entries = [
        entry
        for entry in resp.json()["entries"]
        if entry["service_category"] == "agent_comms"
        and TOOL_NAME in entry.get("description", "")
    ]
    debits = sum(1 for e in entries if e.get("action") == "debit")
    refunds = sum(1 for e in entries if e.get("action") == "refund")
    return debits, refunds


async def _record_count(wallet_id: str, key: str) -> int:
    async with get_session_factory()() as session:
        result = await session.execute(
            select(func.count())
            .select_from(IdempotencyRecordModel)
            .where(
                IdempotencyRecordModel.wallet_id == wallet_id,
                IdempotencyRecordModel.idempotency_key == key,
            )
        )
        return int(result.scalar_one())


async def test_permit_not_found_refusal_does_not_burn_idempotency_key(
    client: AsyncClient, clean_database: None
) -> None:
    counter = _Counter()
    registry = get_service_registry()
    registry.register_local(
        service_id=TOOL_NAME,
        name="F1 key burn tool",
        description="Counted local tool for the permit_not_found key-burn test",
        category=ServiceCategory.AGENT_COMMS,
        func=counter.func,
        credits_per_unit=TOOL_COST,
        unit_name="call",
    )
    try:
        provisioned = await provision_agent_wallet(client)
        permit = await create_tool_permit(
            client,
            wallet_id=provisioned["agent_wallet_id"],
            key_id=provisioned["key_id"],
            tool_name=TOOL_NAME,
            idem_key="f1-key-burn-permit",
        )
        wallet_id = provisioned["agent_wallet_id"]
        key = "f1-key-burn-key"

        # Step 1: a permit_id that names no permit row refuses the call.
        refused = await _post(
            client,
            provisioned,
            _call_body(
                wallet_id=wallet_id,
                permit_id="permit-00000000000000000000000000",
                key=key,
                message="placeholder",
            ),
        )
        assert "permit_not_found" in json.dumps(refused.get("error") or {}), refused
        receipt = _receipt_of(refused)
        assert receipt is None or receipt.get("outcome") != "success", refused
        assert counter.runs == 0
        assert await _ledger_split(client, provisioned) == (0, 0)
        # The refusal must leave no idempotency record under the key.
        assert await _record_count(wallet_id, key) == 0

        # Step 2: the corrected retry (same key, the real permit) must
        # execute as the first call, not refuse idempotency_key_reused.
        good = await _post(
            client,
            provisioned,
            _call_body(
                wallet_id=wallet_id,
                permit_id=permit["permit_id"],
                key=key,
                message="now valid",
            ),
        )
        receipt = _receipt_of(good)
        assert receipt is not None and receipt["outcome"] == "success", good
        assert counter.runs == 1
        assert await _ledger_split(client, provisioned) == (1, 0)
    finally:
        registry.unregister_local(TOOL_NAME)


# ---------------------------------------------------------------------------
# A7: a stored permit_expired denial goes stale when the permit is renewed.
#
# The F1 rule above covers a refusal about a permit row that does not exist.
# A permit_expired refusal is different: the permit exists, the denial is
# signed and stored, and under the default policy a same-key retry replayed
# that denial forever -- even after the permit was renewed -- because the
# stored response is consulted before the permit is re-validated. The
# gateway now rechecks a stored denial whose signed reason is exactly
# permit_expired against the permit presented on the retry: if that permit
# is currently active and unexpired, the denial is archived (signed history
# preserved) and the call is re-evaluated. These tests run under the default
# policy (MCP_RELEASE_EFFECT_FREE_DENIALS off).
# ---------------------------------------------------------------------------


def _register_tool(counter: _Counter) -> None:
    get_service_registry().register_local(
        service_id=TOOL_NAME,
        name="A7 stored-denial tool",
        description="Counted local tool for the stored-denial staleness tests",
        category=ServiceCategory.AGENT_COMMS,
        func=counter.func,
        credits_per_unit=TOOL_COST,
        unit_name="call",
    )


async def _set_permit_expiry(permit_id: str, *, minutes: float) -> None:
    async with get_session_factory()() as session:
        model = await session.get(PermitModel, permit_id)
        assert model is not None
        model.expires_at = utc_now() + timedelta(minutes=minutes)
        await resign_permit_model(model)
        await session.commit()


async def test_permit_expired_denial_does_not_replay_after_permit_renewal(
    client: AsyncClient, clean_database: None
) -> None:
    counter = _Counter()
    registry = get_service_registry()
    _register_tool(counter)
    try:
        provisioned = await provision_agent_wallet(client)
        permit = await create_tool_permit(
            client,
            wallet_id=provisioned["agent_wallet_id"],
            key_id=provisioned["key_id"],
            tool_name=TOOL_NAME,
            idem_key="a7-renewal-permit",
        )
        wallet_id = provisioned["agent_wallet_id"]
        key = "a7-renewal-key"
        body = _call_body(
            wallet_id=wallet_id,
            permit_id=permit["permit_id"],
            key=key,
            message="renew me",
        )

        # The permit lapses, and the call is refused with a signed, stored
        # permit_expired denial.
        await _set_permit_expiry(permit["permit_id"], minutes=-1)
        refused = await _post(client, provisioned, body)
        receipt = _receipt_of(refused)
        assert receipt is not None and receipt["outcome"] == "denied", refused
        assert receipt["reason_code"] == "permit_expired", refused
        assert counter.runs == 0
        assert await _ledger_split(client, provisioned) == (0, 0)
        assert await _record_count(wallet_id, key) == 1

        # Renewal: the same permit is extended and re-signed via the live
        # renew API (issue #666). The same-key retry must be re-evaluated
        # against the renewed permit, not served the stored denial.
        renewed = await client.post(
            f"/v1/permits/{permit['permit_id']}/renew",
            json={
                "expires_at": (utc_now() + timedelta(minutes=30)).isoformat(),
            },
            headers=provisioned["agent_headers"],
        )
        assert renewed.status_code == 200, renewed.text
        assert renewed.json()["permit_id"] == permit["permit_id"]
        good = await _post(client, provisioned, body)
        receipt = _receipt_of(good)
        assert receipt is not None and receipt["outcome"] == "success", good
        assert counter.runs == 1
        assert await _ledger_split(client, provisioned) == (1, 0)
    finally:
        registry.unregister_local(TOOL_NAME)


async def test_permit_expired_denial_still_replays_while_permit_remains_expired(
    client: AsyncClient, clean_database: None
) -> None:
    counter = _Counter()
    registry = get_service_registry()
    _register_tool(counter)
    try:
        provisioned = await provision_agent_wallet(client)
        permit = await create_tool_permit(
            client,
            wallet_id=provisioned["agent_wallet_id"],
            key_id=provisioned["key_id"],
            tool_name=TOOL_NAME,
            idem_key="a7-still-expired-permit",
        )
        wallet_id = provisioned["agent_wallet_id"]
        key = "a7-still-expired-key"
        body = _call_body(
            wallet_id=wallet_id,
            permit_id=permit["permit_id"],
            key=key,
            message="still expired",
        )

        await _set_permit_expiry(permit["permit_id"], minutes=-1)
        refused = await _post(client, provisioned, body)
        receipt = _receipt_of(refused)
        assert receipt is not None and receipt["outcome"] == "denied", refused
        assert receipt["reason_code"] == "permit_expired", refused

        # No renewal happened, so the retry returns the same stored denial:
        # the identical signed receipt, and nothing executes or charges.
        replayed = await _post(client, provisioned, body)
        replay_receipt = _receipt_of(replayed)
        assert replay_receipt is not None, replayed
        assert replay_receipt["receipt_id"] == receipt["receipt_id"], replayed
        assert counter.runs == 0
        assert await _ledger_split(client, provisioned) == (0, 0)
    finally:
        registry.unregister_local(TOOL_NAME)


@pytest.mark.parametrize("replacement", ["foreign_wallet", "revoked"])
async def test_expired_denial_requires_an_active_same_wallet_replacement(
    client: AsyncClient, clean_database: None, replacement: str
) -> None:
    counter = _Counter()
    _register_tool(counter)
    try:
        caller = await provision_agent_wallet(client)
        wallet_id = caller["agent_wallet_id"]
        key = "a7-retained-denial"
        expired = await create_tool_permit(
            client, wallet_id=wallet_id, key_id=caller["key_id"], tool_name=TOOL_NAME
        )
        await _set_permit_expiry(expired["permit_id"], minutes=-1)
        body = _call_body(
            wallet_id=wallet_id, permit_id=expired["permit_id"], key=key, message=key
        )
        receipt = _receipt_of(await _post(client, caller, body))
        assert receipt is not None and receipt["reason_code"] == "permit_expired"
        idem = get_idempotency_service()
        owner = await idem.get_governed_mcp_record(
            wallet_id=wallet_id, idempotency_key=key
        )
        assert owner is not None and owner.response_reference == receipt["receipt_id"]

        issuer = (
            await provision_agent_wallet(client)
            if replacement == "foreign_wallet"
            else caller
        )
        permit = await create_tool_permit(
            client,
            wallet_id=issuer["agent_wallet_id"],
            key_id=issuer["key_id"],
            tool_name=TOOL_NAME,
            idem_key="a7-replacement",
        )
        if replacement == "revoked":
            revoked = await client.post(
                f"/v1/permits/{permit['permit_id']}/revoke",
                headers=issuer["agent_headers"],
            )
            assert revoked.status_code == 200
            assert revoked.json()["status"] == "revoked"

        released = await idem.release_stale_permit_expired_denial(
            record=owner,
            key_id=caller["key_id"],
            presented_permit_id=permit["permit_id"],
        )
        assert released is False
        retained = await idem.get_governed_mcp_record(
            wallet_id=wallet_id, idempotency_key=key
        )
        assert retained is not None and retained.record_id == owner.record_id
        replay = _receipt_of(await _post(client, caller, body))
        assert replay is not None and replay["receipt_id"] == receipt["receipt_id"]
        assert counter.runs == 0
        assert await _ledger_split(client, caller) == (0, 0)
        if replacement == "foreign_wallet":
            assert await _ledger_split(client, issuer) == (0, 0)
    finally:
        get_service_registry().unregister_local(TOOL_NAME)


async def test_non_expiry_denial_still_replays_after_permit_renewal(
    client: AsyncClient, clean_database: None
) -> None:
    counter = _Counter()
    registry = get_service_registry()
    _register_tool(counter)
    try:
        provisioned = await provision_agent_wallet(client)
        # A cap below the tool cost makes the denial about budget, not time.
        permit = await create_tool_permit(
            client,
            wallet_id=provisioned["agent_wallet_id"],
            key_id=provisioned["key_id"],
            tool_name=TOOL_NAME,
            max_credits=1,
            idem_key="a7-budget-permit",
        )
        wallet_id = provisioned["agent_wallet_id"]
        key = "a7-budget-key"
        body = _call_body(
            wallet_id=wallet_id,
            permit_id=permit["permit_id"],
            key=key,
            message="over budget",
        )

        refused = await _post(client, provisioned, body)
        receipt = _receipt_of(refused)
        assert receipt is not None and receipt["outcome"] == "denied", refused
        assert receipt["reason_code"] == "permit_budget_exceeded", refused
        assert counter.runs == 0

        # Renewing the permit (extending its expiry via the live renew API)
        # does not touch the budget fact the denial recorded, so the
        # same-key retry still returns the stored denial unchanged.
        renewed = await client.post(
            f"/v1/permits/{permit['permit_id']}/renew",
            json={
                "expires_at": (utc_now() + timedelta(minutes=120)).isoformat(),
            },
            headers=provisioned["agent_headers"],
        )
        assert renewed.status_code == 200, renewed.text
        replayed = await _post(client, provisioned, body)
        replay_receipt = _receipt_of(replayed)
        assert replay_receipt is not None, replayed
        assert replay_receipt["receipt_id"] == receipt["receipt_id"], replayed
        assert counter.runs == 0
        assert await _ledger_split(client, provisioned) == (0, 0)
    finally:
        registry.unregister_local(TOOL_NAME)
