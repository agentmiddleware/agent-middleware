"""Budget release sweep must reach releasable reservations past stuck attempts.

The sweep used to take the oldest ``limit`` returned_error rows and only then
skip attempts that still hold an unrefunded debit. A backlog larger than the
batch filled every slot, so a newer reservation that could be released waited
until those stuck attempts moved.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.time import utc_now
from app.db.database import get_session_factory
from app.db.models import McpDispatchAttemptModel
from app.main import app
from app.services.agent_money import get_agent_money
from app.services.audit_log import record_audit_event
from app.services.idempotency import get_idempotency_service
from app.services.mcp_dispatch_attempts import get_mcp_dispatch_attempt_service
from app.services.mcp_dispatch_reconciliation import (
    get_mcp_dispatch_reconciliation_service,
)
from app.services.ownership import CallerIdentity
from app.services.permits import get_permit_service
from app.services.receipts import get_receipt_service
from tests.test_mcp_dispatch_reconciliation import (
    CREDITS,
    SeededAttempt,
    _attempt,
    _seed_attempt,
)

# Smaller than the default of 100. The bug is the order of filter and limit,
# so any batch size reproduces it. Two stuck rows are more than this batch.
BATCH_LIMIT = 1

UPSTREAM_RESULT = {
    "content": [{"type": "text", "text": "partner rejected"}],
    "isError": True,
}


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as value:
        yield value


async def _set_updated_at(attempt_id: str, *, age: timedelta) -> None:
    factory = get_session_factory()
    async with factory() as session:
        async with session.begin():
            attempt = await session.get(McpDispatchAttemptModel, attempt_id)
            assert attempt is not None
            attempt.updated_at = utc_now() - age
            session.add(attempt)


async def _refund_without_releasing_budget(seed: SeededAttempt) -> None:
    assert seed.ledger_entry_id is not None
    await get_agent_money().refund_charge(
        wallet_id=seed.wallet_id,
        charge_entry_id=seed.ledger_entry_id,
        caller=CallerIdentity.admin(),
    )
    await get_mcp_dispatch_attempt_service().mark_debit_refunded(
        attempt_id=seed.attempt_id,
        ledger_entry_id=seed.ledger_entry_id,
    )


async def _close_replay_without_budget_release(
    seed: SeededAttempt,
    *,
    outcome: str,
    credits_charged: Decimal,
) -> None:
    """Receipt and replay completion so only the budget sweep can release.

    The earlier reconciliation queries own attempts that still lack a receipt
    or a replay body. Closing both leaves the reservation for the budget sweep.
    """
    attempt = await _attempt(seed.attempt_id)
    audit = await record_audit_event(
        event="mcp.invoke",
        wallet_id=seed.wallet_id,
        tool=seed.tool_name,
        endpoint=seed.idempotency_endpoint,
        auth_source="governed_dispatch",
        key_id=seed.key_id,
        request_id=attempt.attempt_id,
        ok=False,
        error="upstream_returned_error",
        metadata={
            "permit_id": seed.permit_id,
            "dispatch_attempt_id": attempt.attempt_id,
        },
    )
    receipt = await get_receipt_service().create_receipt(
        idempotency_record_id=attempt.idempotency_record_id,
        dispatch_attempt_id=attempt.attempt_id,
        response_hash_override=attempt.response_hash,
        permit_id=attempt.permit_id,
        wallet_id=attempt.wallet_id,
        key_id=attempt.key_id,
        tool=attempt.public_tool_id,
        request_payload=None,
        request_hash=attempt.request_hash,
        response_payload=UPSTREAM_RESULT,
        ledger_entry_id=attempt.ledger_entry_id,
        credits_authorized=attempt.credits_authorized,
        credits_charged=credits_charged,
        outcome=outcome,
        audit_event_id=audit.event_id,
        reason_code="upstream_returned_error",
    )
    await get_idempotency_service().complete(
        wallet_id=seed.wallet_id,
        endpoint=seed.idempotency_endpoint,
        idempotency_key=seed.idempotency_key,
        response_reference=receipt.receipt_id,
        response_json={"receipt_id": receipt.receipt_id},
        status_code=502,
    )


async def _seed_returned_error(client: AsyncClient, suffix: str) -> SeededAttempt:
    return await _seed_attempt(
        client,
        suffix=suffix,
        state="returned_error",
        result_payload=UPSTREAM_RESULT,
        error_code="upstream_returned_error",
    )


async def _spent(permit_id: str) -> Decimal:
    permit = await get_permit_service().get_permit(permit_id)
    assert permit is not None
    return permit.spent_credits


@pytest.mark.anyio
async def test_budget_release_sweep_reaches_past_stuck_attempts(
    client: AsyncClient,
    clean_database,
) -> None:
    """Stuck unrefunded debits older than the batch must not hide a release.

    Each sweep still returns at most ``BATCH_LIMIT`` attempts. A second
    releasable reservation waits for the next sweep. The stuck debits stay
    held, because giving them back would cut ``spent_credits`` below the
    ledger.
    """
    stuck_oldest = await _seed_returned_error(client, "stuck-oldest")
    stuck_older = await _seed_returned_error(client, "stuck-older")
    releasable_older = await _seed_returned_error(client, "releasable-older")
    releasable_newer = await _seed_returned_error(client, "releasable-newer")

    for stuck in (stuck_oldest, stuck_older):
        await _close_replay_without_budget_release(
            stuck,
            outcome="failed_unrefunded",
            credits_charged=CREDITS,
        )
    for releasable in (releasable_older, releasable_newer):
        await _refund_without_releasing_budget(releasable)
        await _close_replay_without_budget_release(
            releasable,
            outcome="failed_refunded",
            credits_charged=Decimal("0"),
        )

    await _set_updated_at(stuck_oldest.attempt_id, age=timedelta(hours=4))
    await _set_updated_at(stuck_older.attempt_id, age=timedelta(hours=3))
    await _set_updated_at(releasable_older.attempt_id, age=timedelta(hours=2))
    await _set_updated_at(releasable_newer.attempt_id, age=timedelta(hours=1))

    candidates = (
        await get_mcp_dispatch_attempt_service().list_unreleased_budget_attempts(
            idle_seconds=300,
            limit=BATCH_LIMIT,
        )
    )
    assert [row.attempt_id for row in candidates] == [releasable_older.attempt_id]
    assert len(candidates) <= BATCH_LIMIT

    first = await get_mcp_dispatch_reconciliation_service().reconcile(
        idle_seconds=300,
        limit=BATCH_LIMIT,
    )
    assert first.budget_released == 1
    assert first.failed_attempt_ids == ()
    assert (await _attempt(releasable_older.attempt_id)).budget_released_at is not None
    assert await _spent(releasable_older.permit_id) == Decimal("0")
    # The batch was full after one release. The newer reservation is untouched.
    assert (await _attempt(releasable_newer.attempt_id)).budget_released_at is None
    assert await _spent(releasable_newer.permit_id) == CREDITS
    for stuck in (stuck_oldest, stuck_older):
        attempt = await _attempt(stuck.attempt_id)
        assert attempt.budget_released_at is None
        assert attempt.debit_refunded_at is None
        assert await _spent(stuck.permit_id) == CREDITS

    second = await get_mcp_dispatch_reconciliation_service().reconcile(
        idle_seconds=300,
        limit=BATCH_LIMIT,
    )
    assert second.budget_released == 1
    assert second.failed_attempt_ids == ()
    assert (await _attempt(releasable_newer.attempt_id)).budget_released_at is not None
    assert await _spent(releasable_newer.permit_id) == Decimal("0")
    for stuck in (stuck_oldest, stuck_older):
        assert (await _attempt(stuck.attempt_id)).budget_released_at is None
        assert await _spent(stuck.permit_id) == CREDITS
