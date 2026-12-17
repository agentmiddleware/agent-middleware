"""Operator settlement for delivery_uncertain receipts (SEL-861)."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.db.database import get_session_factory
from app.db.models import ReceiptModel
from app.main import app
from app.services.mcp_dispatch_attempts import get_mcp_dispatch_attempt_service
from app.services.permits import get_permit_service
from app.services.receipt_resolutions import (
    ReceiptResolutionError,
    get_resolution,
    resolve_and_settle,
)
from app.services.receipts import get_receipt_service
from tests.test_mcp_dispatch_reconciliation import (
    CREDITS,
    _attempt,
    _ledger_counts,
    _seed_attempt,
)
from tests.test_mcp_dispatch_status_lookup import _seed_claimed
from tests.test_trust_helpers import BOOTSTRAP_HEADERS, provision_agent_wallet


@pytest.fixture
async def client():
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as test_client:
        yield test_client


async def _uncertain_with_debit(client: AsyncClient, suffix: str):
    seed = await _seed_claimed(client, suffix)
    from app.services.mcp_dispatch_reconciliation import (
        McpDispatchReconciliationService,
    )

    await McpDispatchReconciliationService(
        max_result_bytes=4096, status_lookups={}
    ).reconcile(idle_seconds=300)
    attempt = await _attempt(seed.attempt_id)
    assert attempt.state == "delivery_uncertain"
    receipt = await get_receipt_service().get_receipt_by_idempotency_record_id(
        attempt.idempotency_record_id
    )
    assert receipt is not None
    assert receipt.outcome == "delivery_uncertain"
    return seed, receipt


@pytest.mark.anyio
async def test_operator_confirmed_success_keeps_debit(client, clean_database):
    seed, receipt = await _uncertain_with_debit(client, "settle-success")
    before = await _ledger_counts(seed.wallet_id)
    assert before == (1, 0)
    permit_before = await get_permit_service().get_permit(seed.permit_id)
    assert permit_before is not None
    spent_before = permit_before.spent_credits

    response = await client.post(
        f"/v1/receipts/{receipt.receipt_id}/resolution",
        json={"outcome": "confirmed_success"},
        headers=BOOTSTRAP_HEADERS,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["outcome"] == "confirmed_success"
    assert body["receipt_id"] == receipt.receipt_id

    assert await _ledger_counts(seed.wallet_id) == (1, 0)
    permit_after = await get_permit_service().get_permit(seed.permit_id)
    assert permit_after is not None
    assert permit_after.spent_credits == spent_before
    attempt = await _attempt(seed.attempt_id)
    assert attempt.state == "delivery_uncertain"
    assert attempt.debit_refunded_at is None
    assert attempt.budget_released_at is None
    after_receipt = await get_receipt_service().get_receipt(receipt.receipt_id)
    assert after_receipt is not None
    assert after_receipt.outcome == "delivery_uncertain"
    assert after_receipt.signature == receipt.signature


@pytest.mark.anyio
async def test_operator_confirmed_not_delivered_refunds_and_releases(
    client, clean_database
):
    seed, receipt = await _uncertain_with_debit(client, "settle-not-delivered")
    permit_before = await get_permit_service().get_permit(seed.permit_id)
    assert permit_before is not None
    spent_before = permit_before.spent_credits

    response = await client.post(
        f"/v1/receipts/{receipt.receipt_id}/resolution",
        json={"outcome": "confirmed_not_delivered"},
        headers=BOOTSTRAP_HEADERS,
    )
    assert response.status_code == 200, response.text
    assert response.json()["outcome"] == "confirmed_not_delivered"

    assert await _ledger_counts(seed.wallet_id) == (1, 1)
    attempt = await _attempt(seed.attempt_id)
    assert attempt.state == "delivery_uncertain"
    assert attempt.debit_refunded_at is not None
    assert attempt.budget_released_at is not None
    permit_after = await get_permit_service().get_permit(seed.permit_id)
    assert permit_after is not None
    assert permit_after.spent_credits == spent_before - CREDITS
    after_receipt = await get_receipt_service().get_receipt(receipt.receipt_id)
    assert after_receipt is not None
    assert after_receipt.outcome == "delivery_uncertain"
    assert after_receipt.signature == receipt.signature


@pytest.mark.anyio
async def test_operator_resolution_replay_is_idempotent(client, clean_database):
    seed, receipt = await _uncertain_with_debit(client, "settle-replay")

    first = await client.post(
        f"/v1/receipts/{receipt.receipt_id}/resolution",
        json={"outcome": "confirmed_not_delivered"},
        headers=BOOTSTRAP_HEADERS,
    )
    assert first.status_code == 200, first.text
    second = await client.post(
        f"/v1/receipts/{receipt.receipt_id}/resolution",
        json={"outcome": "confirmed_not_delivered"},
        headers=BOOTSTRAP_HEADERS,
    )
    assert second.status_code == 200, second.text
    assert first.json()["resolution_id"] == second.json()["resolution_id"]
    assert first.json()["signature"] == second.json()["signature"]
    assert await _ledger_counts(seed.wallet_id) == (1, 1)


@pytest.mark.anyio
async def test_operator_resolution_conflict_is_rejected(client, clean_database):
    _, receipt = await _uncertain_with_debit(client, "settle-conflict")
    first = await client.post(
        f"/v1/receipts/{receipt.receipt_id}/resolution",
        json={"outcome": "confirmed_success"},
        headers=BOOTSTRAP_HEADERS,
    )
    assert first.status_code == 200, first.text
    conflict = await client.post(
        f"/v1/receipts/{receipt.receipt_id}/resolution",
        json={"outcome": "confirmed_not_delivered"},
        headers=BOOTSTRAP_HEADERS,
    )
    assert conflict.status_code == 409
    assert conflict.json()["detail"] == "resolution_outcome_conflict"


@pytest.mark.anyio
async def test_agent_key_cannot_post_resolution(client, clean_database):
    _, receipt = await _uncertain_with_debit(client, "settle-agent-denied")
    provisioned = await provision_agent_wallet(client)
    response = await client.post(
        f"/v1/receipts/{receipt.receipt_id}/resolution",
        json={"outcome": "confirmed_success"},
        headers=provisioned["agent_headers"],
    )
    assert response.status_code in {401, 403}


@pytest.mark.anyio
async def test_release_budget_refuses_uncertain_without_not_delivered_resolution(
    client, clean_database
):
    seed, receipt = await _uncertain_with_debit(client, "settle-release-gate")
    from app.services.ownership import CallerIdentity
    from app.services.permits import PermitError

    with pytest.raises(PermitError, match="dispatch_budget_release_state_invalid"):
        await get_permit_service().release_dispatch_budget_once(
            seed.attempt_id,
            compensating=True,
            caller=CallerIdentity.admin(),
        )
    await resolve_and_settle(receipt.receipt_id, "confirmed_success")
    with pytest.raises(PermitError, match="dispatch_budget_release_state_invalid"):
        await get_permit_service().release_dispatch_budget_once(
            seed.attempt_id,
            compensating=True,
            caller=CallerIdentity.admin(),
        )


@pytest.mark.anyio
async def test_resolve_and_settle_rejects_non_uncertain(client, clean_database):
    seed = await _seed_attempt(
        client,
        suffix="settle-success-terminal",
        state="succeeded",
        result_payload={"content": [{"type": "text", "text": "ok"}], "isError": False},
    )
    from app.services.mcp_dispatch_reconciliation import (
        get_mcp_dispatch_reconciliation_service,
    )

    await get_mcp_dispatch_reconciliation_service().reconcile(idle_seconds=300)
    attempt = await get_mcp_dispatch_attempt_service().get_context(seed.attempt_id)
    assert attempt is not None
    receipt = await get_receipt_service().get_receipt_by_idempotency_record_id(
        attempt.attempt.idempotency_record_id
    )
    assert receipt is not None and receipt.outcome == "success"
    with pytest.raises(ReceiptResolutionError, match="not_delivery_uncertain"):
        await resolve_and_settle(receipt.receipt_id, "confirmed_success")
    assert await get_resolution(receipt.receipt_id) is None


@pytest.mark.anyio
async def test_charged_without_dispatch_attempt_refuses_before_append(
    client, clean_database
):
    """Charged non-MCP uncertain receipts must not get a durable not-delivered row."""
    _, receipt = await _uncertain_with_debit(client, "settle-awi-unsupported")
    assert receipt.ledger_entry_id is not None
    factory = get_session_factory()
    async with factory() as session:
        async with session.begin():
            row = await session.get(ReceiptModel, receipt.receipt_id)
            assert row is not None
            row.dispatch_attempt_id = None
            session.add(row)

    with pytest.raises(ReceiptResolutionError, match="settlement_unsupported"):
        await resolve_and_settle(receipt.receipt_id, "confirmed_not_delivered")
    assert await get_resolution(receipt.receipt_id) is None
    refreshed = await get_receipt_service().get_receipt(receipt.receipt_id)
    assert refreshed is not None
    assert await _ledger_counts(refreshed.wallet_id) == (1, 0)


async def _charged_uncertain_without_dispatch(client, suffix: str):
    """Signed delivery_uncertain receipt with a ledger debit and no MCP attempt."""
    from decimal import Decimal

    from app.services.agent_money import InsufficientFundsResponse, get_agent_money
    from app.services.ownership import CallerIdentity
    from app.services.pricing import ServiceCategory
    from app.services.receipts import get_receipt_service as _get_receipts
    from tests.test_trust_helpers import create_tool_permit

    provisioned = await provision_agent_wallet(client)
    tool_name = f"settle-awi-{suffix}"
    permit = await create_tool_permit(
        client,
        wallet_id=provisioned["agent_wallet_id"],
        key_id=provisioned["key_id"],
        tool_name=tool_name,
        idem_key=f"{suffix}-permit",
    )
    charge = await get_agent_money().charge(
        provisioned["agent_wallet_id"],
        ServiceCategory.AGENT_COMMS,
        Decimal("1"),
        caller=CallerIdentity(wallet_id=provisioned["agent_wallet_id"]),
    )
    assert not isinstance(charge, InsufficientFundsResponse), charge
    receipt = await _get_receipts().create_receipt(
        permit_id=permit["permit_id"],
        wallet_id=provisioned["agent_wallet_id"],
        key_id=provisioned["key_id"],
        tool=tool_name,
        request_payload={"attempt": suffix},
        response_payload=None,
        ledger_entry_id=charge.entry_id,
        credits_authorized=Decimal("1"),
        credits_charged=Decimal("1"),
        outcome="delivery_uncertain",
        audit_event_id=None,
        dispatch_attempt_id=None,
    )
    assert receipt.ledger_entry_id is not None
    assert receipt.dispatch_attempt_id is None
    return receipt


@pytest.mark.anyio
async def test_unsupported_settle_honors_existing_resolution_replay_and_conflict(
    client, clean_database
):
    """Preflight must not mask conflict or same-outcome replay on charged AWI rows."""
    from app.services.receipt_resolutions import append_resolution

    receipt = await _charged_uncertain_without_dispatch(client, "existing")
    existing = await append_resolution(receipt.receipt_id, "confirmed_success")
    replay = await resolve_and_settle(receipt.receipt_id, "confirmed_success")
    assert replay.resolution_id == existing.resolution_id
    assert replay.signature == existing.signature

    with pytest.raises(ReceiptResolutionError, match="resolution_outcome_conflict"):
        await resolve_and_settle(receipt.receipt_id, "confirmed_not_delivered")

    nd_receipt = await _charged_uncertain_without_dispatch(client, "nd-replay")
    not_delivered = await append_resolution(
        nd_receipt.receipt_id, "confirmed_not_delivered"
    )
    # Direct append left confirmed_not_delivered without settlement; replay
    # through resolve_and_settle must return the row, not settlement_unsupported.
    replay_nd = await resolve_and_settle(
        not_delivered.receipt_id, "confirmed_not_delivered"
    )
    assert replay_nd.resolution_id == not_delivered.resolution_id
