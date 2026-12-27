"""Executable examples for docs/refund-operation-contract.md, using the local pilot."""

import hashlib
from uuid import uuid4

import pytest

from app.core.config import get_settings
from app.services.intents import IntentError, intent_in_use, logical_intent_hash
from app.services.jcs import dumps
from app.services.outcome_adapters import STRIPE_CONTRACT
from tests.test_intent_binding import (
    _TOOL,
    _invoke,
    _verify,
    client as client,
    pilot as pilot,
)

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest.fixture
def refund(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "OUTCOMES_ENABLED", True)
    monkeypatch.setattr(settings, "OUTCOME_TOOLS", {_TOOL: STRIPE_CONTRACT})
    return {"payment_intent": "pi_" + uuid4().hex, "amount": 100, "currency": "usd"}


async def _authorize(client, pilot, arguments):
    agent = await pilot.issue(client, outcome_contract=STRIPE_CONTRACT)
    agent["header"] = pilot.sign(
        agent, effect_hash=hashlib.sha256(dumps(arguments)).hexdigest()
    )
    return agent


async def test_one_installment_survives_new_wallet_and_grant(client, pilot, refund):
    first = await _authorize(client, pilot, refund)
    second = await _authorize(client, pilot, refund)
    assert first["agent_wallet_id"] != second["agent_wallet_id"]
    assert first["permit_id"] != second["permit_id"]
    a = _verify(first, arguments=refund)
    b = _verify(second, arguments=refund)
    assert a.authorization_hash != b.authorization_hash
    assert (
        a.intent_hash
        == b.intent_hash
        == logical_intent_hash(
            pilot.policy["principal"], pilot.policy["provider_target"], pilot.operation
        )
    )

    result = await _invoke(client, first, arguments=refund)
    receipt = result["result"]["receipt"]
    commitments = receipt["constraints_evaluated"]
    assert commitments["intent_ref"] == a.intent_hash
    assert commitments["business_operation_id"] == pilot.operation
    assert pilot.upstream.context["business_operation_id"] == pilot.operation
    assert pilot.upstream.calls[0]["invocation_id"] == receipt["idempotency_record_id"]
    assert await intent_in_use(b)
    denied = await _invoke(client, second, arguments=refund)
    assert denied["error"]["message"] == "intent_already_used"
    replay = await _invoke(client, first, arguments=refund)
    assert replay["result"]["receipt"] == receipt
    assert pilot.upstream.dispatch_count == 1


@pytest.mark.parametrize("field", ["principal", "provider_target"])
async def test_refund_namespace_cannot_be_rebound(
    client, pilot, refund, monkeypatch, field
):
    original = await _authorize(client, pilot, refund)
    verified = _verify(original, arguments=refund)
    monkeypatch.setitem(pilot.policy, field, uuid4().hex)
    with pytest.raises(IntentError, match="intent_binding_mismatch"):
        _verify(original, arguments=refund)
    other = await _authorize(client, pilot, refund)
    current = _verify(other, arguments=refund)
    assert current.business_operation_id == verified.business_operation_id
    assert current.intent_hash != verified.intent_hash


async def test_amount_drift_cannot_turn_a_retry_into_a_second_refund(
    client, pilot, refund
):
    first = await _authorize(client, pilot, refund)
    changed = {**refund, "amount": refund["amount"] + 1}
    denied = await _invoke(client, first, arguments=changed)
    assert denied["error"]["message"] == "intent_binding_mismatch"
    assert pilot.upstream.dispatch_count == 0

    accepted = await _invoke(client, first, arguments=refund)
    assert accepted["result"]["receipt"]["outcome"] == "success"
    # Even a newly signed grant for the changed effect hits the spent identity.
    second = await _authorize(client, pilot, changed)
    assert await intent_in_use(_verify(second, arguments=changed))
    denied = await _invoke(client, second, arguments=changed)
    assert denied["error"]["message"] == "intent_already_used"
    assert [call["arguments"] for call in pilot.upstream.calls] == [refund]


async def test_equal_partial_refunds_need_distinct_approved_operations(
    client, pilot, refund
):
    first = await _authorize(client, pilot, refund)
    a = await _invoke(client, first, arguments=refund)
    # Only the issuer knows that another installment was approved.
    pilot.operation = uuid4().hex
    second = await _authorize(client, pilot, refund)
    b = await _invoke(client, second, arguments=refund)
    left = a["result"]["receipt"]
    right = b["result"]["receipt"]
    assert left["receipt_id"] != right["receipt_id"]
    assert (
        left["constraints_evaluated"]["intent_ref"]
        != right["constraints_evaluated"]["intent_ref"]
    )
    assert pilot.upstream.dispatch_count == 2
    assert [call["arguments"] for call in pilot.upstream.calls] == [refund, refund]


@pytest.mark.parametrize("lost_id", [None, ""])
async def test_missing_source_id_cannot_authorize_from_refund_arguments(
    client, pilot, refund, lost_id
):
    agent = await _authorize(client, pilot, refund)
    original = _verify(agent, arguments=refund)
    # A caller lost its source row. Even a countersigned grant with the old
    # intent hash cannot substitute the payment or the arguments for that ID.
    agent["header"] = pilot.sign(
        agent,
        business_operation_id=lost_id,
        effect_hash=hashlib.sha256(dumps(refund)).hexdigest(),
    )
    denied = await _invoke(client, agent, arguments=refund)
    assert denied["error"]["message"] == "intent_invalid"
    assert not await intent_in_use(original)
    assert not pilot.upstream.calls
