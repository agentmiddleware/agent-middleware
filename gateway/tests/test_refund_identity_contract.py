"""Executable examples for docs/refund-operation-contract.md, using the local pilot."""

import hashlib
from dataclasses import replace
from uuid import uuid4

import pytest

from app.core.config import get_settings
from app.services.intents import IntentError, intent_in_use, logical_intent_hash
from app.services.jcs import dumps
from app.services.outcome_adapters import STRIPE_CONTRACT
from app.services.quotes import get_quote_service
from tests.test_intent_binding import (
    _TOOL,
    _invoke,
    _verify,
    client as client,
    pilot as pilot,
)
from tests.test_mcp_upstream_governed import _call_body
from tests.test_quote_vertical_slice import _balance, _quote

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
    first = await _invoke(client, original, arguments=refund)
    assert first["result"]["receipt"]["outcome"] == "success"
    assert await intent_in_use(verified)

    # Deliberately change the namespace to show why aliases must be pinned.
    monkeypatch.setitem(pilot.policy, field, uuid4().hex)
    with pytest.raises(IntentError, match="intent_binding_mismatch"):
        _verify(original, arguments=refund)
    other = await _authorize(client, pilot, refund)
    current = _verify(other, arguments=refund)
    assert current.business_operation_id == verified.business_operation_id
    assert current.intent_hash != verified.intent_hash
    assert not await intent_in_use(current)
    second = await _invoke(client, other, arguments=refund)
    assert second["result"]["receipt"]["outcome"] == "success"
    assert await intent_in_use(current)
    assert pilot.upstream.dispatch_count == 2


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


async def test_finalized_refund_replays_without_spending_fresh_quote(
    client, pilot, refund
):
    agent = await _authorize(client, pilot, refund)
    wallet = agent["agent_wallet_id"]
    headers = agent["agent_headers"]
    body = _call_body(
        tool_name=_TOOL,
        wallet_id=wallet,
        permit_id=agent["permit_id"],
        idempotency_key=uuid4().hex,
    )
    body["params"]["arguments"] = refund

    async def invoke_with(quote_id):
        body["params"]["mcpContext"]["quote_id"] = quote_id
        response = await client.post(
            "/mcp/messages",
            json=body,
            headers={**headers, "X-AMW-Intent": agent["header"]},
        )
        assert response.status_code == 200
        return response.json()

    original = await _quote(client, headers, wallet, _TOOL)
    assert original.status_code == 201
    quote_id = original.json()["quote_id"]
    first = await invoke_with(quote_id)
    receipt = first["result"]["receipt"]
    assert receipt["outcome"] == "success"
    balance = await _balance(wallet)
    denied = await invoke_with(quote_id)
    assert denied["error"]["message"] == "quote_already_consumed"

    fresh = await _quote(client, headers, wallet, _TOOL)
    assert fresh.status_code == 201
    fresh_id = fresh.json()["quote_id"]
    assert fresh_id != quote_id
    replay = await invoke_with(fresh_id)
    assert replay["result"]["receipt"] == receipt
    assert (await get_quote_service().get_quote(fresh_id)).status == "active"
    assert await _balance(wallet) == balance
    assert pilot.upstream.dispatch_count == 1


@pytest.mark.parametrize("renew", [False, True])
async def test_openai_replan_reuses_signed_refund(
    clean_database, client, pilot, refund, tmp_path, renew
):
    """Exercise the SDK and two independent runners against the in-process gateway."""
    from httpx import ASGITransport

    from app.main import app
    from openai_b2a import (
        ApprovedOperation,
        B2AClient,
        GovernedToolResult,
        GovernedToolRunner,
        JsonFileOperationKeyStore,
        RecoveryRequired,
    )
    from openai_b2a.runner import function_name_for
    from tests.test_permit_not_found_idempotency_key import _set_permit_expiry
    from tests.test_trust_helpers import provision_agent_wallet

    agent = await provision_agent_wallet(client)
    operation = ApprovedOperation(
        principal=pilot.policy["principal"],
        provider_target=pilot.policy["provider_target"],
        business_operation_id=pilot.operation,
        wallet_id=agent["agent_wallet_id"],
        tool_name=_TOOL,
        arguments=refund,
        intent_id=uuid4().hex,
        outcome_contract=STRIPE_CONTRACT,
    )

    expire_once = renew

    async def grant(record):
        nonlocal expire_once
        if expire_once:
            await _set_permit_expiry(record.permit_id, minutes=-1)
            expire_once = False
        assert record.business_operation_id == pilot.operation
        assert record.wallet_id == agent["agent_wallet_id"]
        return pilot.sign(
            {**agent, "permit_id": record.permit_id},
            effect_hash=hashlib.sha256(dumps(refund)).hexdigest(),
        )

    async def execute(call_id):
        async with B2AClient(
            api_key=agent["agent_headers"]["X-API-Key"],
            base_url="http://test",
            transport=ASGITransport(app=app),
        ) as sdk:
            runner = GovernedToolRunner(
                sdk,
                wallet_id=operation.wallet_id,
                run_id=uuid4().hex,
                key_store=JsonFileOperationKeyStore(tmp_path / "operations.json"),
                permit_budget=10,
            )
            runner.register_tool(_TOOL, description="Refund an approved installment")
            call = {
                "call_id": call_id,
                "name": function_name_for(_TOOL),
                "arguments": refund,
            }
            result = await runner.run_approved(
                call, operation=operation, get_intent=grant
            )
            return result

    if renew:
        denied = await execute("call_expired")
        assert isinstance(denied, RecoveryRequired)
        assert denied.reason == "permit_expired"
        assert pilot.upstream.dispatch_count == 0
        await _set_permit_expiry(denied.record.permit_id, minutes=30)

    first = await execute("call_original")
    assert isinstance(first, GovernedToolResult)
    if renew:
        assert first.idempotency_key == denied.record.idempotency_key
        assert first.receipt.permit_id == denied.record.permit_id
    replay = await execute("call_replanned")
    assert first.idempotency_key == replay.idempotency_key
    assert first.receipt.receipt_id == replay.receipt.receipt_id
    assert first.receipt.signature == replay.receipt.signature
    assert pilot.upstream.context["business_operation_id"] == pilot.operation
    assert pilot.upstream.dispatch_count == 1

    # A second, independently approved installment on the same payment.
    pilot.operation = uuid4().hex
    operation = replace(
        operation, business_operation_id=pilot.operation, intent_id=uuid4().hex
    )
    second = await execute("call_next_installment")
    assert second.idempotency_key != first.idempotency_key
    assert second.receipt.permit_id != first.receipt.permit_id
    assert pilot.upstream.dispatch_count == 2
