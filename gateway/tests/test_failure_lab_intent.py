"""The lab's signed intent pilot driver, checked against the gateway's verifier."""

from __future__ import annotations

from copy import deepcopy

import pytest

from app.core.config import get_settings
from app.main import app
from app.services.intents import IntentError, logical_intent_hash, verify_intent
from failure_lab.configurations import Configuration, LabEnvironment, configured_target
from failure_lab.gateway import GATEWAY_TOOL_ID
from failure_lab.intent import IntentPilot, intent_hash
from failure_lab.scenarios.base import EventLog, Verdict
from failure_lab.scenarios.t17_agent_restart_new_permit import AgentRestartNewIdentity
from failure_lab.scenarios.t20_agent_restart_intent_pilot import (
    AgentRestartIntentPilot,
)
from tests.test_failure_lab_scenarios import strict_trust_mode as strict_trust_mode
from tests.test_trust_helpers import BOOTSTRAP_HEADERS


pytestmark = pytest.mark.usefixtures("strict_trust_mode")

_ARGUMENTS = {
    "operation_id": "refund:pay_t20",
    "customer_id": "cus_lab",
    "payment_id": "pay_t20",
    "amount": 5000,
    "currency": "USD",
}


@pytest.fixture
def native_gateway(tmp_path, clean_database):
    env = LabEnvironment(
        run_dir=tmp_path, app=app, admin_api_key=BOOTSTRAP_HEADERS["X-API-Key"]
    )
    # The task that enters the downstream lifespan must also exit it.
    # An async yield fixture can run teardown in a different pytest task.
    return configured_target(env, Configuration.GATEWAY_NATIVE)


@pytest.fixture
async def grant_context(native_gateway):
    async with native_gateway as target:
        return _grant_context(target)


def _grant_context(target):
    gateway, tenant, permit = target.require_gateway()
    pilot = IntentPilot.create(
        tool=GATEWAY_TOOL_ID,
        registration=gateway.registration,
        principal=tenant.sponsor_wallet_id,
        provider_target=f"failure-lab-refund:{target.configuration.value}",
    )
    return pilot, {
        "wallet_id": tenant.wallet_id,
        "key_id": tenant.key_id,
        "permit_id": permit["permit_id"],
        "arguments": dict(_ARGUMENTS),
    }


def _sign(context):
    pilot, fields = context
    return pilot.sign(**fields, business_operation_id=_ARGUMENTS["operation_id"])


def _verify(context, signed, **changes):
    _, fields = context
    return verify_intent(
        header=signed.header,
        tool_name=GATEWAY_TOOL_ID,
        **{**fields, **changes},
    )


def test_the_documented_intent_hash_matches_the_gateways():
    """The lab computes the hash from the docs, not by calling the gateway."""
    assert intent_hash("p", "t", "refund:pay_t20") == logical_intent_hash(
        "p", "t", "refund:pay_t20"
    )


@pytest.mark.anyio
async def test_a_lab_grant_passes_the_gateways_own_verifier(grant_context):
    pilot, _ = grant_context
    signed = _sign(grant_context)
    with pilot.installed():
        verified = _verify(grant_context, signed)
    assert verified is not None
    assert verified.business_operation_id == "refund:pay_t20"
    assert verified.intent_hash == signed.intent_hash
    assert verified.authorization_hash == signed.authorization_hash
    assert verified.policy_fingerprint == pilot.fingerprint()


@pytest.mark.anyio
@pytest.mark.parametrize("changed", ["arguments", "permit_id", "wallet_id"])
async def test_a_grant_binds_the_exact_call(native_gateway, changed):
    async with native_gateway as target:
        gateway, tenant, _ = target.require_gateway()
        context = _grant_context(target)
        if changed == "arguments":
            value = {**_ARGUMENTS, "amount": 4000}
        elif changed == "permit_id":
            value = (await gateway.issue_permit(tenant))["permit_id"]
        else:
            value = tenant.sponsor_wallet_id
    pilot, _ = context
    signed = _sign(context)
    with pilot.installed():
        with pytest.raises(IntentError) as refused:
            _verify(context, signed, **{changed: value})
    assert str(refused.value) == "intent_binding_mismatch"


@pytest.mark.anyio
async def test_the_policy_is_scoped_to_the_block_and_never_overwrites_one(
    grant_context,
):
    settings = get_settings()
    before = settings.MCP_INTENT_POLICIES
    pilot, _ = grant_context
    with pilot.installed():
        assert settings.MCP_INTENT_POLICIES[GATEWAY_TOOL_ID] == pilot.policy
        with pytest.raises(RuntimeError, match="already set"):
            with pilot.installed():
                pass
    assert settings.MCP_INTENT_POLICIES is before
    assert GATEWAY_TOOL_ID not in settings.MCP_INTENT_POLICIES

    # Without the policy the gateway refuses a header outright.
    with pytest.raises(IntentError) as refused:
        _verify(grant_context, _sign(grant_context))
    assert str(refused.value) == "intent_policy_invalid"


@pytest.mark.anyio
async def test_secrets_stay_out_of_reprs_and_evidence(grant_context):
    pilot, _ = grant_context
    signed = _sign(grant_context)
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


@pytest.mark.anyio
async def test_pilot_grades_only_the_measured_refusal(native_gateway):
    """Run one restart, then inject one fault at a time into copies of its evidence."""
    scenario = AgentRestartIntentPilot()
    log = EventLog()
    async with native_gateway as target:
        gateway, _, _ = target.require_gateway()
        with scenario.installed_pilot(target, log) as pilot:
            # Stop just before T20 grades the measured T17 restart.
            baseline = await AgentRestartNewIdentity.run_configuration(
                scenario, target, log
            )
            first_grant, restart_grant = scenario._grants
            digest = first_grant["intent_hash"]
            binding = await gateway.intent_binding(digest)
    assert baseline.verdict is Verdict.PASS
    assert binding and binding["consumed"]
    receipts = {r["receipt_id"]: r for r in baseline.receipts}
    first = receipts[baseline.extra["first_attempt_receipt_id"]]
    retry_id = baseline.extra["restart_attempt_receipt_id"]

    def judge(*, extra=None, binding_changes=None, denial=None, verdict=Verdict.PASS):
        row = deepcopy(baseline)
        row.verdict = verdict
        row.extra.update(extra or {})
        if denial:
            retry = next(r for r in row.receipts if r["receipt_id"] == retry_id)
            retry.update(denial)
        observed = None if binding_changes is None else {**binding, **binding_changes}
        return scenario._judge_pilot(
            target.configuration, EventLog(), row, pilot, observed, digest
        )

    passed = judge(binding_changes={})
    assert passed.verdict is Verdict.PASS
    assert passed.extra["intent_pilot_exercised"]
    assert passed.extra["refused_by_intent_pilot"]

    for extra, changes, reason in [
        ({"refused_by": "the duplicate guard"}, {}, "pre-dispatch refusal"),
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
        ({"restart_permit_id": first["permit_id"]}, {}, "two fresh grants"),
        ({"first_attempt_receipt_id": None}, {}, "first dispatch receipt"),
        ({"restart_attempt_receipt_id": None}, {}, "pre-dispatch refusal"),
        ({}, None, "no intent binding"),
        ({}, {"consumed": False}, "never consumed"),
        (
            {},
            {"attempt_permit_id": restart_grant["permit_id"]},
            "first permit's attempt",
        ),
        ({}, {"policy_fingerprint": None}, "another policy"),
        ({}, {"grant_sha256": restart_grant["grant_sha256"]}, "first grant"),
        ({}, {"attempt_id": None}, "first dispatch receipt"),
        ({}, {"intent_hash": None}, "first grant"),
    ]:
        judged = judge(extra=extra, binding_changes=changes)
        assert judged.verdict is Verdict.ERROR, reason
        assert not judged.extra["intent_pilot_exercised"]
        assert not judged.extra["premise_established"]
        assert judged.extra["business_property_held"] is None
        assert any(
            reason in failure for failure in judged.extra["intent_pilot_failures"]
        )
        assert "verdict is ERROR" in judged.observation

    for denial in [
        {"permit_id": first["permit_id"]},
        {"reason_code": "permit_expired"},
        {"outcome": "success"},
        {"dispatch_attempt_id": first["dispatch_attempt_id"]},
        {"ledger_entry_id": first["ledger_entry_id"]},
    ]:
        judged = judge(binding_changes={}, denial=denial)
        assert judged.verdict is Verdict.ERROR
        assert not judged.extra["refused_by_intent_pilot"]

    dispatched = judge(
        extra={"deduplicated_by": "nothing", "refused_by": None},
        binding_changes={},
        verdict=Verdict.FAIL,
    )
    assert dispatched.verdict is Verdict.FAIL


@pytest.mark.anyio
async def test_the_grant_hash_survives_evidence_redaction(grant_context):
    """Published under a name the redactor leaves alone; it hashes a public grant."""
    from failure_lab.evidence import redact

    signed = _sign(grant_context)
    published = redact({"grant": signed.evidence()})
    assert published["grant"]["grant_sha256"] == signed.authorization_hash


def test_a_pilot_duplicate_is_reported_inside_the_pilots_guarantee():
    """A T20 FAIL is a pilot regression, never an out-of-scope gap."""
    scenario = AgentRestartIntentPilot()
    assert scenario.in_scope_duplicate_note is not None
    assert "pilot regression" in scenario.in_scope_duplicate_note
    assert scenario.dispatched_replan_risk is not None
    assert "signed intent pilot" in scenario.dispatched_replan_risk
