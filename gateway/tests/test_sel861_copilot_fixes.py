"""Regression tests for Copilot review findings on SEL-861 (PR #564)."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any, cast
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, update as sa_update
from sqlalchemy.exc import OperationalError

from app.core import health
from app.core.config import DuplicateGuardMode, get_settings
from app.core.time import utc_now
from app.db.database import get_session_factory
from app.db.models import (
    ControlPlaneAuditEventModel,
    LedgerEntryModel,
    McpDispatchAttemptModel,
    PermitModel,
    ReceiptModel,
    WalletModel,
)
from app.main import app
from app.routers import mcp as mcp_router
from app.services import mcp_dispatch_attempts
from app.services.audit_chain import is_pending_unsigned_audit_event
from app.services.mcp_dispatch_attempts import (
    DispatchClaimUnavailableError,
    find_blocking_duplicate,
    get_mcp_dispatch_attempt_service,
)
from app.services.mcp_dispatch_reconciliation import (
    McpDispatchReconciliationService,
    UpstreamDispatchStatus,
)
from app.services.permits import get_permit_service
from app.services import receipt_resolutions as receipt_resolutions_mod
from app.services.receipt_resolutions import (
    ReceiptResolutionError,
    append_resolution,
    get_resolution,
    resolve_and_settle,
)
from app.services.signing_keys import SigningKeyError, SigningKeyService
from app.services.upstream_mcp import (
    UpstreamMcpAdapter,
    UpstreamMcpDeliveryUncertainError,
)
from tests.test_mcp_dispatch_reconciliation import (
    CREDITS,
    _attempt,
    _ledger_counts,
    _seed_attempt,
)
from tests.test_mcp_dispatch_status_lookup import (
    ORIGIN,
    UPSTREAM_RESULT,
    _reconciler,
    _seed_claimed,
)
from tests.test_receipt_resolution_settlement import _uncertain_with_debit
from tests.test_trust_helpers import BOOTSTRAP_HEADERS
from tests.test_upstream_mcp import (
    FakeSession,
    _bind_session,
    _configuration,
    _mark_discovered,
)


@pytest.fixture
async def client():
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as test_client:
        yield test_client


@pytest.mark.anyio
async def test_incomplete_not_delivered_settlement_is_recovered(client, clean_database):
    """Finding 1: crash after append_resolution must be recovered by reconcile."""
    seed, receipt = await _uncertain_with_debit(client, "copilot-incomplete")
    await append_resolution(receipt.receipt_id, "confirmed_not_delivered")
    attempt = await _attempt(seed.attempt_id)
    assert attempt.debit_refunded_at is None
    assert attempt.budget_released_at is None
    assert await _ledger_counts(seed.wallet_id) == (1, 0)

    metrics = await get_mcp_dispatch_attempt_service().summarize(idle_seconds=0)
    assert metrics.incomplete_settlement_count >= 1
    assert metrics.reconciliation_backlog >= 1

    factory = get_session_factory()
    async with factory() as session:
        async with session.begin():
            row = await session.get(McpDispatchAttemptModel, seed.attempt_id)
            assert row is not None
            row.updated_at = utc_now() - timedelta(minutes=10)
            session.add(row)

    result = await McpDispatchReconciliationService(
        max_result_bytes=4096, status_lookups={}
    ).reconcile(idle_seconds=0)
    assert result.settlements_recovered >= 1
    assert await _ledger_counts(seed.wallet_id) == (1, 1)
    recovered = await _attempt(seed.attempt_id)
    assert recovered.debit_refunded_at is not None
    assert recovered.budget_released_at is not None

    # Idempotent: a second sweep must not refund twice.
    second = await McpDispatchReconciliationService(
        max_result_bytes=4096, status_lookups={}
    ).reconcile(idle_seconds=0)
    assert second.settlements_recovered == 0
    assert await _ledger_counts(seed.wallet_id) == (1, 1)
    after = await get_mcp_dispatch_attempt_service().summarize(idle_seconds=0)
    assert after.incomplete_settlement_count == 0


@pytest.mark.anyio
async def test_send_fence_blocks_after_confirmed_not_delivered(client, clean_database):
    """Finding 2: claimed worker cannot send after confirmed_not_delivered.

    A worker may pause after claiming while reconciliation parks the attempt
    as delivery_uncertain. Operator settlement must revoke send authority
    before a resumed worker can call_tool.
    """
    seed, receipt = await _uncertain_with_debit(client, "copilot-fence")
    await resolve_and_settle(receipt.receipt_id, "confirmed_not_delivered")
    with pytest.raises(DispatchClaimUnavailableError) as raised:
        await get_mcp_dispatch_attempt_service().assert_dispatch_send_authorized(
            seed.attempt_id
        )
    assert raised.value.args[0] in {
        "dispatch_send_revoked_by_settlement",
        "dispatch_attempt_advanced",
    }


@pytest.mark.anyio
async def test_send_fence_refuses_after_parked_uncertain(client, clean_database):
    """Finding 2 (Engine): resume after park must refuse send before settle.

    A worker paused after claim can resume once reconciliation has already
    signed delivery_uncertain. The fence must refuse that send so a later
    confirmed_not_delivered refund cannot race a resumed call_tool.
    """
    seed, receipt = await _uncertain_with_debit(client, "copilot-parked-fence")
    attempt = await _attempt(seed.attempt_id)
    assert attempt.state == "delivery_uncertain"
    assert attempt.wire_send_started_at is None
    assert await get_resolution(receipt.receipt_id) is None

    with pytest.raises(
        DispatchClaimUnavailableError, match="dispatch_attempt_advanced"
    ):
        await get_mcp_dispatch_attempt_service().assert_dispatch_send_authorized(
            seed.attempt_id
        )
    parked = await _attempt(seed.attempt_id)
    assert parked.wire_send_started_at is None

    await resolve_and_settle(receipt.receipt_id, "confirmed_not_delivered")
    assert await _ledger_counts(seed.wallet_id) == (1, 1)


@pytest.mark.anyio
async def test_wire_send_stamp_blocks_not_delivered_settlement(client, clean_database):
    """Bugbot: durable fence refuses confirmed_not_delivered while send is open."""
    seed, receipt = await _uncertain_with_debit(client, "copilot-wire-fence")
    stamped_at = utc_now() - timedelta(seconds=5)
    factory = get_session_factory()
    async with factory() as session:
        async with session.begin():
            row = await session.get(McpDispatchAttemptModel, seed.attempt_id)
            assert row is not None
            row.wire_send_started_at = stamped_at
            session.add(row)

    with pytest.raises(ReceiptResolutionError, match="dispatch_in_flight"):
        await resolve_and_settle(receipt.receipt_id, "confirmed_not_delivered")
    assert await get_resolution(receipt.receipt_id) is None
    assert await _ledger_counts(seed.wallet_id) == (1, 0)

    async with factory() as session:
        async with session.begin():
            row = await session.get(McpDispatchAttemptModel, seed.attempt_id)
            assert row is not None
            row.wire_send_started_at = None
            session.add(row)

    await resolve_and_settle(receipt.receipt_id, "confirmed_not_delivered")
    assert await _ledger_counts(seed.wallet_id) == (1, 1)


@pytest.mark.anyio
async def test_assert_send_authorized_stamps_claimed_attempt(client, clean_database):
    """Bugbot: pre-call_tool fence stamps wire_send_started_at under the lock."""
    seed = await _seed_claimed(client, "copilot-stamp-claimed")
    service = get_mcp_dispatch_attempt_service()
    before = await _attempt(seed.attempt_id)
    assert before.wire_send_started_at is None
    assert before.state == "dispatch_claimed"

    await service.assert_dispatch_send_authorized(seed.attempt_id)
    stamped = await _attempt(seed.attempt_id)
    assert stamped.wire_send_started_at is not None

    await service.complete(
        attempt_id=seed.attempt_id,
        state="delivery_uncertain",
        result_payload={"error": "delivery_uncertain"},
        error_code="delivery_uncertain",
        max_result_bytes=4096,
    )
    after = await _attempt(seed.attempt_id)
    assert after.wire_send_started_at is None
    assert after.state == "delivery_uncertain"
    with pytest.raises(
        DispatchClaimUnavailableError, match="dispatch_attempt_advanced"
    ):
        await service.assert_dispatch_send_authorized(seed.attempt_id)


@pytest.mark.anyio
async def test_reconciler_park_preserves_wire_send_stamp(client, clean_database):
    """Bugbot: reconciler uncertain park must not clear an open send fence."""
    seed = await _seed_claimed(client, "copilot-park-preserve")
    service = get_mcp_dispatch_attempt_service()
    await service.assert_dispatch_send_authorized(seed.attempt_id)
    stamped = await _attempt(seed.attempt_id)
    assert stamped.wire_send_started_at is not None
    stamp = stamped.wire_send_started_at

    factory = get_session_factory()
    async with factory() as session:
        async with session.begin():
            row = await session.get(McpDispatchAttemptModel, seed.attempt_id)
            assert row is not None
            # Make the claim idle so reconciler will park it.
            row.updated_at = utc_now() - timedelta(minutes=10)
            session.add(row)

    result = await McpDispatchReconciliationService(
        max_result_bytes=4096, status_lookups={}
    ).reconcile(idle_seconds=0)
    assert result.dispatched_uncertain >= 1
    parked = await _attempt(seed.attempt_id)
    assert parked.state == "delivery_uncertain"
    assert parked.wire_send_started_at == stamp

    async with factory() as session:
        receipt = (
            await session.execute(
                select(ReceiptModel).where(
                    ReceiptModel.dispatch_attempt_id == seed.attempt_id
                )
            )
        ).scalar_one()
        receipt_id = receipt.receipt_id

    with pytest.raises(ReceiptResolutionError, match="dispatch_in_flight"):
        await resolve_and_settle(receipt_id, "confirmed_not_delivered")

    # Engine: dead worker after park; operator abandon clears stamp then refunds.
    await resolve_and_settle(
        receipt_id,
        "confirmed_not_delivered",
        abandon_in_flight_send=True,
    )
    settled = await _attempt(seed.attempt_id)
    assert settled.wire_send_started_at is None
    assert settled.debit_refunded_at is not None
    assert await _ledger_counts(seed.wallet_id) == (1, 1)


@pytest.mark.anyio
async def test_uncertain_replay_after_park_clears_wire_send_stamp(
    client, clean_database
):
    """Bugbot: exact uncertain replay must clear a preserved send fence."""
    seed = await _seed_claimed(client, "copilot-uncertain-replay")
    service = get_mcp_dispatch_attempt_service()
    await service.assert_dispatch_send_authorized(seed.attempt_id)
    assert (await _attempt(seed.attempt_id)).wire_send_started_at is not None

    factory = get_session_factory()
    async with factory() as session:
        async with session.begin():
            row = await session.get(McpDispatchAttemptModel, seed.attempt_id)
            assert row is not None
            row.updated_at = utc_now() - timedelta(minutes=10)
            session.add(row)

    result = await McpDispatchReconciliationService(
        max_result_bytes=4096, status_lookups={}
    ).reconcile(idle_seconds=0)
    assert result.dispatched_uncertain >= 1
    parked = await _attempt(seed.attempt_id)
    assert parked.state == "delivery_uncertain"
    assert parked.wire_send_started_at is not None

    replayed = await service.complete(
        attempt_id=seed.attempt_id,
        state="delivery_uncertain",
        result_payload={"error": "delivery_uncertain"},
        error_code="delivery_uncertain",
        max_result_bytes=4096,
    )
    assert replayed.state == "delivery_uncertain"
    assert replayed.wire_send_started_at is None

    async with factory() as session:
        receipt = (
            await session.execute(
                select(ReceiptModel).where(
                    ReceiptModel.dispatch_attempt_id == seed.attempt_id
                )
            )
        ).scalar_one()
        receipt_id = receipt.receipt_id

    await resolve_and_settle(receipt_id, "confirmed_not_delivered")
    assert (await _attempt(seed.attempt_id)).debit_refunded_at is not None


@pytest.mark.anyio
async def test_aged_wire_send_stamp_still_blocks_not_delivered(client, clean_database):
    """Engine: stamp age alone must not unlock confirmed_not_delivered."""
    seed, receipt = await _uncertain_with_debit(client, "copilot-aged-stamp")
    aged_at = utc_now() - timedelta(seconds=3700)
    factory = get_session_factory()
    async with factory() as session:
        async with session.begin():
            row = await session.get(McpDispatchAttemptModel, seed.attempt_id)
            assert row is not None
            row.wire_send_started_at = aged_at
            session.add(row)

    with pytest.raises(ReceiptResolutionError, match="dispatch_in_flight"):
        await resolve_and_settle(receipt.receipt_id, "confirmed_not_delivered")
    assert await _ledger_counts(seed.wallet_id) == (1, 0)


@pytest.mark.anyio
async def test_dead_worker_parked_stamp_abandons_then_refunds(client, clean_database):
    """Engine: claimed -> fence -> park -> abandon settle must refund."""
    seed = await _seed_claimed(client, "copilot-dead-worker-abandon")
    service = get_mcp_dispatch_attempt_service()
    await service.authorize_wire_send(seed.attempt_id)
    assert (await _attempt(seed.attempt_id)).wire_send_started_at is not None

    factory = get_session_factory()
    async with factory() as session:
        async with session.begin():
            row = await session.get(McpDispatchAttemptModel, seed.attempt_id)
            assert row is not None
            row.updated_at = utc_now() - timedelta(minutes=10)
            session.add(row)

    result = await McpDispatchReconciliationService(
        max_result_bytes=4096, status_lookups={}
    ).reconcile(idle_seconds=0)
    assert result.dispatched_uncertain >= 1
    parked = await _attempt(seed.attempt_id)
    assert parked.state == "delivery_uncertain"
    assert parked.wire_send_started_at is not None

    async with factory() as session:
        receipt = (
            await session.execute(
                select(ReceiptModel).where(
                    ReceiptModel.dispatch_attempt_id == seed.attempt_id
                )
            )
        ).scalar_one()
        receipt_id = receipt.receipt_id

    with pytest.raises(ReceiptResolutionError, match="dispatch_in_flight"):
        await resolve_and_settle(receipt_id, "confirmed_not_delivered")

    # Bugbot: failed append after abandon preflight must leave the stamp set.
    async def boom_append(rid: str, outcome: str):
        raise SigningKeyError("signing_unavailable")

    with patch.object(receipt_resolutions_mod, "append_resolution", boom_append):
        with pytest.raises(SigningKeyError, match="signing_unavailable"):
            await resolve_and_settle(
                receipt_id,
                "confirmed_not_delivered",
                abandon_in_flight_send=True,
            )
    assert (await _attempt(seed.attempt_id)).wire_send_started_at is not None
    assert await get_resolution(receipt_id) is None
    assert await _ledger_counts(seed.wallet_id) == (1, 0)

    await resolve_and_settle(
        receipt_id,
        "confirmed_not_delivered",
        abandon_in_flight_send=True,
    )
    settled = await _attempt(seed.attempt_id)
    assert settled.wire_send_started_at is None
    assert settled.debit_refunded_at is not None
    assert await _ledger_counts(seed.wallet_id) == (1, 1)


@pytest.mark.anyio
async def test_abandon_in_flight_send_refuses_while_still_claimed(
    client, clean_database
):
    """Engine: abandon must not clear a stamp on a still-claimed attempt."""
    seed = await _seed_claimed(client, "copilot-abandon-not-parked")
    service = get_mcp_dispatch_attempt_service()
    await service.authorize_wire_send(seed.attempt_id)

    factory = get_session_factory()
    async with factory() as session:
        async with session.begin():
            row = await session.get(McpDispatchAttemptModel, seed.attempt_id)
            assert row is not None
            row.updated_at = utc_now() - timedelta(minutes=10)
            session.add(row)
    await McpDispatchReconciliationService(
        max_result_bytes=4096, status_lookups={}
    ).reconcile(idle_seconds=0)
    async with factory() as session:
        receipt = (
            await session.execute(
                select(ReceiptModel).where(
                    ReceiptModel.dispatch_attempt_id == seed.attempt_id
                )
            )
        ).scalar_one()
        receipt_id = receipt.receipt_id
    # Simulate a still-claimed row with a stamp after a receipt exists.
    async with factory() as session:
        async with session.begin():
            row = await session.get(McpDispatchAttemptModel, seed.attempt_id)
            assert row is not None
            row.state = "dispatch_claimed"
            row.wire_send_started_at = utc_now()
            session.add(row)

    with pytest.raises(ReceiptResolutionError, match="abandon_send_not_parked"):
        await resolve_and_settle(
            receipt_id,
            "confirmed_not_delivered",
            abandon_in_flight_send=True,
        )
    assert (await _attempt(seed.attempt_id)).wire_send_started_at is not None
    assert await _ledger_counts(seed.wallet_id) == (1, 0)


@pytest.mark.anyio
async def test_second_fence_after_park_clears_stamp_and_allows_settle(
    client, clean_database
):
    """Engine: resume after park must abort send and clear the fence stamp."""
    seed = await _seed_claimed(client, "copilot-second-fence")
    service = get_mcp_dispatch_attempt_service()
    await service.assert_dispatch_send_authorized(seed.attempt_id)
    assert (await _attempt(seed.attempt_id)).wire_send_started_at is not None

    factory = get_session_factory()
    async with factory() as session:
        async with session.begin():
            row = await session.get(McpDispatchAttemptModel, seed.attempt_id)
            assert row is not None
            row.updated_at = utc_now() - timedelta(minutes=10)
            session.add(row)

    result = await McpDispatchReconciliationService(
        max_result_bytes=4096, status_lookups={}
    ).reconcile(idle_seconds=0)
    assert result.dispatched_uncertain >= 1
    assert (await _attempt(seed.attempt_id)).wire_send_started_at is not None

    with pytest.raises(
        DispatchClaimUnavailableError, match="dispatch_attempt_advanced"
    ):
        await service.assert_dispatch_send_authorized(seed.attempt_id)
    aborted = await _attempt(seed.attempt_id)
    assert aborted.state == "delivery_uncertain"
    assert aborted.wire_send_started_at is None

    async with factory() as session:
        receipt = (
            await session.execute(
                select(ReceiptModel).where(
                    ReceiptModel.dispatch_attempt_id == seed.attempt_id
                )
            )
        ).scalar_one()
        receipt_id = receipt.receipt_id

    await resolve_and_settle(receipt_id, "confirmed_not_delivered")
    assert (await _attempt(seed.attempt_id)).debit_refunded_at is not None


@pytest.mark.anyio
async def test_authorize_wire_send_clears_stamp_on_second_fence_failure(
    client, clean_database, monkeypatch
):
    """Bugbot: generic second-fence failure must not strand the send stamp."""
    seed = await _seed_claimed(client, "copilot-second-fence-fail")
    service = get_mcp_dispatch_attempt_service()
    real_assert = service.assert_dispatch_send_authorized
    calls = {"n": 0}

    async def flaky_assert(attempt_id: str) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            await real_assert(attempt_id)
            return
        raise RuntimeError("fence_db_blip")

    monkeypatch.setattr(service, "assert_dispatch_send_authorized", flaky_assert)

    with pytest.raises(RuntimeError, match="fence_db_blip"):
        await service.authorize_wire_send(seed.attempt_id)

    after = await _attempt(seed.attempt_id)
    assert after.state == "dispatch_claimed"
    assert after.wire_send_started_at is None
    assert calls["n"] == 2


@pytest.mark.anyio
async def test_authorize_wire_send_clears_stamp_when_second_fence_cancelled(
    client, clean_database, monkeypatch
):
    """Bugbot: cancellation after the first stamp must still clear under shield."""
    seed = await _seed_claimed(client, "copilot-second-fence-cancel")
    service = get_mcp_dispatch_attempt_service()
    real_assert = service.assert_dispatch_send_authorized
    calls = {"n": 0}

    async def cancelling_assert(attempt_id: str) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            await real_assert(attempt_id)
            return
        raise asyncio.CancelledError()

    monkeypatch.setattr(service, "assert_dispatch_send_authorized", cancelling_assert)

    with pytest.raises(asyncio.CancelledError):
        await service.authorize_wire_send(seed.attempt_id)

    after = await _attempt(seed.attempt_id)
    assert after.state == "dispatch_claimed"
    assert after.wire_send_started_at is None
    assert calls["n"] == 2


@pytest.mark.anyio
async def test_fence_outage_then_refund_prevents_resumed_worker_send(
    client, clean_database, monkeypatch
):
    """A worker must not send after an unstamped fence failure and a refund."""
    seed = await _seed_attempt(client, suffix="fence-outage-refund", state="prepared")
    service = get_mcp_dispatch_attempt_service()
    real_assert = service.assert_dispatch_send_authorized
    factory = get_session_factory()
    database_down = False
    fence_failed = asyncio.Event()
    resume_worker = asyncio.Event()
    fence_calls = 0

    async def outage_on_first_fence(attempt_id: str) -> None:
        nonlocal database_down, fence_calls
        fence_calls += 1
        if fence_calls == 1:
            assert (await _attempt(attempt_id)).state == "dispatch_claimed"
            database_down = True
        if database_down:
            raise OperationalError(
                "fence", None, ConnectionRefusedError("database connection refused")
            )
        await real_assert(attempt_id)

    monkeypatch.setattr(
        service, "assert_dispatch_send_authorized", outage_on_first_fence
    )

    async def claim() -> None:
        await service.claim_dispatch(seed.attempt_id)

    async def fence() -> None:
        try:
            await service.authorize_wire_send(seed.attempt_id)
        finally:
            # Pause the worker after the fence, whether or not it authorized
            # the send, while the database recovers and the attempt is settled.
            fence_failed.set()
            await resume_worker.wait()

    adapter = UpstreamMcpAdapter(_configuration())
    _mark_discovered(adapter)
    upstream = FakeSession()
    _bind_session(adapter, upstream)

    worker = asyncio.create_task(
        adapter.call_tool(
            {},
            invocation_id="fence-outage-refund",
            idempotency_key=seed.idempotency_key,
            before_dispatch=claim,
            before_send=fence,
        )
    )
    try:
        paused = asyncio.create_task(fence_failed.wait())
        done, _ = await asyncio.wait(
            {paused, worker}, timeout=30, return_when=asyncio.FIRST_COMPLETED
        )
        if paused not in done:
            paused.cancel()
            if worker.done():
                worker.result()
            pytest.fail("worker did not reach the send fence")

        database_down = False
        claimed = await _attempt(seed.attempt_id)
        assert claimed.state == "dispatch_claimed"
        assert claimed.credits_charged > 0
        assert claimed.wire_send_started_at is None
        assert await _ledger_counts(seed.wallet_id) == (1, 0)

        await McpDispatchReconciliationService(
            max_result_bytes=4096, status_lookups={}
        ).reconcile(idle_seconds=0)
        async with factory() as session:
            receipt_id = (
                await session.execute(
                    select(ReceiptModel.receipt_id).where(
                        ReceiptModel.dispatch_attempt_id == seed.attempt_id
                    )
                )
            ).scalar_one()
        await resolve_and_settle(receipt_id, "confirmed_not_delivered")
        assert await _ledger_counts(seed.wallet_id) == (1, 1)
        async with factory() as session:
            wallet = await session.get(WalletModel, seed.wallet_id)
            assert wallet is not None
            refunded_balance = wallet.balance
            entries = (
                (
                    await session.execute(
                        select(LedgerEntryModel).where(
                            LedgerEntryModel.wallet_id == seed.wallet_id,
                            LedgerEntryModel.action.in_(["debit", "refund"]),
                        )
                    )
                )
                .scalars()
                .all()
            )
            refund_entries = sorted(
                (entry.entry_id, entry.action, entry.amount) for entry in entries
            )
        assert sum(amount for _, _, amount in refund_entries) == 0

        resume_worker.set()
        outcome = (
            await asyncio.wait_for(
                asyncio.gather(worker, return_exceptions=True), timeout=30
            )
        )[0]
    finally:
        resume_worker.set()
        if not worker.done():
            worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)

    assert "call_tool" not in upstream.events
    assert isinstance(outcome, UpstreamMcpDeliveryUncertainError)
    assert outcome.http_error_code == "upstream_dispatch_send_fence_failed"

    await McpDispatchReconciliationService(
        max_result_bytes=4096, status_lookups={}
    ).reconcile(idle_seconds=0)
    with pytest.raises(DispatchClaimUnavailableError):
        await service.authorize_wire_send(seed.attempt_id)

    settled = await _attempt(seed.attempt_id)
    assert settled.state == "delivery_uncertain"
    assert settled.wire_send_started_at is None
    assert settled.debit_refunded_at is not None
    assert settled.budget_released_at is not None
    resolution = await get_resolution(receipt_id)
    assert resolution is not None
    assert resolution.outcome == "confirmed_not_delivered"
    assert await _ledger_counts(seed.wallet_id) == (1, 1)
    async with factory() as session:
        wallet = await session.get(WalletModel, seed.wallet_id)
        assert wallet is not None
        assert wallet.balance == refunded_balance
        entries = (
            (
                await session.execute(
                    select(LedgerEntryModel).where(
                        LedgerEntryModel.wallet_id == seed.wallet_id,
                        LedgerEntryModel.action.in_(["debit", "refund"]),
                    )
                )
            )
            .scalars()
            .all()
        )
        assert (
            sorted((entry.entry_id, entry.action, entry.amount) for entry in entries)
            == refund_entries
        )
    permit = await get_permit_service().get_permit(seed.permit_id)
    assert permit is not None and permit.spent_credits == 0


@pytest.mark.anyio
@pytest.mark.parametrize("failing_call", [1, 2])
async def test_authorize_wire_send_fails_closed_on_database_outage(
    client, clean_database, monkeypatch, failing_call
):
    seed = await _seed_claimed(client, f"fence-outage-{failing_call}")
    service = get_mcp_dispatch_attempt_service()
    real_assert = service.assert_dispatch_send_authorized
    calls = 0

    async def outage(attempt_id: str) -> None:
        nonlocal calls
        calls += 1
        if calls == failing_call:
            raise OperationalError(
                "fence", None, ConnectionRefusedError("database connection refused")
            )
        await real_assert(attempt_id)

    monkeypatch.setattr(service, "assert_dispatch_send_authorized", outage)

    with pytest.raises(OperationalError, match="database connection refused"):
        await service.authorize_wire_send(seed.attempt_id)

    after = await _attempt(seed.attempt_id)
    assert after.state == "dispatch_claimed"
    assert after.wire_send_started_at is None
    assert calls == failing_call
    assert await _ledger_counts(seed.wallet_id) == (1, 0)


@pytest.mark.anyio
async def test_incomplete_settlement_failure_rotates_updated_at(
    client, clean_database, monkeypatch
):
    """Bugbot: sticky incomplete settlement failure must bump updated_at."""
    seed, receipt = await _uncertain_with_debit(client, "copilot-rotate")
    await append_resolution(receipt.receipt_id, "confirmed_not_delivered")

    factory = get_session_factory()
    stale_at = utc_now() - timedelta(minutes=30)
    async with factory() as session:
        async with session.begin():
            row = await session.get(McpDispatchAttemptModel, seed.attempt_id)
            assert row is not None
            row.updated_at = stale_at
            session.add(row)

    async def _boom(_receipt_id: str, _outcome: str):
        raise RuntimeError("settlement_sticky_boom")

    monkeypatch.setattr(
        "app.services.mcp_dispatch_reconciliation.resolve_and_settle",
        _boom,
    )
    result = await McpDispatchReconciliationService(
        max_result_bytes=4096, status_lookups={}
    ).reconcile(idle_seconds=0)
    assert seed.attempt_id in result.failed_attempt_ids
    rotated = await _attempt(seed.attempt_id)
    assert rotated.updated_at > stale_at
    assert rotated.debit_refunded_at is None


@pytest.mark.anyio
async def test_settled_not_delivered_excluded_from_reconcile_budgets(
    client, clean_database
):
    """Finding 3: complete settlement must not reinflate spent_credits."""
    seed, receipt = await _uncertain_with_debit(client, "copilot-consumed")
    permit_before = await get_permit_service().get_permit(seed.permit_id)
    assert permit_before is not None
    spent_before = permit_before.spent_credits

    await resolve_and_settle(receipt.receipt_id, "confirmed_not_delivered")
    permit_settled = await get_permit_service().get_permit(seed.permit_id)
    assert permit_settled is not None
    assert permit_settled.spent_credits == spent_before - CREDITS

    factory = get_session_factory()
    async with factory() as session:
        async with session.begin():
            model = await session.get(PermitModel, seed.permit_id)
            assert model is not None
            model.expires_at = utc_now() - timedelta(minutes=1)
            model.updated_at = utc_now() - timedelta(hours=1)
            session.add(model)

    # On the buggy code, _consumed_credits still counted the uncertain
    # receipt and reinflated spent_credits. After the fix, reconcile must
    # leave the refunded projection in place.
    await get_permit_service().reconcile_budgets(idle_seconds=0)
    permit_after = await get_permit_service().get_permit(seed.permit_id)
    assert permit_after is not None
    assert permit_after.spent_credits == spent_before - CREDITS


@pytest.mark.anyio
async def test_resolution_unexpected_failure_returns_503(
    client, clean_database, monkeypatch
):
    """Finding 4: unexpected settlement failures become logged stable 503s."""
    _, receipt = await _uncertain_with_debit(client, "copilot-503")

    async def _boom(*_args, **_kwargs):
        raise RuntimeError("settlement_boom")

    monkeypatch.setattr(
        "app.routers.receipts.resolve_and_settle",
        _boom,
    )
    response = await client.post(
        f"/v1/receipts/{receipt.receipt_id}/resolution",
        json={"outcome": "confirmed_success"},
        headers=BOOTSTRAP_HEADERS,
    )
    assert response.status_code == 503
    assert response.json()["detail"] == "receipt_resolution_failed"


@pytest.mark.anyio
async def test_settled_audit_survives_signing_outage(client, clean_database):
    """Finding 5: unsigned mcp.receipt_resolution.settled keeps the operator."""
    seed, receipt = await _uncertain_with_debit(client, "copilot-audit")
    # Settlement (and its resolution signature) must commit first. The finding
    # is about audit signing failing after that commit, so refuse signing only
    # on the replay that records mcp.receipt_resolution.settled.
    await resolve_and_settle(receipt.receipt_id, "confirmed_not_delivered")
    assert await _ledger_counts(seed.wallet_id) == (1, 1)

    def _refuse_to_sign(self, payload, key_id):
        raise SigningKeyError("trust_signing_private_key_required")

    with patch.object(SigningKeyService, "sign_payload_with_key_id", _refuse_to_sign):
        response = await client.post(
            f"/v1/receipts/{receipt.receipt_id}/resolution",
            json={"outcome": "confirmed_not_delivered"},
            headers=BOOTSTRAP_HEADERS,
        )
    assert response.status_code == 200, response.text

    factory = get_session_factory()
    async with factory() as session:
        rows = list(
            (
                await session.execute(
                    select(ControlPlaneAuditEventModel).where(
                        ControlPlaneAuditEventModel.wallet_id == receipt.wallet_id,
                        ControlPlaneAuditEventModel.event
                        == "mcp.receipt_resolution.settled",
                    )
                )
            )
            .scalars()
            .all()
        )
    assert len(rows) == 1
    assert is_pending_unsigned_audit_event(rows[0])
    assert rows[0].key_id is not None or rows[0].auth_source is not None


@pytest.mark.anyio
async def test_resolution_probe_does_not_advance_reconcile_probe_count(
    client, clean_database
):
    """Finding 6: resolution-queue rotation uses its own counter."""
    seed = await _seed_claimed(client, "copilot-probe-counter")
    plain = McpDispatchReconciliationService(max_result_bytes=4096, status_lookups={})
    await plain.reconcile(idle_seconds=300)
    attempt = await _attempt(seed.attempt_id)
    assert attempt.state == "delivery_uncertain"
    before_reconcile = int(attempt.reconcile_probe_count)
    before_resolution = int(attempt.resolution_probe_count)

    factory = get_session_factory()
    async with factory() as session:
        async with session.begin():
            row = await session.get(McpDispatchAttemptModel, seed.attempt_id)
            assert row is not None
            row.updated_at = utc_now() - timedelta(minutes=10)
            session.add(row)

    class _Inconclusive:
        async def __call__(self, query):
            return UpstreamDispatchStatus(delivered=False)

    await _reconciler(_Inconclusive()).reconcile(idle_seconds=0)
    after = await _attempt(seed.attempt_id)
    assert after.reconcile_probe_count == before_reconcile
    assert after.resolution_probe_count == before_resolution + 1


@pytest.mark.anyio
async def test_touch_uncertain_after_probe_is_atomic(client, clean_database):
    """Finding 7: conditional UPDATE refuses a stale expected count."""
    seed = await _seed_claimed(client, "copilot-atomic-touch")
    plain = McpDispatchReconciliationService(max_result_bytes=4096, status_lookups={})
    await plain.reconcile(idle_seconds=300)

    service = get_mcp_dispatch_attempt_service()
    assert (
        await service.touch_uncertain_after_probe(
            attempt_id=seed.attempt_id,
            expected_resolution_probe_count=0,
        )
        is True
    )
    assert (
        await service.touch_uncertain_after_probe(
            attempt_id=seed.attempt_id,
            expected_resolution_probe_count=0,
        )
        is False
    )
    touched = await _attempt(seed.attempt_id)
    assert touched.resolution_probe_count == 1
    # updated_at must stay put (terminal idle clock).
    factory = get_session_factory()
    stale_at = utc_now() - timedelta(minutes=15)
    async with factory() as session:
        async with session.begin():
            await session.execute(
                sa_update(McpDispatchAttemptModel)
                .where(McpDispatchAttemptModel.attempt_id == seed.attempt_id)
                .values(updated_at=stale_at)
            )
    assert (
        await service.touch_uncertain_after_probe(
            attempt_id=seed.attempt_id,
            expected_resolution_probe_count=1,
        )
        is True
    )
    after = await _attempt(seed.attempt_id)
    assert after.resolution_probe_count == 2
    assert after.updated_at == stale_at


@pytest.mark.anyio
async def test_uncertain_batch_skips_origins_without_lookup(client, clean_database):
    """Finding 8: rows without a registered lookup must not consume the limit."""
    with_lookup = await _seed_claimed(client, "copilot-eligible")
    without = await _seed_claimed(client, "copilot-ineligible")
    plain = McpDispatchReconciliationService(max_result_bytes=4096, status_lookups={})
    await plain.reconcile(idle_seconds=300)

    factory = get_session_factory()
    async with factory() as session:
        async with session.begin():
            for attempt_id, origin in (
                (with_lookup.attempt_id, ORIGIN),
                (without.attempt_id, "https://no-lookup.example"),
            ):
                row = await session.get(McpDispatchAttemptModel, attempt_id)
                assert row is not None
                row.upstream_origin = origin
                row.updated_at = utc_now() - timedelta(minutes=10)
                row.resolution_probe_count = 0
                session.add(row)

    # Force the ineligible (older) row first by updated_at if unfiltered.
    async with factory() as session:
        async with session.begin():
            bad = await session.get(McpDispatchAttemptModel, without.attempt_id)
            good = await session.get(McpDispatchAttemptModel, with_lookup.attempt_id)
            assert bad is not None and good is not None
            bad.updated_at = utc_now() - timedelta(minutes=30)
            good.updated_at = utc_now() - timedelta(minutes=10)
            session.add(bad)
            session.add(good)

    queried: list[str] = []

    class _Record:
        async def __call__(self, query):
            queried.append(query.attempt_id)
            return UpstreamDispatchStatus(
                delivered=True, result_payload=UPSTREAM_RESULT
            )

    result = await _reconciler(_Record()).reconcile(idle_seconds=0, limit=1)
    assert queried == [with_lookup.attempt_id]
    assert without.attempt_id not in queried
    assert result.uncertain_resolved == 1


@pytest.mark.anyio
async def test_signed_resolution_clears_unresolved_delivery_count(
    client, clean_database
):
    """Finding 10: corroborated resolutions leave historical state, clear alert."""
    seed, receipt = await _uncertain_with_debit(client, "copilot-metrics")
    before = await get_mcp_dispatch_attempt_service().summarize(idle_seconds=0)
    assert before.unresolved_delivery_count >= 1
    assert before.state_counts.get("delivery_uncertain", 0) >= 1

    await resolve_and_settle(receipt.receipt_id, "confirmed_success")
    after = await get_mcp_dispatch_attempt_service().summarize(idle_seconds=0)
    assert after.state_counts.get("delivery_uncertain", 0) >= 1
    assert after.unresolved_delivery_count == 0


@pytest.mark.anyio
async def test_protect_pending_allows_repeat_after_confirmed_success(
    client, clean_database, monkeypatch
):
    """Finding 11: pending_only must ignore finally-resolved uncertain attempts."""
    monkeypatch.setattr(
        get_settings(),
        "MCP_UPSTREAM_DUPLICATE_GUARD",
        DuplicateGuardMode.PROTECT_PENDING,
    )
    seed, receipt = await _uncertain_with_debit(client, "copilot-pending")
    attempt = await _attempt(seed.attempt_id)
    permit = await get_permit_service().get_permit(seed.permit_id)
    assert permit is not None

    factory = get_session_factory()
    async with factory() as session:
        blocked = await find_blocking_duplicate(
            session,
            await session.get(PermitModel, seed.permit_id),
            attempt.public_tool_id,
            attempt.request_hash,
            pending_only=True,
        )
        assert blocked is not None
        assert blocked.attempt_id == seed.attempt_id

    await resolve_and_settle(receipt.receipt_id, "confirmed_success")
    assert await get_resolution(receipt.receipt_id) is not None

    async with factory() as session:
        permit_row = await session.get(PermitModel, seed.permit_id)
        assert permit_row is not None
        after = await find_blocking_duplicate(
            session,
            permit_row,
            attempt.public_tool_id,
            attempt.request_hash,
            pending_only=True,
        )
        assert after is None


class _RouterCallbacksCaptured(BaseException):
    pass


class _PostgresDriverError(Exception):
    def __init__(self, sqlstate: str, message: str) -> None:
        super().__init__(message)
        self.sqlstate = sqlstate
        self.pgcode = sqlstate


async def _router_send_callbacks(seed: Any) -> tuple[Any, Any]:
    """Capture the callbacks the production router gives to the executor."""
    attempt = await _attempt(seed.attempt_id)
    captured: dict[str, Any] = {}

    class Capture:
        async def call_tool(self, _arguments: Any, **kwargs: Any) -> None:
            captured.update(kwargs)
            raise _RouterCallbacksCaptured

    with pytest.raises(_RouterCallbacksCaptured):
        await mcp_router._execute_upstream_after_charge(
            executor=Capture(),
            dispatch_service=get_mcp_dispatch_attempt_service(),
            dispatch_attempt=attempt,
            decision=cast(Any, object()),
            money=cast(Any, object()),
            idem=cast(Any, object()),
            permit_model=cast(Any, object()),
            wallet_id=seed.wallet_id,
            key_id=seed.key_id,
            endpoint="/mcp/messages",
            idempotency_endpoint=seed.idempotency_endpoint,
            transport="jsonrpc",
            idempotency_key=seed.idempotency_key,
            idempotency_record_id=attempt.idempotency_record_id,
            tool_name=seed.tool_name,
            request_payload=seed.request_payload,
            arguments={},
            registered_cost=CREDITS,
            credits_charged=attempt.credits_charged,
            ledger_entry_id=attempt.ledger_entry_id,
            description="MCP dispatch",
            policy_metadata={},
            approval_check=None,
        )
    return captured["before_dispatch"], captured["before_send"]


async def _park_and_get_receipt(attempt_id: str) -> str:
    await McpDispatchReconciliationService(
        max_result_bytes=4096, status_lookups={}
    ).reconcile(idle_seconds=0)
    async with get_session_factory()() as session:
        return (
            await session.execute(
                select(ReceiptModel.receipt_id).where(
                    ReceiptModel.dispatch_attempt_id == attempt_id
                )
            )
        ).scalar_one()


def _fence_metric_errors() -> dict[str, int]:
    snapshot = getattr(
        mcp_dispatch_attempts, "get_wire_send_fence_metrics_snapshot", None
    )
    if snapshot is None:
        return {"errors_total": 0, "revoked": 0, "error": 0, "cancelled": 0}
    value = snapshot()
    return {"errors_total": value["errors_total"], **value["errors"]}


def _assert_fence_error_recorded(
    caplog: pytest.LogCaptureFixture,
    before: dict[str, int],
    attempt_id: str,
    stage: int,
    error_type: str,
    sqlstate: str | None = None,
) -> None:
    records = [
        record
        for record in caplog.records
        if record.name == mcp_dispatch_attempts.__name__
        and "mcp_dispatch_send_fence_failed" in record.getMessage()
    ]
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    message = records[0].getMessage()
    assert f"attempt_id={attempt_id}" in message
    assert f"stage={stage}" in message
    assert f"error_type={error_type}" in message
    assert f"sqlstate={sqlstate or 'none'}" in message
    after = _fence_metric_errors()
    assert after["errors_total"] == before["errors_total"] + 1
    assert after["error"] == before["error"] + 1


def _database_outage() -> OperationalError:
    return OperationalError(
        "fence", None, ConnectionRefusedError("database connection refused")
    )


@pytest.mark.anyio
async def test_refund_before_outage_prevents_stale_worker_send(
    client, clean_database, monkeypatch, caplog
):
    """Park and refund after claim, then fail the resumed worker's send fence."""
    seed = await _seed_attempt(client, suffix="refund-before-outage", state="prepared")
    service = get_mcp_dispatch_attempt_service()
    before_dispatch, before_send = await _router_send_callbacks(seed)
    refunded: dict[str, Any] = {}

    async def unavailable(_attempt_id: str) -> None:
        raise _database_outage()

    async def claim_then_refund() -> None:
        await before_dispatch()
        receipt_id = await _park_and_get_receipt(seed.attempt_id)
        await resolve_and_settle(receipt_id, "confirmed_not_delivered")
        assert await _ledger_counts(seed.wallet_id) == (1, 1)
        refunded["receipt_id"] = receipt_id
        monkeypatch.setattr(service, "assert_dispatch_send_authorized", unavailable)

    adapter = UpstreamMcpAdapter(_configuration())
    _mark_discovered(adapter)
    upstream = FakeSession()
    _bind_session(adapter, upstream)
    before = _fence_metric_errors()
    caplog.set_level(logging.WARNING, logger=mcp_dispatch_attempts.__name__)

    outcome = (
        await asyncio.gather(
            adapter.call_tool(
                {},
                invocation_id="refund-before-outage",
                idempotency_key=seed.idempotency_key,
                before_dispatch=claim_then_refund,
                before_send=before_send,
            ),
            return_exceptions=True,
        )
    )[0]

    assert "call_tool" not in upstream.events
    assert isinstance(outcome, UpstreamMcpDeliveryUncertainError)
    assert outcome.http_error_code == "upstream_dispatch_send_fence_failed"
    monkeypatch.undo()

    settled = await _attempt(seed.attempt_id)
    assert settled.debit_refunded_at is not None
    assert settled.budget_released_at is not None
    assert settled.wire_send_started_at is None
    resolution = await get_resolution(refunded["receipt_id"])
    assert resolution is not None and resolution.outcome == "confirmed_not_delivered"
    assert await _ledger_counts(seed.wallet_id) == (1, 1)
    permit = await get_permit_service().get_permit(seed.permit_id)
    assert permit is not None and permit.spent_credits == 0
    _assert_fence_error_recorded(caplog, before, seed.attempt_id, 1, "OperationalError")

    with pytest.raises(DispatchClaimUnavailableError):
        await service.authorize_wire_send(seed.attempt_id)
    assert _fence_metric_errors()["revoked"] == before["revoked"] + 1


@pytest.mark.anyio
async def test_database_recovery_during_call_cannot_refund_in_flight_send(
    client, clean_database, monkeypatch, caplog
):
    """An outage at the fence must not allow a send that recovery can refund."""
    seed = await _seed_attempt(client, suffix="mid-flight-refund", state="prepared")
    service = get_mcp_dispatch_attempt_service()
    before_dispatch, before_send = await _router_send_callbacks(seed)
    database_down = False
    observed: dict[str, Any] = {}

    async def unavailable(_attempt_id: str) -> None:
        nonlocal database_down
        database_down = True
        raise _database_outage()

    async def claim() -> None:
        await before_dispatch()
        monkeypatch.setattr(service, "assert_dispatch_send_authorized", unavailable)

    class RecoveringSession(FakeSession):
        async def call_tool(self, *args: Any, **kwargs: Any) -> Any:
            nonlocal database_down
            result = await super().call_tool(*args, **kwargs)
            database_down = False
            receipt_id = await _park_and_get_receipt(seed.attempt_id)
            parked = await _attempt(seed.attempt_id)
            observed["stamp"] = parked.wire_send_started_at
            try:
                await resolve_and_settle(receipt_id, "confirmed_not_delivered")
            except ReceiptResolutionError as exc:
                observed["settlement_error"] = exc.reason
            observed["ledger"] = await _ledger_counts(seed.wallet_id)
            return result

    adapter = UpstreamMcpAdapter(_configuration())
    _mark_discovered(adapter)
    upstream = RecoveringSession()
    _bind_session(adapter, upstream)
    before = _fence_metric_errors()
    caplog.set_level(logging.WARNING, logger=mcp_dispatch_attempts.__name__)

    outcome = (
        await asyncio.gather(
            adapter.call_tool(
                {},
                invocation_id="mid-flight-refund",
                idempotency_key=seed.idempotency_key,
                before_dispatch=claim,
                before_send=before_send,
            ),
            return_exceptions=True,
        )
    )[0]
    monkeypatch.undo()

    assert not observed, observed
    assert "call_tool" not in upstream.events
    assert database_down
    assert isinstance(outcome, UpstreamMcpDeliveryUncertainError)
    assert outcome.http_error_code == "upstream_dispatch_send_fence_failed"
    assert await _ledger_counts(seed.wallet_id) == (1, 0)
    _assert_fence_error_recorded(caplog, before, seed.attempt_id, 1, "OperationalError")

    # The worker has stopped without sending, so recovery may now refund.
    receipt_id = await _park_and_get_receipt(seed.attempt_id)
    await resolve_and_settle(receipt_id, "confirmed_not_delivered")
    assert await _ledger_counts(seed.wallet_id) == (1, 1)


@pytest.mark.anyio
@pytest.mark.parametrize("failing_call", [1, 2])
@pytest.mark.parametrize(
    ("sqlstate", "message"),
    [
        ("40001", "could not serialize access due to concurrent update"),
        ("40P01", "deadlock detected"),
        ("55P03", "could not obtain lock on row"),
        ("57014", "canceling statement due to statement timeout"),
    ],
)
async def test_postgres_contention_at_send_fence_fails_closed(
    client, clean_database, monkeypatch, caplog, sqlstate, message, failing_call
):
    seed = await _seed_attempt(
        client, suffix=f"pg-fence-{sqlstate}-{failing_call}", state="prepared"
    )
    service = get_mcp_dispatch_attempt_service()
    before_dispatch, before_send = await _router_send_callbacks(seed)
    real_assert = service.assert_dispatch_send_authorized
    calls = 0

    async def contended(attempt_id: str) -> None:
        nonlocal calls
        calls += 1
        if calls == failing_call:
            raise OperationalError(
                "fence", None, _PostgresDriverError(sqlstate, message)
            )
        await real_assert(attempt_id)

    monkeypatch.setattr(service, "assert_dispatch_send_authorized", contended)
    adapter = UpstreamMcpAdapter(_configuration())
    _mark_discovered(adapter)
    upstream = FakeSession()
    _bind_session(adapter, upstream)
    before = _fence_metric_errors()
    caplog.set_level(logging.WARNING, logger=mcp_dispatch_attempts.__name__)

    outcome = (
        await asyncio.gather(
            adapter.call_tool(
                {},
                invocation_id="pg-fence",
                idempotency_key=seed.idempotency_key,
                before_dispatch=before_dispatch,
                before_send=before_send,
            ),
            return_exceptions=True,
        )
    )[0]

    assert "call_tool" not in upstream.events
    assert isinstance(outcome, UpstreamMcpDeliveryUncertainError)
    assert outcome.http_error_code == "upstream_dispatch_send_fence_failed"
    assert calls == failing_call
    attempt = await _attempt(seed.attempt_id)
    assert attempt.state == "dispatch_claimed"
    assert attempt.wire_send_started_at is None
    assert attempt.debit_refunded_at is None
    assert await _ledger_counts(seed.wallet_id) == (1, 0)
    _assert_fence_error_recorded(
        caplog, before, seed.attempt_id, failing_call, "OperationalError", sqlstate
    )
    assert message not in "\n".join(
        record.getMessage()
        for record in caplog.records
        if record.name == mcp_dispatch_attempts.__name__
    )


@pytest.mark.anyio
async def test_stamped_in_flight_send_blocks_refund_after_reconciliation(
    client, clean_database
):
    seed = await _seed_attempt(client, suffix="stamped-mid-flight", state="prepared")
    before_dispatch, before_send = await _router_send_callbacks(seed)
    observed: list[str] = []

    class ReconcilingSession(FakeSession):
        async def call_tool(self, *args: Any, **kwargs: Any) -> Any:
            result = await super().call_tool(*args, **kwargs)
            receipt_id = await _park_and_get_receipt(seed.attempt_id)
            assert (await _attempt(seed.attempt_id)).wire_send_started_at is not None
            with pytest.raises(ReceiptResolutionError) as raised:
                await resolve_and_settle(receipt_id, "confirmed_not_delivered")
            observed.append(raised.value.reason)
            assert await _ledger_counts(seed.wallet_id) == (1, 0)
            return result

    adapter = UpstreamMcpAdapter(_configuration())
    _mark_discovered(adapter)
    upstream = ReconcilingSession()
    _bind_session(adapter, upstream)
    await adapter.call_tool(
        {},
        invocation_id="stamped-mid-flight",
        idempotency_key=seed.idempotency_key,
        before_dispatch=before_dispatch,
        before_send=before_send,
    )
    assert observed == ["resolution_dispatch_in_flight"]


@pytest.mark.anyio
async def test_health_reports_send_fence_errors_when_database_is_down(
    client, clean_database, monkeypatch
):
    seed = await _seed_claimed(client, "fence-health-metric")
    service = get_mcp_dispatch_attempt_service()

    async def unavailable(_attempt_id: str) -> None:
        raise _database_outage()

    async def summary_unavailable(*_args: Any, **_kwargs: Any) -> Any:
        raise _database_outage()

    monkeypatch.setattr(get_settings(), "MCP_UPSTREAM_ENABLED", True)
    monkeypatch.setattr(service, "assert_dispatch_send_authorized", unavailable)
    before = _fence_metric_errors()["errors_total"]
    with pytest.raises(OperationalError):
        await service.authorize_wire_send(seed.attempt_id)

    monkeypatch.setattr(service, "summarize", summary_unavailable)
    report = await health.gather_dependency_report(only=frozenset({"upstream_mcp"}))
    metrics = report["dependencies"]["upstream_mcp"]["send_fence_metrics"]
    assert metrics["errors_total"] == before + 1
    assert metrics["errors"]["error"] >= 1
