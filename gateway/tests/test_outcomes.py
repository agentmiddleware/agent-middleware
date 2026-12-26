"""Exercise opt-in evidence, signed revisions, provider reads and retry isolation."""

from __future__ import annotations

import asyncio
import base64
from contextlib import asynccontextmanager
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
from app.services import outcome_adapters as adapters, outcomes, receipts
from app.services.service_registry import get_service_registry
from app.services.signing_keys import (
    canonical_json,
    sha256_hex,
    get_signing_key_service,
)
from b2a_sdk.outcome_verifier import verify_outcome
from tests.conftest import requires_sqlite_row_lock_noop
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
    async with _dispatch(
        client, monkeypatch, getattr(request, "param", "success")
    ) as dispatch:
        yield dispatch


@asynccontextmanager
async def _dispatch(client, monkeypatch, mode="success"):
    tenant = await provision_agent_wallet(client)
    wallet = tenant["agent_wallet_id"]
    tool = "refund-" + uuid4().hex
    contract = adapters.STRIPE_CONTRACT
    op = uuid4().hex

    class PilotExecutor(FakeUpstreamExecutor):
        async def call_tool(self, arguments, *, business_operation_id, **kwargs):
            assert business_operation_id == op
            return await super().call_tool(arguments, **kwargs)

    executor = PilotExecutor(mode)
    _register_upstream(tool, executor)
    settings = get_settings()
    monkeypatch.setattr(settings, "OUTCOMES_ENABLED", True)
    monkeypatch.setattr(
        settings, "OUTCOME_TOOLS", {**settings.OUTCOME_TOOLS, tool: contract}
    )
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
    monkeypatch.setattr(
        settings, "OUTCOME_TRUSTED_SIGNERS", [*settings.OUTCOME_TRUSTED_SIGNERS, signer]
    )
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
        # Keep the per-request correlation field stable for full error-body checks.
        headers = {**tenant["agent_headers"], "X-Request-ID": uuid4().hex}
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
        assert replay.json() == first.json()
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
async def test_no_evidence_cannot_include_a_reference(case, client):
    evidence = {
        **case["evidence"],
        "verdict": "NO_EVIDENCE",
        "observed_effect_digest": None,
        "assertion_results": [
            {**item, "result": "unestablished"}
            for item in case["evidence"]["assertion_results"]
        ],
    }
    response = await client.post(case["post"], headers=case["headers"], json=evidence)
    assert response.status_code == 422
    assert (await client.get(case["get"], headers=case["headers"])).status_code == 404
    evidence["evidence_ref"] = None
    response = await client.post(case["post"], headers=case["headers"], json=evidence)
    assert response.status_code == 200
    assert response.json()["outcome"] == "delivery_uncertain"


@pytest.mark.anyio
async def test_revision_selector_bounds(case, client):
    for number, status in ((2**31 - 1, 404), (2**31, 422), (2**63, 422)):
        reply = await client.get(
            case["get"], params={"sequence": number}, headers=case["headers"]
        )
        assert reply.status_code == status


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


async def _attempt(case):
    async with get_session_factory()() as session:
        return await session.get(
            McpDispatchAttemptModel, case["row"].attempt.attempt_id
        )


@pytest.mark.anyio
@pytest.mark.parametrize("expired", [False, True])
async def test_first_probes_cannot_starve_due_retries_or_review(
    case, client, monkeypatch, expired
):
    receipt = case["row"].receipt
    assert await outcomes.reconcile_outcomes(limit=1) == 1
    due = (await _attempt(case)).reconcile_next_probe_at
    reads = _install_stripe_observer(case, [_refund(case)])
    # A waiting first probe is newer than the retry. At the 24h cutoff even
    # a waiting receipt created just before the retry must yield to review.
    created = due + timedelta(seconds=-1 if expired else 1)
    now = receipt.created_at + timedelta(hours=24) if expired else created
    monkeypatch.setattr(receipts, "utc_now", lambda: created)
    monkeypatch.setattr(outcomes, "utc_now", lambda: now)
    async with _dispatch(client, monkeypatch) as newer:
        assert newer["row"].receipt.created_at == created
        assert await outcomes.reconcile_outcomes(limit=1) == 1
        result = await outcomes.get_outcome(receipt.receipt_id)
        assert result.outcome == ("operator_review" if expired else "confirmed_success")
        assert len(reads) == (0 if expired else 2)
        assert (await _attempt(newer)).reconcile_probe_count == 0
        assert await outcomes.reconcile_outcomes(limit=1) == 1
        assert (await _attempt(newer)).reconcile_probe_count == 1


@pytest.mark.anyio
async def test_invalid_authority_yields_to_newer_receipts_without_signing(
    case, client, monkeypatch
):
    service = outcomes.get_receipt_service()
    original = service.signing_input_for_model

    async def invalidated(model, *, session):
        if model.receipt_id == case["row"].receipt.receipt_id:
            return None
        return await original(model, session=session)

    async with _dispatch(client, monkeypatch) as newer:
        with monkeypatch.context() as patch:
            patch.setattr(service, "signing_input_for_model", invalidated)
            assert await outcomes.reconcile_outcomes(limit=1) == 0
            failed = await _attempt(case)
            assert failed.reconcile_status == "operator_review"
            assert failed.reconcile_lease_owner is None
            assert failed.reconcile_next_probe_at is None
            assert await outcomes.reconcile_outcomes(limit=1) == 1
            assert (await _attempt(newer)).reconcile_probe_count == 1
        assert (
            await client.get(case["get"], headers=case["headers"])
        ).status_code == 404


@pytest.mark.anyio
async def test_transient_probe_failures_back_off_until_deadline(case, monkeypatch):
    async def failed_read(**kwargs):
        raise RuntimeError("temporary adapter failure")

    monkeypatch.setattr(adapters, "read_back", failed_read)
    now = utc_now()
    monkeypatch.setattr(outcomes, "utc_now", lambda: now)
    for delay in (1, 2):
        assert await outcomes.reconcile_outcomes() == 0
        failed = await _attempt(case)
        assert failed.reconcile_status == "observing"
        assert failed.reconcile_lease_owner is None
        assert failed.reconcile_next_probe_at == now + timedelta(minutes=delay)
        assert await outcomes.reconcile_outcomes() == 0
        now = failed.reconcile_next_probe_at
    now = case["row"].receipt.created_at + timedelta(hours=24)
    assert await outcomes.reconcile_outcomes() == 1
    assert (await _attempt(case)).reconcile_status == "operator_review"


@pytest.mark.anyio
@requires_sqlite_row_lock_noop
async def test_expired_probe_cannot_release_successors_lease(case, monkeypatch):
    assert await outcomes.reconcile_outcomes() == 1
    now = (await _attempt(case)).reconcile_next_probe_at
    monkeypatch.setattr(outcomes, "utc_now", lambda: now)
    first_read = asyncio.Event()
    second_claimed = asyncio.Event()
    release_second = asyncio.Event()
    find = outcomes._find
    read_back = adapters.read_back

    async def hold_after_owner_check(*args, **kwargs):
        latest = await find(*args, **kwargs)
        if not first_read.is_set():
            first_read.set()
            await second_claimed.wait()
        return latest

    async def hold_second_probe(**kwargs):
        if first_read.is_set():
            second_claimed.set()
            await release_second.wait()
        return await read_back(**kwargs)

    monkeypatch.setattr(outcomes, "_find", hold_after_owner_check)
    monkeypatch.setattr(adapters, "read_back", hold_second_probe)
    async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
        first = tasks.create_task(outcomes.reconcile_outcomes())
        await first_read.wait()
        now += timedelta(minutes=2)
        _install_stripe_observer(case, [_refund(case)])
        second = tasks.create_task(outcomes.reconcile_outcomes())
        await second_claimed.wait()
        assert await first == 0
        assert (await _attempt(case)).reconcile_lease_owner is not None
        release_second.set()
        assert await second == 1
    attempt = await _attempt(case)
    assert attempt.reconcile_probe_count == 2
    assert attempt.reconcile_lease_owner is None
    assert attempt.reconcile_status == "confirmed_success"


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


@pytest.mark.anyio
async def test_stalled_provider_cannot_extend_observation_window(
    case, client, monkeypatch
):
    deadline = case["row"].receipt.created_at + outcomes.OBSERVATION_WINDOW
    now = deadline - timedelta(milliseconds=50)
    monkeypatch.setattr(outcomes, "utc_now", lambda: now)
    cancelled = asyncio.Event()

    async def stalled(**kwargs):
        nonlocal now
        try:
            await asyncio.Event().wait()
        finally:
            now = deadline
            cancelled.set()

    monkeypatch.setattr(adapters, "read_back", stalled)
    async with asyncio.timeout(5):
        assert await outcomes.reconcile_outcomes() == 1
    assert cancelled.is_set()
    attempt = await _attempt(case)
    assert attempt.reconcile_status == "operator_review"
    assert attempt.reconcile_lease_owner is None
    assert await outcomes.reconcile_outcomes() == 0
    late = await client.post(
        case["post"], headers=case["headers"], json=_provider_evidence(case)
    )
    assert late.json()["outcome"] == "confirmed_success"


@pytest.mark.anyio
async def test_sweep_bounds_workers_and_leaves_unstarted_checks_due(
    case, client, monkeypatch
):
    # Both first reads must overlap. Once the sweep spends its budget, the
    # third dispatch must stay eligible with no lease and no signed probe.
    started = set()
    both = asyncio.Event()
    release = asyncio.Event()
    elapsed = 0
    monkeypatch.setattr(outcomes, "_PROBE_WORKERS", 2)
    monkeypatch.setattr(outcomes, "monotonic", lambda: elapsed)

    async def stalled(*, invocation_id, **kwargs):
        started.add(invocation_id)
        if len(started) == 2:
            both.set()
        await release.wait()

    monkeypatch.setattr(adapters, "read_back", stalled)
    async with (
        _dispatch(client, monkeypatch) as second,
        _dispatch(client, monkeypatch) as third,
        asyncio.timeout(10),
        asyncio.TaskGroup() as tasks,
    ):
        sweep = tasks.create_task(outcomes.reconcile_outcomes())
        await both.wait()
        assert started == {x["evidence"]["invocation_id"] for x in (case, second)}
        elapsed += outcomes._SWEEP_SECONDS
        release.set()
        assert await sweep == 2
        waiting = await _attempt(third)
        assert waiting.reconcile_probe_count == 0
        assert waiting.reconcile_lease_owner is None
        assert await outcomes.reconcile_outcomes() == 1
        assert (await _attempt(third)).reconcile_probe_count == 1
        assert len(started) == 3


@pytest.mark.anyio
async def test_cancelling_a_sweep_drains_readers_and_respects_leases(
    case, client, monkeypatch
):
    active = set()
    ready = asyncio.Event()
    resume = asyncio.Event()

    async def stall(*, invocation_id, **kwargs):
        active.add(invocation_id)
        if len(active) == 2:
            ready.set()
        try:
            await resume.wait()
        finally:
            active.remove(invocation_id)

    monkeypatch.setattr(adapters, "read_back", stall)
    async with _dispatch(client, monkeypatch) as other, asyncio.timeout(10):
        async with asyncio.TaskGroup() as tasks:
            sweep = tasks.create_task(outcomes.reconcile_outcomes())
            await ready.wait()
            sweep.cancel()
        assert sweep.cancelled()
        assert not active
        for dispatch in (case, other):
            attempt = await _attempt(dispatch)
            assert attempt.reconcile_probe_count == 0
            assert attempt.reconcile_lease_owner is not None
        assert await outcomes.reconcile_outcomes() == 0
        resume.set()
        monkeypatch.setattr(
            outcomes, "utc_now", lambda: utc_now() + timedelta(minutes=2)
        )
        assert await outcomes.reconcile_outcomes() == 2
        for dispatch in (case, other):
            attempt = await _attempt(dispatch)
            assert attempt.reconcile_probe_count == 1
            assert attempt.reconcile_lease_owner is None


@pytest.mark.anyio
@pytest.mark.parametrize("case", ["delivery_uncertain"], indirect=True)
@pytest.mark.parametrize("resolution_first", [False, True])
async def test_resolution_and_outcome_are_distinct_signed_records(
    case, client, monkeypatch, resolution_first
):
    from app.services.receipt_resolutions import append_resolution
    from b2a_sdk.resolution_verifier import verify_resolution

    receipt_id = case["row"].receipt.receipt_id
    resolution_path = f"/v1/receipts/{receipt_id}/resolution"
    outcome_path = case["get"]
    headers = case["headers"]

    if resolution_first:
        await append_resolution(receipt_id, "confirmed_success")
        missing = await client.get(outcome_path, headers=headers)
        assert missing.status_code == 404
        assert missing.json()["detail"] == "outcome_not_found"

    evidence = await client.post(
        case["post"], headers=headers, json=_provider_evidence(case)
    )
    assert evidence.status_code == 200, evidence.text
    if not resolution_first:
        missing = await client.get(resolution_path, headers=headers)
        assert missing.status_code == 404
        assert missing.json()["detail"] == "resolution_not_found"
        await append_resolution(receipt_id, "confirmed_success")

    outcome = (await client.get(outcome_path, headers=headers)).json()
    resolution = (await client.get(resolution_path, headers=headers)).json()
    assert outcome == evidence.json()
    assert outcome["version"] == "outcome-v1"
    assert resolution["version"] == "resolution-v0.1"
    key_id, key = get_signing_key_service().offline_key_identity()
    keys = {key_id: base64.b64decode(key)}
    assert verify_outcome(outcome, case["portable"], keys).ok
    assert verify_resolution(resolution, case["portable"], keys).ok

    with monkeypatch.context() as patch:
        patch.setattr(get_settings(), "OUTCOMES_ENABLED", False)
        assert (await client.get(outcome_path, headers=headers)).status_code == 404
        assert (await client.get(resolution_path, headers=headers)).json() == resolution


def _calendar_evidence(case, **changes):
    evidence = {
        **case["evidence"],
        "observation_source": "google-calendar:events.list+events.get",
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


@asynccontextmanager
async def _calendar_dispatch(client, monkeypatch, *, register_signer=True):
    tenant = await provision_agent_wallet(client)
    wallet = tenant["agent_wallet_id"]
    tool = "calendar-" + uuid4().hex
    contract = adapters.CALENDAR_CONTRACT
    op = uuid4().hex

    class PilotExecutor(FakeUpstreamExecutor):
        async def call_tool(self, arguments, *, business_operation_id, **kwargs):
            assert business_operation_id == op
            return await super().call_tool(arguments, **kwargs)

    executor = PilotExecutor("success")
    _register_upstream(tool, executor)
    settings = get_settings()
    monkeypatch.setattr(settings, "OUTCOMES_ENABLED", True)
    monkeypatch.setattr(
        settings, "OUTCOME_TOOLS", {**settings.OUTCOME_TOOLS, tool: contract}
    )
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
    if register_signer:
        monkeypatch.setattr(
            settings,
            "OUTCOME_TRUSTED_SIGNERS",
            [*settings.OUTCOME_TRUSTED_SIGNERS, signer],
        )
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
        query = dict(
            wallet_id=wallet, permit_id=permit["permit_id"], idempotency_key=request_id
        )
        call = _call_body(tool_name=tool, **query)
        call["params"]["arguments"] = {
            "calendar_id": "primary",
            "start": {"dateTime": "2027-01-15T16:00:00Z"},
            "end": {"dateTime": "2027-01-15T17:00:00Z"},
        }
        headers = {**tenant["agent_headers"], "X-Request-ID": uuid4().hex}
        first = await client.post("/mcp/messages", json=call, headers=headers)
        assert executor.dispatch_count == 1, first.text
        row = await _load_persisted_invocation(**query)
        assert row.attempt.outcome_contract == contract
        digest = sha256_hex(
            adapters.intended_effect(contract, call["params"]["arguments"], op)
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
                for name in adapters.CALENDAR_ASSERTIONS
            ],
            "observation_source": "agent_self_report",
            "evidence_ref": "evt-" + uuid4().hex,
            "observed_at": utc_now().replace(tzinfo=timezone.utc).isoformat(),
        }
        yield {
            "row": row,
            "headers": headers,
            "evidence": evidence,
            "key": key,
            "signer": signer,
            "post": base + "/evidence",
            "get": base + "/outcome",
        }
    finally:
        adapters.unregister_read_back(wallet_id=wallet, tool=tool)
        get_service_registry().unregister_local(tool)


@pytest.mark.anyio
async def test_calendar_evidence_accepts_contract_source_labels(
    client, clean_database, monkeypatch
):
    # The Calendar contract's observation procedure is events.list plus
    # events.get; a registered signer naming either contract label, or the
    # canonical read-back label, is accepted.
    async with _calendar_dispatch(client, monkeypatch) as case:
        reply = await client.post(
            case["post"], json=_calendar_evidence(case), headers=case["headers"]
        )
        assert reply.status_code == 200, reply.text
        assert reply.json()["outcome"] == "confirmed_success"
        assert reply.json()["observation_trust"] == "provider_signed"
    async with _calendar_dispatch(client, monkeypatch) as case:
        no_evidence = _calendar_evidence(
            case,
            verdict="NO_EVIDENCE",
            observed_effect_digest=None,
            evidence_ref=None,
            observation_source="google-calendar:events.list",
            assertion_results=[
                {"assertion_id": name, "result": "unestablished"}
                for name in adapters.CALENDAR_ASSERTIONS
            ],
        )
        reply = await client.post(
            case["post"], json=no_evidence, headers=case["headers"]
        )
        assert reply.status_code == 200, reply.text
        assert reply.json()["outcome"] == "delivery_uncertain"
        assert reply.json()["observation_trust"] == "provider_signed"
    async with _calendar_dispatch(client, monkeypatch) as case:
        canonical = _calendar_evidence(
            case, observation_source=adapters.CALENDAR_SOURCE
        )
        reply = await client.post(case["post"], json=canonical, headers=case["headers"])
        assert reply.status_code == 200, reply.text
        assert reply.json()["outcome"] == "confirmed_success"


@pytest.mark.anyio
async def test_calendar_evidence_rejects_untrusted_sources_and_signers(
    client, clean_database, monkeypatch
):
    # A source label outside the contract's set is still rejected, even from
    # a registered signer with a valid signature.
    async with _calendar_dispatch(client, monkeypatch) as case:
        bogus = _calendar_evidence(
            case, observation_source="google-calendar:events.delete"
        )
        reply = await client.post(case["post"], json=bogus, headers=case["headers"])
        assert reply.status_code == 403, reply.text
        assert "evidence_source_untrusted" in reply.text
        assert (
            await client.get(case["get"], headers=case["headers"])
        ).status_code == 404
    # An accepted label does not bypass the signer gate: an unregistered
    # signer is rejected as a signer, and a forged signature fails integrity.
    async with _calendar_dispatch(client, monkeypatch, register_signer=False) as case:
        reply = await client.post(
            case["post"], json=_calendar_evidence(case), headers=case["headers"]
        )
        assert reply.status_code == 403, reply.text
        assert "evidence_signer_untrusted" in reply.text
    async with _calendar_dispatch(client, monkeypatch) as case:
        forged = _calendar_evidence(case)
        forged["signature"] = (
            base64.urlsafe_b64encode(b"\x00" * 64).decode().rstrip("=")
        )
        reply = await client.post(case["post"], json=forged, headers=case["headers"])
        assert reply.status_code == 422, reply.text
        assert "evidence_signature_invalid" in reply.text


@pytest.mark.anyio
async def test_calendar_evidence_accepts_original_six_assertions(
    client, clean_database, monkeypatch
):
    # The agreed amw-evidence-v0.1 package carries the original six
    # assertions, without summary-equals-intended. The gateway accepts that
    # set for the repeat run; the seventh assertion joins in the next
    # contract revision. Signer and signature checks are unchanged.
    six = [
        {"assertion_id": name, "result": "satisfied"}
        for name in adapters.CALENDAR_ASSERTIONS_ORIGINAL
    ]
    assert len(six) == 6
    async with _calendar_dispatch(client, monkeypatch) as case:
        reply = await client.post(
            case["post"],
            json=_calendar_evidence(case, assertion_results=six),
            headers=case["headers"],
        )
        assert reply.status_code == 200, reply.text
        assert reply.json()["outcome"] == "confirmed_success"
        assert reply.json()["observation_trust"] == "provider_signed"
    # An incomplete set is still rejected, even from a registered signer
    # with a valid signature.
    async with _calendar_dispatch(client, monkeypatch) as case:
        reply = await client.post(
            case["post"],
            json=_calendar_evidence(case, assertion_results=six[:-1]),
            headers=case["headers"],
        )
        assert reply.status_code == 422, reply.text
        assert "evidence_assertions_invalid" in reply.text
    # Six entries with the wrong membership are rejected the same way:
    # summary-equals-intended cannot stand in for a missing original.
    wrong = [
        {"assertion_id": name, "result": "satisfied"}
        for name in adapters.CALENDAR_ASSERTIONS
        if name != "intended-calendar"
    ]
    async with _calendar_dispatch(client, monkeypatch) as case:
        reply = await client.post(
            case["post"],
            json=_calendar_evidence(case, assertion_results=wrong),
            headers=case["headers"],
        )
        assert reply.status_code == 422, reply.text
        assert "evidence_assertions_invalid" in reply.text
