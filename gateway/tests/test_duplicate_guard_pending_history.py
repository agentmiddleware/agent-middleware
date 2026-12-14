"""protect_pending must see an older unresolved send behind a later success."""

from __future__ import annotations

import uuid
from datetime import timedelta
from decimal import Decimal

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.time import utc_now
from app.db.database import get_session_factory
from app.db.models import McpDispatchAttemptModel, PermitModel
from app.main import app
from app.schemas.billing import ServiceCategory
from app.services.agent_money import get_agent_money
from app.services.idempotency import get_idempotency_service
from app.services.mcp_dispatch_attempts import (
    find_blocking_duplicate,
    get_mcp_dispatch_attempt_service,
)
from app.services.ownership import CallerIdentity
from app.services.pricing import DEFAULT_PRICING
from tests.test_trust_helpers import (
    BOOTSTRAP_HEADERS,
    create_tool_permit,
    provision_agent_wallet,
)

# Same charge shape as _prepare_attempt in test_mcp_dispatch_claim.py.
_CLAIM_HARNESS_UNITS = Decimal("1")
_CLAIM_HARNESS_CREDITS = Decimal("1.5")


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as value:
        yield value


def _units_and_credits(balance: Decimal) -> tuple[Decimal, Decimal]:
    """Use the claim-harness charge unless two of them exceed the live balance."""
    units = _CLAIM_HARNESS_UNITS
    credits_charged = _CLAIM_HARNESS_CREDITS
    if balance < credits_charged * 2:
        unit_price = DEFAULT_PRICING[ServiceCategory.AGENT_COMMS][1]
        credits_charged = balance / Decimal(2)
        units = credits_charged / unit_price
        credits_charged = units * unit_price
    assert credits_charged > 0
    assert units > 0
    return units, credits_charged


async def _live_balance(client: AsyncClient, wallet_id: str) -> Decimal:
    wallet_resp = await client.get(
        f"/v1/billing/wallets/{wallet_id}",
        headers=BOOTSTRAP_HEADERS,
    )
    assert wallet_resp.status_code == 200
    body = wallet_resp.json()
    exact = body.get("balance_exact")
    if isinstance(exact, str) and exact:
        balance = Decimal(exact)
    else:
        balance = Decimal(str(body["balance"]))
    assert balance > 0
    return balance


async def _charged_attempt(
    service,
    *,
    wallet_id: str,
    permit_id: str,
    key_id: str,
    tool_id: str,
    upstream_tool_name: str,
    record_id: str,
    request_hash: str,
    units: Decimal,
    credits_charged: Decimal,
):
    attempt = await service.prepare(
        idempotency_record_id=record_id,
        wallet_id=wallet_id,
        permit_id=permit_id,
        key_id=key_id,
        public_tool_id=tool_id,
        upstream_tool_name=upstream_tool_name,
        upstream_origin="https://partner.example",
        request_hash=request_hash,
        credits_authorized=credits_charged,
    )
    debit = await get_agent_money().charge(
        wallet_id=wallet_id,
        service_category=ServiceCategory.AGENT_COMMS,
        units=units,
        request_path="/mcp/messages",
        operation_key=record_id,
        caller=CallerIdentity.admin(),
    )
    return await service.attach_charge(
        attempt_id=attempt.attempt_id,
        ledger_entry_id=debit.entry_id,
        credits_charged=credits_charged,
    )


@pytest.mark.parametrize(
    "unresolved_state",
    ["delivery_uncertain", "response_rejected"],
)
@pytest.mark.anyio
async def test_protect_pending_sees_older_unresolved_send_behind_later_success(
    client: AsyncClient,
    clean_database,
    unresolved_state: str,
) -> None:
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    tool_id = uuid.uuid4().hex
    permit = await create_tool_permit(
        client,
        wallet_id=wallet_id,
        key_id=provisioned["key_id"],
        tool_name=tool_id,
        idem_key=uuid.uuid4().hex,
    )
    request_payload = {"tool": tool_id, "arguments": {"value": uuid.uuid4().hex}}
    idempotency = get_idempotency_service()
    older_begun = await idempotency.begin_with_record(
        wallet_id=wallet_id,
        endpoint="/mcp/messages",
        idempotency_key=uuid.uuid4().hex,
        request_payload=request_payload,
    )
    newer_begun = await idempotency.begin_with_record(
        wallet_id=wallet_id,
        endpoint="/mcp/messages",
        idempotency_key=uuid.uuid4().hex,
        request_payload=request_payload,
    )
    assert older_begun.request_hash == newer_begun.request_hash
    request_hash = older_begun.request_hash

    units, credits_charged = _units_and_credits(await _live_balance(client, wallet_id))
    service = get_mcp_dispatch_attempt_service()
    shared = {
        "wallet_id": wallet_id,
        "permit_id": permit["permit_id"],
        "key_id": provisioned["key_id"],
        "tool_id": tool_id,
        "upstream_tool_name": uuid.uuid4().hex,
        "request_hash": request_hash,
        "units": units,
        "credits_charged": credits_charged,
    }
    unresolved = await _charged_attempt(
        service,
        record_id=older_begun.record_id,
        **shared,
    )
    succeeded = await _charged_attempt(
        service,
        record_id=newer_begun.record_id,
        **shared,
    )
    assert unresolved.attempt_id != succeeded.attempt_id

    await service.claim_dispatch(unresolved.attempt_id)
    await service.complete(
        attempt_id=unresolved.attempt_id,
        state=unresolved_state,
        result_payload=None,
        error_code="unresolved_send",
        max_result_bytes=1024,
    )
    await service.claim_dispatch(succeeded.attempt_id)
    await service.complete(
        attempt_id=succeeded.attempt_id,
        state="succeeded",
        result_payload={"ok": True},
        error_code=None,
        max_result_bytes=1024,
    )

    factory = get_session_factory()
    async with factory() as session:
        async with session.begin():
            unresolved_row = await session.get(
                McpDispatchAttemptModel, unresolved.attempt_id
            )
            succeeded_row = await session.get(
                McpDispatchAttemptModel, succeeded.attempt_id
            )
            assert unresolved_row is not None
            assert succeeded_row is not None
            succeeded_at = utc_now()
            succeeded_row.created_at = succeeded_at
            unresolved_row.created_at = succeeded_at - timedelta(seconds=60)
            session.add(succeeded_row)
            session.add(unresolved_row)

    async with factory() as session:
        permit_row = await session.get(PermitModel, permit["permit_id"])
        assert permit_row is not None
        # State filter runs before limit 1. A later success must not hide
        # an older unresolved send. Enforce mode still returns that success.
        pending = await find_blocking_duplicate(
            session,
            permit_row,
            tool_id,
            request_hash,
            pending_only=True,
        )
        assert pending is not None
        assert pending.attempt_id == unresolved.attempt_id
        enforced = await find_blocking_duplicate(
            session,
            permit_row,
            tool_id,
            request_hash,
            pending_only=False,
        )
        assert enforced is not None
        assert enforced.attempt_id == succeeded.attempt_id
