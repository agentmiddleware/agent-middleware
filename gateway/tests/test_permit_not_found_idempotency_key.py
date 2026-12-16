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
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.db.database import get_session_factory
from app.db.models import IdempotencyRecordModel
from app.main import app
from app.schemas.billing import ServiceCategory
from app.services.service_registry import get_service_registry
from tests.test_trust_helpers import create_tool_permit, provision_agent_wallet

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
