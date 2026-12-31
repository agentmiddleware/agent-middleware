"""Every periodic repair runs even when a sibling stage raises."""

import asyncio
from contextlib import ExitStack
from datetime import datetime
from unittest.mock import AsyncMock, Mock, patch

import pytest

import app.main as main
from app.services.awi_session import AWISessionManager
from app.services.idempotency import IdempotencyService
from app.services.mcp_dispatch_attempts import McpDispatchAttemptService
from app.services.mcp_dispatch_reconciliation import McpDispatchReconciliationService
from app.services.permits import PermitService
from app.services.refund_reconciliation import RefundReconciliationService
from app.services.telemetry_pm import EventStore
from app.services.webauthn_provider import WebAuthnProvider


PROOF = {
    "webauthn": (WebAuthnProvider, "cleanup_expired"),
    "awi_sessions": (AWISessionManager, "cleanup_expired_async"),
    "telemetry_retention": (EventStore, "_evict_expired"),
}

DATABASE = {
    "dispatch": (McpDispatchReconciliationService, "reconcile"),
    "dispatch_metrics": (McpDispatchAttemptService, "summarize"),
    "permit_budgets": (PermitService, "reconcile_budgets"),
    "idempotency": (IdempotencyService, "reconcile_stuck_records"),
    "refund_signing": (RefundReconciliationService, "sign_unsigned_pending"),
}


@pytest.mark.anyio
@pytest.mark.parametrize("stage", [*PROOF, *DATABASE])
async def test_failed_stage_preserves_its_clock_and_runs_other_stages(
    clean_database, monkeypatch, stage
):
    monkeypatch.setattr(main.settings, "ENABLE_PROOF_SURFACES", True)
    monkeypatch.setattr(main.get_settings(), "ENABLE_PROOF_SURFACES", True)
    log = Mock()
    monkeypatch.setattr(main, "logger", log)
    stages = PROOF | DATABASE
    last_success = {}
    service, method = stages[stage]
    fault = RuntimeError("do not log the exception payload")
    with patch.object(service, method, side_effect=fault) as failed:
        await main._cleanup_pass(last_success)
        failed.assert_called_once()
    assert last_success.keys() == stages.keys()
    assert last_success[stage] is None
    for name in stages.keys() - {stage}:
        assert datetime.fromisoformat(last_success[name]).tzinfo is not None
    log.warning.assert_called_once_with(
        "cleanup_error", stage=stage, error_type="RuntimeError", last_success_utc=None
    )
    first = last_success.copy()
    log.info.assert_any_call("cleanup_heartbeat", last_success_utc=first)

    await main._cleanup_pass(last_success)
    assert all(last_success.values())
    previous = last_success.copy()
    with patch.object(service, method, side_effect=fault):
        await main._cleanup_pass(last_success)
    assert last_success[stage] == previous[stage]
    assert all(last_success[name] != previous[name] for name in stages.keys() - {stage})
    log.warning.assert_called_with(
        "cleanup_error",
        stage=stage,
        error_type="RuntimeError",
        last_success_utc=previous[stage],
    )
    log.info.assert_any_call("cleanup_heartbeat", last_success_utc=first)
    log.info.assert_any_call("cleanup_heartbeat", last_success_utc=last_success)
    assert str(fault) not in str(log.mock_calls)


@pytest.mark.anyio
async def test_cleanup_cancellation_stops_before_later_repairs(
    clean_database, monkeypatch
):
    monkeypatch.setattr(main.settings, "ENABLE_PROOF_SURFACES", False)
    log = Mock()
    monkeypatch.setattr(main, "logger", log)
    monkeypatch.setattr(
        McpDispatchAttemptService,
        "summarize",
        AsyncMock(side_effect=asyncio.CancelledError),
    )
    budgets = AsyncMock()
    monkeypatch.setattr(PermitService, "reconcile_budgets", budgets)
    last_success = {}
    with pytest.raises(asyncio.CancelledError):
        await main._cleanup_pass(last_success)
    assert last_success["dispatch"]
    assert last_success["dispatch_metrics"] is None
    budgets.assert_not_called()
    log.warning.assert_not_called()


@pytest.mark.anyio
async def test_periodic_cleanup_keeps_repairing_through_metrics_failures(
    clean_database, monkeypatch
):
    """Exercise the scheduled worker, including its real shutdown cancellation."""
    completed = asyncio.Event()
    sleep = asyncio.sleep
    ticks = 0

    async def accelerated(delay, result=None):
        nonlocal ticks
        if delay == 300:
            ticks += 1
            if ticks > 2:
                completed.set()
                await asyncio.Event().wait()
            return result
        return await sleep(delay, result)

    monkeypatch.setattr(main.settings, "ENABLE_PROOF_SURFACES", False)
    monkeypatch.setattr(main.asyncio, "sleep", accelerated)
    monkeypatch.setattr(
        "app.services.upstream_mcp.register_configured_upstream_mcp",
        AsyncMock(return_value=None),
    )
    monkeypatch.setattr(
        McpDispatchAttemptService, "summarize", AsyncMock(side_effect=RuntimeError)
    )
    log = Mock()
    monkeypatch.setattr(main, "logger", log)
    with ExitStack() as patches:
        repairs = []
        for name in ("permit_budgets", "idempotency", "refund_signing"):
            service, method = DATABASE[name]
            repairs.append(
                patches.enter_context(
                    patch.object(
                        service,
                        method,
                        autospec=True,
                        side_effect=getattr(service, method),
                    )
                )
            )
        async with main.lifespan(main.app):
            await asyncio.wait_for(completed.wait(), timeout=20)
        for repair in repairs:
            assert repair.await_count == 2

    passes = [
        call.kwargs["last_success_utc"]
        for call in log.info.call_args_list
        if call.args[0] == "cleanup_heartbeat"
    ]
    assert len(passes) == 2
    for snapshot in passes:
        assert snapshot.keys() == DATABASE.keys()
        assert snapshot["dispatch_metrics"] is None
        for stage in DATABASE.keys() - {"dispatch_metrics"}:
            assert snapshot[stage]
            assert passes[0][stage] != passes[1][stage]
    log.info.assert_any_call("cleanup_task_stopped")


@pytest.mark.anyio
async def test_cleanup_skips_disabled_stages(monkeypatch):
    monkeypatch.setattr(main.settings, "DATABASE_URL", "")
    monkeypatch.setattr(main.settings, "ENABLE_PROOF_SURFACES", False)
    last_success = {}
    await main._cleanup_pass(last_success)
    assert last_success == {}

    monkeypatch.setattr(main.settings, "ENABLE_PROOF_SURFACES", True)
    monkeypatch.setattr(main.get_settings(), "ENABLE_PROOF_SURFACES", True)
    await main._cleanup_pass(last_success)
    assert last_success.keys() == {"webauthn", "awi_sessions"}
