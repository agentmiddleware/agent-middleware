"""Tests for the ACP commerce bridge (WP2).

Covers the governed checkout loop end-to-end (permit v2 bounds, receipt,
audit-chain binding), intent-id idempotency (no double charge), the
client-total exact-equality gate, negative/malformed-input paths, tenant
isolation, durable SPT dispatch claims, cancellation and recovery, the
never-persist-the-token invariant, and a median-latency acceptance bound.

The module stem is in tests/conftest.py's DORMANT_SURFACE_TEST_MODULES, so the
billing expansion routes are mounted automatically for these tests.
"""

from __future__ import annotations

import asyncio
import json
import os
import statistics
import threading
import time
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import get_settings
from app.main import app
from app.schemas.acp import ACPCheckoutRequest
from app.services.acp_bridge import (
    ACP_CHECKOUT_ENDPOINT,
    ACPBridgeError,
    get_acp_commerce_adapter,
    translate_to_permit_bounds,
)
from app.services.audit_log import list_audit_events
from app.services.idempotency import (
    ACP_LOST_SETTLEMENT_ENDPOINT,
    ACP_PREPARING,
    IdempotencyService,
    get_idempotency_service,
)
from app.services.permits import get_permit_service
from app.services.receipts import get_receipt_service
from app.services.signing_keys import sha256_hex
from app.services.stripe_integration import StripeIntegration
from tests.test_trust_helpers import provision_agent_wallet

# A recognizable sentinel: every leak assertion scans persisted artifacts for
# this exact string.
SPT_TOKEN = "spt_test_secret_token_do_not_leak"


@pytest.fixture(autouse=True)
def _configured_stub_payments(monkeypatch):
    # All payment calls in this module are stubbed. Exercise the same
    # configuration gate as a worker initialized with a Stripe key.
    monkeypatch.setattr(get_settings(), "STRIPE_SECRET_KEY", "offline-acp")
    monkeypatch.setattr("app.services.stripe_integration.stripe.api_key", "offline-acp")


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture
def spt_stub(monkeypatch):
    """Stub the outbound SPT charge; records every call it receives."""
    calls: list[dict[str, Any]] = []

    async def _fake_charge(self, *, spt_token, amount_minor, currency, idempotency_key):
        calls.append(
            {
                "spt_token": spt_token,
                "amount_minor": amount_minor,
                "currency": currency,
                "idempotency_key": idempotency_key,
            }
        )
        return {
            "payment_intent_id": f"pi_acp_{len(calls)}",
            "status": "succeeded",
            "amount_received": amount_minor,
            "amount": amount_minor,
            "currency": currency,
        }

    monkeypatch.setattr(StripeIntegration, "charge_shared_payment_token", _fake_charge)
    return calls


def checkout_body(
    intent_id: str,
    *,
    client_total: int = 50,
    quantity: int = 2,
    unit_amount: int = 25,
    currency: str = "usd",
    merchant_domain: str = "merchant.example.com",
) -> dict[str, Any]:
    return {
        "intent_id": intent_id,
        "line_items": [
            {
                "name": "Widget",
                "sku": "W-1",
                "quantity": quantity,
                "unit_amount": unit_amount,
                "currency": currency,
            }
        ],
        "spt_token": SPT_TOKEN,
        "merchant_domain": merchant_domain,
        "client_total": client_total,
    }


def checkout_url(ctx: dict[str, Any]) -> str:
    return (
        "/v1/billing/acp/checkout"
        f"?sponsor_wallet_id={ctx['sponsor_wallet_id']}"
        f"&agent_wallet_id={ctx['agent_wallet_id']}"
    )


def test_translate_to_permit_bounds_is_pure_and_exact():
    request = ACPCheckoutRequest(
        intent_id="intent-translate-1",
        line_items=[
            {
                "name": "Widget",
                "sku": "W-1",
                "quantity": 2,
                "unit_amount": 25,
                "currency": "usd",
            },
            {
                "name": "Gadget",
                "quantity": 3,
                "unit_amount": 100,
                "currency": "usd",
            },
        ],
        spt_token="tok",
        merchant_domain="shop.example.com",
        client_total=350,
    )
    bounds = translate_to_permit_bounds(
        request,
        sponsor_wallet_id="spn-test",
        agent_wallet_id="agt-test",
        key_id="key-test",
    )
    # 350 cents at the default 1000 credits/$ rate.
    assert bounds.max_credits == Decimal("3500")
    assert bounds.aggregate_value_cap == Decimal("3500")
    assert bounds.allowed_tools == ["acp.checkout"]
    assert bounds.max_calls_per_tool == {"acp.checkout": 1}
    assert bounds.recipient_domain == "shop.example.com"
    assert bounds.issuer_wallet_id == "spn-test"
    assert bounds.subject_wallet_id == "agt-test"
    assert bounds.subject_key_id == "key-test"
    assert bounds.forbidden_fields == []


@pytest.mark.anyio
async def test_acp_checkout_end_to_end(client, spt_stub, clean_database):
    ctx = await provision_agent_wallet(client)
    resp = await client.post(
        checkout_url(ctx),
        json=checkout_body("intent-e2e-1"),
        headers=ctx["agent_headers"],
    )
    assert resp.status_code == 201, resp.text
    data = resp.json()
    assert data["order_id"] == "acp-intent-e2e-1"
    assert data["intent_id"] == "intent-e2e-1"
    assert data["status"] == "settled"
    # Exact string: 50 cents must render as "0.50", never "0.5".
    assert data["derived_total"] == "0.50"

    # Exactly one outbound charge, with the server-derived amount and the
    # wallet-scoped, order-derived Stripe idempotency key.
    assert len(spt_stub) == 1
    assert spt_stub[0]["amount_minor"] == 50
    assert spt_stub[0]["currency"] == "usd"
    assert (
        spt_stub[0]["idempotency_key"] == f"acp-intent-e2e-1:{ctx['agent_wallet_id']}"
    )

    # The permit carries the exact v2 bounds the checkout was translated to.
    permit = await get_permit_service().get_permit(data["permit_id"])
    assert permit is not None
    assert permit.issuer_wallet_id == ctx["sponsor_wallet_id"]
    assert permit.subject_wallet_id == ctx["agent_wallet_id"]
    assert permit.subject_key_id == ctx["key_id"]
    assert permit.allowed_tools == ["acp.checkout"]
    assert permit.max_credits == Decimal("500")
    assert permit.max_calls_per_tool == {"acp.checkout": 1}
    assert permit.aggregate_value_cap == Decimal("500")
    assert permit.recipient_domain == "merchant.example.com"
    # The reservation consumed the whole single-use budget.
    assert permit.spent_credits == Decimal("500")

    # The receipt exists and its Ed25519 signature verifies.
    verify = await client.post(
        "/v1/receipts/verify",
        json={"receipt_id": data["receipt_id"]},
        headers=ctx["agent_headers"],
    )
    assert verify.status_code == 200, verify.text
    verdict = verify.json()
    assert verdict["valid"] is True
    receipt = verdict["receipt"]
    assert receipt["permit_id"] == data["permit_id"]
    assert receipt["tool"] == "acp.checkout"
    assert receipt["outcome"] == "success"
    assert receipt["audit_event_id"] == data["audit_event_id"]
    assert Decimal(receipt["credits_charged"]) == Decimal("500")
    assert receipt["ledger_entry_id"] is None  # no real ledger writes

    # The order id is bound into a chained audit event, and the router's
    # governance event is indexed under the SAME request key — one checkout,
    # one request_id across governance and settlement evidence.
    events = await list_audit_events(request_id=data["order_id"])
    assert {e.event for e in events} == {
        "acp_checkout_settled",
        "billing.acp_checkout",
    }
    settled_events = [e for e in events if e.event == "acp_checkout_settled"]
    assert len(settled_events) == 1
    event = settled_events[0]
    assert event.event_id == data["audit_event_id"]
    assert event.wallet_id == ctx["agent_wallet_id"]
    assert event.tool == "acp.checkout"
    assert event.metadata["order_id"] == data["order_id"]
    assert event.metadata["intent_id"] == "intent-e2e-1"
    assert event.metadata["merchant_domain"] == "merchant.example.com"
    assert event.metadata["stripe_payment_intent_id"] == "pi_acp_1"
    assert Decimal(event.metadata["credits"]) == Decimal("500")
    assert event.metadata["permit_id"] == data["permit_id"]

    # ...and the wallet's tamper-evident chain verifies end to end.
    chain = await client.post(
        "/v1/audit/verify-chain", json={}, headers=ctx["agent_headers"]
    )
    assert chain.status_code == 200
    chain_verdict = chain.json()
    assert chain_verdict["valid"] is True, chain_verdict
    assert chain_verdict["checked_events"] >= 1


@pytest.mark.anyio
async def test_acp_checkout_end_to_end_latency_budget(client, spt_stub, clean_database):
    """Median service-level checkout latency stays within the selected budget."""
    ctx = await provision_agent_wallet(client)
    adapter = get_acp_commerce_adapter()

    def make_request(intent_id: str) -> ACPCheckoutRequest:
        return ACPCheckoutRequest(**checkout_body(intent_id))

    async def run(intent_id: str):
        return await adapter.execute_checkout(
            make_request(intent_id),
            sponsor_wallet_id=ctx["sponsor_wallet_id"],
            agent_wallet_id=ctx["agent_wallet_id"],
            key_id=ctx["key_id"],
        )

    # One warm-up so first-use costs (key publication, connection setup) do
    # not land in the measured samples.
    await run("intent-perf-warmup")

    samples: list[float] = []
    for index in range(10):
        started = time.perf_counter()
        result = await run(f"intent-perf-{index}")
        samples.append(time.perf_counter() - started)
        assert result.status == "settled"

    # Median rather than max limits sensitivity to a single scheduling blip.
    # The default and the separate trust gate enforce 45 ms; ordinary CI uses
    # 55 ms for shared-runner noise through the existing environment override.
    budget_s = float(os.environ.get("ACP_CHECKOUT_MEDIAN_BUDGET_S", "0.045"))
    assert statistics.median(samples) < budget_s, samples


@pytest.mark.anyio
async def test_acp_checkout_reads_each_wallet_pair_and_receipt_permit_once(
    client, spt_stub, clean_database
):
    from sqlalchemy import event as sql_event

    from app.db.database import get_engine
    from app.services.receipts import permit_digest_for_permit_id

    ctx = await provision_agent_wallet(client)
    engine = get_engine().sync_engine
    wallet_reads = 0
    pre_charge_permit_reads = 0
    settled_permit_reads = 0
    post_charge_owner_reads = 0
    guard_deletes = 0

    def observe(conn, cursor, statement, parameters, context, executemany):
        nonlocal wallet_reads, pre_charge_permit_reads
        nonlocal settled_permit_reads, post_charge_owner_reads, guard_deletes
        sql = " ".join(statement.lower().split())
        if " from wallets " in sql:
            wallet_reads += 1
        if not spt_stub and " from permits " in sql:
            pre_charge_permit_reads += 1
        if spt_stub and " from permits " in sql:
            settled_permit_reads += 1
        if spt_stub and " from idempotency_records " in sql:
            if (
                sql.startswith("delete from idempotency_records ")
                and "select " not in sql
            ):
                guard_deletes += 1
            else:
                post_charge_owner_reads += 1

    sql_event.listen(engine, "before_cursor_execute", observe)
    try:
        response = await get_acp_commerce_adapter().execute_checkout(
            ACPCheckoutRequest(**checkout_body("intent-read-count")),
            sponsor_wallet_id=ctx["sponsor_wallet_id"],
            agent_wallet_id=ctx["agent_wallet_id"],
            key_id=ctx["key_id"],
        )
    finally:
        sql_event.remove(engine, "before_cursor_execute", observe)

    assert response.status == "settled"
    assert len(spt_stub) == 1
    # One tenant query and a fresh funding query, each for both wallets.
    assert wallet_reads == 2
    # Only the locked authorization read, no mint or reservation refresh.
    assert pre_charge_permit_reads == 1
    # The receipt's action binding and artifact digest use one permit read.
    assert settled_permit_reads == 1
    # Charge and replay writes use the row id obtained before settlement.
    assert post_charge_owner_reads == 0
    assert guard_deletes == 1
    receipt = await get_receipt_service().get_receipt(response.receipt_id)
    assert receipt is not None and receipt.permit_digest is not None
    assert receipt.permit_digest == await permit_digest_for_permit_id(
        response.permit_id
    )


@pytest.mark.anyio
async def test_acp_mint_rechecks_the_signer_in_the_funding_transaction(
    spt_stub, crash_recovery_ctx
):
    from sqlalchemy import event as sql_event

    from app.db.database import get_engine
    from app.services.signing_keys import SigningKeyError, get_signing_key_service

    adapter = crash_recovery_ctx["adapter"]
    kwargs = crash_recovery_ctx["kwargs"]
    signer = get_signing_key_service()
    key = await signer.ensure_active_key()
    engine = get_engine().sync_engine
    transactions = []

    def observe(conn, cursor, statement, parameters, context, executemany):
        sql = " ".join(statement.lower().split())
        if (
            " from wallets " in sql
            and "wallets.balance" in sql
            or " from signing_keys " in sql
            or sql.startswith("insert into permits ")
        ):
            transactions.append(conn.get_transaction())

    sql_event.listen(engine, "before_cursor_execute", observe)
    try:
        result = await adapter.execute_checkout(
            ACPCheckoutRequest(**checkout_body("intent-active-key")), **kwargs
        )
    finally:
        sql_event.remove(engine, "before_cursor_execute", observe)
    assert result.status == "settled"
    assert transactions[0] is not None
    assert transactions[0] is transactions[1] is transactions[2]

    # A second checkout must resolve the current registry state again.
    await signer.retire_key_metadata(key.key_id)
    with pytest.raises(SigningKeyError, match="signing_key_retired"):
        await adapter.execute_checkout(
            ACPCheckoutRequest(**checkout_body("intent-retired-key")), **kwargs
        )
    assert len(spt_stub) == 1
    assert (
        await get_permit_service().list_permits(wallet_id=kwargs["agent_wallet_id"])
    )[1] == 1


@pytest.fixture
async def racing_preparer(monkeypatch):
    """Pause a real begin after its empty lookup, before its insert commits."""
    from sqlalchemy.ext.asyncio import AsyncSession

    commit = AsyncSession.commit
    looked_up = asyncio.Event()
    resume = asyncio.Event()
    task = None

    async def pause_first(session):
        if not looked_up.is_set():
            looked_up.set()
            await resume.wait()
        await commit(session)

    async def start(**fields):
        nonlocal task
        with monkeypatch.context() as patch:
            patch.setattr(AsyncSession, "commit", pause_first)
            task = asyncio.create_task(
                get_idempotency_service().begin_with_record(**fields)
            )
            await asyncio.wait_for(looked_up.wait(), timeout=5)

        async def finish():
            resume.set()
            return await task

        return finish

    try:
        yield start
    finally:
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.anyio
@pytest.mark.parametrize("failure", ["settled", "timeout", "post_checkpoint"])
async def test_acp_dispatch_survives_deleted_owner_before_settlement(
    spt_stub, monkeypatch, crash_recovery_ctx, failure
):
    """An out-of-band deletion cannot authorize a new provider call."""
    from app.db.database import get_session_factory

    kwargs = crash_recovery_ctx["kwargs"]
    adapter = crash_recovery_ctx["adapter"]
    request = ACPCheckoutRequest(**checkout_body("intent-missing-live"))
    coords = dict(
        wallet_id=kwargs["agent_wallet_id"],
        endpoint=ACP_CHECKOUT_ENDPOINT,
        idempotency_key=request.intent_id,
    )
    service = get_idempotency_service()
    charge = StripeIntegration.charge_shared_payment_token
    mark = service.mark_charged
    reached = asyncio.Event()
    resume = asyncio.Event()

    async def slow_charge(self, **fields):
        result = await charge(self, **fields)
        if failure != "post_checkpoint" and not reached.is_set():
            reached.set()
            await resume.wait()
            if failure == "timeout":
                raise TimeoutError("response lost")
        return result

    async def slow_mark(**fields):
        await mark(**fields)
        if failure == "post_checkpoint" and not reached.is_set():
            reached.set()
            await resume.wait()
            raise RuntimeError("checkpoint acknowledgement lost")

    monkeypatch.setattr(StripeIntegration, "charge_shared_payment_token", slow_charge)
    monkeypatch.setattr(service, "mark_charged", slow_mark)
    task = asyncio.create_task(adapter.execute_checkout(request, **kwargs))
    try:
        await asyncio.wait_for(reached.wait(), timeout=5)
        original = await service.get_record(**coords)
        internal = coords | {"endpoint": ACP_LOST_SETTLEMENT_ENDPOINT}
        before = await service.get_record(**internal)
        assert await service.reconcile_stuck_records(idle_seconds=0) == (0, 1)
        async with get_session_factory()() as session:
            await session.delete(original)
            await session.commit()
        # Retry while the first provider call or its acknowledgement is pending.
        result = (
            await asyncio.gather(
                adapter.execute_checkout(request, **kwargs), return_exceptions=True
            )
        )[0]
    finally:
        resume.set()
        outcome = (await asyncio.gather(task, return_exceptions=True))[0]
    assert len(spt_stub) == 1
    assert before is not None
    assert before.record_id == f"lost-{original.record_id}"
    assert before.request_hash == original.request_hash
    assert before.response_reference == original.response_reference
    assert before.ledger_entry_id == (
        "pi_acp_1" if failure == "post_checkpoint" else None
    )
    assert (
        isinstance(result, ACPBridgeError) and result.reason == "acp_intent_in_progress"
    )
    assert (
        isinstance(outcome, ACPBridgeError)
        and outcome.reason == "acp_intent_in_progress"
    )
    assert await service.get_record(**coords) is None
    claim = await service.get_record(**internal)
    assert claim.record_id == before.record_id
    assert claim.request_hash == original.request_hash
    assert claim.response_reference == original.response_reference
    assert claim.ledger_entry_id == (None if failure == "timeout" else "pi_acp_1")
    assert not await service.abandon(**internal, expected_record_id=claim.record_id)
    assert await service.reconcile_stuck_records(idle_seconds=0) == (0, 1)
    for body in (
        checkout_body(request.intent_id),
        checkout_body(request.intent_id, merchant_domain="other.example.com"),
    ):
        with pytest.raises(ACPBridgeError, match="acp_intent_in_progress"):
            await adapter.execute_checkout(ACPCheckoutRequest(**body), **kwargs)
    assert len(spt_stub) == 1
    assert (await get_receipt_service().list_receipts())[1] == 0
    permits, count = await get_permit_service().list_permits(
        wallet_id=kwargs["agent_wallet_id"]
    )
    assert count == 1 and permits[0].spent_credits == permits[0].max_credits > 0


@pytest.mark.anyio
async def test_acp_independent_charge_evidence_when_checkpoint_and_audit_fail(
    spt_stub, monkeypatch, crash_recovery_ctx
):
    kwargs = crash_recovery_ctx["kwargs"]
    adapter = crash_recovery_ctx["adapter"]
    request = ACPCheckoutRequest(**checkout_body("intent-unrecorded"))
    service = get_idempotency_service()
    coords = dict(
        wallet_id=kwargs["agent_wallet_id"],
        endpoint=ACP_CHECKOUT_ENDPOINT,
        idempotency_key=request.intent_id,
    )

    async def fail(**kwargs):
        raise RuntimeError("induced storage error")

    with monkeypatch.context() as patch:
        patch.setattr(service, "mark_charged", fail)
        patch.setattr("app.services.acp_bridge.record_audit_event", fail)
        with pytest.raises(ACPBridgeError, match="acp_intent_in_progress"):
            await adapter.execute_checkout(request, **kwargs)
    original = await service.get_record(**coords)
    assert original.ledger_entry_id is None
    evidence = await service.get_record(
        **(coords | {"endpoint": ACP_LOST_SETTLEMENT_ENDPOINT})
    )
    assert evidence is not None and evidence.ledger_entry_id == "pi_acp_1"
    assert evidence.response_reference == original.response_reference
    assert SPT_TOKEN not in evidence.model_dump_json()
    assert await service.reconcile_stuck_records(idle_seconds=0) == (0, 1)
    await _backdate_intent_record(
        request.intent_id, wallet_id=kwargs["agent_wallet_id"]
    )
    with pytest.raises(ACPBridgeError, match="acp_intent_in_progress"):
        await adapter.execute_checkout(request, **kwargs)
    assert len(spt_stub) == 1
    assert (await get_receipt_service().list_receipts())[1] == 0
    permits, count = await get_permit_service().list_permits(
        wallet_id=kwargs["agent_wallet_id"]
    )
    assert count == 1 and permits[0].spent_credits == permits[0].max_credits > 0


@pytest.mark.anyio
async def test_acp_dispatch_rollback_leaves_preparer_retryable(
    spt_stub, monkeypatch, crash_recovery_ctx
):
    from app.services.idempotency import IdempotencyInProgressError

    kwargs = crash_recovery_ctx["kwargs"]
    wallet_id = kwargs["agent_wallet_id"]
    adapter = crash_recovery_ctx["adapter"]
    request = ACPCheckoutRequest(**checkout_body("intent-claim-abort"))
    service = get_idempotency_service()
    claim = service.claim_acp_dispatch
    coords = dict(wallet_id=wallet_id, idempotency_key=request.intent_id)

    async def abort_after_claim(session, **fields):
        await claim(session, **fields)
        await session.flush()
        raise IdempotencyInProgressError("induced rollback after dispatch claim")

    with monkeypatch.context() as patch:
        patch.setattr(service, "claim_acp_dispatch", abort_after_claim)
        with pytest.raises(ACPBridgeError, match="acp_intent_in_progress"):
            await adapter.execute_checkout(request, **kwargs)
    assert not spt_stub
    owner = await service.get_record(**coords, endpoint=ACP_CHECKOUT_ENDPOINT)
    assert owner.operation_kind == ACP_PREPARING and owner.response_reference is None
    assert (
        await service.get_record(**coords, endpoint=ACP_LOST_SETTLEMENT_ENDPOINT)
        is None
    )
    permits, count = await get_permit_service().list_permits(wallet_id=wallet_id)
    assert count == 1 and permits[0].spent_credits == 0

    await _backdate_intent_record(request.intent_id, wallet_id=wallet_id)
    settled = await adapter.execute_checkout(request, **kwargs)
    assert await adapter.execute_checkout(request, **kwargs) == settled
    assert len(spt_stub) == 1
    assert (
        await service.get_record(**coords, endpoint=ACP_LOST_SETTLEMENT_ENDPOINT)
        is None
    )
    assert await service.reconcile_stuck_records(idle_seconds=0) == (0, 0)


@pytest.mark.anyio
async def test_acp_late_checkpoint_cannot_modify_a_replacement_owner(
    client, spt_stub, clean_database, monkeypatch, racing_preparer
):
    ctx = await provision_agent_wallet(client)
    adapter = get_acp_commerce_adapter()
    service = get_idempotency_service()
    request = ACPCheckoutRequest(**checkout_body("intent-replaced"))
    coords = {
        "wallet_id": ctx["agent_wallet_id"],
        "endpoint": ACP_CHECKOUT_ENDPOINT,
        "idempotency_key": request.intent_id,
    }
    charge = StripeIntegration.charge_shared_payment_token
    owners = []

    finish = await racing_preparer(
        **coords, request_payload={}, operation_kind=ACP_PREPARING
    )

    async def replace_during_charge(self, **kwargs):
        original = await service.get_record(**coords)
        assert not await service.abandon(
            **coords, expected_record_id=original.record_id
        )
        assert not await service.abandon(**coords)
        # Normal cleanup can no longer remove a dispatched owner. Inject an
        # out-of-band deletion to exercise the late checkpoint safeguard.
        from app.db.database import get_session_factory

        async with get_session_factory()() as session:
            await session.delete(original)
            await session.commit()
        replacement = await finish()
        owners.extend([original.record_id, replacement.record_id])
        return await charge(self, **kwargs)

    monkeypatch.setattr(
        StripeIntegration, "charge_shared_payment_token", replace_during_charge
    )
    with pytest.raises(ACPBridgeError, match="acp_intent_in_progress"):
        await adapter.execute_checkout(
            request,
            sponsor_wallet_id=ctx["sponsor_wallet_id"],
            agent_wallet_id=ctx["agent_wallet_id"],
            key_id=ctx["key_id"],
        )
    assert len(spt_stub) == 1
    old_id, new_id = owners
    assert old_id != new_id
    events = await list_audit_events(request_id=f"acp-{request.intent_id}")
    assert [event.event for event in events] == ["acp_charge_owner_lost"]
    evidence = events[0]
    assert evidence.wallet_id == ctx["agent_wallet_id"]
    assert evidence.ok is False
    assert evidence.metadata["idempotency_record_id"] == old_id
    assert evidence.metadata["stripe_payment_intent_id"] == "pi_acp_1"
    assert evidence.metadata["stripe_payment_status"] == "succeeded"
    assert evidence.metadata["stripe_idempotency_key"] == spt_stub[0]["idempotency_key"]
    assert SPT_TOKEN not in json.dumps(evidence.metadata, default=str)
    permit = await get_permit_service().get_permit(evidence.metadata["permit_id"])
    assert permit.spent_credits == permit.max_credits
    # Late recovery and cleanup from the old checkout cannot finalize or
    # release the new owner's key either.
    await service.complete(
        **coords,
        expected_record_id=old_id,
        response_reference="old-receipt",
        response_json={"status": "settled"},
    )
    await adapter._abandon_intent(
        agent_wallet_id=ctx["agent_wallet_id"],
        intent_id=request.intent_id,
        record_id=old_id,
    )
    owner = await service.get_record(**coords)
    assert owner is not None and owner.record_id == new_id
    assert owner.ledger_entry_id is None
    assert owner.response_json is None
    assert owner.response_reference is None


@pytest.mark.anyio
@pytest.mark.parametrize("replaced", [False, True])
async def test_acp_lost_charge_checkpoint_survives_unsigned_audit(
    spt_stub, monkeypatch, crash_recovery_ctx, replaced, racing_preparer
):
    from datetime import timedelta
    from app.db.database import get_session_factory
    from app.services import permits as permit_module
    from app.services.idempotency import IdempotencyInProgressError

    adapter = crash_recovery_ctx["adapter"]
    kwargs = crash_recovery_ctx["kwargs"]
    request = ACPCheckoutRequest(**checkout_body("intent-missing-owner"))
    service = get_idempotency_service()
    coords = dict(
        wallet_id=kwargs["agent_wallet_id"],
        endpoint=ACP_CHECKOUT_ENDPOINT,
        idempotency_key=request.intent_id,
    )
    charge = StripeIntegration.charge_shared_payment_token
    owners = []

    if replaced:
        finish = await racing_preparer(
            **coords,
            request_payload=adapter._idempotency_payload(request, **kwargs),
            operation_kind=ACP_PREPARING,
        )

    async def remove_owner(self, **fields):
        original = await service.get_record(**coords)
        owners.append(original)
        async with get_session_factory()() as session:
            await session.delete(original)
            await session.commit()
        if replaced:
            await finish()
        return await charge(self, **fields)

    async def unsigned(**fields):
        raise RuntimeError("induced audit signing failure")

    with monkeypatch.context() as patch:
        patch.setattr(StripeIntegration, "charge_shared_payment_token", remove_owner)
        patch.setattr("app.services.acp_bridge.record_audit_event", unsigned)
        with pytest.raises(ACPBridgeError, match="acp_intent_in_progress"):
            await adapter.execute_checkout(request, **kwargs)
    assert len(spt_stub) == 1
    assert await list_audit_events(request_id=f"acp-{request.intent_id}") == []

    if replaced:
        await _backdate_intent_record(request.intent_id, wallet_id=coords["wallet_id"])
    replacement = await service.get_record(**coords)
    with pytest.raises(ACPBridgeError, match="acp_intent_in_progress"):
        await adapter.execute_checkout(request, **kwargs)
    assert len(spt_stub) == 1
    assert await service.get_record(**coords) == replacement
    assert (await get_receipt_service().list_receipts())[1] == 0

    pending = await service.get_record(
        **(coords | {"endpoint": ACP_LOST_SETTLEMENT_ENDPOINT})
    )
    original = owners[0]
    assert pending.record_id == f"lost-{original.record_id}"
    assert pending.request_hash == original.request_hash
    assert pending.response_reference == original.response_reference
    assert pending.ledger_entry_id == "pi_acp_1"
    assert pending.response_json is None and SPT_TOKEN not in pending.model_dump_json()
    assert await service.reconcile_stuck_records(idle_seconds=0) == (
        0,
        1 + int(replaced),
    )
    if replaced:
        # The replacement began before the handoff. Neither an outstanding
        # dispatch claim nor a stale cleanup can move that owner afterward.
        assert not await service.abandon(
            **coords, expected_record_id=replacement.record_id
        )
        async with get_session_factory()() as session:
            with pytest.raises(IdempotencyInProgressError):
                await service.claim_acp_dispatch(
                    session,
                    wallet_id=coords["wallet_id"],
                    intent_id=request.intent_id,
                    record_id=replacement.record_id,
                    permit_id=original.response_reference,
                )
        assert await service.get_record(**coords) == replacement
    after_expiry = permit_module.utc_now() + timedelta(days=2)
    monkeypatch.setattr(permit_module, "utc_now", lambda: after_expiry)
    assert await get_permit_service().reconcile_budgets() == 0
    held = await get_permit_service().get_permit(original.response_reference)
    assert held.spent_credits == held.max_credits > 0


@pytest.mark.anyio
async def test_acp_rechecks_funding_after_tenant_check(
    client, spt_stub, clean_database, monkeypatch
):
    from app.db.database import get_session_factory
    from app.db.models import WalletModel
    from app.services import demo_tenant_boundary

    ctx = await provision_agent_wallet(client)
    check = demo_tenant_boundary.enforce_permit_bounds

    async def spend_after_check(request, auth):
        await check(request, auth)
        async with get_session_factory()() as session:
            subject = await session.get(WalletModel, request.subject_wallet_id)
            assert subject.balance >= request.max_credits
            subject.balance = Decimal("0")
            await session.commit()

    monkeypatch.setattr(
        demo_tenant_boundary, "enforce_permit_bounds", spend_after_check
    )
    with pytest.raises(ACPBridgeError, match="permit_budget_exceeds_wallet_balance"):
        await get_acp_commerce_adapter().execute_checkout(
            ACPCheckoutRequest(**checkout_body("intent-funding-changed")),
            sponsor_wallet_id=ctx["sponsor_wallet_id"],
            agent_wallet_id=ctx["agent_wallet_id"],
            key_id=ctx["key_id"],
        )
    assert spt_stub == []


@pytest.mark.anyio
async def test_acp_rechecks_funding_after_signer_bootstrap(
    spt_stub, crash_recovery_ctx, monkeypatch
):
    from app.db.database import get_session_factory
    from app.db.models import WalletModel
    from app.services.signing_keys import get_signing_key_service

    kwargs = crash_recovery_ctx["kwargs"]
    wallet_id = kwargs["agent_wallet_id"]
    signer = get_signing_key_service()
    lookup = signer.configured_key_for_signing
    ensure = signer.ensure_active_key
    bootstrapped = False

    async def first_lookup(*, session, hold_for_mint):
        assert hold_for_mint
        monkeypatch.setattr(signer, "configured_key_for_signing", lookup)
        return None  # Simulate a cold registry on the checkout connection.

    async def spend_during_bootstrap():
        nonlocal bootstrapped
        key = await ensure()
        if not bootstrapped:
            async with get_session_factory()() as session:
                subject = await session.get(WalletModel, wallet_id)
                assert subject.balance > 0
                subject.balance = Decimal("0")
                await session.commit()
            bootstrapped = True
        return key

    monkeypatch.setattr(signer, "configured_key_for_signing", first_lookup)
    monkeypatch.setattr(signer, "ensure_active_key", spend_during_bootstrap)
    with pytest.raises(ACPBridgeError, match="permit_budget_exceeds_wallet_balance"):
        await crash_recovery_ctx["adapter"].execute_checkout(
            ACPCheckoutRequest(**checkout_body("intent-bootstrap-spend")), **kwargs
        )
    assert bootstrapped
    assert spt_stub == []
    assert (await get_permit_service().list_permits(wallet_id=wallet_id))[1] == 0


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("configured", "active"),
    [
        ("", ""),
        (" ", " "),
        ("offline-acp", None),
        ("", "offline-acp"),
        ("offline-acp", "old-offline-acp"),
        (" offline-acp", " offline-acp"),
    ],
)
async def test_acp_missing_payment_configuration_is_retryable_before_mint(
    client, spt_stub, clean_database, monkeypatch, configured, active
):
    ctx = await provision_agent_wallet(client)
    wallet_id = ctx["agent_wallet_id"]
    body = checkout_body("intent-configuration")

    async def post():
        return await client.post(
            checkout_url(ctx), json=body, headers=ctx["agent_headers"]
        )

    with monkeypatch.context() as patch:
        patch.setattr(get_settings(), "STRIPE_SECRET_KEY", configured)
        patch.setattr("app.services.stripe_integration.stripe.api_key", active)
        refused = await post()
    assert refused.status_code == 503
    assert refused.json()["detail"]["error"] == "payments_not_configured"
    assert not spt_stub
    assert (await get_permit_service().list_permits(wallet_id=wallet_id))[1] == 0
    for endpoint in (ACP_CHECKOUT_ENDPOINT, ACP_LOST_SETTLEMENT_ENDPOINT):
        assert (
            await get_idempotency_service().get_record(
                wallet_id=wallet_id,
                endpoint=endpoint,
                idempotency_key=body["intent_id"],
            )
            is None
        )

    settled = await post()
    assert settled.status_code == 201
    # Reading the stored result needs no provider credentials.
    monkeypatch.setattr(get_settings(), "STRIPE_SECRET_KEY", "")
    monkeypatch.setattr("app.services.stripe_integration.stripe.api_key", None)
    replay = await post()
    assert replay.status_code == 201 and replay.json() == settled.json()
    assert len(spt_stub) == 1


@pytest.mark.anyio
async def test_acp_duplicate_intent_id_does_not_double_charge(
    client, spt_stub, clean_database
):
    ctx = await provision_agent_wallet(client)
    body = checkout_body("intent-dup-1")

    first = await client.post(
        checkout_url(ctx), json=body, headers=ctx["agent_headers"]
    )
    assert first.status_code == 201, first.text
    first_data = first.json()
    permit_before = await get_permit_service().get_permit(first_data["permit_id"])
    assert permit_before is not None

    second = await client.post(
        checkout_url(ctx), json=body, headers=ctx["agent_headers"]
    )
    assert second.status_code == 201, second.text
    second_data = second.json()

    # The replay returns the ORIGINAL checkout result in full.
    assert second_data["order_id"] == first_data["order_id"]
    assert second_data["permit_id"] == first_data["permit_id"]
    assert second_data["receipt_id"] == first_data["receipt_id"]
    assert second_data["audit_event_id"] == first_data["audit_event_id"]

    # The SPT rail was hit exactly once, no second permit budget was
    # consumed, and no second receipt exists.
    assert len(spt_stub) == 1
    permit_after = await get_permit_service().get_permit(first_data["permit_id"])
    assert permit_after is not None
    assert permit_after.spent_credits == permit_before.spent_credits
    _, receipts_total = await get_receipt_service().list_receipts(
        wallet_id=ctx["agent_wallet_id"]
    )
    assert receipts_total == 1


@pytest.mark.anyio
async def test_acp_same_intent_different_body_is_rejected(
    client, spt_stub, clean_database
):
    """Reusing a settled intent id with a different cart is a 409 conflict —
    the original checkout is neither replayed for the new body nor
    re-charged."""
    ctx = await provision_agent_wallet(client)
    first = await client.post(
        checkout_url(ctx),
        json=checkout_body("intent-conflict-1"),
        headers=ctx["agent_headers"],
    )
    assert first.status_code == 201, first.text
    assert len(spt_stub) == 1

    # Same intent id, larger cart: the idempotency request hash differs.
    conflicting = checkout_body("intent-conflict-1", quantity=3, client_total=75)
    second = await client.post(
        checkout_url(ctx), json=conflicting, headers=ctx["agent_headers"]
    )
    assert second.status_code == 409, second.text
    assert second.json()["detail"]["error"] == "acp_intent_conflict"

    # The settlement rail was hit exactly once, by the original checkout.
    assert len(spt_stub) == 1


@pytest.mark.anyio
async def test_acp_client_total_mismatch_rejected(client, spt_stub, clean_database):
    ctx = await provision_agent_wallet(client)
    # Off by one cent from the derived 50: must be refused outright.
    resp = await client.post(
        checkout_url(ctx),
        json=checkout_body("intent-mismatch-1", client_total=51),
        headers=ctx["agent_headers"],
    )
    assert resp.status_code == 400
    assert resp.json()["detail"]["error"] == "acp_total_mismatch"

    # Nothing happened: no Stripe call, no permit, no receipt.
    assert spt_stub == []
    _, permits_total = await get_permit_service().list_permits(
        wallet_id=ctx["agent_wallet_id"]
    )
    assert permits_total == 0
    _, receipts_total = await get_receipt_service().list_receipts(
        wallet_id=ctx["agent_wallet_id"]
    )
    assert receipts_total == 0


@pytest.mark.anyio
async def test_acp_checkout_exceeding_wallet_balance_rejected(
    client, spt_stub, clean_database
):
    """A derived total beyond the agent wallet's balance is refused before
    any permit is minted or the settlement rail is touched."""
    ctx = await provision_agent_wallet(client)
    # provision_agent_wallet funds the agent wallet with 1000 budget credits
    # = 100 cents at the default 1000 credits/$ rate; 101 cents overruns it.
    body = checkout_body(
        "intent-overrun-1", quantity=1, unit_amount=101, client_total=101
    )
    resp = await client.post(checkout_url(ctx), json=body, headers=ctx["agent_headers"])
    assert resp.status_code == 400, resp.text
    assert resp.json()["detail"]["error"] == "permit_budget_exceeds_wallet_balance"

    # Nothing moved: no Stripe call, no permit reserved.
    assert spt_stub == []
    _, permits_total = await get_permit_service().list_permits(
        wallet_id=ctx["agent_wallet_id"]
    )
    assert permits_total == 0


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("quantity", "unit_amount", "reason"),
    [
        # $0: a zero credit budget, which no permit may carry.
        (1, 0, "max_credits_must_be_positive"),
        # 1e11 cents -> 1e12 credits: more whole digits than the permit's
        # Numeric(20, 8) budget column (or any wallet balance) can hold.
        (10_000, 10_000_000, None),
    ],
    ids=["zero-total", "beyond-storage"],
)
async def test_acp_checkout_outside_permit_bounds_is_refused_and_frees_intent(
    client, spt_stub, clean_database, quantity, unit_amount, reason
):
    """A derived budget no permit can carry is a clean 400, never a 500.

    The intent id is released (a retry is refused the same way, not left
    ``acp_intent_in_progress``), nothing is minted, and the settlement rail
    is never touched.
    """
    ctx = await provision_agent_wallet(client)
    total = quantity * unit_amount
    body = checkout_body(
        "intent-bounds-1",
        quantity=quantity,
        unit_amount=unit_amount,
        client_total=total,
    )
    errors = []
    for _ in range(2):
        resp = await client.post(
            checkout_url(ctx), json=body, headers=ctx["agent_headers"]
        )
        assert resp.status_code == 400, resp.text
        errors.append(resp.json()["detail"]["error"])
    assert errors[0] == errors[1]
    if reason is not None:
        assert errors[0] == reason

    assert spt_stub == []
    _, permits_total = await get_permit_service().list_permits(
        wallet_id=ctx["agent_wallet_id"]
    )
    assert permits_total == 0


@pytest.mark.anyio
@pytest.mark.parametrize(("quantity", "price"), [(1, 1), (1, 49), (10, 10_000_000)])
async def test_acp_stripe_amount_bounds_before_dispatch(
    client, spt_stub, clean_database, quantity, price
):
    ctx = await provision_agent_wallet(client)
    wallet_id = ctx["agent_wallet_id"]
    intent = "intent-stripe-bounds"
    body = checkout_body(
        intent, quantity=quantity, unit_amount=price, client_total=quantity * price
    )

    async def post(payload):
        return await client.post(
            checkout_url(ctx), json=payload, headers=ctx["agent_headers"]
        )

    for _ in range(2):
        refused = await post(body)
        assert refused.status_code == 400
        assert refused.json()["detail"]["error"] == "invalid_acp_charge_amount"
    assert not spt_stub
    assert (await get_permit_service().list_permits(wallet_id=wallet_id))[1] == 0
    for endpoint in (ACP_CHECKOUT_ENDPOINT, ACP_LOST_SETTLEMENT_ENDPOINT):
        assert (
            await get_idempotency_service().get_record(
                wallet_id=wallet_id, endpoint=endpoint, idempotency_key=intent
            )
            is None
        )

    # Two 25-cent items meet the cart minimum. The rejected intent is reusable.
    corrected = checkout_body(intent)
    settled = await post(corrected)
    assert settled.status_code == 201
    assert (await post(corrected)).json() == settled.json()
    assert [charge["amount_minor"] for charge in spt_stub] == [50]


@pytest.mark.anyio
async def test_acp_rejects_malformed_checkouts(client, spt_stub, clean_database):
    ctx = await provision_agent_wallet(client)
    url = checkout_url(ctx)
    headers = ctx["agent_headers"]

    empty_items = checkout_body("intent-bad-empty")
    empty_items["line_items"] = []
    bad_intent = checkout_body("intent-bad-id")
    bad_intent["intent_id"] = "bad intent id!"
    malformed = [
        ("empty line_items", empty_items),
        ("zero quantity", checkout_body("intent-bad-q0", quantity=0)),
        ("negative quantity", checkout_body("intent-bad-qneg", quantity=-1)),
        (
            "negative unit_amount",
            checkout_body("intent-bad-amt", unit_amount=-5),
        ),
        ("unsupported currency", checkout_body("intent-bad-eur", currency="eur")),
        (
            "uppercase currency not folded",
            checkout_body("intent-bad-usd-upper", currency="USD"),
        ),
        (
            "domain with spaces",
            checkout_body("intent-bad-dom1", merchant_domain="not a domain!"),
        ),
        (
            "domain with scheme",
            checkout_body(
                "intent-bad-dom2",
                merchant_domain="https://merchant.example.com",
            ),
        ),
        (
            "single-label domain",
            checkout_body("intent-bad-dom3", merchant_domain="localhost"),
        ),
        (
            "leading-hyphen label",
            checkout_body("intent-bad-dom4", merchant_domain="-bad.example.com"),
        ),
        ("malformed intent id", bad_intent),
    ]
    for label, body in malformed:
        resp = await client.post(url, json=body, headers=headers)
        assert resp.status_code == 422, f"{label}: {resp.status_code} {resp.text}"

    # No malformed input reached the settlement rail or minted anything.
    assert spt_stub == []
    _, permits_total = await get_permit_service().list_permits(
        wallet_id=ctx["agent_wallet_id"]
    )
    assert permits_total == 0


@pytest.mark.anyio
async def test_acp_unauthorized_caller_rejected(client, spt_stub, clean_database):
    victim = await provision_agent_wallet(client)
    attacker = await provision_agent_wallet(client)

    # A wallet-scoped key from another tenant cannot check out against the
    # victim's agent wallet.
    resp = await client.post(
        checkout_url(victim),
        json=checkout_body("intent-auth-1"),
        headers=attacker["agent_headers"],
    )
    assert resp.status_code == 403
    assert resp.json()["detail"]["error"] == "wallet_access_denied"

    # A key that does own the agent wallet still cannot attribute permit
    # issuance to a sponsor that does not fund it.
    cross_sponsor_url = (
        "/v1/billing/acp/checkout"
        f"?sponsor_wallet_id={attacker['sponsor_wallet_id']}"
        f"&agent_wallet_id={victim['agent_wallet_id']}"
    )
    resp = await client.post(
        cross_sponsor_url,
        json=checkout_body("intent-auth-2"),
        headers=victim["agent_headers"],
    )
    assert resp.status_code == 403
    assert resp.json()["detail"]["error"] == "sponsor_wallet_access_denied"

    assert spt_stub == []
    _, permits_total = await get_permit_service().list_permits(
        wallet_id=victim["agent_wallet_id"]
    )
    assert permits_total == 0
    _, receipts_total = await get_receipt_service().list_receipts(
        wallet_id=victim["agent_wallet_id"]
    )
    assert receipts_total == 0


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("initial_status", "omit_received"),
    [("canceled", False), ("requires_action", False), ("requires_action", True)],
)
async def test_acp_cancellation_is_terminal_even_with_a_new_token(
    client, monkeypatch, clean_database, initial_status, omit_received
):
    ctx = await provision_agent_wallet(client)
    calls = []
    cancels = []
    cache = {}

    def create(*, idempotency_key, **params):
        calls.append(idempotency_key)
        # Stripe replays the original create response even if a later
        # cancellation changed the intent. Changing the token is a conflict.
        if idempotency_key in cache:
            original, response = cache[idempotency_key]
            if original != params:
                raise RuntimeError("idempotency_error")
            return response
        first = not cache
        response = {
            "id": f"pi_acp_{len(cache) + 1}",
            "status": initial_status if first else "succeeded",
            "amount": params["amount"],
            "amount_received": 0 if first else params["amount"],
            "currency": params["currency"],
        }
        if first and omit_received:
            del response["amount_received"]
        cache[idempotency_key] = (params, response)
        return response

    def cancel(payment_intent_id, **params):
        cancels.append(payment_intent_id)
        return {
            "id": payment_intent_id,
            "status": "canceled",
            "amount_received": 0,
            "amount": 50,
            "currency": "usd",
        }

    monkeypatch.setattr(
        "app.services.stripe_integration.stripe.PaymentIntent.create", create
    )
    monkeypatch.setattr(
        "app.services.stripe_integration.stripe.PaymentIntent.cancel", cancel
    )
    body = checkout_body("intent-canceled")

    async def post(data):
        return await client.post(
            checkout_url(ctx), json=data, headers=ctx["agent_headers"]
        )

    failed = await post(body)
    assert failed.status_code == 400
    assert failed.json()["detail"]["error"] == "acp_spt_charge_failed"
    assert "new intent_id" in failed.json()["detail"]["message"]
    assert (
        await get_idempotency_service().get_record(
            wallet_id=ctx["agent_wallet_id"],
            endpoint=ACP_LOST_SETTLEMENT_ENDPOINT,
            idempotency_key=body["intent_id"],
        )
        is None
    )
    await _backdate_intent_record(
        body["intent_id"], wallet_id=ctx["agent_wallet_id"], canceled=True
    )
    for token in (SPT_TOKEN, "spt_reissued"):
        retry = await post({**body, "spt_token": token})
        assert retry.status_code == 400 and retry.json() == failed.json()
    # Stripe eventually forgets its cache. Our local terminal result survives.
    saved = cache.copy()
    cache.clear()
    assert (await post(body)).json() == failed.json()
    cache.update(saved)
    conflict = await post({**body, "merchant_domain": "other.example.com"})
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["error"] == "acp_intent_conflict"
    assert len(calls) == 1
    assert cancels == (["pi_acp_1"] if initial_status == "requires_action" else [])
    permits, count = await get_permit_service().list_permits(
        wallet_id=ctx["agent_wallet_id"]
    )
    assert count == 1 and permits[0].spent_credits == Decimal("0")
    receipts, total = await get_receipt_service().list_receipts(
        wallet_id=ctx["agent_wallet_id"]
    )
    assert total == 1
    valid, _, receipt = await get_receipt_service().verify_receipt(
        receipts[0].receipt_id
    )
    assert valid and receipt is not None
    owner = await get_idempotency_service().get_record(
        wallet_id=ctx["agent_wallet_id"],
        endpoint=ACP_CHECKOUT_ENDPOINT,
        idempotency_key=body["intent_id"],
    )
    assert receipt.idempotency_record_id == owner.record_id
    assert receipt.permit_id == permits[0].permit_id == owner.response_reference
    assert receipt.key_id == ctx["key_id"] and receipt.tool == "acp.checkout"
    assert receipt.outcome == "denied" and receipt.reason_code == "acp_payment_canceled"
    assert receipt.credits_authorized == permits[0].max_credits
    assert receipt.credits_charged == 0 and receipt.ledger_entry_id is None
    assert receipt.request_hash == owner.request_hash
    response = json.loads(owner.response_json)
    assert response == {
        "status": "canceled",
        "payment_intent_id": "pi_acp_1",
        "amount_received": 0,
        "amount": body["client_total"],
        "currency": body["line_items"][0]["currency"],
    }
    assert receipt.response_hash == sha256_hex(response)
    assert SPT_TOKEN not in receipt.model_dump_json()
    failures = await list_audit_events(
        event="acp_checkout_charge_failed", request_id=f"acp-{body['intent_id']}"
    )
    assert len(failures) == 1 and failures[0].signature
    assert receipt.audit_event_id == failures[0].event_id
    assert await get_idempotency_service().reconcile_stuck_records(
        idle_seconds=300
    ) == (0, 0)

    # A separately authorized purchase uses a different business intent.
    purchase = await post(
        {**body, "intent_id": "intent-new", "spt_token": "spt_reissued"}
    )
    assert purchase.status_code == 201, purchase.text
    assert len(calls) == 2 and calls[0] != calls[1]


@pytest.mark.anyio
async def test_acp_missing_received_on_create_and_cancel_retains_reference(
    monkeypatch, crash_recovery_ctx
):
    kwargs = crash_recovery_ctx["kwargs"]
    request = ACPCheckoutRequest(**checkout_body("intent-missing-received"))
    adapter = crash_recovery_ctx["adapter"]
    wallet_id = kwargs["agent_wallet_id"]
    creates = []
    cancels = []

    def create(**params):
        creates.append(params["idempotency_key"])
        return {
            "id": "pi_acp_pending",
            "status": "requires_action",
            "amount": params["amount"],
            "currency": params["currency"],
        }

    def cancel(payment_intent_id, **params):
        cancels.append((payment_intent_id, params["idempotency_key"]))
        return {
            "id": payment_intent_id,
            "status": "canceled",
            "amount": 50,
            "currency": "usd",
        }

    async def fail_audit(**fields):
        raise RuntimeError("audit unavailable")

    monkeypatch.setattr(
        "app.services.stripe_integration.stripe.PaymentIntent.create", create
    )
    monkeypatch.setattr(
        "app.services.stripe_integration.stripe.PaymentIntent.cancel", cancel
    )
    monkeypatch.setattr("app.services.acp_bridge.record_audit_event", fail_audit)
    with pytest.raises(ACPBridgeError, match="acp_intent_in_progress"):
        await adapter.execute_checkout(request, **kwargs)
    await _backdate_intent_record(request.intent_id, wallet_id=wallet_id)
    with pytest.raises(ACPBridgeError, match="acp_intent_in_progress"):
        await adapter.execute_checkout(request, **kwargs)
    key = f"acp-{request.intent_id}:{wallet_id}"
    assert creates == [key]
    assert cancels == [("pi_acp_pending", f"{key}:cancel")]
    service = get_idempotency_service()
    guard = await service.get_record(
        wallet_id=wallet_id,
        endpoint=ACP_LOST_SETTLEMENT_ENDPOINT,
        idempotency_key=request.intent_id,
    )
    assert guard is not None and guard.ledger_entry_id == "pi_acp_pending"
    assert SPT_TOKEN not in guard.model_dump_json()
    assert await service.reconcile_stuck_records(idle_seconds=0) == (0, 1)
    permits, count = await get_permit_service().list_permits(wallet_id=wallet_id)
    assert count == 1 and permits[0].spent_credits == permits[0].max_credits > 0
    assert (await get_receipt_service().list_receipts())[1] == 0


@pytest.mark.anyio
@pytest.mark.parametrize("fault", ["audit", "receipt", "invalid_signature"])
async def test_acp_cancellation_requires_signed_evidence_before_budget_release(
    spt_stub, monkeypatch, crash_recovery_ctx, fault
):
    from app.services.signing_keys import SigningKeyError, get_signing_key_service

    kwargs = crash_recovery_ctx["kwargs"]
    wallet_id = kwargs["agent_wallet_id"]
    request = ACPCheckoutRequest(**checkout_body("intent-cancel-signing"))
    adapter = crash_recovery_ctx["adapter"]
    signer = get_signing_key_service()
    sign = signer.sign_payload_with_key_id
    charge = StripeIntegration.charge_shared_payment_token
    faults = []

    async def canceled(self, **fields):
        response = await charge(self, **fields)
        return {**response, "status": "canceled", "amount_received": 0}

    def fault_signing(payload, key_id):
        is_failure = payload.get("event") == "acp_checkout_charge_failed"
        is_receipt = payload.get("reason_code") == "acp_payment_canceled"
        if (fault == "audit" and is_failure) or (fault != "audit" and is_receipt):
            faults.append(fault)
            if fault == "invalid_signature":
                return sign({**payload, "outcome": "success"}, key_id)
            raise SigningKeyError("induced signing failure")
        return sign(payload, key_id)

    monkeypatch.setattr(StripeIntegration, "charge_shared_payment_token", canceled)
    with monkeypatch.context() as patch:
        patch.setattr(signer, "sign_payload_with_key_id", fault_signing)
        with pytest.raises(ACPBridgeError, match="acp_intent_in_progress"):
            await adapter.execute_checkout(request, **kwargs)
    assert faults == [fault]
    await _backdate_intent_record(request.intent_id, wallet_id=wallet_id)
    with pytest.raises(ACPBridgeError, match="acp_intent_in_progress"):
        await adapter.execute_checkout(request, **kwargs)
    service = get_idempotency_service()
    coords = dict(wallet_id=wallet_id, idempotency_key=request.intent_id)
    owner = await service.get_record(**coords, endpoint=ACP_CHECKOUT_ENDPOINT)
    marker = await service.get_record(**coords, endpoint=ACP_LOST_SETTLEMENT_ENDPOINT)
    assert owner.response_json is None
    assert marker.record_id == f"lost-{owner.record_id}"
    assert marker.ledger_entry_id == "pi_acp_1"
    assert marker.response_reference == owner.response_reference
    permits, count = await get_permit_service().list_permits(wallet_id=wallet_id)
    assert count == 1 and permits[0].spent_credits == permits[0].max_credits > 0
    assert (await get_receipt_service().list_receipts())[1] == 0
    assert await service.reconcile_stuck_records(idle_seconds=0) == (0, 1)
    assert len(spt_stub) == 1


@pytest.mark.anyio
@pytest.mark.parametrize("fault", ["missing", "altered"])
async def test_acp_canceled_replay_rechecks_original_signed_evidence(
    spt_stub, monkeypatch, crash_recovery_ctx, fault
):
    from app.db.database import get_session_factory
    from app.db.models import ReceiptModel

    kwargs = crash_recovery_ctx["kwargs"]
    request = ACPCheckoutRequest(**checkout_body("intent-cancel-corruption"))
    adapter = crash_recovery_ctx["adapter"]
    charge = StripeIntegration.charge_shared_payment_token

    async def canceled(self, **fields):
        response = await charge(self, **fields)
        return {**response, "status": "canceled", "amount_received": 0}

    monkeypatch.setattr(StripeIntegration, "charge_shared_payment_token", canceled)
    with pytest.raises(ACPBridgeError) as confirmed:
        await adapter.execute_checkout(request, **kwargs)
    assert confirmed.value.reason == "acp_spt_charge_failed"
    receipts, count = await get_receipt_service().list_receipts()
    assert count == 1
    async with get_session_factory()() as session:
        evidence = await session.get(ReceiptModel, receipts[0].receipt_id)
        if fault == "missing":
            await session.delete(evidence)
        else:
            evidence.signature = evidence.signature[::-1]
        await session.commit()
    with pytest.raises(ACPBridgeError, match="acp_intent_in_progress"):
        await adapter.execute_checkout(request, **kwargs)
    assert len(spt_stub) == 1


@pytest.mark.anyio
async def test_acp_cancel_commit_failure_keeps_owner_and_budget_together(
    spt_stub, monkeypatch, crash_recovery_ctx
):
    kwargs = crash_recovery_ctx["kwargs"]
    request = ACPCheckoutRequest.model_validate(checkout_body("intent-cancel-db"))
    adapter = crash_recovery_ctx["adapter"]
    service = get_idempotency_service()
    charge = StripeIntegration.charge_shared_payment_token

    async def canceled(self, **fields):
        response = await charge(self, **fields)
        return {**response, "status": "canceled", "amount_received": 0}

    cancel = service.complete_acp_cancellation

    async def fail_checkpoint(session, **fields):
        await cancel(session, **fields)
        await session.flush()
        raise RuntimeError("induced failure after permit and marker updates")

    monkeypatch.setattr(StripeIntegration, "charge_shared_payment_token", canceled)
    monkeypatch.setattr(service, "complete_acp_cancellation", fail_checkpoint)
    with pytest.raises(ACPBridgeError, match="acp_intent_in_progress"):
        await adapter.execute_checkout(request, **kwargs)
    wallet_id = kwargs["agent_wallet_id"]
    coords = dict(wallet_id=wallet_id, idempotency_key=request.intent_id)
    owner = await service.get_record(**coords, endpoint=ACP_CHECKOUT_ENDPOINT)
    marker = await service.get_record(**coords, endpoint=ACP_LOST_SETTLEMENT_ENDPOINT)
    assert marker is not None
    assert marker.record_id == f"lost-{owner.record_id}"
    assert marker.response_reference == owner.response_reference
    assert (await get_receipt_service().list_receipts())[1] == 0
    assert await service.reconcile_stuck_records(idle_seconds=0) == (0, 1)
    await _backdate_intent_record(request.intent_id, wallet_id=wallet_id)
    with pytest.raises(ACPBridgeError, match="acp_intent_in_progress"):
        await adapter.execute_checkout(request, **kwargs)
    assert len(spt_stub) == 1
    permits, count = await get_permit_service().list_permits(wallet_id=wallet_id)
    assert count == 1 and permits[0].spent_credits == permits[0].max_credits > 0
    assert await service.reconcile_stuck_records(idle_seconds=300) == (0, 1)


@pytest.mark.anyio
async def test_acp_unsettled_stripe_status_is_a_failure(
    client, monkeypatch, clean_database
):
    ctx = await provision_agent_wallet(client)

    async def _pending_charge(
        self, *, spt_token, amount_minor, currency, idempotency_key
    ):
        return {
            "payment_intent_id": "pi_acp_pending",
            "status": "requires_action",
            "amount_received": 0,
            "amount": amount_minor,
            "currency": currency,
        }

    cancels: list[dict[str, Any]] = []

    async def _fake_cancel(self, payment_intent_id, idempotency_key=None):
        cancels.append(
            {
                "payment_intent_id": payment_intent_id,
                "idempotency_key": idempotency_key,
            }
        )
        return {
            "payment_intent_id": payment_intent_id,
            "status": "canceled",
            "amount_received": 0,
            "amount": 50,
            "currency": "usd",
        }

    monkeypatch.setattr(
        StripeIntegration, "charge_shared_payment_token", _pending_charge
    )
    monkeypatch.setattr(StripeIntegration, "cancel_payment_intent", _fake_cancel)

    resp = await client.post(
        checkout_url(ctx),
        json=checkout_body("intent-pending-1"),
        headers=ctx["agent_headers"],
    )
    assert resp.status_code == 400
    assert resp.json()["detail"]["error"] == "acp_spt_charge_failed"

    permits, permits_total = await get_permit_service().list_permits(
        wallet_id=ctx["agent_wallet_id"]
    )
    assert permits_total == 1
    assert permits[0].spent_credits == Decimal("0")
    receipts, receipts_total = await get_receipt_service().list_receipts(
        wallet_id=ctx["agent_wallet_id"]
    )
    assert receipts_total == 1
    assert receipts[0].reason_code == "acp_payment_canceled"
    assert receipts[0].credits_charged == 0 and receipts[0].ledger_entry_id is None

    # Request cancellation of exactly this intent before it can settle.
    expected_stripe_key = f"acp-intent-pending-1:{ctx['agent_wallet_id']}"
    assert cancels == [
        {
            "payment_intent_id": "pi_acp_pending",
            "idempotency_key": f"{expected_stripe_key}:cancel",
        }
    ]

    # Uniform rule: every rollback after the charge attempt leaves evidence —
    # a definitively non-settled status included, since Stripe may still hold
    # a resolvable PaymentIntent under the recorded idempotency key. The
    # evidence also records the cancel outcome.
    events = await list_audit_events(request_id="acp-intent-pending-1")
    failures = [e for e in events if e.event == "acp_checkout_charge_failed"]
    assert len(failures) == 1
    assert failures[0].ok is False
    assert failures[0].metadata["stripe_idempotency_key"] == expected_stripe_key
    assert failures[0].metadata["stripe_payment_intent_id"] == "pi_acp_pending"
    assert failures[0].metadata["stripe_payment_status"] == "requires_action"
    assert failures[0].metadata["payment_intent_cancel"] == "canceled"
    assert receipts[0].audit_event_id == failures[0].event_id


@pytest.mark.anyio
async def test_acp_processing_stripe_status_fails_without_cancel_attempt(
    client, monkeypatch, clean_database
):
    """Processing can still settle. Keep the original owner and budget."""
    ctx = await provision_agent_wallet(client)

    async def _processing_charge(
        self, *, spt_token, amount_minor, currency, idempotency_key
    ):
        return {
            "payment_intent_id": "pi_acp_processing",
            "status": "processing",
            "amount": amount_minor,
            "currency": currency,
        }

    cancels: list[str] = []

    async def _fake_cancel(self, payment_intent_id, idempotency_key=None):
        cancels.append(payment_intent_id)
        return {
            "payment_intent_id": payment_intent_id,
            "status": "canceled",
            "amount_received": 0,
        }

    monkeypatch.setattr(
        StripeIntegration, "charge_shared_payment_token", _processing_charge
    )
    monkeypatch.setattr(StripeIntegration, "cancel_payment_intent", _fake_cancel)

    resp = await client.post(
        checkout_url(ctx),
        json=checkout_body("intent-processing-1"),
        headers=ctx["agent_headers"],
    )
    assert resp.status_code == 409
    assert resp.json()["detail"]["error"] == "acp_intent_in_progress"
    assert cancels == []  # never attempted

    # An unfinished payment must retain the reservation.
    permits, permits_total = await get_permit_service().list_permits(
        wallet_id=ctx["agent_wallet_id"]
    )
    assert permits_total == 1
    assert permits[0].spent_credits == permits[0].max_credits > 0
    _, receipts_total = await get_receipt_service().list_receipts(
        wallet_id=ctx["agent_wallet_id"]
    )
    assert receipts_total == 0

    events = await list_audit_events(request_id="acp-intent-processing-1")
    failures = [e for e in events if e.event == "acp_checkout_charge_failed"]
    assert len(failures) == 1
    assert failures[0].metadata["payment_intent_cancel"] == "not_cancelable"
    assert failures[0].metadata["stripe_payment_intent_id"] == "pi_acp_processing"
    assert failures[0].metadata["stripe_payment_status"] == "processing"


@pytest.mark.anyio
async def test_acp_ambiguous_charge_failure_leaves_audit_evidence(
    client, monkeypatch, clean_database
):
    """A transport-style failure (timeout/connection reset) after the charge
    was dispatched may hide money Stripe actually captured. Preserve the
    reservation and append an audit event carrying the Stripe idempotency key,
    so an orphaned charge is always discoverable from the audit chain."""
    ctx = await provision_agent_wallet(client)

    calls = []

    async def _transport_failure(
        self, *, spt_token, amount_minor, currency, idempotency_key
    ):
        calls.append(idempotency_key)
        raise RuntimeError("connection reset")

    monkeypatch.setattr(
        StripeIntegration, "charge_shared_payment_token", _transport_failure
    )

    resp = await client.post(
        checkout_url(ctx),
        json=checkout_body("intent-ambiguous-1"),
        headers=ctx["agent_headers"],
    )
    assert resp.status_code == 409
    assert resp.json()["detail"]["error"] == "acp_intent_in_progress"
    await _backdate_intent_record(
        "intent-ambiguous-1", wallet_id=ctx["agent_wallet_id"]
    )
    retry = await client.post(
        checkout_url(ctx),
        json=checkout_body("intent-ambiguous-1"),
        headers=ctx["agent_headers"],
    )
    assert retry.status_code == 409
    assert retry.json()["detail"]["error"] == "acp_intent_in_progress"
    assert len(calls) == 1

    # No receipt exists and the reservation remains held.
    permits, permits_total = await get_permit_service().list_permits(
        wallet_id=ctx["agent_wallet_id"]
    )
    assert permits_total == 1
    assert permits[0].spent_credits == permits[0].max_credits > 0
    _, receipts_total = await get_receipt_service().list_receipts(
        wallet_id=ctx["agent_wallet_id"]
    )
    assert receipts_total == 0

    # The failure is durable evidence, indexed under the SAME request
    # key a settlement would use and carrying everything needed to find a
    # possibly-orphaned Stripe charge — never the token.
    events = await list_audit_events(request_id="acp-intent-ambiguous-1")
    failures = [e for e in events if e.event == "acp_checkout_charge_failed"]
    assert len(failures) == 1
    failure = failures[0]
    assert failure.ok is False
    assert failure.wallet_id == ctx["agent_wallet_id"]
    assert failure.tool == "acp.checkout"
    assert failure.metadata["order_id"] == "acp-intent-ambiguous-1"
    assert failure.metadata["intent_id"] == "intent-ambiguous-1"
    assert failure.metadata["merchant_domain"] == "merchant.example.com"
    assert failure.metadata["derived_total_minor"] == 50
    assert failure.metadata["currency"] == "usd"
    assert (
        failure.metadata["stripe_idempotency_key"]
        == f"acp-intent-ambiguous-1:{ctx['agent_wallet_id']}"
    )
    assert failure.metadata["failure"] == "RuntimeError"
    assert SPT_TOKEN not in json.dumps(failure.metadata, default=str)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("source", "audit_down"),
    [
        ("missing_received", True),
        ("secret_response", False),
        ("malformed_status", False),
        ("stripe_object", True),
        ("stripe_object", False),
        ("stripe_string", False),
        ("secret", False),
        ("no_attachment", False),
    ],
)
async def test_acp_unconfirmed_reference_is_only_reconciliation_evidence(
    monkeypatch, crash_recovery_ctx, caplog, source, audit_down
):
    import stripe

    kwargs = crash_recovery_ctx["kwargs"]
    wallet = kwargs["agent_wallet_id"]
    adapter = crash_recovery_ctx["adapter"]
    request = ACPCheckoutRequest(**checkout_body("intent-provider-evidence"))
    calls = []
    reference = "pi_acp_unconfirmed"
    secret = f"{reference}_secret_{SPT_TOKEN}"

    def create(**params):
        calls.append(params["idempotency_key"])
        intent = {
            "id": reference,
            "object": "payment_intent",
            "status": "succeeded",
            "amount": params["amount"],
            "currency": params["currency"],
            "client_secret": secret,
        }
        if source == "missing_received":
            return intent
        if source == "secret_response":
            return {**intent, "id": secret, "amount_received": params["amount"]}
        if source == "malformed_status":
            return {**intent, "status": {"private": SPT_TOKEN}}
        attachment = {
            "stripe_object": intent,
            "stripe_string": reference,
            "secret": secret,
        }.get(source)
        raise stripe.APIError(
            SPT_TOKEN, json_body={"error": {"payment_intent": attachment}}
        )

    async def fail_audit(**fields):
        raise RuntimeError("audit unavailable")

    def unexpected_cancel(*args, **fields):
        pytest.fail("a reference cannot authorize cancellation")

    monkeypatch.setattr(stripe.PaymentIntent, "create", create)
    monkeypatch.setattr(stripe.PaymentIntent, "cancel", unexpected_cancel)
    if audit_down:
        monkeypatch.setattr("app.services.acp_bridge.record_audit_event", fail_audit)
    with pytest.raises(ACPBridgeError, match="acp_intent_in_progress"):
        await adapter.execute_checkout(request, **kwargs)
    await _backdate_intent_record(request.intent_id, wallet_id=wallet)
    with pytest.raises(ACPBridgeError, match="acp_intent_in_progress"):
        await adapter.execute_checkout(request, **kwargs)
    assert len(calls) == 1
    expected = (
        None if source in ("no_attachment", "secret", "secret_response") else reference
    )
    service = get_idempotency_service()
    coords = dict(wallet_id=wallet, idempotency_key=request.intent_id)
    guard = await service.get_record(**coords, endpoint=ACP_LOST_SETTLEMENT_ENDPOINT)
    owner = await service.get_record(**coords, endpoint=ACP_CHECKOUT_ENDPOINT)
    assert guard.ledger_entry_id == expected
    assert owner.ledger_entry_id is None and owner.response_json is None
    assert (
        SPT_TOKEN not in guard.model_dump_json() + owner.model_dump_json() + caplog.text
    )
    events = await list_audit_events(request_id=f"acp-{request.intent_id}")
    if audit_down:
        assert not events
    else:
        assert len(events) == 1 and events[0].event == "acp_checkout_charge_failed"
        assert events[0].metadata.get("stripe_payment_intent_id") == expected
        assert events[0].metadata["stripe_idempotency_key"] == calls[0]
        assert SPT_TOKEN not in json.dumps(events[0].metadata)
    permits, count = await get_permit_service().list_permits(wallet_id=wallet)
    assert count == 1 and permits[0].spent_credits == permits[0].max_credits > 0
    assert (await get_receipt_service().list_receipts())[1] == 0


@pytest.mark.anyio
async def test_charge_shared_payment_token_runs_stripe_io_off_the_event_loop(
    monkeypatch,
):
    """The real charge helper must offload the sync Stripe SDK call to a
    worker thread instead of blocking the event loop."""
    seen: dict[str, Any] = {}

    def _sync_create(**kwargs):
        seen["thread"] = threading.current_thread()
        seen["kwargs"] = kwargs
        return {
            "id": "pi_offload_1",
            "status": "succeeded",
            "amount": kwargs["amount"],
            "amount_received": kwargs["amount"],
            "currency": kwargs["currency"],
        }

    monkeypatch.setattr(
        "app.services.stripe_integration.stripe.PaymentIntent.create",
        _sync_create,
    )

    result = await StripeIntegration().charge_shared_payment_token(
        spt_token="tok_offload",
        amount_minor=50,
        currency="usd",
        idempotency_key="acp-intent-offload-1",
    )

    assert result == {
        "payment_intent_id": "pi_offload_1",
        "status": "succeeded",
        "amount": 50,
        "amount_received": 50,
        "currency": "usd",
    }
    # Idempotency-key passthrough semantics are unchanged by the offload.
    assert seen["kwargs"]["idempotency_key"] == "acp-intent-offload-1"
    assert seen["kwargs"]["payment_method"] == "tok_offload"
    # The sync Stripe call ran on a worker thread, not the loop's thread.
    assert seen["thread"] is not threading.current_thread()


@pytest.mark.anyio
async def test_cancel_payment_intent_runs_stripe_io_off_the_event_loop(
    monkeypatch,
):
    """The cancel helper mirrors the charge helper: sync Stripe SDK I/O is
    offloaded to a worker thread, with idempotency-key passthrough."""
    seen: dict[str, Any] = {}

    def _sync_cancel(payment_intent_id, **kwargs):
        seen["thread"] = threading.current_thread()
        seen["payment_intent_id"] = payment_intent_id
        seen["kwargs"] = kwargs
        return {
            "id": payment_intent_id,
            "status": "canceled",
            "amount_received": 0,
            "amount": 50,
            "currency": "usd",
        }

    monkeypatch.setattr(
        "app.services.stripe_integration.stripe.PaymentIntent.cancel",
        _sync_cancel,
    )

    result = await StripeIntegration().cancel_payment_intent(
        "pi_cancel_offload_1",
        idempotency_key="acp-intent-x:agt-1:cancel",
    )

    assert result == {
        "payment_intent_id": "pi_cancel_offload_1",
        "status": "canceled",
        "amount_received": 0,
        "amount": 50,
        "currency": "usd",
    }
    assert seen["payment_intent_id"] == "pi_cancel_offload_1"
    assert seen["kwargs"] == {"idempotency_key": "acp-intent-x:agt-1:cancel"}
    assert seen["thread"] is not threading.current_thread()

    # No idempotency key -> none is sent (Stripe treats absence as "no key").
    seen.clear()
    await StripeIntegration().cancel_payment_intent("pi_cancel_offload_2")
    assert seen["kwargs"] == {}

    # Best-effort or not, an empty id is a caller bug, refused outright.
    with pytest.raises(ValueError, match="missing_payment_intent_id"):
        await StripeIntegration().cancel_payment_intent("")


@pytest.mark.anyio
async def test_acp_permit_error_at_reserve_frees_the_intent_id(
    client, spt_stub, monkeypatch, clean_database
):
    """A PermitError from the atomic reserve step (e.g. write contention) is
    surfaced as a typed ACPBridgeError AND abandons the begun idempotency
    record — the immediate same-intent retry re-runs instead of being wedged
    on acp_intent_in_progress until the 300s stale-recovery window."""
    from app.services.permits import PermitService, PermitWriteContendedError

    ctx = await provision_agent_wallet(client)
    adapter = get_acp_commerce_adapter()
    request = ACPCheckoutRequest.model_validate(checkout_body("intent-reserve-1"))
    kwargs = {
        "sponsor_wallet_id": ctx["sponsor_wallet_id"],
        "agent_wallet_id": ctx["agent_wallet_id"],
        "key_id": ctx["key_id"],
    }

    original_reserve = PermitService.authorize_and_reserve

    async def _contended(self, **reserve_kwargs):
        raise PermitWriteContendedError()

    monkeypatch.setattr(PermitService, "authorize_and_reserve", _contended)
    with pytest.raises(ACPBridgeError) as failed:
        await adapter.execute_checkout(request, **kwargs)
    assert failed.value.reason == "permit_write_contended"
    assert spt_stub == []  # the settlement rail was never reached

    # The record was abandoned, so the retry re-runs and settles — it does
    # NOT die on acp_intent_in_progress.
    monkeypatch.setattr(PermitService, "authorize_and_reserve", original_reserve)
    settled = await adapter.execute_checkout(request, **kwargs)
    assert settled.status == "settled"
    assert len(spt_stub) == 1


@pytest.mark.anyio
async def test_acp_receipt_failure_never_releases_a_settled_payment(
    client, spt_stub, monkeypatch, clean_database
):
    """A failed receipt write cannot undo a successful Stripe charge."""
    from app.services.receipts import ReceiptService

    ctx = await provision_agent_wallet(client)
    adapter = get_acp_commerce_adapter()
    request = ACPCheckoutRequest.model_validate(checkout_body("intent-rollbk-1"))
    kwargs = {
        "sponsor_wallet_id": ctx["sponsor_wallet_id"],
        "agent_wallet_id": ctx["agent_wallet_id"],
        "key_id": ctx["key_id"],
    }

    async def _receipt_failure(self, **receipt_kwargs):
        raise RuntimeError("induced receipt failure")

    release = AsyncMock(side_effect=RuntimeError("induced release failure"))
    with monkeypatch.context() as patch:
        patch.setattr(ReceiptService, "create_receipt", _receipt_failure)
        patch.setattr(get_permit_service(), "release_budget", release)
        with pytest.raises(ACPBridgeError) as failed:
            await adapter.execute_checkout(request, **kwargs)
    assert failed.value.reason == "acp_intent_in_progress"
    release.assert_not_called()
    await _backdate_intent_record("intent-rollbk-1", wallet_id=ctx["agent_wallet_id"])
    with pytest.raises(ACPBridgeError, match="acp_intent_in_progress"):
        await adapter.execute_checkout(request, **kwargs)
    assert len(spt_stub) == 1


@pytest.mark.anyio
async def test_acp_stripe_idempotency_key_is_wallet_scoped(
    client, spt_stub, clean_database
):
    """Two wallets reusing the SAME client-chosen intent_id must not share a
    Stripe idempotency key: the key is scoped by the agent wallet, so wallet
    B can neither silently replay wallet A's PaymentIntent (identical
    params) nor draw a Stripe idempotency_error (different params). It stays
    deterministic per (wallet, intent) — the crash-retry double-charge
    defense — and the caller-visible order_id itself is unchanged."""
    from app.services.acp_bridge import stripe_idempotency_key

    first = await provision_agent_wallet(client)
    second = await provision_agent_wallet(client)
    body = checkout_body("intent-shared-id-1")

    resp_a = await client.post(
        checkout_url(first), json=body, headers=first["agent_headers"]
    )
    assert resp_a.status_code == 201, resp_a.text
    resp_b = await client.post(
        checkout_url(second), json=body, headers=second["agent_headers"]
    )
    assert resp_b.status_code == 201, resp_b.text
    # Same caller-visible order handle for both...
    assert resp_a.json()["order_id"] == "acp-intent-shared-id-1"
    assert resp_b.json()["order_id"] == "acp-intent-shared-id-1"

    # ...but two distinct wallet-scoped keys on the settlement rail.
    assert len(spt_stub) == 2
    key_a = spt_stub[0]["idempotency_key"]
    key_b = spt_stub[1]["idempotency_key"]
    assert key_a == f"acp-intent-shared-id-1:{first['agent_wallet_id']}"
    assert key_b == f"acp-intent-shared-id-1:{second['agent_wallet_id']}"
    assert key_a != key_b

    # The helper itself is a pure deterministic function of its inputs, and
    # a maximal-length key provably fits Stripe's 255-char cap (order_id is
    # capped at 132 chars by the schema, wallet ids at 50 by the table).
    assert stripe_idempotency_key("acp-x", "agt-1") == "acp-x:agt-1"
    assert len(stripe_idempotency_key("acp-" + "i" * 128, "w" * 50)) <= 255


@pytest.mark.anyio
async def test_acp_spt_token_never_persisted(client, spt_stub, clean_database):
    ctx = await provision_agent_wallet(client)
    resp = await client.post(
        checkout_url(ctx),
        json=checkout_body("intent-secret-1"),
        headers=ctx["agent_headers"],
    )
    assert resp.status_code == 201, resp.text
    data = resp.json()

    # The checkout response itself.
    assert SPT_TOKEN not in resp.text

    # The stored receipt (payload hashes and every field it exposes).
    receipt_resp = await client.get(
        f"/v1/receipts/{data['receipt_id']}", headers=ctx["agent_headers"]
    )
    assert receipt_resp.status_code == 200
    assert SPT_TOKEN not in receipt_resp.text

    # Every audit event on the wallet's chain, the settled event included —
    # metadata is inside the signed payload, so a token here would be
    # permanent.
    events = await list_audit_events(wallet_id=ctx["agent_wallet_id"], limit=200)
    settled = [e for e in events if e.event == "acp_checkout_settled"]
    assert len(settled) == 1
    for event in events:
        assert SPT_TOKEN not in json.dumps(event.metadata, default=str)

    # The durable idempotency record's stored response.
    record = await get_idempotency_service().get_record(
        wallet_id=ctx["agent_wallet_id"],
        endpoint=ACP_CHECKOUT_ENDPOINT,
        idempotency_key="intent-secret-1",
    )
    assert record is not None
    assert record.response_json is not None
    assert SPT_TOKEN not in record.response_json

    # The stored request identity must be the hash of the SANITIZED payload:
    # rebuild it independently with the bridge's own payload builder and the
    # exact hashing begin_with_record applies (sha256_hex over the dict). Any
    # future change that starts folding the token into the hashed payload
    # changes the digest and fails here.
    sanitized_payload = get_acp_commerce_adapter()._idempotency_payload(
        ACPCheckoutRequest.model_validate(checkout_body("intent-secret-1")),
        sponsor_wallet_id=ctx["sponsor_wallet_id"],
        agent_wallet_id=ctx["agent_wallet_id"],
        key_id=ctx["key_id"],
    )
    assert SPT_TOKEN not in json.dumps(sanitized_payload, default=str)
    assert record.request_hash == sha256_hex(sanitized_payload)


async def _backdate_intent_record(
    intent_id: str, *, wallet_id: str, canceled: bool = False
) -> None:
    """Age one wallet's intent record past the staleness threshold.

    Constrained by the full idempotency identity (wallet, endpoint, key) so
    two wallets reusing an intent id can never make ``scalar_one`` ambiguous.
    """
    from datetime import timedelta

    from sqlalchemy import select

    from app.core.time import utc_now
    from app.db.database import get_session_factory
    from app.db.models import IdempotencyRecordModel
    from app.services.acp_bridge import _INTENT_STALE_SECONDS

    factory = get_session_factory()
    async with factory() as session:
        record = (
            await session.execute(
                select(IdempotencyRecordModel).where(
                    IdempotencyRecordModel.wallet_id == wallet_id,
                    IdempotencyRecordModel.endpoint == ACP_CHECKOUT_ENDPOINT,
                    IdempotencyRecordModel.idempotency_key == intent_id,
                )
            )
        ).scalar_one()
        if canceled:
            assert record.status_code == 400
            assert json.loads(record.response_json)["status"] == "canceled"
        else:
            assert record.response_json is None  # crashed before completion
        record.created_at = utc_now() - timedelta(
            days=2, seconds=_INTENT_STALE_SECONDS + 1
        )
        session.add(record)
        await session.commit()


@pytest.fixture
async def crash_recovery_ctx(client, clean_database):
    """Shared setup for the stale-crashed-intent recovery tests: a funded
    wallet, the adapter, and the checkout kwargs. A process that dies
    mid-finalization leaves the intent's record in progress with no repair
    path of its own; each recovery test induces one crash shape on top of
    this context with its own isolated patches."""
    ctx = await provision_agent_wallet(client)
    return {
        "ctx": ctx,
        "adapter": get_acp_commerce_adapter(),
        "kwargs": {
            "sponsor_wallet_id": ctx["sponsor_wallet_id"],
            "agent_wallet_id": ctx["agent_wallet_id"],
            "key_id": ctx["key_id"],
        },
    }


@pytest.mark.anyio
async def test_acp_stale_intent_crashed_after_receipt_recovers_from_receipt(
    spt_stub, monkeypatch, crash_recovery_ctx
):
    """Crash shape 1: death between the receipt write and idem.complete. The
    settlement is durable, so once the record goes stale it is completed FROM
    the receipt with zero re-execution — and the original crash surfaces
    unwrapped, with the budget reservation intact."""
    ctx = crash_recovery_ctx["ctx"]
    adapter = crash_recovery_ctx["adapter"]
    kwargs = crash_recovery_ctx["kwargs"]
    request = ACPCheckoutRequest.model_validate(checkout_body("intent-crash-1"))

    original_complete = IdempotencyService.complete

    async def _crash_complete(self, **complete_kwargs):
        raise RuntimeError("induced crash before idem.complete")

    monkeypatch.setattr(IdempotencyService, "complete", _crash_complete)
    # idem.complete runs OUTSIDE the settlement rollback guard: once the
    # charge, audit event, and receipt are durable the checkout IS settled,
    # so the induced error must surface as itself — not re-labeled a
    # settlement-record failure.
    with pytest.raises(RuntimeError) as crash:
        await adapter.execute_checkout(request, **kwargs)
    assert not isinstance(crash.value, ACPBridgeError)
    assert len(spt_stub) == 1  # the charge itself succeeded

    # The budget reservation SURVIVED: the charge is durable, so the
    # rollback (release + abandon) must not have run.
    permits, permits_total = await get_permit_service().list_permits(
        wallet_id=ctx["agent_wallet_id"]
    )
    assert permits_total == 1
    assert permits[0].spent_credits == Decimal("500")

    marker_coords = dict(
        wallet_id=ctx["agent_wallet_id"],
        endpoint=ACP_LOST_SETTLEMENT_ENDPOINT,
        idempotency_key=request.intent_id,
    )
    marker = await get_idempotency_service().get_record(**marker_coords)
    assert marker is not None
    assert marker.ledger_entry_id == "pi_acp_1"
    assert marker.response_reference == permits[0].permit_id
    assert await get_idempotency_service().reconcile_stuck_records(idle_seconds=0) == (
        0,
        1,
    )

    # Once the receipt exists the owner cannot disappear on its own.
    # A lost completion and a lost pre-receipt owner are distinct failures.
    from sqlalchemy import delete
    from sqlalchemy.exc import IntegrityError

    from app.db.database import get_session_factory
    from app.db.models import IdempotencyRecordModel

    owner = await get_idempotency_service().get_record(
        wallet_id=ctx["agent_wallet_id"],
        endpoint=ACP_CHECKOUT_ENDPOINT,
        idempotency_key=request.intent_id,
    )
    assert owner is not None and marker.record_id == f"lost-{owner.record_id}"
    async with get_session_factory()() as session:
        with pytest.raises(IntegrityError):
            async with session.begin():
                await session.execute(
                    delete(IdempotencyRecordModel).where(
                        IdempotencyRecordModel.record_id == owner.record_id
                    )
                )

    # Restore the real complete so recovery can finish the record.
    monkeypatch.setattr(IdempotencyService, "complete", original_complete)

    # Fresh record = possibly a live concurrent attempt: still refused.
    with pytest.raises(ACPBridgeError) as blocked:
        await adapter.execute_checkout(request, **kwargs)
    assert blocked.value.reason == "acp_intent_in_progress"
    assert len(spt_stub) == 1

    await _backdate_intent_record("intent-crash-1", wallet_id=ctx["agent_wallet_id"])

    # The generic ledger reaper must not overwrite ACP's typed replay data.
    assert await get_idempotency_service().reconcile_stuck_records(
        idle_seconds=300
    ) == (0, 1)

    # Recovery completes the record from the durable receipt: NO re-charge,
    # NO re-execution — the original settlement's identifiers come back.
    receipts_before, _ = await get_receipt_service().list_receipts()
    settled = await adapter.execute_checkout(request, **kwargs)
    assert settled.order_id == "acp-intent-crash-1"
    assert settled.status == "settled"
    assert settled.derived_total == "0.50"
    assert len(spt_stub) == 1
    receipts_after, _ = await get_receipt_service().list_receipts()
    assert len(receipts_after) == len(receipts_before)
    assert settled.receipt_id in {r.receipt_id for r in receipts_after}

    assert await get_idempotency_service().get_record(**marker_coords) is None
    assert await get_idempotency_service().reconcile_stuck_records(idle_seconds=0) == (
        0,
        0,
    )

    # The recovered intent now replays like any settled one.
    replay = await adapter.execute_checkout(request, **kwargs)
    assert replay == settled
    assert len(spt_stub) == 1


@pytest.mark.anyio
@pytest.mark.parametrize("checkpoint", ["before_mark", "failed_mark", "before_audit"])
async def test_acp_crash_after_charge_holds_stale_intent_for_review(
    spt_stub, monkeypatch, crash_recovery_ctx, checkpoint
):
    """The provider may forget the key. Even concurrent retries cannot re-send."""
    from app.services import acp_bridge

    wallet_id = crash_recovery_ctx["ctx"]["agent_wallet_id"]
    adapter = crash_recovery_ctx["adapter"]
    kwargs = crash_recovery_ctx["kwargs"]
    request = ACPCheckoutRequest.model_validate(checkout_body("intent-crash-2"))
    service = get_idempotency_service()

    async def die(**fields):
        if checkpoint == "failed_mark":
            raise RuntimeError("database unavailable")
        raise KeyboardInterrupt("worker stopped after successful Stripe call")

    with monkeypatch.context() as patch:
        if checkpoint == "before_audit":
            patch.setattr(acp_bridge, "record_audit_event", die)
        else:
            patch.setattr(service, "mark_charged", die)
        with pytest.raises(
            ACPBridgeError if checkpoint == "failed_mark" else KeyboardInterrupt
        ):
            await adapter.execute_checkout(request, **kwargs)
    if checkpoint == "failed_mark":
        events = await list_audit_events(request_id="acp-intent-crash-2")
        assert [event.event for event in events] == ["acp_charge_checkpoint_failed"]
        assert events[0].metadata["stripe_payment_intent_id"] == "pi_acp_1"
    assert len(spt_stub) == 1
    coords = {
        "wallet_id": wallet_id,
        "endpoint": ACP_CHECKOUT_ENDPOINT,
        "idempotency_key": request.intent_id,
    }
    first = await service.get_record(**coords)
    assert first.response_json is None
    assert bool(first.ledger_entry_id) == (checkpoint == "before_audit")
    await _backdate_intent_record(request.intent_id, wallet_id=wallet_id)
    assert await service.reconcile_stuck_records(idle_seconds=300) == (0, 1)
    results = await asyncio.gather(
        *(adapter.execute_checkout(request, **kwargs) for _ in range(4)),
        return_exceptions=True,
    )
    for result in results:
        assert isinstance(result, ACPBridgeError)
        assert result.reason == "acp_intent_in_progress"
    changed = ACPCheckoutRequest.model_validate(
        checkout_body(request.intent_id, merchant_domain="other.example.com")
    )
    with pytest.raises(ACPBridgeError, match="acp_intent_conflict"):
        await adapter.execute_checkout(changed, **kwargs)
    retained = await service.get_record(**coords)
    assert retained.record_id == first.record_id and retained.response_json is None
    assert len(spt_stub) == 1
    _, receipts = await get_receipt_service().list_receipts(wallet_id=wallet_id)
    assert receipts == 0
    permits, count = await get_permit_service().list_permits(wallet_id=wallet_id)
    assert count == 1 and permits[0].permit_id == first.response_reference
    assert permits[0].spent_credits == permits[0].max_credits > 0

    # Permit expiry must not cause the generic budget sweep to compensate an
    # uncertain payment. Keep the signed permit intact and advance the clock.
    from datetime import timedelta
    from app.services import permits as permit_module

    after_expiry = permit_module.utc_now() + timedelta(days=2)
    monkeypatch.setattr(permit_module, "utc_now", lambda: after_expiry)
    assert await get_permit_service().reconcile_budgets() == 0
    held = await get_permit_service().get_permit(first.response_reference)
    assert held.spent_credits == held.max_credits > 0


@pytest.mark.anyio
async def test_acp_stale_preparer_loses_dispatch_authority_after_takeover(
    spt_stub, monkeypatch, crash_recovery_ctx
):
    """A paused worker cannot reserve or charge after a safe replacement."""
    kwargs = crash_recovery_ctx["kwargs"]
    adapter = crash_recovery_ctx["adapter"]
    request = ACPCheckoutRequest.model_validate(checkout_body("intent-preparing"))
    wallet_id = kwargs["agent_wallet_id"]
    permits = get_permit_service()
    authorize = permits.authorize_and_reserve
    reached = asyncio.Event()
    resume = asyncio.Event()

    async def pause_first(**fields):
        if not reached.is_set():
            reached.set()
            await resume.wait()
        return await authorize(**fields)

    monkeypatch.setattr(permits, "authorize_and_reserve", pause_first)
    task = asyncio.create_task(adapter.execute_checkout(request, **kwargs))
    try:
        await asyncio.wait_for(reached.wait(), timeout=5)
        await _backdate_intent_record(request.intent_id, wallet_id=wallet_id)
        winner = await adapter.execute_checkout(request, **kwargs)
    finally:
        resume.set()
    with pytest.raises(ACPBridgeError, match="acp_intent_in_progress"):
        await task
    assert await adapter.execute_checkout(request, **kwargs) == winner
    assert len(spt_stub) == 1
    minted, count = await permits.list_permits(wallet_id=wallet_id)
    assert count == 2
    assert [p.permit_id for p in minted if p.spent_credits] == [winner.permit_id]
    events = await list_audit_events(request_id=winner.order_id)
    recovered = [event for event in events if event.event == "acp_intent_recovered"]
    assert len(recovered) == 1
    assert recovered[0].metadata["operation_kind"] == "acp_preparing"
    assert recovered[0].metadata["abandoned_record_id"]


@pytest.mark.anyio
async def test_acp_live_stripe_call_survives_stale_retry(
    spt_stub, monkeypatch, crash_recovery_ctx
):
    kwargs = crash_recovery_ctx["kwargs"]
    adapter = crash_recovery_ctx["adapter"]
    request = ACPCheckoutRequest.model_validate(checkout_body("intent-active"))
    charge = StripeIntegration.charge_shared_payment_token
    reached = asyncio.Event()
    resume = asyncio.Event()

    async def pending(self, **fields):
        result = await charge(self, **fields)
        if not reached.is_set():
            reached.set()
            await resume.wait()
        return result

    monkeypatch.setattr(StripeIntegration, "charge_shared_payment_token", pending)
    task = asyncio.create_task(adapter.execute_checkout(request, **kwargs))
    try:
        await asyncio.wait_for(reached.wait(), timeout=5)
        await _backdate_intent_record(
            request.intent_id, wallet_id=kwargs["agent_wallet_id"]
        )
        with pytest.raises(ACPBridgeError, match="acp_intent_in_progress"):
            await adapter.execute_checkout(request, **kwargs)
    finally:
        resume.set()
    settled = await task
    assert await adapter.execute_checkout(request, **kwargs) == settled
    assert len(spt_stub) == 1


@pytest.mark.anyio
async def test_acp_legacy_unmarked_owner_never_reexecutes(spt_stub, crash_recovery_ctx):
    kwargs = crash_recovery_ctx["kwargs"]
    adapter = crash_recovery_ctx["adapter"]
    request = ACPCheckoutRequest.model_validate(checkout_body("intent-legacy"))
    wallet_id = kwargs["agent_wallet_id"]
    service = get_idempotency_service()
    coords = {
        "wallet_id": wallet_id,
        "endpoint": ACP_CHECKOUT_ENDPOINT,
        "idempotency_key": request.intent_id,
    }
    owner = await service.begin_with_record(
        **coords, request_payload=adapter._idempotency_payload(request, **kwargs)
    )
    await _backdate_intent_record(request.intent_id, wallet_id=wallet_id)
    with pytest.raises(ACPBridgeError, match="acp_intent_in_progress"):
        await adapter.execute_checkout(request, **kwargs)
    assert not await service.abandon(**coords, expected_record_id=owner.record_id)
    assert (await service.get_record(**coords)).record_id == owner.record_id
    assert not spt_stub


@pytest.mark.anyio
@pytest.mark.parametrize(
    "result",
    [
        "wrong_id",
        "pending",
        "error",
        "amount",
        "currency",
        "partial",
        "unknown",
        "cancel_partial",
        "cancel_unknown",
        "cancel_amount",
        "cancel_currency",
        "cancel_missing_amount",
        "cancel_missing_currency",
        "pending_partial",
        "canceled_unknown",
    ],
)
async def test_acp_unverified_provider_result_blocks_retry(
    spt_stub, monkeypatch, crash_recovery_ctx, result
):
    kwargs = crash_recovery_ctx["kwargs"]
    adapter = crash_recovery_ctx["adapter"]
    request = ACPCheckoutRequest.model_validate(checkout_body("intent-unverified"))
    charge = StripeIntegration.charge_shared_payment_token

    async def unverified_charge(self, **fields):
        response = await charge(self, **fields)
        if result == "amount":
            response["amount"] += 1
        elif result == "currency":
            response["currency"] = "eur"
        elif result == "partial":
            response["amount_received"] -= 1
        elif result == "unknown":
            del response["amount_received"]
        elif result == "canceled_unknown":
            response["status"] = "canceled"
            del response["amount_received"]
        else:
            response["status"] = "requires_action"
            response["amount_received"] = 1 if result == "pending_partial" else 0
        return response

    async def cancel(self, payment_intent_id, **fields):
        if result == "error":
            raise TimeoutError()
        return {
            "status": "processing" if result == "pending" else "canceled",
            "amount": {"cancel_amount": 51, "cancel_missing_amount": None}.get(
                result, 50
            ),
            "currency": {"cancel_currency": "eur", "cancel_missing_currency": None}.get(
                result, "usd"
            ),
            "amount_received": {"cancel_partial": 1, "cancel_unknown": None}.get(
                result, 0
            ),
            "payment_intent_id": "other" if result == "wrong_id" else payment_intent_id,
        }

    monkeypatch.setattr(
        StripeIntegration, "charge_shared_payment_token", unverified_charge
    )
    monkeypatch.setattr(StripeIntegration, "cancel_payment_intent", cancel)
    with pytest.raises(ACPBridgeError, match="acp_intent_in_progress"):
        await adapter.execute_checkout(request, **kwargs)
    await _backdate_intent_record(
        request.intent_id, wallet_id=kwargs["agent_wallet_id"]
    )
    with pytest.raises(ACPBridgeError, match="acp_intent_in_progress"):
        await adapter.execute_checkout(request, **kwargs)
    assert len(spt_stub) == 1
    permits, count = await get_permit_service().list_permits(
        wallet_id=kwargs["agent_wallet_id"]
    )
    assert count == 1 and permits[0].spent_credits == permits[0].max_credits > 0


@pytest.mark.anyio
async def test_acp_rebind_prevented_by_mark_charged(client, spt_stub, clean_database):
    """After a Stripe charge succeeds, mark_charged sets ledger_entry_id.
    On retry with different cart but same intent_id, idempotency conflict
    is detected immediately (not a rebind to the original charge)."""
    from sqlalchemy import select

    from app.db.database import get_session_factory
    from app.db.models import IdempotencyRecordModel

    ctx = await provision_agent_wallet(client)

    # First checkout with intent_id="rebind-1", merchant="alice.com", total=$50
    first = await client.post(
        checkout_url(ctx),
        json=checkout_body("rebind-1"),
        headers=ctx["agent_headers"],
    )
    assert first.status_code == 201, first.text
    assert len(spt_stub) == 1

    # Verify mark_charged() set ledger_entry_id on the idempotency record
    factory = get_session_factory()
    async with factory() as session:
        record = (
            await session.execute(
                select(IdempotencyRecordModel).where(
                    IdempotencyRecordModel.wallet_id == ctx["agent_wallet_id"],
                    IdempotencyRecordModel.endpoint == ACP_CHECKOUT_ENDPOINT,
                    IdempotencyRecordModel.idempotency_key == "rebind-1",
                )
            )
        ).scalar_one()
        # ledger_entry_id should be set to the Stripe payment_intent_id
        assert record.ledger_entry_id is not None
        assert record.ledger_entry_id.startswith("pi_")

    # Second attempt: same intent_id, different cart (quantity 3 instead of 2).
    # The idempotency record has ledger_entry_id set, so this is rejected
    # as a conflict before any Stripe call is made.
    conflicting = await client.post(
        checkout_url(ctx),
        json=checkout_body("rebind-1", quantity=3, client_total="75"),
        headers=ctx["agent_headers"],
    )
    assert conflicting.status_code == 409, conflicting.text
    assert conflicting.json()["detail"]["error"] == "acp_intent_conflict"

    # Stripe was called only once (for the first checkout); the second attempt
    # was rejected by idempotency conflict before reaching Stripe.
    assert len(spt_stub) == 1


@pytest.mark.anyio
@pytest.mark.parametrize("fault", ["write_conflict", "lost_commit_ack"])
async def test_acp_receipt_retry_preserves_single_settlement(
    spt_stub, monkeypatch, crash_recovery_ctx, fault
):
    from sqlalchemy.exc import OperationalError

    service = get_receipt_service()
    issue = service.create_receipt
    attempts = []

    async def inject_fault(**fields):
        session = fields["session"]
        attempts.append(session)
        receipt = await issue(**fields)
        if len(attempts) == 1:
            commit = session.commit

            async def fail_commit():
                if fault == "write_conflict":
                    raise OperationalError(
                        "COMMIT", (), RuntimeError("database is locked")
                    )
                await commit()
                raise RuntimeError("lost commit acknowledgement")

            monkeypatch.setattr(session, "commit", fail_commit)
        return receipt

    monkeypatch.setattr(service, "create_receipt", inject_fault)
    adapter = crash_recovery_ctx["adapter"]
    kwargs = crash_recovery_ctx["kwargs"]
    request = ACPCheckoutRequest.model_validate(checkout_body("intent-receipt-retry"))
    settled = await adapter.execute_checkout(request, **kwargs)
    assert await adapter.execute_checkout(request, **kwargs) == settled
    assert len(attempts) == 2 and attempts[0] is not attempts[1]
    assert len(spt_stub) == 1
    events = await list_audit_events(request_id=settled.order_id)
    assert [event.event_id for event in events] == [settled.audit_event_id]
    permit = await get_permit_service().get_permit(settled.permit_id)
    assert permit.spent_credits == permit.max_credits
    receipts, total = await service.list_receipts(permit_id=settled.permit_id)
    assert total == 1
    assert receipts[0].audit_event_id == settled.audit_event_id
    assert receipts[0].receipt_id == settled.receipt_id
    valid, _, _ = await service.verify_receipt(settled.receipt_id)
    assert valid


@pytest.mark.anyio
async def test_acp_rechecks_signing_key_after_audit(
    spt_stub, monkeypatch, crash_recovery_ctx
):
    from app.services import acp_bridge
    from app.services.signing_keys import get_signing_key_service

    record = acp_bridge.record_audit_event

    async def retire_after_audit(**fields):
        event = await record(**fields)
        if event.event == "acp_checkout_settled":
            await get_signing_key_service().retire_key_metadata(event.signature_key_id)
        return event

    monkeypatch.setattr(acp_bridge, "record_audit_event", retire_after_audit)
    adapter = crash_recovery_ctx["adapter"]
    kwargs = crash_recovery_ctx["kwargs"]
    request = ACPCheckoutRequest.model_validate(checkout_body("intent-rotated-signer"))
    with pytest.raises(ACPBridgeError, match="acp_intent_in_progress"):
        await adapter.execute_checkout(request, **kwargs)
    assert len(spt_stub) == 1
    wallet_id = kwargs["agent_wallet_id"]
    permits, count = await get_permit_service().list_permits(wallet_id=wallet_id)
    assert count == 1 and permits[0].spent_credits == permits[0].max_credits > 0
    _, count = await get_receipt_service().list_receipts(wallet_id=wallet_id)
    assert count == 0
    begun = await get_idempotency_service().get_record(
        wallet_id=wallet_id,
        endpoint=ACP_CHECKOUT_ENDPOINT,
        idempotency_key=request.intent_id,
    )
    assert begun.ledger_entry_id and begun.response_json is None


@pytest.mark.anyio
@pytest.mark.parametrize("fault", ["recheck", "lookup", "before_commit"])
async def test_acp_receipt_failure_preserves_settled_reservation(
    spt_stub, monkeypatch, crash_recovery_ctx, fault
):
    service = get_receipt_service()
    issue = service.create_receipt
    adapter = crash_recovery_ctx["adapter"]
    kwargs = crash_recovery_ctx["kwargs"]
    wallet_id = kwargs["agent_wallet_id"]
    request = ACPCheckoutRequest.model_validate(checkout_body("intent-ack-failure"))

    async def unavailable(*args, **kwargs):
        raise RuntimeError("receipt recovery unavailable")

    async def inject_fault(**fields):
        receipt = await issue(**fields)
        if fault == "before_commit":
            raise RuntimeError("failed after flush, before commit")
        session = fields["session"]
        commit = session.commit

        async def lose_ack():
            await commit()
            target = (
                "verify_model"
                if fault == "recheck"
                else "get_receipt_by_idempotency_record_id"
            )
            patch.setattr(service, target, unavailable)
            raise RuntimeError("lost receipt commit acknowledgement")

        patch.setattr(session, "commit", lose_ack)
        return receipt

    with monkeypatch.context() as patch:
        patch.setattr(service, "create_receipt", inject_fault)
        with pytest.raises(ACPBridgeError, match="acp_intent_in_progress"):
            await adapter.execute_checkout(request, **kwargs)

    assert len(spt_stub) == 1
    record = await get_idempotency_service().get_record(
        wallet_id=wallet_id,
        endpoint=ACP_CHECKOUT_ENDPOINT,
        idempotency_key=request.intent_id,
    )
    assert record.ledger_entry_id and record.response_json is None
    permits, count = await get_permit_service().list_permits(wallet_id=wallet_id)
    assert count == 1
    permit = permits[0]
    receipt = await service.get_receipt_by_idempotency_record_id(record.record_id)
    if fault == "before_commit":
        assert receipt is None
        assert permit.spent_credits == permit.max_credits > 0
        return

    assert receipt is not None and receipt.permit_id == permit.permit_id
    assert permit.spent_credits == permit.max_credits > 0
    with pytest.raises(ACPBridgeError, match="acp_intent_in_progress"):
        await adapter.execute_checkout(request, **kwargs)
    await _backdate_intent_record(request.intent_id, wallet_id=wallet_id)

    # A persistent outage must not authorize a new charge on a stale intent.
    with monkeypatch.context() as patch:
        method = (
            "verify_receipt"
            if fault == "recheck"
            else "get_receipt_by_idempotency_record_id"
        )
        patch.setattr(service, method, unavailable)
        with pytest.raises(ACPBridgeError, match="acp_intent_in_progress"):
            await adapter.execute_checkout(request, **kwargs)

    # Even a stale checkout cannot turn unverified evidence into a settlement.
    async def invalid_signature(*args, **kwargs):
        return False

    with monkeypatch.context() as patch:
        patch.setattr(service, "verify_model", invalid_signature)
        with pytest.raises(ACPBridgeError, match="acp_intent_in_progress"):
            await adapter.execute_checkout(request, **kwargs)
    assert len(spt_stub) == 1
    held = await get_permit_service().get_permit(permit.permit_id)
    assert held.spent_credits == held.max_credits
    recovered = await adapter.execute_checkout(request, **kwargs)
    assert recovered.receipt_id == receipt.receipt_id
    assert recovered.audit_event_id == receipt.audit_event_id
    assert recovered.permit_id == permit.permit_id
    assert await adapter.execute_checkout(request, **kwargs) == recovered
    assert len(spt_stub) == 1
