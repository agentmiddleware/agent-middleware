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


@pytest.mark.anyio
async def test_releasable_budget_counts_once_across_terminal_work(
    client,
    clean_database,
):
    dispatch = get_mcp_dispatch_attempt_service()
    seed = await _seed_returned_error(client, "overlap")
    before = await dispatch.summarize()
    assert before.unfinalized_terminal == 1
    assert before.releasable_budget == 0  # live debit

    await _refund_without_releasing_budget(seed)
    await _set_updated_at(seed.attempt_id, age=timedelta(hours=1))
    overlap = await dispatch.summarize()
    assert overlap.unfinalized_terminal == overlap.releasable_budget == 1
    assert overlap.reconciliation_backlog == 1

    await _close_replay_without_budget_release(
        seed,
        outcome="failed_refunded",
        credits_charged=Decimal("0"),
    )
    held = await dispatch.summarize()
    assert held.unfinalized_terminal == held.terminal_idempotency_incomplete == 0
    assert held.reconciliation_backlog == held.releasable_budget == 1


@pytest.mark.anyio
async def test_receipt_committed_during_summary_cannot_count_a_hold_twice(
    client, clean_database, monkeypatch
):
    """Complete a replay on a second connection after the first receipt read."""
    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlalchemy.sql.util import find_tables

    from app.db.models import ReceiptModel

    dispatch = get_mcp_dispatch_attempt_service()
    seed = await _seed_returned_error(client, "concurrent-receipt")
    await _refund_without_releasing_budget(seed)
    await _set_updated_at(seed.attempt_id, age=timedelta(hours=1))
    completed = False

    def interleave(read):
        async def read_then_complete(session, statement, *args, **kwargs):
            nonlocal completed
            result = await read(session, statement, *args, **kwargs)
            if (
                not completed
                and getattr(statement, "whereclause", None) is not None
                and ReceiptModel.__table__ in find_tables(statement)
            ):
                completed = True
                await _close_replay_without_budget_release(
                    seed,
                    outcome="failed_refunded",
                    credits_charged=Decimal("0"),
                )
            return result

        return read_then_complete

    with monkeypatch.context() as patch:
        for name in ("scalar", "execute"):
            patch.setattr(AsyncSession, name, interleave(getattr(AsyncSession, name)))
        during = await dispatch.summarize()

    assert completed
    assert during.reconciliation_backlog == 1
    assert during.unfinalized_terminal == during.releasable_budget == 1
    assert during.budget_only == 0
    after = await dispatch.summarize()
    assert after.reconciliation_backlog == after.budget_only == 1
    assert after.unfinalized_terminal == 0


@pytest.mark.anyio
@pytest.mark.parametrize("blocked", [1, 2])
async def test_budget_repair_continues_past_failed_releases(
    client,
    clean_database,
    monkeypatch,
    blocked,
):
    from app.services.mcp_dispatch_reconciliation import (
        McpDispatchReconciliationService,
    )
    from tests.test_mcp_dispatch_reconciliation import _ledger_counts

    dispatch = get_mcp_dispatch_attempt_service()
    service = McpDispatchReconciliationService()
    seeds = []
    now = utc_now()
    for i in range(blocked + 1):
        seed = await _seed_returned_error(client, f"stranded-{i}")
        await _refund_without_releasing_budget(seed)
        await _close_replay_without_budget_release(
            seed,
            outcome="failed_refunded",
            credits_charged=Decimal("0"),
        )
        seeds.append(seed)

    # Tie all timestamps to exercise the attempt-ID tiebreaker.
    async with get_session_factory()() as session, session.begin():
        for seed in seeds:
            attempt = await session.get(McpDispatchAttemptModel, seed.attempt_id)
            assert attempt is not None
            attempt.updated_at = now - timedelta(hours=1)

    seeds.sort(key=lambda seed: seed.attempt_id)
    blocked_ids = {s.attempt_id for s in seeds[:-1]}
    permits = get_permit_service()
    original = permits.release_dispatch_budget_once
    calls = []

    async def fail_older(attempt_id, **kwargs):
        calls.append(attempt_id)
        if attempt_id in blocked_ids:
            raise RuntimeError("injected permit contention")
        return await original(attempt_id, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(permits, "release_dispatch_budget_once", fail_older)
        first = await service.reconcile(limit=1)
        assert set(first.failed_attempt_ids) == set(calls) & blocked_ids
        if blocked == 2:
            assert len(calls) == 2
            assert first.budget_released == 0
            second = await service.reconcile(limit=1)
            assert second.budget_released == 1
        else:
            assert first.budget_released == 1
        assert calls == [s.attempt_id for s in seeds]
        assert await _spent(seeds[-1].permit_id) == 0
        metrics = await dispatch.summarize()
        assert metrics.reconciliation_backlog == metrics.releasable_budget == blocked
        for seed in seeds[:-1]:
            assert await _spent(seed.permit_id) == CREDITS

    repaired = await service.reconcile(limit=blocked)
    assert repaired.budget_released == blocked
    assert (await service.reconcile()).budget_released == 0
    assert (await dispatch.summarize()).reconciliation_backlog == 0
    for seed in seeds:
        assert await _spent(seed.permit_id) == 0
        assert await _ledger_counts(seed.wallet_id) == (1, 1)


@pytest.mark.anyio
async def test_failed_debit_recheck_keeps_hold_and_allows_next_release(
    client, clean_database, monkeypatch
):
    from app.services.mcp_dispatch_reconciliation import (
        McpDispatchReconciliationService,
    )

    service = McpDispatchReconciliationService()
    older = await _seed_attempt(
        client,
        suffix="inspection",
        state="returned_error",
        result_payload=UPSTREAM_RESULT,
        error_code="insufficient_funds",
        create_charge=False,
        claim_dispatch=False,
    )
    await _close_replay_without_budget_release(
        older, outcome="insufficient_funds", credits_charged=Decimal("0")
    )
    newer = await _seed_returned_error(client, "after-inspection")
    await _refund_without_releasing_budget(newer)
    await _close_replay_without_budget_release(
        newer, outcome="failed_refunded", credits_charged=Decimal("0")
    )
    await _set_updated_at(older.attempt_id, age=timedelta(hours=2))
    await _set_updated_at(newer.attempt_id, age=timedelta(hours=1))

    async def fail_lookup(attempt):
        assert attempt.attempt_id == older.attempt_id
        raise RuntimeError("injected lookup failure")

    with monkeypatch.context() as patch:
        patch.setattr(service, "_find_operation_debit", fail_lookup)
        result = await service.reconcile(limit=1)
        assert result.failed_attempt_ids == (older.attempt_id,)
        assert result.budget_released == 1
        assert await _spent(older.permit_id) == CREDITS
        assert await _spent(newer.permit_id) == 0
    assert (await service.reconcile(limit=1)).budget_released == 1
    assert await _spent(older.permit_id) == 0
