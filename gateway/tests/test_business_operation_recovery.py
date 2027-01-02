"""Distinguish authorization, AMW accounting and provider effects after a timeout."""

from dataclasses import replace
from datetime import timedelta
import hashlib
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.core.config import DuplicateGuardMode, get_settings
from app.core.time import utc_now
from app.db.database import get_session_factory
from app.db.models import LedgerEntryModel
from app.services import outcome_adapters as adapters, outcomes
from app.services.jcs import dumps
from app.services.upstream_mcp import UpstreamMcpDeliveryUncertainError
from tests.test_intent_binding import _TOOL, _verify, client as client, pilot as pilot
from tests.test_mcp_upstream_governed import (
    _call_body,
    _load_persisted_invocation,
    _upstream_result,
)
from tests.test_outcomes import _install_stripe_observer


class _RefundProvider:
    """The first response is lost. A native provider also deduplicates pending work."""

    def __init__(self, world, native):
        self.world = world
        self.native = native
        self.sends = []
        self.effects = []
        self.pending = []
        self.by_operation = {}

    def settle(self):
        self.effects.extend(self.pending)
        self.pending.clear()

    async def send(
        self,
        arguments,
        *,
        invocation_id,
        business_operation_id,
        before_dispatch,
        **kwargs,
    ):
        await before_dispatch()
        self.sends.append(invocation_id)
        first = len(self.sends) == 1
        if first and self.world == "absent":
            raise UpstreamMcpDeliveryUncertainError()

        if self.native and business_operation_id in self.by_operation:
            # Join the original attempt and return its reference.
            self.settle()
            refund = self.by_operation[business_operation_id]
        else:
            refund = {
                **arguments,
                "id": "re_" + uuid4().hex,
                "status": "succeeded",
                "metadata": {
                    "business_operation_id": business_operation_id,
                    "amw_invocation_id": invocation_id,
                },
            }
            self.by_operation[business_operation_id] = refund
            if first and self.world == "late":
                self.pending.append(refund)
            else:
                self.effects.append(refund)
        if first:
            raise UpstreamMcpDeliveryUncertainError()
        return _upstream_result(
            {"content": [], "_meta": {"io.agentmiddleware/execution_ref": refund["id"]}}
        )


async def _issue(client, pilot, args, signed):
    agent = await pilot.issue(client, outcome_contract=adapters.STRIPE_CONTRACT)
    if signed:
        agent["header"] = pilot.sign(
            agent, effect_hash=hashlib.sha256(dumps(args)).hexdigest()
        )
    else:
        agent["header"] = None
    agent["request"] = dict(
        wallet_id=agent["agent_wallet_id"],
        permit_id=agent["permit_id"],
        idempotency_key=uuid4().hex,
    )
    return agent


async def _invoke(client, agent, args):
    headers = dict(agent["agent_headers"])
    if agent["header"]:
        headers["X-AMW-Intent"] = agent["header"]
    body = _call_body(tool_name=_TOOL, **agent["request"])
    body["params"]["arguments"] = args
    response = await client.post("/mcp/messages", headers=headers, json=body)
    response.raise_for_status()
    return response.json()


async def _debited_wallets(*wallets):
    async with get_session_factory()() as session:
        return sorted(
            await session.scalars(
                select(LedgerEntryModel.wallet_id).where(
                    LedgerEntryModel.wallet_id.in_(wallets),
                    LedgerEntryModel.action == "debit",
                )
            )
        )


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("native", [False, True], ids=["naive", "native"])
@pytest.mark.parametrize("signed", [False, True], ids=["permit-only", "signed-intent"])
@pytest.mark.parametrize("world", ["absent", "late", "hidden"])
async def test_recovery_across_permits(
    clean_database, client, pilot, monkeypatch, signed, world, native
):
    """The same empty read can hide no effect, a pending write or a completed write."""
    settings = get_settings()
    monkeypatch.setattr(settings, "OUTCOMES_ENABLED", True)
    monkeypatch.setattr(settings, "OUTCOME_TOOLS", {_TOOL: adapters.STRIPE_CONTRACT})
    monkeypatch.setattr(
        settings, "MCP_UPSTREAM_DUPLICATE_GUARD", DuplicateGuardMode.ENFORCE
    )
    if not signed:
        monkeypatch.setattr(settings, "MCP_INTENT_POLICIES", {})
    provider = _RefundProvider(world, native)
    monkeypatch.setattr(pilot.upstream, "call_tool", provider.send)
    args = {"payment_intent": "pi_" + uuid4().hex, "amount": 100, "currency": "usd"}
    first = await _issue(client, pilot, args, signed)
    initial = await _invoke(client, first, args)
    receipt = initial["error"]["data"]["receipt"]
    assert receipt["outcome"] == "delivery_uncertain"
    replay = await _invoke(client, first, args)
    assert replay["error"]["data"]["receipt"] == receipt
    row = await _load_persisted_invocation(**first["request"])
    assert provider.sends == [row.record.record_id]
    assert len(provider.effects) == int(world == "hidden")
    assert len(provider.pending) == int(world == "late")

    # The provider's visible view starts empty in all three histories.
    visible = []
    wallet = first["agent_wallet_id"]
    rid = receipt["receipt_id"]
    accesses = _install_stripe_observer({"row": row, "args": args}, visible)
    try:
        assert await outcomes.reconcile_outcomes() == 1
        initial_read = await outcomes.get_outcome(rid)
        assert initial_read.observation_trust == "provider_readback"
        assert initial_read.verdict == "NO_EVIDENCE"
        assert initial_read.outcome == "delivery_uncertain"
        assert accesses[-1] == "/v1/refunds"

        replacement = await _issue(client, pilot, args, signed)
        second_wallet = replacement["agent_wallet_id"]
        assert second_wallet != wallet
        assert replacement["permit_id"] != first["permit_id"]
        assert (
            replacement["request"]["idempotency_key"]
            != first["request"]["idempotency_key"]
        )
        if signed:
            original = _verify(first, arguments=args)
            fresh = _verify(replacement, arguments=args)
            assert original.authorization_hash != fresh.authorization_hash
            assert original.intent_hash == fresh.intent_hash == initial_read.intent_ref

        follow = await _invoke(client, replacement, args)
        if signed:
            assert follow["error"]["message"] == "intent_already_used"
        else:
            assert follow["result"]["receipt"]["outcome"] == "success"

        # Let the original request finish even when AMW refused the second one.
        provider.settle()
        visible.extend(provider.effects)
        monkeypatch.setattr(
            outcomes, "utc_now", lambda: utc_now() + timedelta(minutes=3)
        )
        await outcomes.reconcile_outcomes()
        observed = await outcomes.get_outcome(rid)
        assert accesses.count("/v1/refunds") == 2
        assert observed.invocation_id == row.record.record_id
        if world == "absent":
            # A refund from a different invocation cannot confirm the first one.
            assert len(provider.effects) == (0 if signed else 1)
            assert observed.outcome == "delivery_uncertain"
            assert observed.verdict == "NO_EVIDENCE"
        elif signed or native:
            assert len(provider.effects) == 1
            assert observed.outcome == "confirmed_success"
            assert observed.evidence_ref == provider.effects[0]["id"]
        else:
            assert len(provider.effects) == 2
            assert observed.outcome == "confirmed_effect_mismatch"
            assert {
                check.assertion_id
                for check in observed.assertion_results
                if check.result == "contradicted"
            } == {"exactly-one-correlated-refund"}

        monkeypatch.setattr(
            outcomes, "utc_now", lambda: utc_now() + timedelta(hours=25)
        )
        await outcomes.reconcile_outcomes()
        final = await outcomes.get_outcome(rid)
        assert final.outcome == (
            "operator_review" if world == "absent" else observed.outcome
        )
        assert await outcomes.get_outcome(rid, sequence=1) == initial_read
        replay = await _invoke(client, first, args)
        assert replay["error"]["data"]["receipt"] == receipt
        expected_wallets = [wallet] if signed else sorted([wallet, second_wallet])
        assert await _debited_wallets(wallet, second_wallet) == expected_wallets
        assert len(provider.sends) == len(expected_wallets)
        assert all(
            item["metadata"]["business_operation_id"] == pilot.operation
            for item in provider.effects
        )

        # Equal arguments may describe separately authorized work.
        count = len(provider.effects)
        distinct = replace(pilot, operation=uuid4().hex)
        control = await _issue(client, distinct, args, signed)
        response = await _invoke(client, control, args)
        assert response["result"]["receipt"]["outcome"] == "success"
        assert len(provider.sends) == len(expected_wallets) + 1
        assert len(provider.effects) == count + 1
        assert (
            provider.effects[-1]["metadata"]["business_operation_id"]
            == distinct.operation
        )
    finally:
        adapters.unregister_read_back(wallet_id=wallet, tool=_TOOL)
