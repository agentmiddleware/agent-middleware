"""A confirmed observation describes one point in time, not every future read."""

import asyncio
import base64
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.core.time import utc_now
from app.db.database import get_session_factory
from app.db.transparency_models import TransparencyLeaf
from app.services import mcp_dispatch_attempts, outcomes
from app.services.pilot_metrics import pilot_status
from app.services.signing_keys import get_signing_key_service, sha256_hex
from b2a_sdk.outcome_verifier import verify_outcome
from tests.test_outcomes import (
    _attempt,
    _install_stripe_observer,
    _provider_evidence,
    _refund,
    case as case,
    client as client,
)

pytestmark = pytest.mark.asyncio(loop_scope="session")


def _advance(monkeypatch, when):
    monkeypatch.setattr(outcomes, "utc_now", lambda: when)


@pytest.mark.parametrize("case", ["success", "delivery_uncertain"], indirect=True)
@pytest.mark.parametrize(
    "visibility", ["never_seen", "hidden", "late", "single", "both_now", "second_later"]
)
async def test_observe_through_settlement(
    clean_database, case, client, monkeypatch, visibility
):
    """The same timeout can conceal no effect, a delayed effect or a hidden one."""
    monkeypatch.setattr(get_settings(), "OUTCOME_RECHECK_SUCCESSES", True)
    monkeypatch.setattr(get_settings(), "TRANSPARENCY_ENABLED", True)
    first = _refund(case)
    second = {**first, "id": "re_" + uuid4().hex}
    # The provider's committed history and its visible list are distinct.
    history = [] if visibility in ("never_seen", "late") else [first]
    if visibility == "both_now":
        history.append(second)
    visible = [] if visibility == "hidden" else history.copy()
    reads = _install_stripe_observer(case, visible)

    async def read(sequence=None):
        result = await client.get(
            case["get"],
            headers=case["headers"],
            params={"sequence": sequence} if sequence else {},
        )
        assert result.status_code == 200
        return result.json()

    assert await outcomes.reconcile_outcomes() == 1
    original = await read()
    expected = {
        0: "delivery_uncertain",
        1: "confirmed_success",
        2: "confirmed_effect_mismatch",
    }
    assert original["outcome"] == expected[len(visible)]
    assert len(reads) == 2
    if visibility == "second_later":
        history.append(second)
        totals = (await pilot_status())["outcomes"]
        assert totals["open"] == 1 and totals["unresolved"] == 0
        if case["row"].attempt.state == "delivery_uncertain":
            summary = await mcp_dispatch_attempts.get_mcp_dispatch_attempt_service().summarize()
            assert summary.unresolved_delivery_count == 0
    elif visibility == "late":
        history.append(first)
    visible[:] = history
    assert await outcomes.reconcile_outcomes() == 0
    _advance(monkeypatch, utc_now() + timedelta(minutes=3))
    sweeps = await asyncio.gather(
        outcomes.reconcile_outcomes(), outcomes.reconcile_outcomes()
    )
    assert sum(sweeps) == int(visibility != "both_now")
    assert len(reads) == (2 if visibility == "both_now" else 4)
    latest = await read()
    assert latest["outcome"] == expected[len(history)]
    assert await read(1) == original
    changed = latest["outcome"] != original["outcome"]
    assert latest["sequence"] == 1 + int(changed)
    if changed:
        assert latest["previous_outcome_digest"] == sha256_hex(
            original["signing_input"]
        )
    else:
        assert latest == original
    kid, key = get_signing_key_service().offline_key_identity()
    for item in (original, latest):
        checked = verify_outcome(item, case["portable"], {kid: base64.b64decode(key)})
        assert checked.ok, checked.reason
    if len(history) == 2:
        assert latest["assertion_results"][-1]["result"] == "contradicted"
        assert (await pilot_status())["outcomes"]["confirmed_mismatches"] == 1
        async with get_session_factory()() as session:
            ids = (
                await session.scalars(
                    select(TransparencyLeaf.record_id).where(
                        TransparencyLeaf.kind == "outcome",
                        TransparencyLeaf.wallet_key == case["row"].receipt.wallet_id,
                    )
                )
            ).all()
            assert set(ids) == {item["outcome_id"] for item in (original, latest)}
    requests = len(reads)
    _advance(monkeypatch, case["row"].receipt.created_at + outcomes.OBSERVATION_WINDOW)
    assert await outcomes.reconcile_outcomes() == int(len(history) < 2)
    assert len(reads) == requests
    final = await read()
    if not history:
        assert final["outcome"] == "operator_review"
    else:
        assert final == latest
    assert await outcomes.reconcile_outcomes() == 0
    assert (await _attempt(case)).reconcile_next_probe_at is None
    # The shared case fixture also checks replay, dispatch, receipt, debit,
    # wallet balance, permit spend and absence of refunds at teardown.


@pytest.mark.parametrize("stop", [False, True])
async def test_unknown_or_disabled_recheck_keeps_original(
    clean_database, case, client, monkeypatch, stop
):
    settings = get_settings()
    monkeypatch.setattr(settings, "OUTCOME_RECHECK_SUCCESSES", True)
    records = [_refund(case)]
    reads = _install_stripe_observer(case, records)
    assert await outcomes.reconcile_outcomes() == 1
    rid = case["row"].receipt.receipt_id
    first = await outcomes.get_outcome(rid)
    assert first.outcome == "confirmed_success"
    assert (
        await client.post(
            case["post"], headers=case["headers"], json=_provider_evidence(case)
        )
    ).status_code == 409
    monkeypatch.setattr(settings, "OUTCOME_RECHECK_SUCCESSES", not stop)
    records.clear()
    _advance(monkeypatch, utc_now() + timedelta(minutes=3))
    assert await outcomes.reconcile_outcomes() == 1
    assert len(reads) == (2 if stop else 4)
    assert await outcomes.get_outcome(rid) == first
    assert (await _attempt(case)).reconcile_status == (
        "confirmed_success" if stop else "rechecking"
    )


async def test_failed_recheck_backs_off_without_forgetting_success(
    clean_database, case, monkeypatch
):
    monkeypatch.setattr(get_settings(), "OUTCOME_RECHECK_SUCCESSES", True)
    records = [_refund(case)]
    _install_stripe_observer(case, records)
    assert await outcomes.reconcile_outcomes() == 1
    rid = case["row"].receipt.receipt_id
    first = await outcomes.get_outcome(rid)
    records.append({**records[0], "id": "re_" + uuid4().hex})
    due = (await _attempt(case)).reconcile_next_probe_at
    _advance(monkeypatch, due)

    async def unavailable(**kwargs):
        raise RuntimeError("temporary observer error")

    with monkeypatch.context() as patch:
        patch.setattr(outcomes.adapters, "read_back", unavailable)
        assert await outcomes.reconcile_outcomes() == 0
    attempt = await _attempt(case)
    assert attempt.reconcile_status == "rechecking"
    assert attempt.reconcile_lease_owner is None
    assert attempt.reconcile_next_probe_at == due + timedelta(minutes=2)
    assert await outcomes.get_outcome(rid) == first
    _advance(monkeypatch, attempt.reconcile_next_probe_at)
    assert await outcomes.reconcile_outcomes() == 1
    assert (await outcomes.get_outcome(rid)).outcome == "confirmed_effect_mismatch"


@pytest.mark.parametrize("clock", ["same_time", "deadline"])
@pytest.mark.parametrize("write_fails", [False, True])
async def test_stale_or_out_of_window_contradiction_cannot_append(
    clean_database, case, monkeypatch, clock, write_fails
):
    monkeypatch.setattr(get_settings(), "OUTCOME_RECHECK_SUCCESSES", True)
    records = [_refund(case)]
    _install_stripe_observer(case, records)
    instant = utc_now()
    _advance(monkeypatch, instant)
    assert await outcomes.reconcile_outcomes() == 1
    receipt = case["row"].receipt
    first = await outcomes.get_outcome(receipt.receipt_id)
    records.append({**records[0], "id": "re_" + uuid4().hex})
    _advance(monkeypatch, instant + timedelta(minutes=2))
    read_back = outcomes.adapters.read_back

    async def cross_boundary(**kwargs):
        result = await read_back(**kwargs)
        assert result.verdict == "FAIL"
        # The observer finishes at the deadline or after a backwards clock step.
        _advance(
            monkeypatch,
            instant
            if clock == "same_time"
            else receipt.created_at + outcomes.OBSERVATION_WINDOW,
        )
        return result

    async def interrupted_write(*args, **kwargs):
        raise RuntimeError("temporary recording failure")

    monkeypatch.setattr(outcomes.adapters, "read_back", cross_boundary)
    if write_fails:
        monkeypatch.setattr(outcomes, "_record", interrupted_write)
    expected = 0 if write_fails and clock == "same_time" else 1
    assert await outcomes.reconcile_outcomes() == expected
    assert await outcomes.get_outcome(receipt.receipt_id) == first
    assert (await _attempt(case)).reconcile_status == (
        "rechecking" if clock == "same_time" else "confirmed_success"
    )


async def test_last_provider_error_at_cutoff_preserves_verified_success(
    clean_database, case, monkeypatch
):
    monkeypatch.setattr(get_settings(), "OUTCOME_RECHECK_SUCCESSES", True)
    _install_stripe_observer(case, [_refund(case)])
    receipt = case["row"].receipt
    assert await outcomes.reconcile_outcomes() == 1
    first = await outcomes.get_outcome(receipt.receipt_id)
    assert first.outcome == "confirmed_success"
    deadline = receipt.created_at + outcomes.OBSERVATION_WINDOW
    _advance(monkeypatch, deadline - timedelta(seconds=1))
    calls = []

    async def fail_at_deadline(**kwargs):
        calls.append(kwargs["invocation_id"])
        _advance(monkeypatch, deadline)
        raise RuntimeError("final provider read interrupted")

    monkeypatch.setattr(outcomes.adapters, "read_back", fail_at_deadline)
    assert await outcomes.reconcile_outcomes() == 1
    assert calls == [first.invocation_id]
    assert await outcomes.get_outcome(receipt.receipt_id) == first
    assert (await _attempt(case)).reconcile_status == "confirmed_success"
    assert (await pilot_status())["outcomes"]["review_required"] == 0
    assert await outcomes.reconcile_outcomes() == 0


async def test_recheck_waiting_for_binding_cannot_start_a_read_at_cutoff(
    clean_database, case, monkeypatch
):
    monkeypatch.setattr(get_settings(), "OUTCOME_RECHECK_SUCCESSES", True)
    reads = _install_stripe_observer(case, [_refund(case)])
    assert await outcomes.reconcile_outcomes() == 1
    receipt = case["row"].receipt
    first = await outcomes.get_outcome(receipt.receipt_id)
    assert first.outcome == "confirmed_success"
    initial_reads = len(reads)
    deadline = receipt.created_at + outcomes.OBSERVATION_WINDOW
    _advance(monkeypatch, deadline - timedelta(seconds=1))
    original_binding = outcomes._binding

    async def slow_binding(*args, **kwargs):
        binding = await original_binding(*args, **kwargs)
        _advance(monkeypatch, deadline)
        return binding

    monkeypatch.setattr(outcomes, "_binding", slow_binding)
    assert await outcomes.reconcile_outcomes() == 1
    assert len(reads) == initial_reads
    assert await outcomes.get_outcome(receipt.receipt_id) == first
    assert (await _attempt(case)).reconcile_status == "confirmed_success"


@pytest.mark.parametrize("failure", ["binding", "record", "invalid", "missing"])
async def test_cutoff_failure_closes_only_a_verified_recheck(
    clean_database, case, monkeypatch, failure
):
    monkeypatch.setattr(get_settings(), "OUTCOME_RECHECK_SUCCESSES", True)
    reads = _install_stripe_observer(case, [_refund(case)])
    assert await outcomes.reconcile_outcomes() == 1
    receipt = case["row"].receipt
    first = await outcomes.get_outcome(receipt.receipt_id)
    assert first.outcome == "confirmed_success"
    deadline = receipt.created_at + outcomes.OBSERVATION_WINDOW
    initial_reads = len(reads)
    _advance(monkeypatch, deadline)
    binding = outcomes._binding

    async def interrupted_lookup(session, receipt_id, *, writing=False):
        if not writing:
            raise RuntimeError("temporary lookup failure")
        return await binding(session, receipt_id, writing=writing)

    async def interrupted_write(*args, **kwargs):
        raise RuntimeError("temporary recording failure")

    async def unverifiable(*args, **kwargs):
        if failure == "invalid":
            raise outcomes.OutcomeError("outcome_integrity_invalid")
        return None

    with monkeypatch.context() as patch:
        if failure == "binding":
            patch.setattr(outcomes, "_binding", interrupted_lookup)
        else:
            patch.setattr(outcomes, "_record", interrupted_write)
        verified = failure in ("binding", "record")
        if not verified:
            patch.setattr(outcomes, "_find", unverifiable)
        assert await outcomes.reconcile_outcomes() == int(verified)
    attempt = await _attempt(case)
    assert attempt.reconcile_status == (
        "confirmed_success" if verified else "operator_review"
    )
    assert attempt.reconcile_lease_owner is None
    assert attempt.reconcile_next_probe_at is None
    assert len(reads) == initial_reads
    assert await outcomes.get_outcome(receipt.receipt_id) == first
    assert await outcomes.reconcile_outcomes() == 0


@pytest.mark.parametrize("at_cutoff", [False, True])
async def test_failed_contradiction_write_cannot_hide_behind_prior_success(
    clean_database, case, monkeypatch, at_cutoff
):
    monkeypatch.setattr(get_settings(), "OUTCOME_RECHECK_SUCCESSES", True)
    refunds = [_refund(case)]
    _install_stripe_observer(case, refunds)
    assert await outcomes.reconcile_outcomes() == 1
    receipt = case["row"].receipt
    first = await outcomes.get_outcome(receipt.receipt_id)
    refunds.append({**refunds[0], "id": "re_" + uuid4().hex})
    deadline = receipt.created_at + outcomes.OBSERVATION_WINDOW
    _advance(monkeypatch, deadline - timedelta(seconds=1))
    writes = []

    async def fail_append(session, binding, fields, trust, outcome, *args, **kwargs):
        writes.append((trust, outcome))
        if at_cutoff:
            _advance(monkeypatch, deadline)
        raise RuntimeError("lost write")

    monkeypatch.setattr(outcomes, "_append", fail_append)
    assert await outcomes.reconcile_outcomes() == 0
    assert writes == [("provider_readback", "confirmed_effect_mismatch")]
    assert (await _attempt(case)).reconcile_status == "operator_review"
    assert await outcomes.get_outcome(receipt.receipt_id) == first
    _advance(monkeypatch, deadline)
    assert await outcomes.reconcile_outcomes() == 0


@pytest.mark.parametrize("interruption", ["shutdown", "double_write_failure"])
@pytest.mark.parametrize("near_cutoff", [False, True])
@pytest.mark.parametrize("mapping", ["unchanged", "removed", "replaced"])
async def test_interrupted_recheck_requires_review_after_lease_expiry(
    clean_database, case, monkeypatch, interruption, near_cutoff, mapping
):
    monkeypatch.setattr(get_settings(), "OUTCOME_RECHECK_SUCCESSES", True)
    refunds = [_refund(case)]
    reads = _install_stripe_observer(case, refunds)
    assert await outcomes.reconcile_outcomes() == 1
    receipt = case["row"].receipt
    first = await outcomes.get_outcome(receipt.receipt_id)
    assert first.outcome == "confirmed_success"
    refunds.append({**refunds[0], "id": "re_" + uuid4().hex})
    deadline = receipt.created_at + outcomes.OBSERVATION_WINDOW
    due = (await _attempt(case)).reconcile_next_probe_at
    _advance(monkeypatch, deadline - timedelta(seconds=1) if near_cutoff else due)
    writes = []
    ready = asyncio.Event()

    async def interrupt_schedule(*args, status, **kwargs):
        # The mismatch is in the transaction, but neither it nor the schedule
        # is durable yet. Simulate a shutdown or loss of both database writes.
        writes.append(status)
        if interruption == "shutdown":
            ready.set()
            await asyncio.Event().wait()
        raise RuntimeError("database unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(outcomes, "_schedule", interrupt_schedule)
        if interruption == "shutdown":
            async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
                sweep = tasks.create_task(outcomes.reconcile_outcomes())
                await ready.wait()
                sweep.cancel()
            assert sweep.cancelled()
            assert writes == ["confirmed_effect_mismatch"]
        else:
            assert await outcomes.reconcile_outcomes() == 0
            assert writes == ["confirmed_effect_mismatch", "operator_review"]

    abandoned = await _attempt(case)
    assert abandoned.reconcile_lease_owner is not None
    assert abandoned.reconcile_status == "rechecking"
    if mapping != "unchanged":
        tools = (
            {}
            if mapping == "removed"
            else {receipt.tool: outcomes.adapters.CALENDAR_CONTRACT}
        )
        monkeypatch.setattr(get_settings(), "OUTCOME_TOOLS", tools)
    assert await outcomes.reconcile_outcomes() == 0
    count = len(reads)
    # The duplicate may no longer be visible to another worker.
    refunds.pop()
    _advance(monkeypatch, abandoned.reconcile_lease_expires_at)
    sweeps = await asyncio.gather(
        outcomes.reconcile_outcomes(), outcomes.reconcile_outcomes()
    )
    assert sorted(sweeps) == [0, 1]
    attempt = await _attempt(case)
    assert attempt.reconcile_status == "operator_review"
    assert attempt.reconcile_lease_owner is None
    assert attempt.reconcile_lease_expires_at is None
    assert attempt.reconcile_next_probe_at is None
    assert (await pilot_status())["outcomes"]["review_required"] == 1
    assert await outcomes.get_outcome(receipt.receipt_id) == first
    assert await outcomes.reconcile_outcomes() == 0
    assert len(reads) == count


@pytest.mark.parametrize("confirmed", [False, True])
async def test_retiring_a_tool_does_not_authorize_probes_or_flag_clean_leases(
    clean_database, case, monkeypatch, confirmed
):
    settings = get_settings()
    monkeypatch.setattr(settings, "OUTCOME_RECHECK_SUCCESSES", True)
    reads = _install_stripe_observer(case, [_refund(case)])
    if confirmed:
        assert await outcomes.reconcile_outcomes() == 1
    attempt = await _attempt(case)
    assert attempt.reconcile_lease_owner is None
    count = len(reads)
    _advance(monkeypatch, utc_now() + timedelta(minutes=5))
    with monkeypatch.context() as patch:
        patch.setattr(settings, "OUTCOME_TOOLS", {})
        assert await outcomes.reconcile_outcomes() == 0
        assert (await _attempt(case)).reconcile_status == attempt.reconcile_status
        assert len(reads) == count
    assert await outcomes.reconcile_outcomes() == 1
    assert len(reads) > count


@pytest.mark.parametrize("mapping", ["unchanged", "removed", "replaced"])
async def test_rollback_drains_only_matching_rechecks_without_reading_again(
    clean_database, case, monkeypatch, mapping
):
    settings = get_settings()
    monkeypatch.setattr(settings, "OUTCOME_RECHECK_SUCCESSES", True)
    reads = _install_stripe_observer(case, [_refund(case)])
    assert await outcomes.reconcile_outcomes() == 1
    receipt = case["row"].receipt
    first = await outcomes.get_outcome(receipt.receipt_id)
    assert first.outcome == "confirmed_success"
    queued = await _attempt(case)
    assert queued.reconcile_status == "rechecking"
    count = len(reads)
    monkeypatch.setattr(settings, "OUTCOME_RECHECK_SUCCESSES", False)
    assert await outcomes.reconcile_outcomes() == 0
    _advance(monkeypatch, queued.reconcile_next_probe_at)
    if mapping != "unchanged":
        tools = (
            {}
            if mapping == "removed"
            else {receipt.tool: outcomes.adapters.CALENDAR_CONTRACT}
        )
        with monkeypatch.context() as patch:
            patch.setattr(settings, "OUTCOME_TOOLS", tools)
            assert await outcomes.reconcile_outcomes() == 0
            assert (await _attempt(case)).reconcile_status == "rechecking"
            assert (await pilot_status())["outcomes"]["open"] == 1
    # The original mapping is present for the drain, even after early retirement.
    assert await outcomes.reconcile_outcomes() == 1
    drained = await _attempt(case)
    assert drained.reconcile_status == "confirmed_success"
    assert drained.reconcile_lease_owner is None
    assert drained.reconcile_next_probe_at is None
    assert (await pilot_status())["outcomes"]["open"] == 0
    monkeypatch.setattr(settings, "OUTCOME_TOOLS", {})
    assert await outcomes.reconcile_outcomes() == 0
    assert await outcomes.get_outcome(receipt.receipt_id) == first
    assert len(reads) == count


async def test_cutoff_fallback_cannot_close_a_successor_lease(
    clean_database, case, monkeypatch
):
    monkeypatch.setattr(get_settings(), "OUTCOME_RECHECK_SUCCESSES", True)
    _install_stripe_observer(case, [_refund(case)])
    assert await outcomes.reconcile_outcomes() == 1
    receipt = case["row"].receipt
    first = await outcomes.get_outcome(receipt.receipt_id)
    deadline = receipt.created_at + outcomes.OBSERVATION_WINDOW
    _advance(monkeypatch, deadline)
    successor = uuid4().hex

    async def interrupted_write(*args, lease, **kwargs):
        async with get_session_factory()() as session, session.begin():
            attempt = await session.get(outcomes.Attempt, receipt.dispatch_attempt_id)
            assert attempt.reconcile_lease_owner == lease
            attempt.reconcile_lease_owner = successor
            attempt.reconcile_lease_expires_at = deadline + timedelta(minutes=2)
        raise RuntimeError("temporary write failure after lease handoff")

    monkeypatch.setattr(outcomes, "_record", interrupted_write)
    assert await outcomes.reconcile_outcomes() == 0
    attempt = await _attempt(case)
    assert attempt.reconcile_lease_owner == successor
    assert attempt.reconcile_status == "rechecking"
    assert await outcomes.get_outcome(receipt.receipt_id) == first
