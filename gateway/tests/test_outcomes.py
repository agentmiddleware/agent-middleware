"""Exercise opt-in evidence, signed revisions, provider reads and retry isolation."""

from __future__ import annotations

import asyncio
import base64
from datetime import timedelta, timezone
import json
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import httpx
from pydantic import SecretStr
import pytest
from sqlalchemy import func, select

from app.core.config import get_settings
from app.core.time import utc_now
from app.db.database import get_session_factory
from app.db.models import McpDispatchAttemptModel
from app.db.outcome_models import ReceiptOutcomeModel
from app.db.transparency_models import TransparencyLeaf
from app.services import outcome_adapters as adapters, outcomes
from app.services.service_registry import get_service_registry
from app.services.signing_keys import (
    canonical_json,
    sha256_hex,
    get_signing_key_service,
)
from b2a_sdk.outcome_verifier import verify_outcome
from tests.test_mcp_upstream_governed import (
    FakeUpstreamExecutor,
    _call_body,
    _load_persisted_invocation,
    _register_upstream,
    client as client,
)
from tests.test_trust_helpers import BOOTSTRAP_HEADERS, provision_agent_wallet


def _provider_evidence(case, **changes):
    evidence = {
        **case["evidence"],
        "observation_source": adapters.STRIPE_SOURCE,
        "signer": case["signer"]["signer"],
        "kid": case["signer"]["kid"],
        "alg": "Ed25519",
        **changes,
    }
    signature = case["key"].sign(canonical_json(evidence).encode())
    return {
        **evidence,
        "signature": base64.urlsafe_b64encode(signature).decode().rstrip("="),
    }


@pytest.fixture
async def case(request, client, clean_database, monkeypatch):
    tenant = await provision_agent_wallet(client)
    wallet = tenant["agent_wallet_id"]
    tool = "refund-" + uuid4().hex
    contract = adapters.STRIPE_CONTRACT
    op = uuid4().hex

    class PilotExecutor(FakeUpstreamExecutor):
        async def call_tool(self, arguments, *, business_operation_id, **kwargs):
            assert business_operation_id == op
            return await super().call_tool(arguments, **kwargs)

    executor = PilotExecutor(getattr(request, "param", "success"))
    _register_upstream(tool, executor)
    settings = get_settings()
    monkeypatch.setattr(settings, "OUTCOMES_ENABLED", True)
    monkeypatch.setattr(settings, "OUTCOME_TOOLS", {tool: contract})
    key = Ed25519PrivateKey.generate()
    signer = {
        "wallet_id": wallet,
        "tool": tool,
        "effect_contract_ref": contract,
        "signer": uuid4().hex,
        "kid": uuid4().hex,
        "public_key_b64": base64.b64encode(
            key.public_key().public_bytes_raw()
        ).decode(),
    }
    monkeypatch.setattr(settings, "OUTCOME_TRUSTED_SIGNERS", [signer])
    try:
        permit_response = await client.post(
            "/v1/permits",
            headers={**BOOTSTRAP_HEADERS, "Idempotency-Key": uuid4().hex},
            json={
                "issuer_wallet_id": wallet,
                "subject_wallet_id": wallet,
                "subject_key_id": tenant["key_id"],
                "allowed_tools": [tool],
                "scopes": [f"tool:{tool}:invoke", "billing:charge"],
                "max_credits": 10,
                "expires_at": (utc_now() + timedelta(minutes=30)).isoformat(),
                "business_operation_id": op,
                "outcome_contract": contract,
            },
        )
        assert permit_response.status_code == 201, permit_response.text
        permit = permit_response.json()
        request_id = uuid4().hex
        receipt_query = dict(
            wallet_id=wallet, permit_id=permit["permit_id"], idempotency_key=request_id
        )
        call = _call_body(tool_name=tool, **receipt_query)
        args = {"payment_intent": "pi_" + uuid4().hex, "amount": 100, "currency": "usd"}
        call["params"]["arguments"] = args
        headers = tenant["agent_headers"]
        first = await client.post("/mcp/messages", json=call, headers=headers)
        assert executor.dispatch_count == 1, first.text
        row = await _load_persisted_invocation(**receipt_query)
        assert row.attempt.business_operation_id == op
        assert row.attempt.outcome_contract == contract
        digest = sha256_hex(adapters.intended_effect(contract, args, op))
        assert (
            json.loads(row.receipt.constraints_evaluated_json)["intended_effect_digest"]
            == digest
        )
        base = "/v1/receipts/" + row.receipt.receipt_id
        original = (await client.get(base + "/portable", headers=headers)).json()
        evidence = {
            "schema_version": "amw-evidence-v0.1",
            "effect_contract_ref": contract,
            "invocation_id": row.record.record_id,
            "receipt_digest": sha256_hex(original["signing_input"]),
            "business_operation_id": op,
            "intended_effect_digest": digest,
            "observed_effect_digest": digest,
            "verdict": "PASS",
            "assertion_results": [
                {"assertion_id": name, "result": "satisfied"}
                for name in adapters.STRIPE_ASSERTIONS
            ],
            "observation_source": "agent_self_report",
            "evidence_ref": "re_" + uuid4().hex,
            "observed_at": utc_now().replace(tzinfo=timezone.utc).isoformat(),
        }
        yield {
            "row": row,
            "portable": original,
            "headers": headers,
            "evidence": evidence,
            "key": key,
            "signer": signer,
            "post": base + "/evidence",
            "get": base + "/outcome",
            "args": args,
        }
        replay = await client.post("/mcp/messages", json=call, headers=headers)
        assert replay.status_code == first.status_code
        assert executor.dispatch_count == 1
        after = await _load_persisted_invocation(**receipt_query)
        assert after.receipt.signature == row.receipt.signature
        assert after.receipt.outcome == row.receipt.outcome
        assert after.debit.entry_id == row.debit.entry_id
        assert after.wallet.balance == row.wallet.balance
        assert after.permit.spent_credits == row.permit.spent_credits
        assert after.refunds == row.refunds == []
    finally:
        adapters.unregister_read_back(wallet_id=wallet, tool=tool)
        get_service_registry().unregister_local(tool)


@pytest.mark.anyio
async def test_signed_evidence_concurrent_replay_and_integrity(
    case, client, monkeypatch
):
    monkeypatch.setattr(get_settings(), "TRANSPARENCY_ENABLED", True)
    headers = case["headers"]
    data = _provider_evidence(case)
    replies = await asyncio.gather(
        *(client.post(case["post"], json=data, headers=headers) for _ in range(4))
    )
    for reply in replies:
        assert reply.status_code == 200, reply.text
        assert reply.json() == replies[0].json()
    outcome = replies[0].json()
    assert outcome["outcome"] == "confirmed_success"
    assert outcome["observation_trust"] == "provider_signed"
    assert outcome["artifact_integrity"] == "verified"
    assert outcome["sequence"] == 1
    signed = json.loads(outcome["signing_input"])
    assert all(outcome[k] == v for k, v in signed.items())
    assert signed["kid"] == outcome["kid"] and signed["alg"] == "Ed25519"
    assert canonical_json(signed) == outcome["signing_input"]
    key_id, key = get_signing_key_service().offline_key_identity()
    assert key_id == signed["kid"]
    keys = {key_id: base64.b64decode(key)}
    checked = verify_outcome(outcome, case["portable"], keys)
    assert checked.ok, checked.reason
    assert not verify_outcome(
        {**outcome, "observation_trust": "provider_readback"}, case["portable"], keys
    ).ok
    assert not verify_outcome(
        {**outcome, "execution_ref": uuid4().hex}, case["portable"], keys
    ).ok
    altered = outcome["signing_input"].replace(
        "confirmed_success", "delivery_uncertain"
    )
    assert not verify_outcome(
        {**outcome, "signing_input": altered}, case["portable"], keys
    ).ok
    assert not verify_outcome(
        outcome, {**case["portable"], "signature": outcome["signature"]}, keys
    ).ok
    response = await client.get(case["get"], headers=headers)
    assert response.json() == outcome
    conflicting = _provider_evidence(case, evidence_ref="re_" + uuid4().hex)
    assert (
        await client.post(case["post"], headers=headers, json=conflicting)
    ).status_code == 409
    async with get_session_factory()() as session, session.begin():
        assert (
            await session.scalar(select(func.count()).select_from(ReceiptOutcomeModel))
            == 1
        )
        leaves = (
            (
                await session.execute(
                    select(TransparencyLeaf).where(TransparencyLeaf.kind == "outcome")
                )
            )
            .scalars()
            .all()
        )
        assert len(leaves) == 1
        assert leaves[0].wallet_key == case["row"].receipt.wallet_id
        assert leaves[0].record_id == outcome["outcome_id"]
        assert leaves[0].digest == sha256_hex(outcome["signing_input"])
        item = await session.get(ReceiptOutcomeModel, outcome["outcome_id"])
        item.signing_input = item.signing_input.replace(
            "confirmed_success", "delivery_uncertain"
        )
    assert (await client.get(case["get"], headers=headers)).status_code == 409


@pytest.mark.anyio
async def test_reject_cross_wallet_tampering_and_ambiguous_evidence(case, client):
    stranger = (await provision_agent_wallet(client))["agent_headers"]
    headers = case["headers"]
    good = _provider_evidence(case)
    assert (await client.get(case["get"])).status_code in (401, 403)
    assert (await client.get(case["get"], headers=stranger)).status_code == 403
    assert (
        await client.post(case["post"], headers=stranger, json=good)
    ).status_code == 403
    for field, bad in (
        ("business_operation_id", uuid4().hex),
        ("invocation_id", uuid4().hex),
        ("receipt_digest", sha256_hex(uuid4().hex)),
        ("intended_effect_digest", sha256_hex(uuid4().hex)),
        ("effect_contract_ref", adapters.CALENDAR_CONTRACT),
        ("observation_source", adapters.CALENDAR_SOURCE),
        ("kid", uuid4().hex),
        ("signer", uuid4().hex),
        ("verdict", "NO_EVIDENCE"),
        ("observed_effect_digest", sha256_hex(uuid4().hex)),
        ("assertion_results", good["assertion_results"] * 2),
    ):
        invalid = _provider_evidence(case, **{field: bad})
        reply = await client.post(case["post"], headers=headers, json=invalid)
        assert reply.status_code in (403, 409, 422), (field, reply.text)
    forged = {**good, "evidence_ref": uuid4().hex}
    assert (
        await client.post(case["post"], headers=headers, json=forged)
    ).status_code == 422
    duplicate = json.dumps(good).replace(
        '"result":', '"result":"contradicted","result":', 1
    )
    assert (
        await client.post(
            case["post"],
            headers={**headers, "content-type": "application/json"},
            content=duplicate,
        )
    ).status_code == 422
    assert (await client.get(case["get"], headers=headers)).status_code == 404


@pytest.mark.anyio
async def test_self_report_and_fail_alone_then_proven_wrong_effect(case, client):
    async def submit(evidence):
        reply = await client.post(case["post"], json=evidence, headers=case["headers"])
        assert reply.status_code == 200, reply.text
        return reply.json()

    first = await submit(case["evidence"])
    assert first["outcome"] == "delivery_uncertain"
    assert first["observation_trust"] == "agent_self_report"
    bare_fail = _provider_evidence(
        case,
        verdict="FAIL",
        assertion_results=[],
        evidence_ref=None,
        observed_effect_digest=None,
    )
    second = await submit(bare_fail)
    assert second["outcome"] == "delivery_uncertain"
    assert second["previous_outcome_digest"] == sha256_hex(first["signing_input"])
    bad = [dict(a) for a in case["evidence"]["assertion_results"]]
    bad[1]["result"] = "contradicted"
    wrong = _provider_evidence(
        case,
        verdict="FAIL",
        assertion_results=bad,
        observed_effect_digest=sha256_hex(uuid4().hex),
    )
    third = await submit(wrong)
    assert third["outcome"] == "confirmed_effect_mismatch"
    assert third["sequence"] == 3
    assert await submit(bare_fail) == second
    assert (
        await client.get(case["get"] + "?sequence=1", headers=case["headers"])
    ).json() == first
    assert (await client.get(case["get"], headers=case["headers"])).json() == third


def _install_stripe_observer(case, data):
    receipt = case["row"].receipt
    accesses = []

    async def handler(request: httpx.Request):
        assert request.method == "GET"
        accesses.append(request.url.path)
        if request.url.path.startswith("/v1/payment_intents/"):
            return httpx.Response(
                200, json={"id": case["args"]["payment_intent"], "livemode": False}
            )
        assert request.url.path == "/v1/refunds"
        return httpx.Response(200, json={"has_more": False, "data": data})

    adapters.register_read_back(
        wallet_id=receipt.wallet_id,
        tool=receipt.tool,
        effect_contract_ref=adapters.STRIPE_CONTRACT,
        adapter=adapters.StripeTestRefundAdapter(
            SecretStr("rk_test_" + uuid4().hex), transport=httpx.MockTransport(handler)
        ),
    )
    return accesses


def _refund(case):
    return {
        **case["args"],
        "id": case["evidence"]["evidence_ref"],
        "status": "succeeded",
        "metadata": {
            "business_operation_id": case["evidence"]["business_operation_id"],
            "amw_invocation_id": case["evidence"]["invocation_id"],
        },
    }


@pytest.mark.anyio
@pytest.mark.parametrize("case", ["success", "delivery_uncertain"], indirect=True)
async def test_readback_exclusive_leases_and_eventual_success(
    case, client, monkeypatch
):
    async def read():
        reply = await client.get(case["get"], headers=case["headers"])
        assert reply.status_code == 200, reply.text
        return reply.json()

    data = []
    accesses = _install_stripe_observer(case, data)
    counts = await asyncio.gather(
        outcomes.reconcile_outcomes(), outcomes.reconcile_outcomes()
    )
    assert sorted(counts) == [0, 1]
    assert len(accesses) == 2
    initial = await read()
    assert initial["verdict"] == "NO_EVIDENCE"
    assert initial["observation_trust"] == "provider_readback"
    assert initial["outcome"] == "delivery_uncertain"
    assert await outcomes.reconcile_outcomes() == 0
    data.append(_refund(case))
    monkeypatch.setattr(outcomes, "utc_now", lambda: utc_now() + timedelta(minutes=3))
    assert await outcomes.reconcile_outcomes() == 1
    confirmed = await read()
    assert confirmed["outcome"] == "confirmed_success"
    assert confirmed["observation_trust"] == "provider_readback"
    assert confirmed["artifact_integrity"] == "unsigned"
    assert confirmed["sequence"] == 2
    assert confirmed["evidence_ref"] == case["evidence"]["evidence_ref"]
    assert await outcomes.reconcile_outcomes() == 0
    assert len(accesses) == 4


@pytest.mark.anyio
async def test_api_read_back_overrides_provider_signed(case, client):
    accesses = _install_stripe_observer(
        case, [{**_refund(case), "amount": case["args"]["amount"] + 1}]
    )
    signed = await client.post(
        case["post"], headers=case["headers"], json=_provider_evidence(case)
    )
    assert signed.json()["outcome"] == "confirmed_success"
    assert await outcomes.reconcile_outcomes() == 1
    checked = (await client.get(case["get"], headers=case["headers"])).json()
    assert checked["outcome"] == "confirmed_effect_mismatch"
    assert checked["observation_trust"] == "provider_readback"
    assert checked["sequence"] == 2
    assert len(accesses) == 2


@pytest.mark.anyio
async def test_late_evidence_after_operator_review(case, client, monkeypatch):
    receipt = case["row"].receipt
    assert await outcomes.reconcile_outcomes() == 1
    first = await outcomes.get_outcome(receipt.receipt_id)
    assert first.observation_trust == "none"
    assert first.outcome == "delivery_uncertain"
    monkeypatch.setattr(
        outcomes, "utc_now", lambda: receipt.created_at + timedelta(hours=24)
    )
    assert await outcomes.reconcile_outcomes() == 1
    assert (await outcomes.get_outcome(receipt.receipt_id)).outcome == "operator_review"
    assert await outcomes.reconcile_outcomes() == 0
    late = await client.post(
        case["post"], headers=case["headers"], json=_provider_evidence(case)
    )
    assert late.json()["outcome"] == "confirmed_success"
    assert late.json()["sequence"] == 3


@pytest.mark.anyio
async def test_cannot_rebind_intended_effect(case, client):
    async with get_session_factory()() as session, session.begin():
        row = await session.get(McpDispatchAttemptModel, case["row"].attempt.attempt_id)
        effect = json.loads(row.intended_effect_json)
        effect["amount"] += 1
        row.intended_effect_json = canonical_json(effect)
    failed = await client.post(
        case["post"], headers=case["headers"], json=_provider_evidence(case)
    )
    assert failed.status_code == 409


@pytest.mark.anyio
async def test_other_key_on_same_wallet_cannot_access_outcome(case, client):
    created = await client.post(
        "/v1/api-keys",
        json={"wallet_id": case["row"].receipt.wallet_id},
        headers=BOOTSTRAP_HEADERS,
    )
    assert created.status_code == 201
    other = {"X-API-Key": created.json()["api_key"]}
    data = _provider_evidence(case)
    assert (
        await client.post(case["post"], headers=other, json=data)
    ).status_code == 403
    assert (
        await client.post(case["post"], headers=case["headers"], json=data)
    ).status_code == 200
    assert (await client.get(case["get"], headers=other)).status_code == 403
    assert (await client.get(case["get"], headers=BOOTSTRAP_HEADERS)).status_code == 200
