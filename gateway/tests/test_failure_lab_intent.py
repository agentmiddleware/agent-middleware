"""The lab's signed intent pilot driver, checked against the gateway's verifier."""

from __future__ import annotations

import pytest

from app.core.config import get_settings
from app.services.intents import IntentError, logical_intent_hash, verify_intent
from failure_lab.configurations import CONFIGURATION_LABELS, Configuration
from failure_lab.gateway import GATEWAY_TOOL_ID
from failure_lab.intent import IntentPilot, intent_hash
from failure_lab.scenarios.base import ConfigurationResult, Counters, EventLog, Verdict
from failure_lab.scenarios.t20_agent_restart_intent_pilot import (
    PILOT,
    AgentRestartIntentPilot,
)

_REGISTRATION = {
    "upstream_origin": "http://localhost:9000",
    "upstream_tool_name": "refund.create",
}
_ARGUMENTS = {
    "operation_id": "refund:pay_t20",
    "customer_id": "cus_lab",
    "payment_id": "pay_t20",
    "amount": 5000,
    "currency": "USD",
}


def _pilot() -> IntentPilot:
    return IntentPilot.create(
        tool=GATEWAY_TOOL_ID,
        registration=_REGISTRATION,
        principal="sponsor-wallet",
        provider_target="failure-lab-refund:test",
    )


def _sign(pilot: IntentPilot, **changes):
    fields = {
        "wallet_id": "wallet-1",
        "key_id": "key-1",
        "permit_id": "permit-1",
        "business_operation_id": "refund:pay_t20",
        "arguments": _ARGUMENTS,
        **changes,
    }
    return pilot.sign(**fields)


def _verify(signed, **changes):
    fields = {
        "header": signed.header,
        "tool_name": GATEWAY_TOOL_ID,
        "wallet_id": "wallet-1",
        "permit_id": "permit-1",
        "key_id": "key-1",
        "arguments": dict(_ARGUMENTS),
        **changes,
    }
    return verify_intent(**fields)


def test_the_documented_intent_hash_matches_the_gateways():
    """The lab computes the hash from the docs, not by calling the gateway."""
    assert intent_hash("p", "t", "refund:pay_t20") == logical_intent_hash(
        "p", "t", "refund:pay_t20"
    )


def test_a_lab_grant_passes_the_gateways_own_verifier():
    pilot = _pilot()
    signed = _sign(pilot)
    with pilot.installed():
        verified = _verify(signed)
    assert verified is not None
    assert verified.business_operation_id == "refund:pay_t20"
    assert verified.intent_hash == signed.intent_hash
    assert verified.authorization_hash == signed.authorization_hash
    assert verified.policy_fingerprint == pilot.fingerprint()


@pytest.mark.parametrize(
    "changes",
    [
        {"arguments": {**_ARGUMENTS, "amount": 4000}},
        {"permit_id": "permit-2"},
        {"wallet_id": "wallet-2"},
    ],
)
def test_a_grant_binds_the_exact_call(changes):
    pilot = _pilot()
    signed = _sign(pilot)
    with pilot.installed():
        with pytest.raises(IntentError) as refused:
            _verify(signed, **changes)
    assert str(refused.value) == "intent_binding_mismatch"


def test_the_policy_is_scoped_to_the_block_and_never_overwrites_one():
    settings = get_settings()
    before = settings.MCP_INTENT_POLICIES
    pilot = _pilot()
    with pilot.installed():
        assert settings.MCP_INTENT_POLICIES[GATEWAY_TOOL_ID] == pilot.policy
        with pytest.raises(RuntimeError, match="already set"):
            with _pilot().installed():
                pass
    assert settings.MCP_INTENT_POLICIES is before
    assert GATEWAY_TOOL_ID not in settings.MCP_INTENT_POLICIES

    # Without the policy the gateway refuses a header outright.
    with pytest.raises(IntentError) as refused:
        _verify(_sign(pilot))
    assert str(refused.value) == "intent_policy_invalid"


def test_secrets_stay_out_of_reprs_and_evidence():
    pilot = _pilot()
    signed = _sign(pilot)
    secrets = [*pilot.secret_values(), *signed.secret_values()]
    assert len(secrets) == 9 and all(secrets)
    published = repr(pilot) + repr(signed) + repr(signed.evidence())
    for value in secrets:
        assert value not in published
    assert set(signed.evidence()) == {
        "permit_id",
        "business_operation_id",
        "intent_hash",
        "grant_sha256",
        "nbf",
        "exp",
    }


# -- T20's own premise: the pilot is what was exercised -------------------------


def _result(**extra) -> ConfigurationResult:
    base = {
        "first_permit_id": "permit-1",
        "restart_permit_id": "permit-2",
        "first_attempt_receipt_id": "receipt-1",
        "restart_attempt_receipt_id": "receipt-2",
        "deduplicated_by": "gateway",
        "refused_by": PILOT,
        "restart_attempt_reason": "intent_already_used",
    }
    return ConfigurationResult(
        configuration=Configuration.GATEWAY_NATIVE.value,
        label=CONFIGURATION_LABELS[Configuration.GATEWAY_NATIVE],
        verdict=extra.pop("verdict", Verdict.PASS),
        expectation=Verdict.PASS.value,
        observation="measured.",
        counters=Counters(),
        receipts=[
            {
                "receipt_id": "receipt-1",
                "permit_id": "permit-1",
                "dispatch_attempt_id": "a",
                "outcome": "delivery_uncertain",
            },
            {
                "receipt_id": "receipt-2",
                "permit_id": "permit-2",
                "dispatch_attempt_id": None,
                "ledger_entry_id": None,
                "outcome": "denied",
                "reason_code": "intent_already_used",
            },
        ],
        extra={**base, **extra},
    )


def _binding(pilot: IntentPilot, **changes):
    return {
        "intent_hash": "h",
        "attempt_id": "a",
        "grant_sha256": "x",
        "policy_fingerprint": pilot.fingerprint(),
        "consumed": True,
        "attempt_permit_id": "permit-1",
        "attempt_state": "delivery_uncertain",
        **changes,
    }


def _judged(result, pilot, binding):
    scenario = AgentRestartIntentPilot()
    scenario._grants = [
        {"permit_id": "permit-1", "intent_hash": "h", "grant_sha256": "x"},
        {"permit_id": "permit-2", "intent_hash": "h", "grant_sha256": "y"},
    ]
    return scenario._judge_pilot(
        Configuration.GATEWAY_NATIVE, EventLog(), result, pilot, binding, "h"
    )


def test_a_pilot_refusal_with_a_consumed_binding_keeps_its_pass():
    pilot = _pilot()
    judged = _judged(_result(), pilot, _binding(pilot))
    assert judged.verdict is Verdict.PASS
    assert judged.extra["intent_pilot_exercised"] is True
    assert judged.extra["refused_by_intent_pilot"] is True


@pytest.mark.parametrize(
    ("changes", "binding_changes", "reason"),
    [
        (
            {"refused_by": "the duplicate guard"},
            {},
            "pre-dispatch refusal",
        ),
        (
            {"refused_by": None, "restart_attempt_reason": "intent_required"},
            {},
            "pre-dispatch refusal",
        ),
        (
            {"deduplicated_by": "downstream", "refused_by": None},
            {},
            "pre-dispatch refusal",
        ),
        ({"restart_permit_id": "permit-1"}, {}, "two fresh grants"),
        ({"first_attempt_receipt_id": "missing"}, {}, "first dispatch receipt"),
        ({"restart_attempt_receipt_id": "missing"}, {}, "pre-dispatch refusal"),
        ({}, None, "no intent binding"),
        ({}, {"consumed": False}, "never consumed"),
        ({}, {"attempt_permit_id": "permit-2"}, "first permit's attempt"),
        ({}, {"policy_fingerprint": "0" * 64}, "another policy"),
        ({}, {"grant_sha256": "y"}, "first grant"),
        ({}, {"attempt_id": "other"}, "first dispatch receipt"),
        ({}, {"intent_hash": "other"}, "first grant"),
    ],
)
def test_a_pass_the_pilot_did_not_earn_is_an_error(changes, binding_changes, reason):
    pilot = _pilot()
    binding = None if binding_changes is None else _binding(pilot, **binding_changes)
    judged = _judged(_result(**changes), pilot, binding)
    assert judged.verdict is Verdict.ERROR
    assert judged.extra["intent_pilot_exercised"] is False
    assert judged.extra["premise_established"] is False
    assert judged.extra["business_property_held"] is None
    assert any(reason in failure for failure in judged.extra["intent_pilot_failures"])
    assert "verdict is ERROR" in judged.observation


@pytest.mark.parametrize(
    "change",
    [
        {"permit_id": "permit-1"},
        {"reason_code": "permit_expired"},
        {"outcome": "success"},
        {"dispatch_attempt_id": "b"},
        {"ledger_entry_id": "debit-2"},
    ],
)
def test_a_pilot_refusal_requires_a_matching_pre_dispatch_receipt(change):
    pilot = _pilot()
    result = _result()
    result.receipts[1].update(change)
    judged = _judged(result, pilot, _binding(pilot))
    assert judged.verdict is Verdict.ERROR
    assert judged.extra["refused_by_intent_pilot"] is False


def test_a_replan_the_pilot_let_through_stays_a_fail():
    """A dispatched replan with the pilot exercised is a real pilot FAIL."""
    pilot = _pilot()
    result = _result(verdict=Verdict.FAIL, deduplicated_by="nothing", refused_by=None)
    judged = _judged(result, pilot, _binding(pilot))
    assert judged.verdict is Verdict.FAIL


def test_the_grant_hash_survives_evidence_redaction():
    """Published under a name the redactor leaves alone; it hashes a public grant."""
    from failure_lab.evidence import redact

    signed = _sign(_pilot())
    published = redact({"grant": signed.evidence()})
    assert published["grant"]["grant_sha256"] == signed.authorization_hash


def test_a_pilot_duplicate_is_reported_inside_the_pilots_guarantee():
    """A T20 FAIL is a pilot regression, never an out-of-scope gap."""
    scenario = AgentRestartIntentPilot()
    assert scenario.in_scope_duplicate_note is not None
    assert "pilot regression" in scenario.in_scope_duplicate_note
    assert scenario.dispatched_replan_risk is not None
    assert "signed intent pilot" in scenario.dispatched_replan_risk
