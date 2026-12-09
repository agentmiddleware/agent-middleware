"""One refunded upstream call gives its permit reservation back once (#434).

Two writers can hand back the reservation of a failed upstream call: the
dispatch reconciler, which is keyed on the attempt and gated by
``budget_released_at``, and the operator refund retry, which is keyed on the
pending work item. The retry used to decrement ``spent_credits`` without
reading or setting ``budget_released_at``, so the pair released the same
reservation twice in either order and the permit admitted one more call than
``max_credits`` allows.

Every scenario below drives the product routes. The only injected fault is
the refund checkpoint (``mark_debit_refunded``) raising, either after its
commit (a lost acknowledgement) or before it (a rollback).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core.time import utc_now
from app.db.database import get_session_factory
from app.db.models import (
    LedgerEntryModel,
    McpDispatchAttemptModel,
    PermitModel,
    ReceiptModel,
)
from app.main import app
from app.services.mcp_dispatch_attempts import McpDispatchAttemptService
from app.services.mcp_dispatch_reconciliation import (
    get_mcp_dispatch_reconciliation_service,
)
from app.services.ownership import CallerIdentity
from app.services.permits import get_permit_service
from app.services.service_registry import get_service_registry
from tests.conftest import interleaving_factory, requires_sqlite_row_lock_noop
from tests.test_mcp_upstream_governed import (
    ExecutorMode,
    FakeUpstreamExecutor,
    _call_body,
    _register_upstream,
)
from tests.test_trust_helpers import (
    BOOTSTRAP_HEADERS,
    create_tool_permit,
    provision_agent_wallet,
)

CALL_COST = Decimal("2")
MAX_CREDITS = Decimal("4")
SWEEP_IDLE_SECONDS = 300


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as instance:
        yield instance


class _Scenario:
    """A permit with one failed upstream call whose live refund path raised."""

    def __init__(
        self,
        *,
        client: AsyncClient,
        tool_name: str,
        executor: FakeUpstreamExecutor,
        provisioned: dict[str, Any],
        permit_id: str,
        opening_balance: Decimal,
    ) -> None:
        self.client = client
        self.tool_name = tool_name
        self.executor = executor
        self.provisioned = provisioned
        self.wallet_id: str = provisioned["agent_wallet_id"]
        self.permit_id = permit_id
        self.opening_balance = opening_balance
        self.receipt_id = ""
        self.attempt_id = ""
        self.ledger_entry_id = ""
        self._calls = 0

    async def call(self) -> dict[str, Any]:
        self._calls += 1
        response = await self.client.post(
            "/mcp/messages",
            json=_call_body(
                tool_name=self.tool_name,
                wallet_id=self.wallet_id,
                permit_id=self.permit_id,
                idempotency_key=f"{self.tool_name}-call-{self._calls}",
                message=f"call {self._calls}",
            ),
            headers=self.provisioned["agent_headers"],
        )
        assert response.status_code == 200, response.text
        return response.json()

    async def spent_credits(self) -> Decimal:
        permit = await get_permit_service().get_permit(self.permit_id)
        assert permit is not None
        return permit.spent_credits

    async def calls_counted(self) -> int:
        """The permit's ``max_calls_per_tool`` counter for this tool."""
        async with get_session_factory()() as session:
            permit = await session.get(PermitModel, self.permit_id)
        assert permit is not None
        counts = json.loads(permit.tool_call_counts_json or "{}")
        return int(counts.get(self.tool_name, 0))

    async def wallet_paid(self) -> Decimal:
        wallet = await self.client.get(
            f"/v1/billing/wallets/{self.wallet_id}",
            headers=self.provisioned["agent_headers"],
        )
        assert wallet.status_code == 200
        return self.opening_balance - Decimal(wallet.json()["balance_exact"])

    async def attempt(self) -> McpDispatchAttemptModel:
        async with get_session_factory()() as session:
            attempt = await session.get(McpDispatchAttemptModel, self.attempt_id)
        assert attempt is not None
        return attempt

    async def refund_rows(self) -> int:
        async with get_session_factory()() as session:
            rows = (
                await session.execute(
                    select(LedgerEntryModel).where(
                        LedgerEntryModel.wallet_id == self.wallet_id,
                        LedgerEntryModel.action == "refund",
                    )
                )
            ).scalars()
            return len(list(rows))

    async def sweep(self) -> int:
        """Run the periodic dispatch reconciliation once the attempt is idle."""
        async with get_session_factory()() as session:
            async with session.begin():
                attempt = await session.get(McpDispatchAttemptModel, self.attempt_id)
                assert attempt is not None
                attempt.updated_at = utc_now() - timedelta(
                    seconds=SWEEP_IDLE_SECONDS * 2
                )
                session.add(attempt)
        result = await get_mcp_dispatch_reconciliation_service().reconcile(
            idle_seconds=SWEEP_IDLE_SECONDS
        )
        assert not result.failed_attempt_ids
        return result.budget_released

    async def operator_retry(self):
        return await self.client.post(
            f"/v1/receipts/reconciliation/refunds/{self.receipt_id}/retry",
            headers=BOOTSTRAP_HEADERS,
        )

    async def calls_admitted_until_refused(self) -> int:
        """Spend on the permit until it refuses; return how many calls ran."""
        self.executor.mode = "success"
        admitted = 0
        for _ in range(4):
            body = await self.call()
            if "error" in body:
                assert "permit_budget_exceeded" in str(body["error"]), body
                return admitted
            admitted += 1
        raise AssertionError("the permit never refused a call")


async def _failed_call_with_raising_refund_checkpoint(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    *,
    suffix: str,
    checkpoint_commits: bool,
    other_spend: bool,
    failure_mode: ExecutorMode = "returned_error",
    max_calls: int | None = None,
) -> _Scenario:
    provisioned = await provision_agent_wallet(client)
    tool_name = f"partner-upstream-release-once-{suffix}"
    executor = FakeUpstreamExecutor("success")
    _register_upstream(tool_name, executor, credits_per_call=float(CALL_COST))
    if max_calls is None:
        permit = await create_tool_permit(
            client,
            wallet_id=provisioned["agent_wallet_id"],
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            max_credits=float(MAX_CREDITS),
            idem_key=f"{tool_name}-permit",
        )
    else:
        created = await client.post(
            "/v1/permits",
            json={
                "issuer_wallet_id": provisioned["agent_wallet_id"],
                "subject_wallet_id": provisioned["agent_wallet_id"],
                "subject_key_id": provisioned["key_id"],
                "allowed_tools": [tool_name],
                "scopes": [f"tool:{tool_name}:invoke", "billing:charge"],
                "max_credits": float(MAX_CREDITS),
                "max_calls_per_tool": {tool_name: max_calls},
                "expires_at": (
                    datetime.now(timezone.utc) + timedelta(minutes=30)
                ).isoformat(),
            },
            headers={**BOOTSTRAP_HEADERS, "Idempotency-Key": f"{tool_name}-permit"},
        )
        assert created.status_code == 201, created.text
        permit = created.json()
    wallet = await client.get(
        f"/v1/billing/wallets/{provisioned['agent_wallet_id']}",
        headers=provisioned["agent_headers"],
    )
    scenario = _Scenario(
        client=client,
        tool_name=tool_name,
        executor=executor,
        provisioned=provisioned,
        permit_id=permit["permit_id"],
        opening_balance=Decimal(wallet.json()["balance_exact"]),
    )

    spent_before_failure = Decimal("0")
    if other_spend:
        assert "result" in await scenario.call()
        spent_before_failure = CALL_COST

    real_checkpoint = McpDispatchAttemptService.mark_debit_refunded

    async def raising_checkpoint(self, **kwargs: Any):  # noqa: ANN001
        if checkpoint_commits:
            await real_checkpoint(self, **kwargs)
        raise RuntimeError("refund checkpoint acknowledgement lost")

    executor.mode = failure_mode
    with monkeypatch.context() as patched:
        patched.setattr(
            McpDispatchAttemptService, "mark_debit_refunded", raising_checkpoint
        )
        failed = await scenario.call()

    data = failed["error"]["data"]
    assert failed["error"]["message"].startswith("refund_failed")
    assert data["receipt"]["outcome"] == "failed_unrefunded"
    assert data["refund_reconciliation"]["status"] == "pending"
    scenario.receipt_id = data["receipt"]["receipt_id"]
    scenario.ledger_entry_id = data["receipt"]["ledger_entry_id"]
    async with get_session_factory()() as session:
        receipt = await session.get(ReceiptModel, scenario.receipt_id)
    assert receipt is not None and receipt.dispatch_attempt_id is not None
    scenario.attempt_id = receipt.dispatch_attempt_id

    # The charge was refunded exactly once by the live path; only the
    # checkpoint differs between the lost acknowledgement and the rollback.
    attempt = await scenario.attempt()
    assert attempt.state == "returned_error"
    assert (attempt.debit_refunded_at is not None) is checkpoint_commits
    assert attempt.budget_released_at is None
    assert await scenario.refund_rows() == 1
    assert await scenario.wallet_paid() == spent_before_failure
    assert await scenario.spent_credits() == spent_before_failure + CALL_COST
    return scenario


async def _assert_released_once(scenario: _Scenario) -> None:
    """The permit ends with exactly the paid call reserved, and enforces it."""
    assert (await scenario.attempt()).budget_released_at is not None
    assert await scenario.spent_credits() == CALL_COST
    assert await scenario.refund_rows() == 1

    replay = await scenario.operator_retry()
    assert replay.status_code == 200, replay.text
    assert replay.json()["replayed"] is True
    assert await scenario.spent_credits() == CALL_COST

    # One good call is paid for, so a permit capped at two calls' worth has
    # room for exactly one more. A second release would admit two.
    assert await scenario.calls_admitted_until_refused() == 1
    assert await scenario.spent_credits() == MAX_CREDITS
    assert await scenario.wallet_paid() == MAX_CREDITS
    assert await scenario.refund_rows() == 1


@pytest.mark.anyio
async def test_sweep_then_operator_retry_releases_the_reservation_once(
    client, clean_database, monkeypatch
):
    scenario = await _failed_call_with_raising_refund_checkpoint(
        client,
        monkeypatch,
        suffix="sweep-retry",
        checkpoint_commits=True,
        other_spend=True,
    )
    try:
        assert await scenario.sweep() == 1
        assert await scenario.spent_credits() == CALL_COST

        resolved = await scenario.operator_retry()
        assert resolved.status_code == 200, resolved.text
        assert resolved.json()["replayed"] is False
        assert resolved.json()["item"]["status"] == "resolved"

        await _assert_released_once(scenario)
    finally:
        get_service_registry().unregister_local(scenario.tool_name)


@pytest.mark.anyio
async def test_operator_retry_then_sweep_releases_the_reservation_once(
    client, clean_database, monkeypatch
):
    scenario = await _failed_call_with_raising_refund_checkpoint(
        client,
        monkeypatch,
        suffix="retry-sweep",
        checkpoint_commits=True,
        other_spend=True,
    )
    try:
        resolved = await scenario.operator_retry()
        assert resolved.status_code == 200, resolved.text
        assert resolved.json()["replayed"] is False
        assert await scenario.spent_credits() == CALL_COST
        # The retry released through the attempt, so the sweep has nothing
        # left to give back.
        assert (await scenario.attempt()).budget_released_at is not None

        assert await scenario.sweep() == 0

        await _assert_released_once(scenario)
    finally:
        get_service_registry().unregister_local(scenario.tool_name)


@pytest.mark.anyio
async def test_operator_retry_still_releases_when_the_sweep_must_skip(
    client, clean_database, monkeypatch
):
    """Control: the refund checkpoint rolled back, so only the retry releases.

    With ``debit_refunded_at`` unset and a debit on the ledger the sweep has
    no proof the money came back and leaves the reservation alone. The
    operator retry is then the single release, and it must still happen.
    """
    scenario = await _failed_call_with_raising_refund_checkpoint(
        client,
        monkeypatch,
        suffix="rollback",
        checkpoint_commits=False,
        other_spend=True,
    )
    try:
        assert await scenario.sweep() == 0
        assert (await scenario.attempt()).budget_released_at is None
        assert await scenario.spent_credits() == CALL_COST * 2

        resolved = await scenario.operator_retry()
        assert resolved.status_code == 200, resolved.text
        assert resolved.json()["replayed"] is False

        assert await scenario.sweep() == 0
        await _assert_released_once(scenario)
    finally:
        get_service_registry().unregister_local(scenario.tool_name)


@pytest.mark.anyio
async def test_operator_retry_resolves_an_item_the_sweep_already_released(
    client, clean_database, monkeypatch
):
    """An already released reservation is not a budget conflict.

    With no other spend the sweep leaves ``spent_credits`` at zero. The retry
    used to answer ``refund_reconciliation_budget_conflict`` for that state,
    so the item stayed pending for a charge that was refunded, and a later
    retry, after new spend, released a second time.
    """
    scenario = await _failed_call_with_raising_refund_checkpoint(
        client,
        monkeypatch,
        suffix="no-other-spend",
        checkpoint_commits=True,
        other_spend=False,
    )
    try:
        assert await scenario.sweep() == 1
        assert await scenario.spent_credits() == Decimal("0")

        resolved = await scenario.operator_retry()
        assert resolved.status_code == 200, resolved.text
        assert resolved.json()["item"]["status"] == "resolved"
        assert await scenario.spent_credits() == Decimal("0")
        assert await scenario.refund_rows() == 1

        # Nothing was paid, so the whole cap is available and no more.
        assert await scenario.calls_admitted_until_refused() == 2
        assert await scenario.spent_credits() == MAX_CREDITS
        assert await scenario.wallet_paid() == MAX_CREDITS
    finally:
        get_service_registry().unregister_local(scenario.tool_name)


@pytest.mark.anyio
async def test_operator_retry_returns_the_call_slot_of_an_undispatched_call(
    client, clean_database, monkeypatch
):
    """Winning the release also owns the attempt's ``max_calls_per_tool`` slot.

    A call that failed before dispatch never used its slot, and the dispatch
    reconciler returns it together with the reservation. Once the retry has
    claimed the release the reconciler does nothing more, so the retry has to
    return the slot itself or the counter stays one too high.
    """
    scenario = await _failed_call_with_raising_refund_checkpoint(
        client,
        monkeypatch,
        suffix="call-slot",
        checkpoint_commits=True,
        other_spend=True,
        failure_mode="pre_dispatch_failure",
        max_calls=3,
    )
    try:
        attempt = await scenario.attempt()
        assert attempt.call_slot_reserved is True
        assert attempt.dispatched_at is None
        assert await scenario.calls_counted() == 2

        resolved = await scenario.operator_retry()
        assert resolved.status_code == 200, resolved.text
        assert await scenario.calls_counted() == 1

        assert await scenario.sweep() == 0
        assert await scenario.calls_counted() == 1
        await _assert_released_once(scenario)
        # The paid call and the one admitted above; the refunded call's slot
        # was returned once, not twice.
        assert await scenario.calls_counted() == 2
    finally:
        get_service_registry().unregister_local(scenario.tool_name)


@pytest.mark.anyio
async def test_operator_retry_leaves_a_boolean_call_count_untouched(
    client, clean_database, monkeypatch
):
    """A JSON boolean is not a call slot (#466).

    ``True`` is a subclass of ``int`` and ``True - 1`` is ``0``, so an
    ``isinstance`` check would store a zero and free a slot the counter never
    held. The credit reservation still comes back.
    """
    scenario = await _failed_call_with_raising_refund_checkpoint(
        client,
        monkeypatch,
        suffix="bool-count",
        checkpoint_commits=True,
        other_spend=True,
        failure_mode="pre_dispatch_failure",
        max_calls=3,
    )
    try:
        attempt = await scenario.attempt()
        assert attempt.call_slot_reserved is True
        assert attempt.dispatched_at is None
        async with get_session_factory()() as session:
            permit = await session.get(PermitModel, scenario.permit_id)
            assert permit is not None
            permit.tool_call_counts_json = json.dumps({scenario.tool_name: True})
            session.add(permit)
            await session.commit()
        spent_before = await scenario.spent_credits()

        resolved = await scenario.operator_retry()
        assert resolved.status_code == 200, resolved.text

        async with get_session_factory()() as session:
            permit = await session.get(PermitModel, scenario.permit_id)
        assert permit is not None
        stored = json.loads(permit.tool_call_counts_json or "{}")
        assert stored[scenario.tool_name] is True
        assert await scenario.spent_credits() == spent_before - CALL_COST
        assert (await scenario.attempt()).budget_released_at is not None
    finally:
        get_service_registry().unregister_local(scenario.tool_name)


@requires_sqlite_row_lock_noop
@pytest.mark.anyio
async def test_release_landing_inside_the_operator_retry_is_not_repeated(
    client, clean_database, monkeypatch
):
    """The claim, not the earlier read, decides who releases.

    The dispatch release is forced in after the retry has loaded the attempt
    with ``budget_released_at`` unset, which is the state a retry and a sweep
    on two workers can both observe. Deciding from that read would subtract a
    second time; the guarded claim matches no row and the retry subtracts
    nothing.
    """
    import app.services.refund_reconciliation as reconciliation_module

    scenario = await _failed_call_with_raising_refund_checkpoint(
        client,
        monkeypatch,
        suffix="interleaved",
        checkpoint_commits=True,
        other_spend=True,
    )
    try:
        state: dict[str, Any] = {}

        async def concurrent_dispatch_release() -> None:
            state["released"] = await get_permit_service().release_dispatch_budget_once(
                scenario.attempt_id,
                caller=CallerIdentity.for_wallet(scenario.wallet_id),
            )

        with monkeypatch.context() as patched:
            patched.setattr(
                reconciliation_module,
                "get_session_factory",
                # Statement 4 is the correlated-refund lookup: the attempt and
                # the permit are already loaded and nothing is written yet.
                interleaving_factory(
                    get_session_factory(),
                    concurrent_dispatch_release,
                    state,
                    fire_on=4,
                ),
            )
            resolved = await scenario.operator_retry()

        assert resolved.status_code == 200, resolved.text
        assert state.get("released") is True, "the interleaved release never ran"
        await _assert_released_once(scenario)
    finally:
        get_service_registry().unregister_local(scenario.tool_name)
