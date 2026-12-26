"""SEL-1015: formal state-transition pass for permit caps and wallet debits.

Boris Cherny's formal-methods pattern (model → counter-example → concurrent
repro → fix) applied to the gateway's permit spend-cap and wallet-debit
machines. The BFS model below is a bounded, executable abstraction of the
semantics on ``main`` as of this PR's base; it is not a proof of the full
SQLAlchemy/SQLite/Postgres stack.

Disjoint-file scope: this module and ``gateway/docs/permit-wallet-formal-model.md``
only. It does not edit ``permits.py``, ``mcp.py``, or other files owned by
open PR #635 (SEL-1000). Counter-examples that require those edits are kept as
``xfail(strict=True)`` repros so CI stays green while preserving the failing
schedule.
"""

from __future__ import annotations

import json
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Callable, Iterable, cast

import anyio
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.sql.elements import ColumnElement

from app.db.database import get_session_factory
from app.db.models import LedgerEntryModel, PermitModel, WalletModel
from app.main import app
from app.schemas.billing import ServiceCategory
from app.services.agent_money import InsufficientFundsResponse, get_agent_money
from app.services.ownership import CallerIdentity
from app.services.permits import PermitService, get_permit_service
from app.services.service_registry import get_service_registry
from tests.conftest import interleaving_factory, requires_sqlite_row_lock_noop
from tests.test_trust_helpers import BOOTSTRAP_HEADERS, provision_agent_wallet

# ---------------------------------------------------------------------------
# Bounded formal model (pure Python, no I/O)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ModelState:
    """Snapshot of one permit + one wallet + idempotency/ledger maps."""

    permit_status: str  # "active" | "revoked"
    spent: int
    max_credits: int
    expired: bool
    call_count: int
    max_calls: int
    balance: int
    daily_spent: int
    daily_limit: int | None
    # idem_key -> request_hash for accepted begins; completed keys map to debit id
    idem_hashes: frozenset[tuple[str, str]]
    completed: frozenset[tuple[str, str]]  # (idem_key, op_debit_id)
    # op_key (idem record id stand-in) -> debit amount still on the ledger
    debits: frozenset[tuple[str, int]]
    # Logical request hash -> first completing idem key (models receipt-backed
    # cross-key identity). Empty under main's local-path semantics until #635.
    cross_key_seen: frozenset[tuple[str, str]]


def _debits_map(state: ModelState) -> dict[str, int]:
    return dict(state.debits)


def _idem_map(state: ModelState) -> dict[str, str]:
    return dict(state.idem_hashes)


def _completed_map(state: ModelState) -> dict[str, str]:
    return dict(state.completed)


def initial_state(
    *,
    max_credits: int = 2,
    balance: int = 5,
    max_calls: int = 2,
    daily_limit: int | None = None,
) -> ModelState:
    return ModelState(
        permit_status="active",
        spent=0,
        max_credits=max_credits,
        expired=False,
        call_count=0,
        max_calls=max_calls,
        balance=balance,
        daily_spent=0,
        daily_limit=daily_limit,
        idem_hashes=frozenset(),
        completed=frozenset(),
        debits=frozenset(),
        cross_key_seen=frozenset(),
    )


def _replace(state: ModelState, **kwargs: Any) -> ModelState:
    data = {
        "permit_status": state.permit_status,
        "spent": state.spent,
        "max_credits": state.max_credits,
        "expired": state.expired,
        "call_count": state.call_count,
        "max_calls": state.max_calls,
        "balance": state.balance,
        "daily_spent": state.daily_spent,
        "daily_limit": state.daily_limit,
        "idem_hashes": state.idem_hashes,
        "completed": state.completed,
        "debits": state.debits,
        "cross_key_seen": state.cross_key_seen,
    }
    data.update(kwargs)
    return ModelState(**data)


def step_reserve(state: ModelState, amount: int) -> ModelState | None:
    """Atomic permit reserve (guarded UPDATE on main)."""
    if state.permit_status != "active" or state.expired:
        return None
    if state.spent + amount > state.max_credits:
        return None
    if state.call_count + 1 > state.max_calls:
        return None
    return _replace(state, spent=state.spent + amount, call_count=state.call_count + 1)


def step_release(state: ModelState, amount: int) -> ModelState:
    """Clamped release; allowed after revoke/expiry (main: release_budget)."""
    return _replace(state, spent=max(0, state.spent - amount))


def step_release_call(state: ModelState) -> ModelState:
    return _replace(state, call_count=max(0, state.call_count - 1))


def step_revoke(state: ModelState) -> ModelState | None:
    if state.permit_status != "active":
        return None
    return _replace(state, permit_status="revoked")


def step_expire(state: ModelState) -> ModelState | None:
    if state.expired or state.permit_status != "active":
        return None
    return _replace(state, expired=True)


def step_begin_idem(state: ModelState, key: str, req_hash: str) -> ModelState | None:
    """Idempotency begin: same key + different hash conflicts; same hash replays."""
    known = _idem_map(state)
    if key in known and known[key] != req_hash:
        return None
    if key in known:
        return state
    return _replace(state, idem_hashes=frozenset(state.idem_hashes | {(key, req_hash)}))


def step_debit(
    state: ModelState,
    op_key: str,
    amount: int,
    *,
    enforce_daily: bool = True,
) -> ModelState | None:
    """Wallet debit with atomic balance guard; soft daily_limit after velocity.

    Models ``BillingEngine._apply_charge_to_locked_wallet`` on main:
    - velocity increments ``daily_spent`` first;
    - Python refuses when ``daily_spent > daily_limit``;
    - the guarded UPDATE re-checks ``balance >= amount`` (and child cap /
      spendable status), but **not** ``daily_limit``.
    """
    debits = _debits_map(state)
    if op_key in debits:
        return state  # adopt existing debit (idempotent operation_key)
    new_daily = state.daily_spent + amount
    if (
        enforce_daily
        and state.daily_limit is not None
        and new_daily > state.daily_limit
    ):
        return None
    if state.balance < amount:
        return None
    return _replace(
        state,
        balance=state.balance - amount,
        daily_spent=new_daily,
        debits=frozenset(state.debits | {(op_key, amount)}),
    )


def step_refund(state: ModelState, op_key: str) -> ModelState | None:
    debits = _debits_map(state)
    if op_key not in debits:
        return None
    amount = debits[op_key]
    remaining = {k: v for k, v in debits.items() if k != op_key}
    return _replace(
        state,
        balance=state.balance + amount,
        daily_spent=max(0, state.daily_spent - amount),
        debits=frozenset(remaining.items()),
    )


def step_governed_success(
    state: ModelState,
    *,
    key: str,
    req_hash: str,
    amount: int,
    cross_key_guard: bool,
) -> ModelState | None:
    """One successful local governed invoke under modeled main semantics.

    When ``cross_key_guard`` is False (main local path before #635), a second
    distinct idempotency key with the same request hash still reserves and
    debits. When True, the second key is refused with zero debit.
    """
    begun = step_begin_idem(state, key, req_hash)
    if begun is None:
        return None
    if key in _completed_map(begun):
        return begun  # replay completed response; no new effects

    if cross_key_guard:
        seen = dict(begun.cross_key_seen)
        prior = seen.get(req_hash)
        if prior is not None and prior != key:
            return begun  # zero-debit denial; state unchanged beyond begin

    reserved = step_reserve(begun, amount)
    if reserved is None:
        return None
    op_key = f"op:{key}"
    debited = step_debit(reserved, op_key, amount)
    if debited is None:
        # insufficient funds / daily: unwind reservation (main local path)
        unwound = step_release(reserved, amount)
        return step_release_call(unwound)

    seen = dict(debited.cross_key_seen)
    if req_hash not in seen:
        seen[req_hash] = key
    return _replace(
        debited,
        completed=frozenset(debited.completed | {(key, op_key)}),
        cross_key_seen=frozenset(seen.items()),
    )


# --- Invariants -------------------------------------------------------------


def inv_spent_le_max(state: ModelState) -> bool:
    return state.spent <= state.max_credits


def inv_calls_le_max(state: ModelState) -> bool:
    return state.call_count <= state.max_calls


def inv_balance_nonnegative(state: ModelState) -> bool:
    return state.balance >= 0


def inv_one_debit_per_op_key(state: ModelState) -> bool:
    keys = [k for k, _ in state.debits]
    return len(keys) == len(set(keys))


def inv_daily_spent_le_limit(state: ModelState) -> bool:
    if state.daily_limit is None:
        return True
    # Main allows daily_spent == daily_limit (check is strict ``>``).
    return state.daily_spent <= state.daily_limit


def inv_cross_key_at_most_one_debit_per_hash(state: ModelState) -> bool:
    """Product claim: one logical request → at most one debit, even across keys.

    Main's local path does not enforce this today (#635). The model with
    ``cross_key_guard=False`` is expected to violate it.
    """
    # Count completed ops per request hash.
    hash_by_key = _idem_map(state)
    completed = _completed_map(state)
    counts: dict[str, int] = {}
    for key in completed:
        req_hash = hash_by_key.get(key)
        if req_hash is None:
            continue
        counts[req_hash] = counts.get(req_hash, 0) + 1
    return all(n <= 1 for n in counts.values())


Invariant = Callable[[ModelState], bool]


@dataclass(frozen=True)
class CounterExample:
    invariant: str
    path: tuple[str, ...]
    state: ModelState


def explore(
    *,
    cross_key_guard: bool,
    max_depth: int = 8,
    amounts: Iterable[int] = (1,),
    keys: tuple[str, ...] = ("k1", "k2"),
    hashes: tuple[str, ...] = ("hA",),
    invariants: list[tuple[str, Invariant]] | None = None,
    max_credits: int = 2,
    balance: int = 5,
    max_calls: int = 2,
    daily_limit: int | None = 3,
    max_states: int = 50_000,
) -> tuple[int, list[CounterExample]]:
    """Bounded BFS over modeled transitions. Returns (states_seen, counterexamples)."""
    if invariants is None:
        invariants = [
            ("spent_le_max", inv_spent_le_max),
            ("calls_le_max", inv_calls_le_max),
            ("balance_nonnegative", inv_balance_nonnegative),
            ("one_debit_per_op_key", inv_one_debit_per_op_key),
            ("daily_spent_le_limit", inv_daily_spent_le_limit),
            (
                "cross_key_at_most_one_debit_per_hash",
                inv_cross_key_at_most_one_debit_per_hash,
            ),
        ]

    start = initial_state(
        max_credits=max_credits,
        balance=balance,
        max_calls=max_calls,
        daily_limit=daily_limit,
    )
    queue: deque[tuple[ModelState, tuple[str, ...]]] = deque([(start, ())])
    seen: set[ModelState] = {start}
    findings: list[CounterExample] = []
    found_names: set[str] = set()

    def check(state: ModelState, path: tuple[str, ...]) -> None:
        for name, pred in invariants:
            if name in found_names:
                continue
            if not pred(state):
                findings.append(CounterExample(name, path, state))
                found_names.add(name)

    check(start, ())

    while queue and len(seen) < max_states:
        state, path = queue.popleft()
        if len(path) >= max_depth:
            continue

        candidates: list[tuple[str, ModelState | None]] = []
        candidates.append(("revoke", step_revoke(state)))
        candidates.append(("expire", step_expire(state)))
        for amount in amounts:
            candidates.append((f"reserve({amount})", step_reserve(state, amount)))
            candidates.append((f"release({amount})", step_release(state, amount)))
            for key in keys:
                op = f"op:{key}"
                candidates.append(
                    (f"debit({key},{amount})", step_debit(state, op, amount))
                )
            for key in keys:
                if any(k == f"op:{key}" for k, _ in state.debits):
                    candidates.append(
                        (f"refund({key})", step_refund(state, f"op:{key}"))
                    )
        candidates.append(("release_call", step_release_call(state)))
        for key in keys:
            for req_hash in hashes:
                for amount in amounts:
                    label = (
                        f"governed(key={key},hash={req_hash},amt={amount},"
                        f"guard={cross_key_guard})"
                    )
                    candidates.append(
                        (
                            label,
                            step_governed_success(
                                state,
                                key=key,
                                req_hash=req_hash,
                                amount=amount,
                                cross_key_guard=cross_key_guard,
                            ),
                        )
                    )

        for label, nxt in candidates:
            if nxt is None:
                continue
            new_path = path + (label,)
            check(nxt, new_path)
            if nxt not in seen:
                seen.add(nxt)
                queue.append((nxt, new_path))

    return len(seen), findings


def run_model_report() -> dict[str, Any]:
    """Execute both guard postures and return a JSON-serializable report."""
    states_ungarded, findings_unguarded = explore(cross_key_guard=False)
    states_guarded, findings_guarded = explore(cross_key_guard=True)

    def _ser(findings: list[CounterExample]) -> list[dict[str, Any]]:
        return [
            {
                "invariant": f.invariant,
                "path": list(f.path),
                "spent": f.state.spent,
                "balance": f.state.balance,
                "daily_spent": f.state.daily_spent,
                "completed": sorted(f.state.completed),
                "debits": sorted(f.state.debits),
            }
            for f in findings
        ]

    return {
        "unguarded_local_path": {
            "states_explored": states_ungarded,
            "counterexamples": _ser(findings_unguarded),
        },
        "with_cross_key_guard": {
            "states_explored": states_guarded,
            "counterexamples": _ser(findings_guarded),
        },
    }


# ---------------------------------------------------------------------------
# Model checker tests
# ---------------------------------------------------------------------------


def test_formal_model_proves_cap_balance_and_daily_under_main_semantics():
    """Under main's atomic reserve/debit guards, core money invariants hold.

    The unguarded (pre-#635 local) posture still preserves spent/balance/daily;
    it only breaks the cross-key exactly-once claim.
    """
    _, findings = explore(cross_key_guard=False)
    broken = {f.invariant for f in findings}
    assert "spent_le_max" not in broken
    assert "calls_le_max" not in broken
    assert "balance_nonnegative" not in broken
    assert "one_debit_per_op_key" not in broken
    assert "daily_spent_le_limit" not in broken


def test_formal_model_finds_cross_key_double_debit_without_local_guard():
    """Counter-example: two distinct keys, same hash, both debit (main local)."""
    _, findings = explore(cross_key_guard=False)
    cross = [
        f for f in findings if f.invariant == "cross_key_at_most_one_debit_per_hash"
    ]
    assert cross, (
        "expected a cross-key double-debit counter-example under unguarded "
        "local-path semantics; model may have drifted from main"
    )
    example = cross[0]
    # Minimal shape: two governed successes with distinct keys, shared hash.
    governed = [step for step in example.path if step.startswith("governed(")]
    assert len(governed) >= 2
    assert any("key=k1" in step for step in governed)
    assert any("key=k2" in step for step in governed)
    assert len(example.state.debits) >= 2


def test_formal_model_cross_key_invariant_holds_with_guard():
    """The same BFS finds no cross-key violation once the #635 guard is on."""
    _, findings = explore(cross_key_guard=True)
    broken = {f.invariant for f in findings}
    assert "cross_key_at_most_one_debit_per_hash" not in broken
    assert not findings, findings


def test_formal_model_report_is_stable_enough_to_document():
    report = run_model_report()
    unguarded = report["unguarded_local_path"]["counterexamples"]
    assert any(
        item["invariant"] == "cross_key_at_most_one_debit_per_hash"
        for item in unguarded
    )
    assert report["with_cross_key_guard"]["counterexamples"] == []


# ---------------------------------------------------------------------------
# Concurrent reproduction against real gateway code
# ---------------------------------------------------------------------------


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def _register_echo(tool_name: str, credits: float = 1.0):
    registry = get_service_registry()

    def echo(input: str = "ok") -> dict:
        return {"message": input}

    registry.register_local(
        service_id=tool_name,
        name="Formal Pass Echo",
        description="SEL-1015 formal-pass tool",
        category=ServiceCategory.AGENT_COMMS,
        func=echo,
        credits_per_unit=credits,
        unit_name="call",
    )


async def _spent(permit_id: str) -> Decimal:
    factory = get_session_factory()
    async with factory() as session:
        permit = await session.get(PermitModel, permit_id)
        assert permit is not None
        return Decimal(permit.spent_credits)


async def _balance(wallet_id: str) -> Decimal:
    factory = get_session_factory()
    async with factory() as session:
        wallet = await session.get(WalletModel, wallet_id)
        assert wallet is not None
        return wallet.balance


async def _debit_total(wallet_id: str) -> Decimal:
    factory = get_session_factory()
    async with factory() as session:
        rows = (
            (
                await session.execute(
                    select(LedgerEntryModel.amount).where(
                        cast(
                            ColumnElement[bool],
                            LedgerEntryModel.wallet_id == wallet_id,
                        ),
                        cast(
                            ColumnElement[bool],
                            LedgerEntryModel.action == "debit",
                        ),
                    )
                )
            )
            .scalars()
            .all()
        )
    return sum((abs(amount) for amount in rows), Decimal("0"))


@pytest.mark.anyio
@requires_sqlite_row_lock_noop
async def test_concurrent_permit_reserve_respects_spend_cap(
    client, clean_database, monkeypatch
):
    """Real ``authorize_and_reserve``: two racers cannot push spent past max.

    Matches the model's ``spent_le_max`` invariant under the guarded UPDATE on
    ``main`` (``permits.py``). Read-only exercise of that service from this PR.
    Both callers validate first (barrier), then race the budget UPDATE.
    """
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    key_id = provisioned["key_id"]
    tool = "formal.pass.reserve"

    _register_echo(tool, credits=1.0)
    permit_resp = await client.post(
        "/v1/permits",
        json={
            "issuer_wallet_id": wallet_id,
            "subject_wallet_id": wallet_id,
            "subject_key_id": key_id,
            "allowed_tools": [tool],
            "scopes": [f"tool:{tool}:invoke", "billing:charge"],
            "max_credits": 1,
            "expires_at": (
                datetime.now(timezone.utc) + timedelta(minutes=30)
            ).isoformat(),
        },
        headers={**BOOTSTRAP_HEADERS, "Idempotency-Key": "formal-reserve-permit"},
    )
    assert permit_resp.status_code == 201, permit_resp.text
    permit_id = permit_resp.json()["permit_id"]

    concurrency = 2
    original_validate = PermitService._validate_model_for_action
    arrived = 0
    both_validated = anyio.Event()

    async def _barriered_validate(self, **kwargs):
        result = await original_validate(self, **kwargs)
        nonlocal arrived
        arrived += 1
        if arrived >= concurrency:
            both_validated.set()
        with anyio.fail_after(30):
            await both_validated.wait()
        return result

    monkeypatch.setattr(
        PermitService, "_validate_model_for_action", _barriered_validate
    )

    results: dict[int, object] = {}

    async def _reserve(index: int) -> None:
        try:
            results[index] = await get_permit_service().authorize_and_reserve(
                permit_id=permit_id,
                wallet_id=wallet_id,
                tool_name=tool,
                estimated_credits=Decimal("1"),
                key_id=key_id,
            )
        except Exception as exc:
            results[index] = exc

    with anyio.fail_after(90):
        async with anyio.create_task_group() as tg:
            for index in range(concurrency):
                tg.start_soon(_reserve, index)

    assert arrived >= concurrency
    outcomes = list(results.values())
    assert len(outcomes) == concurrency
    for outcome in outcomes:
        assert not isinstance(outcome, Exception), outcome
    allowed = [v for v in outcomes if getattr(v, "allowed", False)]
    assert len(allowed) == 1
    assert await _spent(permit_id) <= Decimal("1")


@pytest.mark.anyio
@requires_sqlite_row_lock_noop
async def test_concurrent_wallet_debit_respects_balance(
    client, clean_database, monkeypatch
):
    """Real ``BillingEngine.charge``: concurrent charges cannot overdraw."""
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]

    money = get_agent_money()
    factory = get_session_factory()
    async with factory() as session:
        async with session.begin():
            wallet = await session.get(WalletModel, wallet_id)
            assert wallet is not None
            wallet.balance = Decimal("1")
            session.add(wallet)

    real_factory = get_session_factory()
    state: dict = {}

    async def _concurrent_charge() -> None:
        state["second"] = await money.charge(
            wallet_id=wallet_id,
            service_category=ServiceCategory.AGENT_COMMS,
            units=Decimal("1"),
            request_path="/formal-debit-b",
            caller=CallerIdentity.admin(),
        )

    monkeypatch.setattr(
        money._billing_engine,
        "_session_factory",
        interleaving_factory(real_factory, _concurrent_charge, state, fire_on=1),
    )

    state["first"] = await money.charge(
        wallet_id=wallet_id,
        service_category=ServiceCategory.AGENT_COMMS,
        units=Decimal("1"),
        request_path="/formal-debit-a",
        caller=CallerIdentity.admin(),
    )

    assert state.get("fired"), "the interleave never ran — the test proved nothing"
    assert await _balance(wallet_id) >= Decimal("0")
    assert await _debit_total(wallet_id) <= Decimal("1")
    assert await _balance(wallet_id) == Decimal("1") - await _debit_total(wallet_id)


@pytest.mark.anyio
@requires_sqlite_row_lock_noop
async def test_concurrent_daily_limit_does_not_overspend(
    client, clean_database, monkeypatch
):
    """Soft daily_limit check still fails closed under the forced interleave.

    ``daily_limit`` is enforced in Python after the velocity increment and is
    **not** repeated in the debit UPDATE WHERE (unlike balance / child
    ``max_spend`` / spendable status). The model and this repro treat that as
    fail-closed under main's velocity-before-check order, not as an overspend
    bug. Documented in ``permit-wallet-formal-model.md`` as residual asymmetry.
    """
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]

    factory = get_session_factory()
    async with factory() as session:
        async with session.begin():
            wallet = await session.get(WalletModel, wallet_id)
            assert wallet is not None
            wallet.balance = Decimal("100")
            wallet.daily_limit = Decimal("1")
            wallet.daily_spent = Decimal("0")
            session.add(wallet)

    money = get_agent_money()
    real_factory = get_session_factory()
    state: dict = {}

    async def _concurrent_charge() -> None:
        state["second"] = await money.charge(
            wallet_id=wallet_id,
            service_category=ServiceCategory.AGENT_COMMS,
            units=Decimal("1"),
            request_path="/formal-daily-b",
            caller=CallerIdentity.admin(),
        )

    monkeypatch.setattr(
        money._billing_engine,
        "_session_factory",
        interleaving_factory(real_factory, _concurrent_charge, state, fire_on=1),
    )

    state["first"] = await money.charge(
        wallet_id=wallet_id,
        service_category=ServiceCategory.AGENT_COMMS,
        units=Decimal("1"),
        request_path="/formal-daily-a",
        caller=CallerIdentity.admin(),
    )

    assert state.get("fired"), "the interleave never ran — the test proved nothing"
    assert await _debit_total(wallet_id) <= Decimal("1")
    async with real_factory() as session:
        wallet = await session.get(WalletModel, wallet_id)
        assert wallet is not None
        assert wallet.daily_spent <= Decimal("1")


@pytest.mark.anyio
async def test_same_idempotency_key_replay_does_not_double_debit(
    client, clean_database
):
    """Same key + same payload: at most one ledger debit (main idempotency)."""
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    key_id = provisioned["key_id"]
    agent_headers = provisioned["agent_headers"]
    tool = "formal.pass.samekey"
    _register_echo(tool, credits=1.0)

    permit_resp = await client.post(
        "/v1/permits",
        json={
            "issuer_wallet_id": wallet_id,
            "subject_wallet_id": wallet_id,
            "subject_key_id": key_id,
            "allowed_tools": [tool],
            "scopes": [f"tool:{tool}:invoke", "billing:charge"],
            "max_credits": 10,
            "expires_at": (
                datetime.now(timezone.utc) + timedelta(minutes=30)
            ).isoformat(),
        },
        headers={**BOOTSTRAP_HEADERS, "Idempotency-Key": "formal-samekey-permit"},
    )
    assert permit_resp.status_code == 201, permit_resp.text
    permit_id = permit_resp.json()["permit_id"]

    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": tool,
            "arguments": {"input": "once"},
            "mcpContext": {
                "wallet_id": wallet_id,
                "permit_id": permit_id,
                "idempotency_key": "formal-same-key-1",
            },
        },
    }
    first = await client.post("/mcp/messages", json=body, headers=agent_headers)
    second = await client.post("/mcp/messages", json=body, headers=agent_headers)
    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert await _debit_total(wallet_id) == Decimal("1")


@pytest.mark.anyio
@pytest.mark.xfail(
    strict=True,
    reason=(
        "cross-key duplicate debit on local-backend tools; fix lives in "
        "authorize_and_reserve / mcp router (PR #635 / SEL-1000). Sequenced "
        "after #635 — do not edit those files in SEL-1015."
    ),
)
async def test_distinct_idempotency_keys_same_payload_must_not_double_debit(
    client, clean_database, monkeypatch
):
    """Failing repro of the formal counter-example on the real local path.

    Two sequential governed invokes, identical tool/args/wallet/permit, distinct
    idempotency keys. On main today both dispatch and debit. After #635 the
    second must be a zero-debit ``duplicate_request_new_key`` denial.
    """
    # Pin the duplicate guard off only if an env flag exists; on main without
    # #635 the local path has no guard regardless of upstream mode.
    monkeypatch.setenv("AMW_DUPLICATE_GUARD_MODE", "enforce")

    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    key_id = provisioned["key_id"]
    agent_headers = provisioned["agent_headers"]
    tool = "formal.pass.crosskey"
    _register_echo(tool, credits=1.0)

    permit_resp = await client.post(
        "/v1/permits",
        json={
            "issuer_wallet_id": wallet_id,
            "subject_wallet_id": wallet_id,
            "subject_key_id": key_id,
            "allowed_tools": [tool],
            "scopes": [f"tool:{tool}:invoke", "billing:charge"],
            "max_credits": 10,
            "expires_at": (
                datetime.now(timezone.utc) + timedelta(minutes=30)
            ).isoformat(),
        },
        headers={**BOOTSTRAP_HEADERS, "Idempotency-Key": "formal-crosskey-permit"},
    )
    assert permit_resp.status_code == 201, permit_resp.text
    permit_id = permit_resp.json()["permit_id"]

    async def _invoke(idem_key: str):
        return await client.post(
            "/mcp/messages",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": tool,
                    "arguments": {"input": "same-payload"},
                    "mcpContext": {
                        "wallet_id": wallet_id,
                        "permit_id": permit_id,
                        "idempotency_key": idem_key,
                    },
                },
            },
            headers=agent_headers,
        )

    first = await _invoke("formal-cross-key-a")
    second = await _invoke("formal-cross-key-b")
    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text

    # Desired post-#635: exactly one debit. Today on main this asserts False,
    # which is what xfail(strict=True) records.
    assert await _debit_total(wallet_id) == Decimal("1"), (
        f"cross-key local path debited {await _debit_total(wallet_id)}; "
        "expected 1 after #635"
    )


@pytest.mark.anyio
async def test_release_after_failed_debit_unwinds_reservation(client, clean_database):
    """Reserve then refuse debit: spent must return after explicit release.

    Models the failure unwind edge (main local path calls ``release_budget`` +
    ``release_tool_call``). Exercised here at the service boundary without
    editing ``mcp.py``.
    """
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    key_id = provisioned["key_id"]
    tool = "formal.pass.unwind"
    _register_echo(tool, credits=1.0)

    permit_resp = await client.post(
        "/v1/permits",
        json={
            "issuer_wallet_id": wallet_id,
            "subject_wallet_id": wallet_id,
            "subject_key_id": key_id,
            "allowed_tools": [tool],
            "scopes": [f"tool:{tool}:invoke", "billing:charge"],
            "max_credits": 5,
            "expires_at": (
                datetime.now(timezone.utc) + timedelta(minutes=30)
            ).isoformat(),
        },
        headers={**BOOTSTRAP_HEADERS, "Idempotency-Key": "formal-unwind-permit"},
    )
    assert permit_resp.status_code == 201, permit_resp.text
    permit_id = permit_resp.json()["permit_id"]

    factory = get_session_factory()
    async with factory() as session:
        async with session.begin():
            wallet = await session.get(WalletModel, wallet_id)
            assert wallet is not None
            wallet.balance = Decimal("0")
            session.add(wallet)

    permits = get_permit_service()
    reserved = await permits.authorize_and_reserve(
        permit_id=permit_id,
        wallet_id=wallet_id,
        tool_name=tool,
        estimated_credits=Decimal("1"),
        key_id=key_id,
    )
    assert reserved.allowed, reserved
    assert await _spent(permit_id) == Decimal("1")

    money = get_agent_money()
    charge = await money.charge(
        wallet_id=wallet_id,
        service_category=ServiceCategory.AGENT_COMMS,
        units=Decimal("1"),
        request_path="/formal-unwind",
        caller=CallerIdentity.admin(),
    )
    assert isinstance(charge, InsufficientFundsResponse)

    await permits.release_budget(
        permit_id=permit_id,
        amount=Decimal("1"),
        caller=CallerIdentity.admin(),
    )
    await permits.release_tool_call(
        permit_id=permit_id,
        tool_name=tool,
        caller=CallerIdentity.admin(),
    )
    assert await _spent(permit_id) == Decimal("0")


def test_model_module_exports_json_report_for_docs():
    """Keep a machine-readable artifact the doc can cite without hand-waving."""
    report = run_model_report()
    # Ensure the report round-trips through JSON (docs / CI paste).
    payload = json.dumps(report, sort_keys=True)
    assert "cross_key_at_most_one_debit_per_hash" in payload
