"""Conformance tests: the Lean ExactlyOnceV2 model vs the gateway.

The vectors in fixtures/lean_exactly_once_vectors_v2.json were generated
by executing the Lean 4 v2 model of AMW's governed invoke. The model and
its generator live in this repository at verifier/lean-exactly-once/
(MyProofProject/ExactlyOnceV2.lean and conformance/GenVectorsV2.lean;
see the README there for the toolchain pin and the regeneration
command). Where v1 (test_lean_exactly_once_conformance.py) covers the
idempotency claim layer, the v2 model covers the governed invoke one
layer up: issued permits with a scope and a consumed state, ledger
entries, and receipts. It proves, over any operation sequence, that
entries per key stay at most one and equal the distinct accepted keys
(entries_card_eq_seen_card), that every entry traces to an issued permit
that stands consumed (no_charge_without_permit), that a permit is
consumed at most once (entries_per_permit_le_one), that receipts are
exactly the entries (receipts_eq_entries), and that a denied invoke
changes nothing but the denial count (invoke_denied_clean).

Each vector replays one operation sequence against the real governed
invoke route (POST /mcp/messages, tools/call) with real permits issued
through POST /v1/permits and two registered upstream tools with a
counting executor. Per invoke step the test compares the model's
classification against the gateway's observed behavior:

- model accepted vs a success whose dispatch count increased;
- model replayed vs a success returning the stored result with no new
  dispatch;
- model denied vs a JSON-RPC error and no dispatch.

Per sequence the test then compares the model's final entries and
receipts against the product's own rows: DEBIT ledger entries for the
wallet (grouped per idempotency key through the product's idempotency
records, at most one debit per key), success receipts tied to (key,
permit) pairs matching the model's entries, and per-permit
spent_credits.

Mapping: each vector runs under its own product-provisioned sponsor and
agent wallet pair, which plays the role of the model's single ledger.
Model scopes 1 and 2 map to the two registered tools; model key n is
sent as the client-chosen idempotency key "v2-key-<n>". A permit is
issued with max_credits equal to exactly one call's price (2 credits),
so one successful invoke consumes its whole budget: the gateway's
permit-consumed state is spent_credits reaching max_credits, and a
further invoke under it is denied with permit_budget_exceeded. Permit
ids recorded by the product are always taken from the product's own
responses, never written by hand. An invoke naming a permit the vector
never issued sends a client-chosen placeholder id, which the product
denies as permit_not_found; permit 0 sends no permit id at all (denied
as permit_required).

Known divergences, tested separately at the bottom of this file as
probes: the gateway binds an idempotency key to its first attempt under
a real permit. A key denied under a real permit and retried under a
fresh valid permit is accepted by the model but errors
idempotency_key_reused in the gateway (P1); a key accepted under one
permit and retried under a different valid permit replays in the model
but errors idempotency_key_reused in the gateway (P2). In both probes
the exactly-once safety effect holds (no second dispatch, no second
debit); only the retry classification differs. A denial for a permit
that does not exist does not bind the key; that probe accepts the same
key under a later real permit. The vectors avoid the P1/P2 shapes by
construction: each key is bound to one fixed (permit, scope) pair and
only retried identically.

Claim boundary: the model is sequential and abstracts amounts to the
fixed per-call price. The gateway also writes signed denial receipts;
the model's receipts are success receipts only, so denial receipts are
counted in the final state read but not compared.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.db.database import get_session_factory
from app.db.models import (
    IdempotencyRecordModel,
    LedgerEntryModel,
    PermitModel,
    ReceiptModel,
)
from app.main import app
from app.schemas.billing import LedgerAction
from app.services.service_registry import get_service_registry
from tests.test_mcp_upstream_governed import FakeUpstreamExecutor, _register_upstream
from tests.test_trust_helpers import create_tool_permit, provision_agent_wallet

VECTORS = json.loads(
    (
        Path(__file__).parent / "fixtures" / "lean_exactly_once_vectors_v2.json"
    ).read_text()
)

CALL_PRICE = Decimal(2)  # credits_per_unit of the registered tools


@pytest.fixture
async def client() -> AsyncClient:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as value:
        yield value


def _key_str(n: int) -> str:
    return f"v2-key-{n}"


def _vector_id(vector: dict) -> str:
    parts = []
    for op in vector["ops"]:
        if op["op"] == "issue":
            parts.append(f"i{op['permit']}s{op['scope']}")
        else:
            parts.append(f"k{op['key']}p{op['permit']}s{op['scope']}")
    return "ops-" + "-".join(parts) if parts else "ops-empty"


class _VectorRun:
    """One vector's worth of gateway state: tools, wallet, permits."""

    def __init__(self, client, idx: int):
        self.client = client
        self.idx = idx
        self.tools: dict[int, str] = {}
        self.executors: dict[int, FakeUpstreamExecutor] = {}
        self.wallet = None
        self.issued: dict[int, str] = {}  # model permit -> product permit_id
        self.stored_result: dict[int, dict] = {}  # model key -> product result

    def dispatch_total(self) -> int:
        return sum(e.dispatch_count for e in self.executors.values())

    async def setup(self) -> None:
        for scope, suffix in ((1, "a"), (2, "b")):
            name = f"v2tool-{self.idx}-{suffix}"
            executor = FakeUpstreamExecutor("success")
            _register_upstream(name, executor)
            self.tools[scope] = name
            self.executors[scope] = executor
        self.wallet = await provision_agent_wallet(self.client)

    async def teardown(self) -> None:
        registry = get_service_registry()
        for name in self.tools.values():
            registry.unregister_local(name)

    async def issue(self, permit: int, scope: int) -> None:
        if permit in self.issued:
            return  # model re-issue is a no-op; do not re-issue either
        issued = await create_tool_permit(
            self.client,
            wallet_id=self.wallet["agent_wallet_id"],
            key_id=self.wallet["key_id"],
            tool_name=self.tools[scope],
            max_credits=float(CALL_PRICE),
            idem_key=f"v2-{self.idx}-issue-{permit}",
        )
        self.issued[permit] = issued["permit_id"]

    async def invoke_detail(
        self, key: int, permit: int, scope: int
    ) -> tuple[str, str | None]:
        """Return (classification, error_message_or_None)."""
        context = {
            "wallet_id": self.wallet["agent_wallet_id"],
            "idempotency_key": _key_str(key),
        }
        if permit != 0:
            context["permit_id"] = self.issued.get(permit, f"v2-unissued-{permit}")
        body = {
            "jsonrpc": "2.0",
            "id": f"v2-call-{self.idx}-{key}",
            "method": "tools/call",
            "params": {
                "name": self.tools[scope],
                "arguments": {"message": "hello"},
                "mcpContext": context,
            },
        }
        before = self.dispatch_total()
        response = await self.client.post(
            "/mcp/messages", json=body, headers=self.wallet["agent_headers"]
        )
        payload = response.json()
        if "error" in payload:
            return "denied", payload["error"].get("message")
        result = payload["result"]
        if self.dispatch_total() > before:
            self.stored_result[key] = result
            return "accepted", None
        if self.stored_result.get(key) != result:
            return "replayed-but-result-differs", None
        return "replayed", None

    async def invoke(self, key: int, permit: int, scope: int) -> str:
        classification, _message = await self.invoke_detail(key, permit, scope)
        return classification

    async def final_state(self) -> dict:
        wallet_id = self.wallet["agent_wallet_id"]
        async with get_session_factory()() as session:
            debits = list(
                (
                    await session.execute(
                        select(LedgerEntryModel).where(
                            LedgerEntryModel.wallet_id == wallet_id,
                            LedgerEntryModel.action == LedgerAction.DEBIT.value,
                        )
                    )
                ).scalars()
            )
            records = list(
                (
                    await session.execute(
                        select(IdempotencyRecordModel).where(
                            IdempotencyRecordModel.wallet_id == wallet_id
                        )
                    )
                ).scalars()
            )
            record_by_id = {r.record_id: r for r in records}
            receipts = (
                list(
                    (
                        await session.execute(
                            select(ReceiptModel).where(
                                ReceiptModel.idempotency_record_id.in_(
                                    list(record_by_id)
                                )
                            )
                        )
                    ).scalars()
                )
                if record_by_id
                else []
            )
            permits = {}
            for model_permit, permit_id in self.issued.items():
                row = await session.get(PermitModel, permit_id)
                permits[model_permit] = row.spent_credits if row else None
        success_receipts = [r for r in receipts if r.outcome == "success"]
        permit_by_product_id = {v: k for k, v in self.issued.items()}
        entry_pairs = set()
        for receipt in success_receipts:
            record = record_by_id[receipt.idempotency_record_id]
            model_key = int(record.idempotency_key.removeprefix("v2-key-"))
            entry_pairs.add((model_key, permit_by_product_id.get(receipt.permit_id)))
        debits_per_key: dict[str, int] = {}
        for debit in debits:
            record = record_by_id.get(debit.operation_key)
            if record is not None:
                debits_per_key[record.idempotency_key] = (
                    debits_per_key.get(record.idempotency_key, 0) + 1
                )
        return {
            "debits": len(debits),
            "debits_per_key": debits_per_key,
            "success_receipts": len(success_receipts),
            "denial_receipts": len(receipts) - len(success_receipts),
            "entry_pairs": entry_pairs,
            "permit_spent": permits,
        }


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("idx", "vector"), list(enumerate(VECTORS)), ids=[_vector_id(v) for v in VECTORS]
)
async def test_gateway_matches_lean_v2_model(idx, vector, client, clean_database):
    run = _VectorRun(client, idx)
    await run.setup()
    try:
        observed: list[str] = []
        for op in vector["ops"]:
            if op["op"] == "issue":
                await run.issue(op["permit"], op["scope"])
            else:
                observed.append(await run.invoke(op["key"], op["permit"], op["scope"]))
        assert observed == vector["outcomes"], (
            f"outcomes {observed}, model expects {vector['outcomes']}"
        )
        final = await run.final_state()
        assert final["debits"] == vector["entriesCard"], (
            f"gateway debits {final['debits']}, model entries {vector['entriesCard']}"
        )
        assert final["success_receipts"] == vector["receiptsCard"], (
            f"gateway success receipts {final['success_receipts']}, "
            f"model receipts {vector['receiptsCard']}"
        )
        model_pairs = {(k, p) for k, p, _sc in vector["entries"]}
        assert final["entry_pairs"] == model_pairs, (
            f"gateway (key, permit) entry pairs {final['entry_pairs']}, "
            f"model expects {model_pairs}"
        )
        for key_name, count in final["debits_per_key"].items():
            assert count <= 1, f"key {key_name} debited {count} times"
        model_consumed = set(vector["consumed"])
        for model_permit, spent in final["permit_spent"].items():
            entries_for_permit = sum(
                1 for _k, p, _sc in vector["entries"] if p == model_permit
            )
            expected_spent = CALL_PRICE * entries_for_permit
            assert spent is not None and Decimal(spent) == expected_spent, (
                f"permit {model_permit} spent {spent}, expected {expected_spent}"
            )
            assert (model_permit in model_consumed) == (entries_for_permit > 0), (
                f"permit {model_permit} consumption disagrees with model"
            )
    finally:
        await run.teardown()


@pytest.mark.anyio
async def test_lean_v2_probe_denied_key_retry_under_fresh_permit(
    client, clean_database
):
    """P1: the model accepts a key that was denied under a real permit
    when it is retried under a fresh valid permit. The gateway binds the
    key to its first attempt and denies the retry with
    idempotency_key_reused. The safety effect still holds: one dispatch,
    one debit."""
    run = _VectorRun(client, 9001)
    await run.setup()
    try:
        await run.issue(1, 1)
        await run.issue(2, 1)
        assert await run.invoke(1, 1, 1) == "accepted"
        first_denial, first_reason = await run.invoke_detail(2, 1, 1)
        assert first_denial == "denied"
        assert first_reason == "permit_budget_exceeded"
        retry, retry_reason = await run.invoke_detail(2, 2, 1)
        assert retry == "denied"
        assert retry_reason == "idempotency_key_reused"
        assert run.dispatch_total() == 1
        final = await run.final_state()
        assert final["debits"] == 1
    finally:
        await run.teardown()


@pytest.mark.anyio
async def test_lean_v2_probe_accepted_key_retry_under_other_permit(
    client, clean_database
):
    """P2: the model replays a key accepted under one permit when it is
    retried under a different valid permit. The gateway denies the retry
    with idempotency_key_reused. The safety effect still holds: one
    dispatch, one debit."""
    run = _VectorRun(client, 9002)
    await run.setup()
    try:
        await run.issue(1, 1)
        await run.issue(2, 1)
        assert await run.invoke(1, 1, 1) == "accepted"
        retry, retry_reason = await run.invoke_detail(1, 2, 1)
        assert retry == "denied"
        assert retry_reason == "idempotency_key_reused"
        assert run.dispatch_total() == 1
        final = await run.final_state()
        assert final["debits"] == 1
    finally:
        await run.teardown()


@pytest.mark.anyio
async def test_lean_v2_probe_missing_permit_denial_does_not_bind_key(
    client, clean_database
):
    """A denial for a permit that does not exist does not bind the key.
    The same key under a later real permit is accepted (one dispatch, one
    debit). Binding is created only by denials under a real permit."""
    run = _VectorRun(client, 9003)
    await run.setup()
    try:
        missing, missing_reason = await run.invoke_detail(1, 9, 1)
        assert missing == "denied"
        assert missing_reason == "permit_not_found"
        await run.issue(1, 1)
        accepted, accepted_reason = await run.invoke_detail(1, 1, 1)
        assert accepted == "accepted"
        assert accepted_reason is None
        assert run.dispatch_total() == 1
        final = await run.final_state()
        assert final["debits"] == 1
    finally:
        await run.teardown()
