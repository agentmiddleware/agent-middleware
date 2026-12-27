"""Offline evidence contracts. All provider reads go through MockTransport."""

from __future__ import annotations

import copy
from datetime import timedelta
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from app.core.config import get_settings
from app.core.time import utc_now
from app.services.outcome_adapters import (
    CALENDAR_ASSERTIONS,
    CALENDAR_ASSERTIONS_ORIGINAL,
    CALENDAR_CONTRACT,
    CALENDAR_SOURCE,
    STRIPE_CONTRACT,
    STRIPE_SOURCE,
    CalendarAdapter,
    StripeTestRefundAdapter,
    calendar_arguments,
    get_read_back_contract,
    intended_effect,
    read_back,
    register_read_back,
    register_stripe_test_observers,
    unregister_read_back,
    verify_assertions,
)
from app.services.outcomes import reconcile_outcomes
from app.services.service_registry import get_service_registry
from app.services.signing_keys import sha256_hex
from tests.test_mcp_upstream_governed import (
    FakeUpstreamExecutor,
    _call_body,
    _load_persisted_invocation,
    _register_upstream,
    client as client,
)
from tests.test_trust_helpers import BOOTSTRAP_HEADERS, provision_agent_wallet

OP = "op-example-0001"
INVOCATION = "inv-example-0001"
TEST_KEY = SecretStr("sk_test_" + "offlineTransport")
WALLET = "readback-wallet"
TOOL = "readback-tool"
# Nalvis draft shared calendar test vector. These are caller inputs.
EVENT = {
    "calendar_id": "amw-test-calendar",
    "start": {"dateTime": "2027-01-15T16:00:00Z"},
    "end": {"dateTime": "2027-01-15T17:00:00Z"},
    "summary": "AMW-Nalvis contract test event",
}
PAYMENT = {"payment_intent": "pi_offline_test", "amount": 100, "currency": "usd"}


@pytest.fixture(autouse=True)
def reset_observer():
    yield
    unregister_read_back(wallet_id=WALLET, tool=TOOL)


def query(contract, args):
    return dict(
        wallet_id=WALLET,
        tool=TOOL,
        invocation_id=INVOCATION,
        business_operation_id=OP,
        effect_contract_ref=contract,
        intended_effect=intended_effect(contract, args, OP),
    )


def consistent(observation, request):
    return verify_assertions(
        request["effect_contract_ref"],
        observation.verdict,
        observation.assertion_results,
        sha256_hex(request["intended_effect"]),
        observation.observed_effect_digest,
    )


def test_calendar_marker_preserves_others_and_cannot_be_spoofed():
    args = {
        **EVENT,
        "extendedProperties": {
            "private": {"other": "unchanged"},
            "shared": {"label": "public"},
        },
    }
    original = copy.deepcopy(args)
    enriched = calendar_arguments(args, OP)
    assert args == original
    assert enriched["extendedProperties"] == {
        "shared": {"label": "public"},
        "private": {"other": "unchanged", "business_operation_id": OP},
    }
    assert (
        sha256_hex(intended_effect(CALENDAR_CONTRACT, enriched, OP))
        == "f9096a40b360873558eeec0052a3643f6cffde8a875201f50a6f68f280b23c1a"
    )
    with pytest.raises(ValueError, match="invalid_intended_effect"):
        calendar_arguments(enriched, "different")
    for value in (None, INVOCATION):
        spoof = {
            **EVENT,
            "extendedProperties": {"private": {"amw_invocation_id": value}},
        }
        with pytest.raises(ValueError, match="invalid_intended_effect"):
            calendar_arguments(spoof, OP)
        with pytest.raises(ValueError, match="invalid_intended_effect"):
            intended_effect(CALENDAR_CONTRACT, spoof, OP)
    with pytest.raises(ValueError, match="calendar_contract_pending"):
        CalendarAdapter(SecretStr("test"), EVENT["calendar_id"], None)


@pytest.mark.parametrize(
    "args",
    [
        {**EVENT, "start": {"dateTime": "2027-01-15T17:00:00"}},
        {**EVENT, "end": EVENT["start"]},
        {**EVENT, "extendedProperties": {"private": []}},
        {**EVENT, "start": {"dateTime": "2027-01-15T24:00:00Z"}},
    ],
)
def test_rejects_incomplete_calendar_effects(args):
    with pytest.raises(ValueError, match="invalid_intended_effect"):
        intended_effect(CALENDAR_CONTRACT, args, OP)


@pytest.mark.parametrize(
    ("case", "verdict"),
    [
        ("matching", "PASS"),
        ("wrong_end", "FAIL"),
        ("changed_summary", "FAIL"),
        ("missing_summary", "FAIL"),
        ("extra_summary", "FAIL"),
        ("both_summaries_omitted", "PASS"),
        ("duplicate", "FAIL"),
        ("later_invocation", "FAIL"),
        ("missing_invocation", "NO_EVIDENCE"),
        ("wrong_invocation", "NO_EVIDENCE"),
        ("unrelated_duplicates", "NO_EVIDENCE"),
        ("lookalike", "NO_EVIDENCE"),
        ("lost_marker", None),
        ("cancelled_duplicate", "PASS"),
    ],
)
async def test_calendar_exact_private_correlation_and_requery(case, verdict):
    seen = []
    first = calendar_arguments({**EVENT, "id": "first", "status": "confirmed"}, OP)
    first["extendedProperties"]["private"]["amw_invocation_id"] = INVOCATION
    if case == "wrong_end":
        first["end"] = {"dateTime": "2027-01-15T17:30:00Z"}
    second = {**first, "id": "second"}
    if case == "cancelled_duplicate":
        second["status"] = "cancelled"
    if case == "lookalike":
        first.pop("extendedProperties")

    def calendar(request):
        assert request.method == "GET" and request.url.host == "www.googleapis.com"
        assert request.url.path.startswith(
            "/calendar/v3/calendars/amw-test-calendar/events"
        )
        seen.append(request.url.path)
        if request.url.path.endswith("/events"):
            assert (
                request.url.params["privateExtendedProperty"]
                == f"business_operation_id={OP}"
            )
            if "pageToken" in request.url.params:
                return httpx.Response(200, json={"items": [second]})
            page = {"items": [first]}
            if case in (
                "duplicate",
                "cancelled_duplicate",
                "later_invocation",
                "unrelated_duplicates",
            ):
                page["nextPageToken"] = "more"
            return httpx.Response(200, json=page)
        event = copy.deepcopy(first if request.url.path.endswith("/first") else second)
        if case == "missing_invocation":
            event["extendedProperties"]["private"].pop("amw_invocation_id")
        elif case in ("wrong_invocation", "unrelated_duplicates") or (
            case == "later_invocation" and event["id"] == "first"
        ):
            event["extendedProperties"]["private"]["amw_invocation_id"] = "different"
        elif case == "lost_marker":
            event.pop("extendedProperties")
        elif case == "changed_summary":
            event["summary"] = "A different event title"
        elif case in ("missing_summary", "both_summaries_omitted"):
            event.pop("summary")
        return httpx.Response(200, json=event)

    adapter = CalendarAdapter(
        SecretStr("draft-access-token"),
        EVENT["calendar_id"],
        httpx.MockTransport(calendar),
    )
    register_read_back(
        wallet_id=WALLET,
        tool=TOOL,
        effect_contract_ref=CALENDAR_CONTRACT,
        adapter=adapter,
    )
    arguments = dict(EVENT)
    if case in ("extra_summary", "both_summaries_omitted"):
        arguments.pop("summary")
    q = query(CALENDAR_CONTRACT, arguments)
    assert await read_back(**{**q, "wallet_id": "another"}) is None
    assert await read_back(**{**q, "tool": "another"}) is None
    assert (
        await read_back(
            **{
                **q,
                "intended_effect": {**q["intended_effect"], "calendar_id": "another"},
            }
        )
        is None
    )
    assert not seen
    observation = await read_back(**q)
    if verdict is None:
        assert observation is None
        return
    assert observation.verdict == verdict
    assert observation.observation_source == CALENDAR_SOURCE
    assert consistent(observation, q)
    assert (
        tuple(a["assertion_id"] for a in observation.assertion_results)
        == CALENDAR_ASSERTIONS
    )
    if verdict == "NO_EVIDENCE":
        assert observation.evidence_ref is observation.observed_effect_digest is None
        if case == "lookalike":
            assert len(seen) == 1
        else:
            assert seen[-1].endswith(
                "/second" if case == "unrelated_duplicates" else "/first"
            )
    else:
        assert observation.evidence_ref == (
            "second" if case == "later_invocation" else "first"
        )
    if case == "wrong_end":
        assert (
            observation.observed_effect_digest
            == "3da7422cda718006edbd0852fde0810d134b0d15ee71a420c2ebe6e4f38b903c"
        )
    if case in ("duplicate", "later_invocation"):
        assert observation.assertion_results[-1]["result"] == "contradicted"
    if case in ("changed_summary", "missing_summary", "extra_summary"):
        assert [
            a["assertion_id"]
            for a in observation.assertion_results
            if a["result"] == "contradicted"
        ] == ["summary-equals-intended"]


def test_strict_assertions_require_positive_correlated_observation():
    digest = sha256_hex(EVENT)
    other = sha256_hex({**EVENT, "end": EVENT["start"]})
    results = [
        {"assertion_id": name, "result": "satisfied"} for name in CALENDAR_ASSERTIONS
    ]
    assert verify_assertions(CALENDAR_CONTRACT, "PASS", results, digest, digest)
    assert not verify_assertions(CALENDAR_CONTRACT, "FAIL", results, digest, None)
    assert not verify_assertions(CALENDAR_CONTRACT, "PASS", results, digest, other)
    assert not verify_assertions(
        CALENDAR_CONTRACT, "PASS", results[:-1] + results[:1], digest, digest
    )
    summary = results[CALENDAR_ASSERTIONS.index("summary-equals-intended")]
    summary["result"] = "contradicted"
    assert not verify_assertions(CALENDAR_CONTRACT, "FAIL", results, digest, digest)
    summary["result"] = "satisfied"
    results[-1]["result"] = "contradicted"
    assert verify_assertions(CALENDAR_CONTRACT, "FAIL", results, digest, digest)
    results[-1]["result"] = "satisfied"
    results[2]["result"] = "contradicted"
    assert verify_assertions(CALENDAR_CONTRACT, "FAIL", results, digest, other)
    results[3]["result"] = "unestablished"
    assert not verify_assertions(CALENDAR_CONTRACT, "FAIL", results, digest, other)


def test_calendar_assertions_accept_original_six_set():
    digest = sha256_hex(EVENT)
    other = sha256_hex({**EVENT, "end": EVENT["start"]})
    six = [
        {"assertion_id": name, "result": "satisfied"}
        for name in CALENDAR_ASSERTIONS_ORIGINAL
    ]
    assert len(six) == 6
    assert "summary-equals-intended" not in CALENDAR_ASSERTIONS_ORIGINAL
    # The original six-assertion set verifies on a matching observation and
    # still requires the observed digest to equal the intended one.
    assert verify_assertions(CALENDAR_CONTRACT, "PASS", six, digest, digest)
    assert not verify_assertions(CALENDAR_CONTRACT, "PASS", six, digest, other)
    # NO_EVIDENCE under the original set: nothing observed, nothing established.
    unestablished = [{**entry, "result": "unestablished"} for entry in six]
    assert verify_assertions(
        CALENDAR_CONTRACT, "NO_EVIDENCE", unestablished, digest, None
    )
    # A FAIL under the original set still needs the existence and marker
    # assertions satisfied plus a contradicted one.
    failed = [dict(entry) for entry in six]
    failed[-1]["result"] = "contradicted"
    assert verify_assertions(CALENDAR_CONTRACT, "FAIL", failed, digest, digest)
    failed[0]["result"] = "unestablished"
    assert not verify_assertions(CALENDAR_CONTRACT, "FAIL", failed, digest, digest)
    # A five-assertion subset is incomplete under either accepted set.
    assert not verify_assertions(CALENDAR_CONTRACT, "PASS", six[:-1], digest, digest)
    # Six entries with the wrong membership fail: summary-equals-intended
    # cannot stand in for a missing original assertion.
    wrong = [
        {"assertion_id": name, "result": "satisfied"}
        for name in CALENDAR_ASSERTIONS
        if name != "intended-calendar"
    ]
    assert len(wrong) == 6
    assert not verify_assertions(CALENDAR_CONTRACT, "PASS", wrong, digest, digest)


@pytest.mark.parametrize(
    ("case", "verdict"),
    [
        ("ok", "PASS"),
        ("partial", "FAIL"),
        ("double", "FAIL"),
        ("lookalike", "NO_EVIDENCE"),
        ("wrong_invocation", "NO_EVIDENCE"),
        ("pending", None),
        ("foreign_payment", None),
        ("live", None),
        ("duplicate_key", None),
        ("truncated", None),
        ("redirect", None),
        ("timeout", None),
        ("too_large", None),
        ("duplicate_page", None),
    ],
)
async def test_stripe_test_only_gets_correlated_completed_refund(case, verdict):
    q = query(STRIPE_CONTRACT, PAYMENT)
    requests = []

    def stripe(request):
        assert request.method == "GET" and request.url.host == "api.stripe.com"
        assert (
            request.headers["authorization"] == "Bearer " + TEST_KEY.get_secret_value()
        )
        requests.append(request)
        if request.url.path.startswith("/v1/payment_intents/"):
            assert (
                request.url.path == "/v1/payment_intents/" + PAYMENT["payment_intent"]
            )
            return httpx.Response(
                200, json={"id": PAYMENT["payment_intent"], "livemode": case == "live"}
            )
        assert request.url.path == "/v1/refunds"
        assert request.url.params["payment_intent"] == PAYMENT["payment_intent"]
        if case == "redirect":
            return httpx.Response(302, headers={"Location": "https://example.com"})
        if case == "timeout":
            raise httpx.ReadTimeout("network interrupted")
        if case == "too_large":
            return httpx.Response(200, content=b" " * (513 * 1024))
        if case == "duplicate_key":
            return httpx.Response(
                200, content=b'{"data":[],"has_more":true,"has_more":false}'
            )
        if case == "truncated":
            return httpx.Response(200, json={"data": [], "has_more": True})
        refund = {
            **PAYMENT,
            "id": "re_one",
            "status": "succeeded",
            "metadata": {"business_operation_id": OP, "amw_invocation_id": INVOCATION},
        }
        if case == "partial":
            refund["amount"] = 70
        if case == "pending":
            refund["status"] = "pending"
        if case == "foreign_payment":
            refund["payment_intent"] = "pi_other"
        if case == "lookalike":
            refund["metadata"] = {}
        if case == "wrong_invocation":
            refund["metadata"]["amw_invocation_id"] = "other"
        if "starting_after" not in request.url.params:
            return httpx.Response(200, json={"data": [refund], "has_more": True})
        assert request.url.params["starting_after"] == "re_one"
        if case != "duplicate_page":
            refund["id"] = "re_two"
        refund["metadata"] = (
            {"business_operation_id": OP, "amw_invocation_id": "another"}
            if case == "double"
            else {}
        )
        return httpx.Response(200, json={"data": [refund], "has_more": False})

    adapter = StripeTestRefundAdapter(TEST_KEY, httpx.MockTransport(stripe))
    assert TEST_KEY.get_secret_value() not in repr(adapter)
    register_read_back(
        wallet_id=WALLET,
        tool=TOOL,
        effect_contract_ref=STRIPE_CONTRACT,
        adapter=adapter,
    )
    assert await read_back(**{**q, "effect_contract_ref": CALENDAR_CONTRACT}) is None
    assert not requests
    observation = await read_back(**q)
    if case == "live":
        assert [request.url.path for request in requests] == [
            "/v1/payment_intents/" + PAYMENT["payment_intent"]
        ]
    if verdict is None:
        assert observation is None
        return
    assert observation.verdict == verdict
    assert observation.observation_source == STRIPE_SOURCE
    assert consistent(observation, q)
    assert len(requests) == 3
    assert observation.evidence_ref == (None if verdict == "NO_EVIDENCE" else "re_one")


@pytest.mark.parametrize("prefix", ["sk_test_", "rk_test_", "rkcs_test_"])
def test_stripe_supported_test_keys(prefix):
    StripeTestRefundAdapter(SecretStr(prefix + "x" * 24))


@pytest.mark.parametrize(
    "value", ["rk_live_x", "rkcs_live_x", "rkcs_test_", "rkcs_test_x x", "pk_test_x"]
)
def test_stripe_refuses_other_key_formats(value):
    with pytest.raises(ValueError, match="stripe_test_key_required"):
        StripeTestRefundAdapter(SecretStr(value))


def test_stripe_registration_and_live_key_refusal():
    with pytest.raises(ValueError, match="stripe_test_key_required"):
        StripeTestRefundAdapter(SecretStr("sk_live_" + "x" * 24))
    assert get_read_back_contract(WALLET, TOOL) is None
    assert register_stripe_test_observers(
        wallet_id=WALLET,
        key=TEST_KEY,
        tools={TOOL: STRIPE_CONTRACT, "other": CALENDAR_CONTRACT},
    ) == [TOOL]
    assert get_read_back_contract(WALLET, TOOL) == STRIPE_CONTRACT
    assert get_read_back_contract(WALLET, "other") is None
    with pytest.raises(ValueError, match="invalid_stripe_observer_binding"):
        register_stripe_test_observers(
            wallet_id=WALLET, key=TEST_KEY, tools={TOOL: STRIPE_CONTRACT}
        )


@pytest.mark.parametrize(
    ("case", "outcome"),
    [
        ("pass", "confirmed_success"),
        ("reused_operation", "confirmed_success"),
        ("wrong_effect", "confirmed_effect_mismatch"),
        ("changed_summary", "confirmed_effect_mismatch"),
        ("lookalike", "delivery_uncertain"),
    ],
)
async def test_calendar_draft_lost_response(
    case, outcome, client, clean_database, monkeypatch
):
    """Check the full pilot path including the marker on the actual tool call."""
    tenant = await provision_agent_wallet(client)
    wallet = tenant["agent_wallet_id"]
    tool = "calendar-" + uuid4().hex
    settings = get_settings()
    monkeypatch.setattr(settings, "OUTCOMES_ENABLED", True)
    monkeypatch.setattr(settings, "OUTCOME_TOOLS", {tool: CALENDAR_CONTRACT})

    class CalendarExecutor(FakeUpstreamExecutor):
        async def call_tool(self, arguments, *, business_operation_id, **kwargs):
            assert business_operation_id == OP
            assert (
                arguments["extendedProperties"]["private"]["business_operation_id"]
                == OP
            )
            assert "amw_invocation_id" not in arguments["extendedProperties"]["private"]
            return await super().call_tool(arguments, **kwargs)

    executor = CalendarExecutor("delivery_uncertain")
    ref = uuid4().hex

    def provider(request):
        assert request.method == "GET"
        # The partner persisted only the first invocation's event. It copies
        # the ID from MCP metadata, never from the caller's arguments.
        call = executor.calls[0]
        event = {**copy.deepcopy(call["arguments"]), "id": ref, "status": "confirmed"}
        event["extendedProperties"]["private"]["amw_invocation_id"] = call[
            "invocation_id"
        ]
        if case == "lookalike":
            event.pop("extendedProperties")
        elif case == "wrong_effect":
            event["end"] = {"dateTime": "2027-01-15T17:30:00Z"}
        if request.url.path.endswith("/events"):
            assert (
                request.url.params["privateExtendedProperty"]
                == f"business_operation_id={OP}"
            )
            return httpx.Response(200, json={"items": [event]})
        assert request.url.path.endswith("/events/" + ref)
        if case == "changed_summary":
            event["summary"] = "A different event title"
        return httpx.Response(200, json=event)

    _register_upstream(tool, executor)
    register_read_back(
        wallet_id=wallet,
        tool=tool,
        effect_contract_ref=CALENDAR_CONTRACT,
        adapter=CalendarAdapter(
            SecretStr(uuid4().hex), EVENT["calendar_id"], httpx.MockTransport(provider)
        ),
    )
    headers = tenant["agent_headers"]

    async def dispatch():
        permit = await client.post(
            "/v1/permits",
            headers={**BOOTSTRAP_HEADERS, "Idempotency-Key": uuid4().hex},
            json={
                "issuer_wallet_id": wallet,
                "subject_wallet_id": wallet,
                "subject_key_id": tenant["key_id"],
                "scopes": [f"tool:{tool}:invoke", "billing:charge"],
                "allowed_tools": [tool],
                "max_credits": 5,
                "expires_at": (utc_now() + timedelta(minutes=30)).isoformat(),
                "business_operation_id": OP,
                "outcome_contract": CALENDAR_CONTRACT,
            },
        )
        assert permit.status_code == 201, permit.text
        request = dict(
            wallet_id=wallet,
            permit_id=permit.json()["permit_id"],
            idempotency_key=uuid4().hex,
        )
        body = _call_body(tool_name=tool, **request)
        body["params"]["arguments"] = EVENT
        response = await client.post("/mcp/messages", headers=headers, json=body)
        receipt = response.json()["error"]["data"]["receipt"]
        assert receipt["outcome"] == "delivery_uncertain"
        return request, body, receipt

    try:
        request, body, receipt = await dispatch()
        assert await reconcile_outcomes() == 1
        proof = await client.get(
            f"/v1/receipts/{receipt['receipt_id']}/outcome", headers=headers
        )
        assert proof.status_code == 200, proof.text
        signed = proof.json()
        assert signed["outcome"] == outcome
        assert signed["observation_trust"] == "provider_readback"
        assert signed["evidence_ref"] == (None if case == "lookalike" else ref)
        assert len(signed["assertion_results"]) == len(CALENDAR_ASSERTIONS)
        replay = await client.post("/mcp/messages", headers=headers, json=body)
        assert replay.json()["error"]["data"]["receipt"] == receipt
        assert executor.dispatch_count == 1
        persisted = await _load_persisted_invocation(**request)
        assert persisted.receipt.ledger_entry_id == persisted.debit.entry_id
        assert persisted.refunds == []

        if case == "reused_operation":
            second_request, _, second = await dispatch()
            assert second_request["permit_id"] != request["permit_id"]
            assert second["receipt_id"] != receipt["receipt_id"]
            assert executor.dispatch_count == 2
            assert (
                executor.calls[0]["invocation_id"] != executor.calls[1]["invocation_id"]
            )
            assert await reconcile_outcomes() == 1
            proof = await client.get(
                f"/v1/receipts/{second['receipt_id']}/outcome", headers=headers
            )
            assert proof.status_code == 200, proof.text
            second_signed = proof.json()
            assert second_signed["invocation_id"] == executor.calls[1]["invocation_id"]
            assert second_signed["outcome"] == "delivery_uncertain"
            assert second_signed["verdict"] == "NO_EVIDENCE"
            assert second_signed["evidence_ref"] is None
    finally:
        unregister_read_back(wallet_id=wallet, tool=tool)
        get_service_registry().unregister_local(tool)
