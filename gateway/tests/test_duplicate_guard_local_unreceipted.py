"""Cross-key duplicate guard for local calls that have no receipt yet.

A governed local call records its ledger debit on its idempotency record
immediately before it runs the tool, and writes its receipt only after the
tool returns. Between those two points the receipt lookup cannot see the
call, so ``PermitService.authorize_and_reserve`` also reads the idempotency
record. Every prior call here is a real ``POST /mcp/messages``. The only test
inputs beyond the request are injected faults and timing.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import select

import app.services.permits as permits_module
from app.core.config import DuplicateGuardMode, get_settings
from app.db.database import get_session_factory
from app.db.models import IdempotencyRecordModel
from app.main import app
from app.schemas.billing import ServiceCategory
from app.services.agent_money import AgentMoney
from app.services.idempotency import IdempotencyService
from app.services.receipts import ReceiptService
from app.services.refund_reconciliation import get_refund_reconciliation_service
from app.services.service_registry import get_service_registry
from app.services.signing_keys import SigningKeyError
from tests.conftest import requires_sqlite_row_lock_noop
from tests.test_duplicate_guard_local_backend import (
    _ledger_count,
    _permit,
    _receipt_outcomes,
    _register_local,
)
from tests.test_trust_helpers import provision_agent_wallet
from tests.test_upstream_retry_cap_enforcement import _call_body, _permit_slot_state


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def _set_guard(monkeypatch: pytest.MonkeyPatch, mode: DuplicateGuardMode) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "MCP_UPSTREAM_DUPLICATE_GUARD", mode)
    monkeypatch.setattr(settings, "MCP_UPSTREAM_DUPLICATE_GUARD_OVERRIDES", "")


def _register_tool(tool_name: str, func: Callable[..., Any]) -> None:
    get_service_registry().register_local(
        service_id=tool_name,
        name="Test Local Tool",
        description="Test local tool for the cross-key duplicate guard",
        category=ServiceCategory.AGENT_COMMS,
        func=func,
        credits_per_unit=2.0,
        unit_name="call",
    )


async def _call(
    client: AsyncClient,
    provisioned: dict[str, Any],
    *,
    tool_name: str,
    permit_id: str,
    key: str,
    message: str = "same-action",
) -> Response:
    return await client.post(
        "/mcp/messages",
        json=_call_body(
            tool_name=tool_name,
            wallet_id=provisioned["agent_wallet_id"],
            permit_id=permit_id,
            idempotency_key=key,
            message=message,
        ),
        headers=provisioned["agent_headers"],
    )


async def _record_for(key: str) -> IdempotencyRecordModel:
    """Read back the idempotency record the gateway wrote for ``key``."""
    async with get_session_factory()() as session:
        return (
            await session.execute(
                select(IdempotencyRecordModel).where(
                    IdempotencyRecordModel.idempotency_key == key
                )
            )
        ).scalar_one()


def _duplicate_denial(response: Response) -> dict[str, Any] | None:
    """The denial's ``error`` object, or None when the call was not refused."""
    error = response.json().get("error")
    if error and error["message"] == "duplicate_request_new_key":
        return error
    return None


async def _receipt_store_down(*_args: Any, **_kwargs: Any) -> None:
    raise RuntimeError("receipt store down")


async def _run_and_lose_the_receipt(
    client: AsyncClient,
    provisioned: dict[str, Any],
    *,
    tool_name: str,
    permit_id: str,
    key: str,
) -> IdempotencyRecordModel:
    """One real call whose tool runs and whose receipt write then fails.

    This is the state a worker leaves when it stops after the tool's side
    effect: the debit is recorded on the idempotency record, no receipt
    exists, and the original key stays in progress for operator review.
    """
    with patch.object(ReceiptService, "create_receipt", _receipt_store_down):
        first = await _call(
            client, provisioned, tool_name=tool_name, permit_id=permit_id, key=key
        )
    assert first.status_code == 200, first.text
    assert first.json()["error"]["message"] == "internal_error", first.text
    record = await _record_for(key)
    assert record.operation_kind == "local"
    assert record.ledger_entry_id is not None
    assert record.response_json is None
    assert await _receipt_outcomes(permit_id) == []
    return record


@pytest.mark.anyio
@pytest.mark.parametrize(
    "mode",
    [
        DuplicateGuardMode.AUTO,
        DuplicateGuardMode.ENFORCE,
        DuplicateGuardMode.PROTECT_PENDING,
    ],
)
async def test_local_call_that_ran_without_a_receipt_blocks_a_fresh_key(
    client, clean_database, monkeypatch, caplog, mode
):
    """The tool ran once; a new key carrying the same request must not run it."""
    _set_guard(monkeypatch, mode)
    caplog.set_level(logging.INFO, logger="app.services.permits")
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    tool_name = f"guard.local.unreceipted.{mode.value}"
    runs = _register_local(tool_name, read_only=False)
    try:
        permit_id = await _permit(
            client,
            wallet_id=wallet_id,
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            idem_key=f"permit-guard-local-unreceipted-{mode.value}",
        )
        record = await _run_and_lose_the_receipt(
            client,
            provisioned,
            tool_name=tool_name,
            permit_id=permit_id,
            key="guard-local-unreceipted-1",
        )
        assert runs["count"] == 1
        counts, spent = await _permit_slot_state(permit_id)
        ledger_after_first = await _ledger_count(wallet_id)

        # The original key is held for review and never runs the tool again.
        same_key = await _call(
            client,
            provisioned,
            tool_name=tool_name,
            permit_id=permit_id,
            key="guard-local-unreceipted-1",
        )
        assert same_key.json()["error"]["message"] == "idempotency_in_progress"

        fresh_key = await _call(
            client,
            provisioned,
            tool_name=tool_name,
            permit_id=permit_id,
            key="guard-local-unreceipted-2",
        )
        assert fresh_key.status_code == 200, fresh_key.text
        error = _duplicate_denial(fresh_key)
        assert error is not None, fresh_key.text
        assert error["data"]["details"] == {
            "prior_idempotency_record_id": record.record_id,
            "prior_state": "in_progress",
            "request_hash": record.request_hash,
        }
        receipt = error["data"]["receipt"]
        assert receipt["outcome"] == "denied"
        assert receipt["reason_code"] == "duplicate_request_new_key"
        assert receipt["request_hash"] == record.request_hash
        # Refused before any effect: no run, no reservation, no debit.
        assert runs["count"] == 1
        assert await _permit_slot_state(permit_id) == (counts, spent)
        assert await _ledger_count(wallet_id) == ledger_after_first
        assert await _receipt_outcomes(permit_id) == ["denied"]
        assert any(
            "Duplicate request detected" in entry.getMessage()
            and f"prior_record={record.record_id}" in entry.getMessage()
            for entry in caplog.records
        )
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_log_mode_reports_the_unreceipted_call_and_allows_the_repeat(
    client, clean_database, monkeypatch, caplog
):
    _set_guard(monkeypatch, DuplicateGuardMode.LOG)
    caplog.set_level(logging.WARNING, logger="app.services.permits")
    provisioned = await provision_agent_wallet(client)
    tool_name = "guard.local.unreceipted.log"
    runs = _register_local(tool_name, read_only=False)
    try:
        permit_id = await _permit(
            client,
            wallet_id=provisioned["agent_wallet_id"],
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            idem_key="permit-guard-local-unreceipted-log",
        )
        record = await _run_and_lose_the_receipt(
            client,
            provisioned,
            tool_name=tool_name,
            permit_id=permit_id,
            key="guard-local-unreceipted-log-1",
        )
        repeat = await _call(
            client,
            provisioned,
            tool_name=tool_name,
            permit_id=permit_id,
            key="guard-local-unreceipted-log-2",
        )
        assert repeat.json()["result"]["receipt"]["outcome"] == "success"
        assert runs["count"] == 2
        assert any(
            "allowing in observe mode" in entry.getMessage()
            and f"prior_record={record.record_id}" in entry.getMessage()
            for entry in caplog.records
        )
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
@pytest.mark.parametrize("opt_out", ["permit_allows_repeats", "guard_off"])
async def test_opt_outs_still_allow_a_repeat_of_an_unreceipted_call(
    client, clean_database, monkeypatch, opt_out
):
    _set_guard(
        monkeypatch,
        DuplicateGuardMode.OFF
        if opt_out == "guard_off"
        else DuplicateGuardMode.ENFORCE,
    )
    provisioned = await provision_agent_wallet(client)
    tool_name = f"guard.local.unreceipted.{opt_out}"
    runs = _register_local(tool_name, read_only=False)
    try:
        permit_id = await _permit(
            client,
            wallet_id=provisioned["agent_wallet_id"],
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            idem_key=f"permit-guard-local-unreceipted-{opt_out}",
            allow_identical_repeats=opt_out == "permit_allows_repeats",
        )
        await _run_and_lose_the_receipt(
            client,
            provisioned,
            tool_name=tool_name,
            permit_id=permit_id,
            key=f"guard-local-{opt_out}-1",
        )
        repeat = await _call(
            client,
            provisioned,
            tool_name=tool_name,
            permit_id=permit_id,
            key=f"guard-local-{opt_out}-2",
        )
        assert repeat.json()["result"]["receipt"]["outcome"] == "success"
        assert runs["count"] == 2
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_a_changed_request_is_not_blocked_by_an_unreceipted_call(
    client, clean_database, monkeypatch
):
    _set_guard(monkeypatch, DuplicateGuardMode.ENFORCE)
    provisioned = await provision_agent_wallet(client)
    tool_name = "guard.local.unreceipted.changed"
    runs = _register_local(tool_name, read_only=False)
    try:
        permit_id = await _permit(
            client,
            wallet_id=provisioned["agent_wallet_id"],
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            idem_key="permit-guard-local-unreceipted-changed",
        )
        await _run_and_lose_the_receipt(
            client,
            provisioned,
            tool_name=tool_name,
            permit_id=permit_id,
            key="guard-local-changed-1",
        )
        other = await _call(
            client,
            provisioned,
            tool_name=tool_name,
            permit_id=permit_id,
            key="guard-local-changed-2",
            message="another-action",
        )
        assert other.json()["result"]["receipt"]["outcome"] == "success"
        assert runs["count"] == 2
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_a_call_that_was_never_charged_does_not_block(
    client, clean_database, monkeypatch
):
    """No debit means the tool was never cleared to run, so nothing blocks."""
    _set_guard(monkeypatch, DuplicateGuardMode.ENFORCE)
    provisioned = await provision_agent_wallet(client)
    tool_name = "guard.local.uncharged"
    runs = _register_local(tool_name, read_only=False)

    async def _charge_backend_down(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("charge backend down")

    try:
        permit_id = await _permit(
            client,
            wallet_id=provisioned["agent_wallet_id"],
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            idem_key="permit-guard-local-uncharged",
        )
        with patch.object(AgentMoney, "charge", _charge_backend_down):
            first = await _call(
                client,
                provisioned,
                tool_name=tool_name,
                permit_id=permit_id,
                key="guard-local-uncharged-1",
            )
        assert first.json()["error"]["message"] == "internal_error", first.text
        record = await _record_for("guard-local-uncharged-1")
        assert record.ledger_entry_id is None
        assert runs["count"] == 0

        fresh_key = await _call(
            client,
            provisioned,
            tool_name=tool_name,
            permit_id=permit_id,
            key="guard-local-uncharged-2",
        )
        assert fresh_key.json()["result"]["receipt"]["outcome"] == "success"
        assert runs["count"] == 1
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_a_call_still_running_blocks_then_its_receipt_takes_over(
    client, clean_database, monkeypatch
):
    """An identical call is refused while the first runs and after it settles."""
    _set_guard(monkeypatch, DuplicateGuardMode.ENFORCE)
    provisioned = await provision_agent_wallet(client)
    tool_name = "guard.local.inflight"
    runs = {"count": 0}
    started = asyncio.Event()
    release = asyncio.Event()

    async def _slow(message: str = "") -> dict[str, Any]:
        runs["count"] += 1
        if runs["count"] == 1:
            # Only the first run waits, so a repeat the guard lets through
            # finishes and is counted instead of hanging the test.
            started.set()
            await release.wait()
        return {"message": message}

    _register_tool(tool_name, _slow)
    first_call = None
    try:
        permit_id = await _permit(
            client,
            wallet_id=provisioned["agent_wallet_id"],
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            idem_key="permit-guard-local-inflight",
        )
        first_call = asyncio.create_task(
            _call(
                client,
                provisioned,
                tool_name=tool_name,
                permit_id=permit_id,
                key="guard-local-inflight-1",
            )
        )
        await asyncio.wait_for(started.wait(), timeout=20)
        record = await _record_for("guard-local-inflight-1")

        while_running = await _call(
            client,
            provisioned,
            tool_name=tool_name,
            permit_id=permit_id,
            key="guard-local-inflight-2",
        )
        error = _duplicate_denial(while_running)
        assert error is not None, while_running.text
        assert error["data"]["details"] == {
            "prior_idempotency_record_id": record.record_id,
            "prior_state": "in_progress",
            "request_hash": record.request_hash,
        }

        release.set()
        first = await asyncio.wait_for(first_call, timeout=20)
        success = first.json()["result"]["receipt"]
        assert success["outcome"] == "success"

        after_settling = await _call(
            client,
            provisioned,
            tool_name=tool_name,
            permit_id=permit_id,
            key="guard-local-inflight-3",
        )
        error = _duplicate_denial(after_settling)
        assert error is not None, after_settling.text
        assert error["data"]["details"] == {
            "prior_receipt_id": success["receipt_id"],
            "prior_outcome": "success",
            "request_hash": record.request_hash,
        }
        assert runs["count"] == 1
    finally:
        release.set()
        if first_call is not None:
            await asyncio.wait({first_call}, timeout=20)
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_an_identical_call_that_reserves_before_the_first_is_charged_also_runs(
    client, clean_database, monkeypatch
):
    """Both calls run when the second reserves before the first is charged.

    The record lookup matches a call from the time its debit is linked to its
    record. A first call that has reserved its permit and is not charged yet
    has no debit, so an identical call under a new key is not refused, and
    identical calls sent at the same moment both run. This pins that limit so
    that a change to it is a deliberate one.
    """
    from app.routers import mcp as mcp_router

    _set_guard(monkeypatch, DuplicateGuardMode.ENFORCE)
    provisioned = await provision_agent_wallet(client)
    tool_name = "guard.local.before.charge"
    runs = _register_local(tool_name)
    reserved = asyncio.Event()
    release = asyncio.Event()
    charge = mcp_router._charge_and_checkpoint
    charges = {"count": 0}

    async def _held_before_the_first_charge(**kwargs: Any) -> Any:
        charges["count"] += 1
        if charges["count"] == 1:
            reserved.set()
            await release.wait()
        return await charge(**kwargs)

    monkeypatch.setattr(
        mcp_router, "_charge_and_checkpoint", _held_before_the_first_charge
    )
    first_call = None
    try:
        permit_id = await _permit(
            client,
            wallet_id=provisioned["agent_wallet_id"],
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            idem_key="permit-guard-local-before-charge",
        )
        first_call = asyncio.create_task(
            _call(
                client,
                provisioned,
                tool_name=tool_name,
                permit_id=permit_id,
                key="guard-local-before-charge-1",
            )
        )
        await asyncio.wait_for(reserved.wait(), timeout=20)
        record = await _record_for("guard-local-before-charge-1")
        assert record.ledger_entry_id is None
        assert record.response_json is None

        second = await _call(
            client,
            provisioned,
            tool_name=tool_name,
            permit_id=permit_id,
            key="guard-local-before-charge-2",
        )
        assert _duplicate_denial(second) is None, second.text
        assert second.json()["result"]["receipt"]["outcome"] == "success"
        assert runs["count"] == 1

        release.set()
        first = await asyncio.wait_for(first_call, timeout=20)
        assert first.json()["result"]["receipt"]["outcome"] == "success"
        assert runs["count"] == 2
        assert await _receipt_outcomes(permit_id) == ["success", "success"]
    finally:
        release.set()
        if first_call is not None:
            await asyncio.wait({first_call}, timeout=20)
        get_service_registry().unregister_local(tool_name)


@requires_sqlite_row_lock_noop
@pytest.mark.anyio
async def test_a_receipt_written_between_the_two_lookups_is_still_seen(
    client, clean_database, monkeypatch
):
    """The record is read before the receipt, so a hand-over cannot hide a call.

    A call's evidence moves one way: a debit on its record, then a receipt.
    Here the first call is still uncharged when the second call reads records,
    and has charged, run and written its receipt by the time the second call
    reads receipts. Reading receipts first would miss it in the mirror case.

    The second call is paused inside its reservation while the first writes
    its receipt. On PostgreSQL the reservation's row lock on the permit makes
    that receipt insert wait, so this interleave exists only where the lock is
    a no-op.
    """
    _set_guard(monkeypatch, DuplicateGuardMode.ENFORCE)
    provisioned = await provision_agent_wallet(client)
    tool_name = "guard.local.handover"
    runs = _register_local(tool_name, read_only=False)
    charge_entered = asyncio.Event()
    charge_may_proceed = asyncio.Event()
    real_charge = AgentMoney.charge
    charges = {"count": 0}

    async def _held_first_charge(self: AgentMoney, *args: Any, **kwargs: Any) -> Any:
        charges["count"] += 1
        if charges["count"] == 1:
            charge_entered.set()
            await charge_may_proceed.wait()
        return await real_charge(self, *args, **kwargs)

    real_record_lookup = permits_module.find_blocking_unreceipted_execution
    in_flight: dict[str, Any] = {}

    async def _first_call_finishes_after_the_record_read(
        *args: Any, **kwargs: Any
    ) -> Any:
        found = await real_record_lookup(*args, **kwargs)
        if "first" not in in_flight:
            assert found is None
            charge_may_proceed.set()
            in_flight["first"] = await asyncio.wait_for(in_flight["task"], timeout=20)
        return found

    try:
        permit_id = await _permit(
            client,
            wallet_id=provisioned["agent_wallet_id"],
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            idem_key="permit-guard-local-handover",
        )
        with patch.object(AgentMoney, "charge", _held_first_charge):
            in_flight["task"] = asyncio.create_task(
                _call(
                    client,
                    provisioned,
                    tool_name=tool_name,
                    permit_id=permit_id,
                    key="guard-local-handover-1",
                )
            )
            await asyncio.wait_for(charge_entered.wait(), timeout=20)
            with patch.object(
                permits_module,
                "find_blocking_unreceipted_execution",
                _first_call_finishes_after_the_record_read,
            ):
                second = await _call(
                    client,
                    provisioned,
                    tool_name=tool_name,
                    permit_id=permit_id,
                    key="guard-local-handover-2",
                )
        success = in_flight["first"].json()["result"]["receipt"]
        assert success["outcome"] == "success"
        error = _duplicate_denial(second)
        assert error is not None, second.text
        assert error["data"]["details"]["prior_receipt_id"] == success["receipt_id"]
        assert runs["count"] == 1
    finally:
        charge_may_proceed.set()
        if in_flight.get("task") is not None:
            await asyncio.wait({in_flight["task"]}, timeout=20)
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_protect_pending_leaves_a_receipted_call_to_its_receipt(
    client, clean_database, monkeypatch
):
    """A success receipt exists, so the open record must not block on its own.

    The receipt committed and only the record's completion was lost. Under
    ``protect_pending`` a finished success permits a new call, and the record
    lookup must not turn that into a refusal.
    """
    _set_guard(monkeypatch, DuplicateGuardMode.PROTECT_PENDING)
    provisioned = await provision_agent_wallet(client)
    tool_name = "guard.local.receipted"
    runs = _register_local(tool_name, read_only=False)

    async def _completion_lost(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("record completion lost")

    try:
        permit_id = await _permit(
            client,
            wallet_id=provisioned["agent_wallet_id"],
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            idem_key="permit-guard-local-receipted",
        )
        with patch.object(IdempotencyService, "complete", _completion_lost):
            first = await _call(
                client,
                provisioned,
                tool_name=tool_name,
                permit_id=permit_id,
                key="guard-local-receipted-1",
            )
        assert first.json()["error"]["message"] == "internal_error", first.text
        record = await _record_for("guard-local-receipted-1")
        assert record.ledger_entry_id is not None
        assert record.response_json is None
        assert await _receipt_outcomes(permit_id) == ["success"]

        fresh_key = await _call(
            client,
            provisioned,
            tool_name=tool_name,
            permit_id=permit_id,
            key="guard-local-receipted-2",
        )
        assert fresh_key.json()["result"]["receipt"]["outcome"] == "success"
        assert runs["count"] == 2
    finally:
        get_service_registry().unregister_local(tool_name)


async def _refund_down(*_args: Any, **_kwargs: Any) -> None:
    raise RuntimeError("refund down")


async def _signing_key_disabled(*_args: Any, **_kwargs: Any) -> None:
    raise SigningKeyError("signing_key_disabled")


async def _fail_unrefunded_and_unsigned(
    client: AsyncClient,
    provisioned: dict[str, Any],
    *,
    tool_name: str,
    permit_id: str,
    key: str,
) -> IdempotencyRecordModel:
    """One real call whose tool fails, whose refund fails, and whose receipt
    cannot be signed. The gateway stores the error on the record and signs the
    ``failed_unrefunded`` receipt later, from a replica whose key can sign."""
    with (
        patch.object(AgentMoney, "refund_charge", _refund_down),
        patch.object(ReceiptService, "create_receipt", _signing_key_disabled),
    ):
        first = await _call(
            client, provisioned, tool_name=tool_name, permit_id=permit_id, key=key
        )
    assert first.status_code == 200, first.text
    reconciliation = first.json()["error"]["data"]["refund_reconciliation"]
    assert reconciliation["receipt_status"] == "unsigned", first.text
    record = await _record_for(key)
    assert record.ledger_entry_id is not None
    assert record.response_json is not None
    assert await _receipt_outcomes(permit_id) == []
    return record


def _register_failing_tool(tool_name: str) -> dict[str, int]:
    runs = {"count": 0}

    def _raises(message: str = "") -> dict[str, Any]:
        runs["count"] += 1
        raise RuntimeError("tool failed")

    _register_tool(tool_name, _raises)
    return runs


@pytest.mark.anyio
async def test_a_failure_awaiting_its_signature_blocks_until_and_after_signing(
    client, clean_database, monkeypatch
):
    _set_guard(monkeypatch, DuplicateGuardMode.ENFORCE)
    provisioned = await provision_agent_wallet(client)
    tool_name = "guard.local.unsigned.enforce"
    runs = _register_failing_tool(tool_name)
    try:
        permit_id = await _permit(
            client,
            wallet_id=provisioned["agent_wallet_id"],
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            idem_key="permit-guard-local-unsigned-enforce",
        )
        record = await _fail_unrefunded_and_unsigned(
            client,
            provisioned,
            tool_name=tool_name,
            permit_id=permit_id,
            key="guard-local-unsigned-1",
        )
        assert runs["count"] == 1

        before_signing = await _call(
            client,
            provisioned,
            tool_name=tool_name,
            permit_id=permit_id,
            key="guard-local-unsigned-2",
        )
        error = _duplicate_denial(before_signing)
        assert error is not None, before_signing.text
        assert error["data"]["details"] == {
            "prior_idempotency_record_id": record.record_id,
            "prior_state": "receipt_pending",
            "request_hash": record.request_hash,
        }

        # The product signs the pending receipt; the verdict must not change.
        assert await get_refund_reconciliation_service().sign_unsigned_pending() == (
            1,
            0,
        )
        assert await _receipt_outcomes(permit_id) == ["denied", "failed_unrefunded"]

        after_signing = await _call(
            client,
            provisioned,
            tool_name=tool_name,
            permit_id=permit_id,
            key="guard-local-unsigned-3",
        )
        error = _duplicate_denial(after_signing)
        assert error is not None, after_signing.text
        assert error["data"]["details"]["prior_outcome"] == "failed_unrefunded"
        assert runs["count"] == 1
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_protect_pending_allows_a_repeat_of_a_failure_awaiting_its_signature(
    client, clean_database, monkeypatch
):
    """An error already returned to the caller is not pending, signed or not."""
    _set_guard(monkeypatch, DuplicateGuardMode.PROTECT_PENDING)
    provisioned = await provision_agent_wallet(client)
    tool_name = "guard.local.unsigned.pending"
    runs = _register_failing_tool(tool_name)
    try:
        permit_id = await _permit(
            client,
            wallet_id=provisioned["agent_wallet_id"],
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            idem_key="permit-guard-local-unsigned-pending",
        )
        await _fail_unrefunded_and_unsigned(
            client,
            provisioned,
            tool_name=tool_name,
            permit_id=permit_id,
            key="guard-local-unsigned-pending-1",
        )
        repeat = await _call(
            client,
            provisioned,
            tool_name=tool_name,
            permit_id=permit_id,
            key="guard-local-unsigned-pending-2",
        )
        assert _duplicate_denial(repeat) is None, repeat.text
        assert runs["count"] == 2
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_an_unreceipted_call_blocks_until_the_window_ends(
    client, clean_database, monkeypatch
):
    """The record's window is measured in seconds from the start of its call.

    Both probes read the guard's clock at an offset from the earlier call's
    own start, as the upstream window test does, so neither waits. One second
    inside a 60 second window still blocks; one second past it does not.
    """
    _set_guard(monkeypatch, DuplicateGuardMode.ENFORCE)
    monkeypatch.setattr(get_settings(), "MCP_UPSTREAM_DUPLICATE_WINDOW_SECONDS", 60)
    provisioned = await provision_agent_wallet(client)
    tool_name = "guard.local.unreceipted.window"
    runs = _register_local(tool_name, read_only=False)
    try:
        permit_id = await _permit(
            client,
            wallet_id=provisioned["agent_wallet_id"],
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            idem_key="permit-guard-local-unreceipted-window",
        )
        record = await _run_and_lose_the_receipt(
            client,
            provisioned,
            tool_name=tool_name,
            permit_id=permit_id,
            key="guard-local-window-1",
        )
        started = record.created_at

        with patch.object(
            permits_module, "utc_now", lambda: started + timedelta(seconds=59)
        ):
            inside = await _call(
                client,
                provisioned,
                tool_name=tool_name,
                permit_id=permit_id,
                key="guard-local-window-2",
            )
        denial = _duplicate_denial(inside)
        assert denial is not None, inside.text
        details = denial["data"]["details"]
        assert details["prior_idempotency_record_id"] == record.record_id
        assert runs["count"] == 1

        with patch.object(
            permits_module, "utc_now", lambda: started + timedelta(seconds=61)
        ):
            outside = await _call(
                client,
                provisioned,
                tool_name=tool_name,
                permit_id=permit_id,
                key="guard-local-window-3",
            )
        assert "error" not in outside.json(), outside.text
        assert outside.json()["result"]["receipt"]["outcome"] == "success"
        assert runs["count"] == 2
    finally:
        get_service_registry().unregister_local(tool_name)
