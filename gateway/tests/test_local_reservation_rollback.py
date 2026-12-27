"""A local reservation that provably rolled back leaves its key retryable.

The governed idempotency record is begun before the permit reservation. A
fault inside the reservation's transaction body happens before COMMIT is
issued, so nothing was reserved, charged or run, and the same key must be
free to try again. A fault raised by the COMMIT itself proves nothing: the
server may have applied it, so the key stays held.

Every call here is a real ``POST /mcp/messages`` or a real
``authorize_and_reserve``. The only test inputs beyond the request are
injected faults and timing.
"""

from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.exc import OperationalError

import app.services.permits as permits_module
from app.core.config import get_settings
from app.main import app
from app.services.idempotency import IdempotencyInProgressError
from app.services.permits import (
    PermitReservationRolledBackError,
    get_permit_service,
)
from app.services.service_registry import get_service_registry
from app.services.signing_keys import sha256_hex
from tests.test_duplicate_guard_local_backend import (
    _ledger_count,
    _permit,
    _receipt_outcomes,
    _register_local,
    _use_default_guard,
)
from tests.test_trust_helpers import create_tool_permit, provision_agent_wallet
from tests.test_upstream_retry_cap_enforcement import _call_body, _permit_slot_state

COST = Decimal("2")
LOOKUPS = [
    "find_blocking_unreceipted_execution",
    "find_blocking_duplicate_receipt",
]


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def _database_fault(text: str) -> OperationalError:
    return OperationalError("SELECT 1", {}, Exception(text))


def _fail_lookup(
    monkeypatch: pytest.MonkeyPatch, lookup: str, *, text: str, times: int = 1
) -> dict[str, int]:
    """Make one duplicate lookup raise a database fault ``times`` times."""
    real = getattr(permits_module, lookup)
    state = {"raised": 0}

    async def faulting(*args: Any, **kwargs: Any) -> Any:
        if state["raised"] < times:
            state["raised"] += 1
            raise _database_fault(text)
        return await real(*args, **kwargs)

    monkeypatch.setattr(permits_module, lookup, faulting)
    return state


def _lose_commit_acknowledgement(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """Let the permit service's next transaction commit, then raise.

    This is a driver that reports a failed COMMIT after the server applied
    it. The reservation is really committed by the product; only the
    acknowledgement is replaced by a fault.
    """
    real_get_session_factory = permits_module.get_session_factory
    state = {"committed_then_raised": 0}

    def patched_get_session_factory() -> Any:
        maker = real_get_session_factory()

        def make_session(*args: Any, **kwargs: Any) -> Any:
            session = maker(*args, **kwargs)
            real_begin = session.begin

            def begin(*b_args: Any, **b_kwargs: Any) -> Any:
                real_cm = real_begin(*b_args, **b_kwargs)

                class _AcknowledgementLost:
                    async def __aenter__(self) -> Any:
                        return await real_cm.__aenter__()

                    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
                        if exc_type is not None or state["committed_then_raised"]:
                            return await real_cm.__aexit__(exc_type, exc, tb)
                        await real_cm.__aexit__(None, None, None)
                        state["committed_then_raised"] += 1
                        raise _database_fault("connection was closed")

                return _AcknowledgementLost()

            session.begin = begin
            return session

        return make_session

    monkeypatch.setattr(
        permits_module, "get_session_factory", patched_get_session_factory
    )
    return state


async def _setup(client: AsyncClient, tool_name: str) -> tuple[dict[str, Any], dict]:
    provisioned = await provision_agent_wallet(client)
    provisioned["permit_id"] = await _permit(
        client,
        wallet_id=provisioned["agent_wallet_id"],
        key_id=provisioned["key_id"],
        tool_name=tool_name,
        idem_key=f"permit-{tool_name}",
    )
    # Registered last: the callers' try/finally starts after this returns, so
    # nothing here may fail once the tool is in the process-wide registry.
    runs = _register_local(tool_name, read_only=False)
    return provisioned, runs


def _body(provisioned: dict[str, Any], tool_name: str, key: str) -> dict[str, Any]:
    return _call_body(
        tool_name=tool_name,
        wallet_id=provisioned["agent_wallet_id"],
        permit_id=provisioned["permit_id"],
        idempotency_key=key,
        message="same-action",
    )


def _approve_in_simulation(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let the gateway's own simulation mode grant a required approval."""
    settings = get_settings()
    monkeypatch.setattr(settings, "SIMULATION_MODE_HUMAN_APPROVAL", True)
    monkeypatch.setattr(settings, "SENTINEL_API_URL", "")
    monkeypatch.setattr(settings, "SENTINEL_API_KEY", "")
    monkeypatch.setattr(settings, "SENTINEL_WAIT_SECONDS", 0.0)


@pytest.mark.anyio
@pytest.mark.parametrize("lookup", LOOKUPS)
async def test_a_lookup_fault_leaves_the_same_key_retryable(
    client, clean_database, monkeypatch, lookup
):
    _use_default_guard(monkeypatch)
    tool_name = f"guard.local.fault.{LOOKUPS.index(lookup)}"
    provisioned, runs = await _setup(client, tool_name)
    wallet_id = provisioned["agent_wallet_id"]
    permit_id = provisioned["permit_id"]
    headers = provisioned["agent_headers"]
    try:
        body = _body(provisioned, tool_name, "guard-local-fault-1")
        ledger_before = await _ledger_count(wallet_id)
        with pytest.MonkeyPatch.context() as fault:
            state = _fail_lookup(fault, lookup, text="disk I/O error")
            failed = await client.post("/mcp/messages", json=body, headers=headers)
        assert state["raised"] == 1
        assert failed.status_code == 200, failed.text
        assert failed.json()["error"]["message"] == "internal_error"
        # Nothing was reserved, charged or run.
        assert runs["count"] == 0
        assert await _permit_slot_state(permit_id) == ({}, Decimal("0"))
        assert await _ledger_count(wallet_id) == ledger_before
        assert await _receipt_outcomes(permit_id) == []

        retry = await client.post("/mcp/messages", json=body, headers=headers)
        assert retry.status_code == 200, retry.text
        assert "error" not in retry.json(), retry.text
        assert retry.json()["result"]["receipt"]["outcome"] == "success"
        assert runs["count"] == 1
        _, spent = await _permit_slot_state(permit_id)
        assert spent == COST

        # The guard still refuses a new key for the request the retry ran.
        duplicate = await client.post(
            "/mcp/messages",
            json=_body(provisioned, tool_name, "guard-local-fault-2"),
            headers=headers,
        )
        assert duplicate.json()["error"]["message"] == "duplicate_request_new_key"
        assert runs["count"] == 1
        assert await _receipt_outcomes(permit_id) == ["success", "denied"]
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_a_lookup_fault_after_a_consumed_approval_resolves_the_key(
    client, clean_database, monkeypatch
):
    """A spent approval does not keep a rolled-back reservation's key held.

    The approval authorizes one invoke and stays consumed. The reservation
    rolled back, so the key is released and its retry is refused terminally
    with a signed human_approval_consumed receipt. A held key would answer
    idempotency_in_progress with no receipt, and nothing would ever resolve
    it.
    """
    _use_default_guard(monkeypatch)
    _approve_in_simulation(monkeypatch)
    tool_name = "guard.local.fault.approval"
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    headers = provisioned["agent_headers"]
    runs = _register_local(tool_name, read_only=False)
    try:
        permit = await create_tool_permit(
            client,
            wallet_id=wallet_id,
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            max_credits=10,
            idem_key=f"permit-{tool_name}",
            requires_human_approval=True,
        )
        assert permit["requires_human_approval"] is True
        permit_id = permit["permit_id"]
        body = _call_body(
            tool_name=tool_name,
            wallet_id=wallet_id,
            permit_id=permit_id,
            idempotency_key="guard-local-fault-approval-1",
            message="same-action",
        )
        ledger_before = await _ledger_count(wallet_id)
        with pytest.MonkeyPatch.context() as fault:
            state = _fail_lookup(fault, LOOKUPS[0], text="disk I/O error")
            failed = await client.post("/mcp/messages", json=body, headers=headers)
        assert state["raised"] == 1
        assert failed.json()["error"]["message"] == "internal_error", failed.text
        assert runs["count"] == 0
        assert await _permit_slot_state(permit_id) == ({}, Decimal("0"))

        retry = await client.post("/mcp/messages", json=body, headers=headers)
        assert retry.status_code == 200, retry.text
        retry_error = retry.json()["error"]
        assert retry_error["message"] == "human_approval_consumed", retry_error
        receipt = retry_error["data"]["receipt"]
        assert receipt["outcome"] == "denied", receipt
        assert receipt["reason_code"] == "human_approval_consumed", receipt
        assert receipt["credits_charged"] == "0", receipt
        assert receipt["signature"], receipt
        assert runs["count"] == 0
        assert await _permit_slot_state(permit_id) == ({}, Decimal("0"))
        assert await _ledger_count(wallet_id) == ledger_before
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_a_reservation_that_committed_keeps_its_key_held(
    client, clean_database, monkeypatch
):
    """A fault raised by the COMMIT is not proof of a rollback."""
    _use_default_guard(monkeypatch)
    tool_name = "guard.local.commit.fault"
    provisioned, runs = await _setup(client, tool_name)
    wallet_id = provisioned["agent_wallet_id"]
    permit_id = provisioned["permit_id"]
    headers = provisioned["agent_headers"]
    try:
        body = _body(provisioned, tool_name, "guard-local-commit-1")
        ledger_before = await _ledger_count(wallet_id)
        with pytest.MonkeyPatch.context() as fault:
            state = _lose_commit_acknowledgement(fault)
            failed = await client.post("/mcp/messages", json=body, headers=headers)
        assert state["committed_then_raised"] == 1
        assert failed.json()["error"]["message"] == "internal_error"
        assert runs["count"] == 0
        _, spent = await _permit_slot_state(permit_id)
        assert spent == COST

        retry = await client.post("/mcp/messages", json=body, headers=headers)
        assert retry.json()["error"]["message"] == "idempotency_in_progress"
        assert runs["count"] == 0
        # Not reserved a second time, not charged, no receipt.
        _, spent = await _permit_slot_state(permit_id)
        assert spent == COST
        assert await _ledger_count(wallet_id) == ledger_before
        assert await _receipt_outcomes(permit_id) == []
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
@pytest.mark.parametrize("lookup", LOOKUPS)
async def test_a_write_conflict_inside_a_lookup_is_still_restarted(
    client, clean_database, monkeypatch, lookup
):
    """Naming a rollback must not hide the conflict the restart helper replays."""
    _use_default_guard(monkeypatch)
    tool_name = f"guard.local.conflict.{LOOKUPS.index(lookup)}"
    provisioned, runs = await _setup(client, tool_name)
    try:
        with pytest.MonkeyPatch.context() as fault:
            state = _fail_lookup(fault, lookup, text="database is locked", times=3)
            response = await client.post(
                "/mcp/messages",
                json=_body(provisioned, tool_name, "guard-local-conflict-1"),
                headers=provisioned["agent_headers"],
            )
        assert state["raised"] == 3
        assert "error" not in response.json(), response.text
        assert runs["count"] == 1
        _, spent = await _permit_slot_state(provisioned["permit_id"])
        assert spent == COST
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_a_cancelled_request_whose_lookup_faults_leaves_the_key_retryable(
    client, clean_database, monkeypatch
):
    """The shielded reservation still reports its rollback after a disconnect."""
    _use_default_guard(monkeypatch)
    tool_name = "guard.local.fault.cancel"
    provisioned, runs = await _setup(client, tool_name)
    permit_id = provisioned["permit_id"]
    headers = provisioned["agent_headers"]
    looking = asyncio.Event()
    release = asyncio.Event()

    async def faulting(*_args: Any, **_kwargs: Any) -> None:
        looking.set()
        await release.wait()
        raise _database_fault("disk I/O error")

    request = None
    try:
        body = _body(provisioned, tool_name, "guard-local-cancel-1")
        with pytest.MonkeyPatch.context() as fault:
            fault.setattr(permits_module, LOOKUPS[0], faulting)
            request = asyncio.create_task(
                client.post("/mcp/messages", json=body, headers=headers)
            )
            await asyncio.wait_for(looking.wait(), timeout=10)
            request.cancel()
            await asyncio.sleep(0)
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await request
        assert runs["count"] == 0
        _, spent = await _permit_slot_state(permit_id)
        assert spent == Decimal("0")

        retry = await client.post("/mcp/messages", json=body, headers=headers)
        assert "error" not in retry.json(), retry.text
        assert runs["count"] == 1
        assert await _receipt_outcomes(permit_id) == ["success"]
    finally:
        release.set()
        if request is not None:
            await asyncio.wait({request}, timeout=20)
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_a_cancelled_approval_gated_request_whose_lookup_faults_keeps_its_key_held(
    client, clean_database, monkeypatch
):
    """One rolled-back reservation does not release its key.

    The request is cancelled while the shielded reservation is in flight, and
    a human approval was consumed before it. The reservation still rolls back:
    nothing is reserved, charged or run. The wrapper is handed the
    cancellation and not the rollback, and the cancel path does not release a
    key behind a consumed approval, so the key stays in progress with no
    receipt. Contention on this path behaves the same way. This pins that
    limit so that a change to it is a deliberate one.
    """
    _use_default_guard(monkeypatch)
    _approve_in_simulation(monkeypatch)
    tool_name = "guard.local.fault.cancel.approval"
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    headers = provisioned["agent_headers"]
    runs = _register_local(tool_name, read_only=False)
    looking = asyncio.Event()
    release = asyncio.Event()

    async def faulting(*_args: Any, **_kwargs: Any) -> None:
        looking.set()
        await release.wait()
        raise _database_fault("disk I/O error")

    request = None
    try:
        permit = await create_tool_permit(
            client,
            wallet_id=wallet_id,
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            max_credits=10,
            idem_key=f"permit-{tool_name}",
            requires_human_approval=True,
        )
        permit_id = permit["permit_id"]
        body = _call_body(
            tool_name=tool_name,
            wallet_id=wallet_id,
            permit_id=permit_id,
            idempotency_key="guard-local-cancel-approval-1",
            message="same-action",
        )
        ledger_before = await _ledger_count(wallet_id)
        with pytest.MonkeyPatch.context() as fault:
            fault.setattr(permits_module, LOOKUPS[0], faulting)
            request = asyncio.create_task(
                client.post("/mcp/messages", json=body, headers=headers)
            )
            await asyncio.wait_for(looking.wait(), timeout=10)
            request.cancel()
            await asyncio.sleep(0)
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await request
        assert runs["count"] == 0
        assert await _permit_slot_state(permit_id) == ({}, Decimal("0"))

        retry = await client.post("/mcp/messages", json=body, headers=headers)
        assert retry.status_code == 200, retry.text
        assert retry.json()["error"]["message"] == "idempotency_in_progress", retry.text
        assert runs["count"] == 0
        assert await _receipt_outcomes(permit_id) == []
        assert await _permit_slot_state(permit_id) == ({}, Decimal("0"))
        assert await _ledger_count(wallet_id) == ledger_before
    finally:
        release.set()
        if request is not None:
            await asyncio.wait({request}, timeout=20)
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_the_reservation_names_only_a_fault_before_commit_as_rolled_back(
    client, clean_database, monkeypatch
):
    _use_default_guard(monkeypatch)
    tool_name = "guard.local.fault.type"
    provisioned, _runs = await _setup(client, tool_name)
    permit_id = provisioned["permit_id"]

    async def reserve() -> Any:
        return await get_permit_service().authorize_and_reserve(
            permit_id=permit_id,
            wallet_id=provisioned["agent_wallet_id"],
            tool_name=tool_name,
            estimated_credits=COST,
            key_id=provisioned["key_id"],
            request_hash=sha256_hex({"message": "same-action"}),
        )

    try:
        with pytest.MonkeyPatch.context() as fault:
            _fail_lookup(fault, LOOKUPS[0], text="disk I/O error")
            with pytest.raises(
                PermitReservationRolledBackError, match="rolled back"
            ) as raised:
                await reserve()
        assert isinstance(raised.value.__cause__, OperationalError)
        _, spent = await _permit_slot_state(permit_id)
        assert spent == Decimal("0")

        with pytest.MonkeyPatch.context() as fault:
            _lose_commit_acknowledgement(fault)
            with pytest.raises(OperationalError, match="connection was closed") as lost:
                await reserve()
        assert not isinstance(lost.value, PermitReservationRolledBackError)
        _, spent = await _permit_slot_state(permit_id)
        assert spent == COST
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_a_checkpoint_that_lost_its_operation_keeps_its_verdict(
    client, clean_database, monkeypatch
):
    """The checkpoint's refusal reaches its caller and reserves nothing."""
    _use_default_guard(monkeypatch)
    tool_name = "guard.local.checkpoint.verdict"
    provisioned, _runs = await _setup(client, tool_name)
    permit_id = provisioned["permit_id"]
    refusals = 0

    async def lost_operation(_session: Any) -> None:
        nonlocal refusals
        refusals += 1
        raise IdempotencyInProgressError("idempotency_in_progress")

    try:
        with pytest.raises(IdempotencyInProgressError, match="in_progress"):
            await get_permit_service().authorize_and_reserve(
                permit_id=permit_id,
                wallet_id=provisioned["agent_wallet_id"],
                tool_name=tool_name,
                estimated_credits=COST,
                key_id=provisioned["key_id"],
                on_reserved=lost_operation,
            )
        assert refusals == 1
        assert await _permit_slot_state(permit_id) == ({}, Decimal("0"))
    finally:
        get_service_registry().unregister_local(tool_name)
