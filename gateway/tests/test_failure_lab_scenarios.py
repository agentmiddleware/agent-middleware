"""Contract guards for the failure-lab scenario suite.

The expensive part of the suite runs as its own CI step, in the Python 3.12
gateway job of ``.github/workflows/ci.yml``
(``python -m failure_lab run --tier fast``). What belongs here is the set of
properties a contributor must not be able to break without noticing:

* every scenario declares a claim, a tier, and a documented expectation for
  every configuration it runs;
* the expectation map is the guarantee the product *documents*, so a scenario
  whose observed verdict drifts away from it fails loudly rather than quietly
  being re-baselined;
* no scenario can report PASS without having implemented anything.

One scenario is executed end to end in strict trust mode, so the suite cannot
rot into a set of well-formed classes that no longer run.
"""

from __future__ import annotations

import pytest

from failure_lab.configurations import ALL_CONFIGURATIONS, Configuration, LabEnvironment
from failure_lab.scenarios import (
    FAST_SCENARIO_IDS,
    SCENARIO_CLASSES,
    SLOW_SCENARIO_IDS,
    get_scenario,
)
from failure_lab.scenarios.base import Scenario, Verdict

ALL_IDS = [scenario.test_id for scenario in SCENARIO_CLASSES]


# Non-secret, 32 raw bytes, the same material the repository's own CI uses.
TEST_SIGNING_KEY = "dGVzdC1zaWduaW5nLWtleS1tYXRlcmlhbC0zMmJ5dGU="


@pytest.fixture
def strict_trust_mode(monkeypatch):
    """Run against the posture a production deployment actually boots with.

    The shared conftest opts the suite into permissive legacy MCP so older
    tests keep working, and sets no signing key. A failure lab measured under
    permissive flags, or without the signing key that makes receipts possible,
    would be measuring something nobody deploys.
    """
    from app.core.config import get_settings

    monkeypatch.setenv("TRUST_SIGNING_PRIVATE_KEY_B64", TEST_SIGNING_KEY)
    monkeypatch.setenv("TRUST_SIGNING_KEY_ID", "failure-lab-test-ed25519")
    get_settings.cache_clear()
    settings = get_settings()
    settings.TRUST_MODE_ENABLED = True
    settings.ALLOW_LEGACY_UNPERMITTED_MCP = False
    try:
        yield settings
    finally:
        get_settings.cache_clear()


def test_the_suite_covers_the_p0_test_plan():
    """Twenty-six tests, no gaps, no duplicates."""
    assert ALL_IDS == [f"T{index:02d}" for index in range(1, 27)]
    assert len(set(ALL_IDS)) == len(ALL_IDS)
    assert set(FAST_SCENARIO_IDS) | set(SLOW_SCENARIO_IDS) == set(ALL_IDS)
    assert not set(FAST_SCENARIO_IDS) & set(SLOW_SCENARIO_IDS)


@pytest.mark.parametrize("test_id", ALL_IDS)
def test_every_scenario_declares_what_it_tests_and_what_it_does_not(test_id):
    scenario = get_scenario(test_id)

    assert scenario.title.strip()
    assert len(scenario.claim.split()) >= 8, "a claim must be a sentence, not a label"
    assert scenario.tier in ("fast", "slow")
    assert scenario.limitations, "a scenario that claims no limitation is overclaiming"
    assert scenario.configurations, "a scenario must run against something"


@pytest.mark.parametrize("test_id", ALL_IDS)
def test_every_configuration_has_a_documented_expectation(test_id):
    """A configuration with no stated expectation cannot regress detectably."""
    scenario = get_scenario(test_id)
    expected = scenario.expected

    assert set(expected) == {c.value for c in ALL_CONFIGURATIONS}
    valid = {verdict.value for verdict in Verdict}
    assert set(expected.values()) <= valid

    for configuration in ALL_CONFIGURATIONS:
        runs = configuration in scenario.configurations
        verdict = expected[configuration.value]
        if runs:
            assert verdict != Verdict.NOT_APPLICABLE.value, (
                f"{test_id} runs {configuration.value} but documents it as not applicable"
            )
        else:
            assert verdict == Verdict.NOT_APPLICABLE.value, (
                f"{test_id} does not run {configuration.value} but documents {verdict}"
            )


@pytest.mark.parametrize("test_id", ALL_IDS)
def test_scenario_definitions_are_content_addressed(test_id):
    """A claims manifest points at a definition hash; it has to be stable."""
    first = get_scenario(test_id)
    second = get_scenario(test_id)
    assert first.definition_hash() == second.definition_hash()
    assert len(first.definition_hash()) == 64

    # An option that changes the workload must change the hash, so a published
    # claim cannot silently refer to a different test.
    altered = get_scenario(test_id, concurrency=3)
    assert altered.definition_hash() != first.definition_hash()


@pytest.mark.parametrize("test_id", ALL_IDS)
def test_every_scenario_is_actually_implemented(test_id):
    """Guards against a placeholder, or a half-written one, joining the suite.

    Checking only for a body that is exactly ``raise NotImplementedError``
    misses the more likely case: a scenario written most of the way and left
    with one unreachable-looking stub in a branch nobody exercised. That
    reports PASS for the configurations that do run and says nothing about the
    one that does not, which is worse than an obvious placeholder because it
    looks finished. So the whole method is walked for any NotImplementedError
    raise, at any depth.
    """
    import ast
    import inspect
    import textwrap

    scenario = get_scenario(test_id)
    method = type(scenario).run_configuration

    assert method is not Scenario.run_configuration, (
        f"{test_id} inherits the abstract body"
    )

    source = textwrap.dedent(inspect.getsource(method))
    tree = ast.parse(source)
    stubs = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Raise)
        and (
            (isinstance(node.exc, ast.Name) and node.exc.id == "NotImplementedError")
            or (
                isinstance(node.exc, ast.Call)
                and isinstance(node.exc.func, ast.Name)
                and node.exc.func.id == "NotImplementedError"
            )
        )
    ]
    assert not stubs, (
        f"{test_id} still raises NotImplementedError inside run_configuration "
        f"(relative line(s) {stubs}) -- it is a placeholder or half written"
    )


def test_the_expected_map_records_the_restart_duplicate_refusal():
    """T06 is the test the PRD says must exist.

    An agent that restarts and mints a fresh idempotency key for the same
    business operation is not covered by a guarantee keyed on that key. It
    failed in the gateway configurations until #563 turned the upstream
    duplicate guard on by default; the guard now refuses the replanned attempt
    because its permit, tool and request hash match the first. That change came
    with a documentation change (docs/failure-lab-suite.md, "T06 and the
    duplicate guard"). If the expectation moves again, the documentation must
    move with it, which is why this assertion exists.
    """
    scenario = get_scenario("T06")
    assert scenario.expected["C_gateway_with_native_idempotency"] == Verdict.PASS.value
    assert scenario.expected["D_gateway_naive_downstream"] == Verdict.PASS.value
    assert scenario.expected["B_direct_native_idempotency"] == Verdict.PASS.value
    assert scenario.expected["A_direct_naive"] == Verdict.OBSERVED.value


def test_the_expected_maps_record_the_restart_gaps_the_guard_leaves():
    """T17 and T18 keep a measured gateway FAIL for restarts T06 does not cover.

    The duplicate guard matches a new key on permit and request hash. A
    restarted agent that comes back under a new permit (T17), or that
    regenerates its operation_id (T18), matches on neither, and the gateway
    executes or charges the replan again. Under T18 the direct native baseline
    fails too. The expectations and the documentation (docs/failure-lab-suite.md,
    "T17, T18 and the restarts the guard does not match") move together.
    """
    new_permit = get_scenario("T17")
    assert new_permit.expected == {
        "A_direct_naive": Verdict.OBSERVED.value,
        "B_direct_native_idempotency": Verdict.PASS.value,
        "C_gateway_with_native_idempotency": Verdict.FAIL.value,
        "D_gateway_naive_downstream": Verdict.FAIL.value,
    }
    new_operation_id = get_scenario("T18")
    assert new_operation_id.expected == {
        "A_direct_naive": Verdict.OBSERVED.value,
        "B_direct_native_idempotency": Verdict.FAIL.value,
        "C_gateway_with_native_idempotency": Verdict.FAIL.value,
        "D_gateway_naive_downstream": Verdict.FAIL.value,
    }
    assert new_permit.tier == new_operation_id.tier == "fast"
    # One procedure, so both definitions hash the shared body.
    assert type(new_permit).__mro__[1] is type(new_operation_id).__mro__[1]


def test_the_expected_map_records_the_gateway_beating_a_provider_shaped_baseline():
    """T19 reruns T06's restart against a downstream shaped like a provider.

    Idempotency scoped to the request key, as Stripe documents for API v1, sees
    the restart's new key as a new request, so the direct baseline (B) executes
    twice. The gateway's duplicate guard refuses the replan (C, D). The
    expectation and the documentation (docs/failure-lab-suite.md, "T19 and a
    provider-shaped downstream") move together; B in every other scenario
    stays the best case.
    """
    scenario = get_scenario("T19")
    assert scenario.expected == {
        "A_direct_naive": Verdict.OBSERVED.value,
        "B_direct_native_idempotency": Verdict.FAIL.value,
        "C_gateway_with_native_idempotency": Verdict.PASS.value,
        "D_gateway_naive_downstream": Verdict.PASS.value,
    }
    assert scenario.tier == "fast"
    assert type(scenario).__mro__[1] is type(get_scenario("T17")).__mro__[1]
    # Its reshaped columns are not labelled as the best case.
    for configuration in (Configuration.DIRECT_NATIVE, Configuration.GATEWAY_NATIVE):
        label = scenario.label_for(configuration)
        assert label.startswith("Provider-shaped"), label
        assert "operation_id" not in label
    assert (
        get_scenario("T06")
        .label_for(Configuration.DIRECT_NATIVE)
        .startswith("Correct native baseline")
    )


def test_the_expected_map_records_the_signed_intent_pilot_closing_t17():
    """T20 reruns T17's restart with the opt-in signed intent pilot enabled.

    The pilot reserves the business operation across permits, so the replan
    is refused before dispatch in both gateway configurations. The pilot is a
    gateway extension, so the direct configurations are not run. The
    expectation and the documentation (docs/failure-lab-suite.md, "T20 and the
    signed intent pilot") move together; T17 stays the default's row.
    """
    scenario = get_scenario("T20")
    assert scenario.expected == {
        "A_direct_naive": Verdict.NOT_APPLICABLE.value,
        "B_direct_native_idempotency": Verdict.NOT_APPLICABLE.value,
        "C_gateway_with_native_idempotency": Verdict.PASS.value,
        "D_gateway_naive_downstream": Verdict.PASS.value,
    }
    assert scenario.tier == "fast"
    assert type(scenario).__mro__[1] is type(get_scenario("T17")).__mro__[1]
    for configuration in (Configuration.GATEWAY_NATIVE, Configuration.GATEWAY_NAIVE):
        assert "signed intent pilot on" in scenario.label_for(configuration)
    assert get_scenario("T17").expected["C_gateway_with_native_idempotency"] == (
        Verdict.FAIL.value
    )


def test_the_expected_map_records_the_unkeyed_reissue_joining_the_original():
    """T21: a standard MCP client stops waiting and re-issues with a new id.

    With no key, the gateway derives one from the caller, the tool and the
    arguments and leaves the JSON-RPC id out, so the re-issue joins the
    original in both gateway configurations. A direct integration has no
    JSON-RPC id and always sends a key, so the direct configurations are not
    run. The expectation and the documentation (docs/failure-lab-suite.md,
    "T21 and the unkeyed re-issue") move together.
    """
    scenario = get_scenario("T21")
    assert scenario.expected == {
        "A_direct_naive": Verdict.NOT_APPLICABLE.value,
        "B_direct_native_idempotency": Verdict.NOT_APPLICABLE.value,
        "C_gateway_with_native_idempotency": Verdict.PASS.value,
        "D_gateway_naive_downstream": Verdict.PASS.value,
    }
    assert scenario.tier == "fast"
    assert scenario.configurations == (
        Configuration.GATEWAY_NATIVE,
        Configuration.GATEWAY_NAIVE,
    )
    assert "T03" in scenario.inapplicable_reason


def test_the_expected_map_records_the_reissue_after_an_uncertain_outcome():
    """T22: the unkeyed re-issue after the gateway answered delivery_uncertain.

    The gateway replays the stored uncertain outcome to the re-issue under the
    same receipt and keeps the one charge, in both gateway configurations. A
    direct integration has no JSON-RPC id and always sends a key, so the
    direct configurations are not run. The expectation and the documentation
    (docs/failure-lab-suite.md, "T22 and the re-issue after an uncertain
    outcome") move together.
    """
    scenario = get_scenario("T22")
    assert scenario.expected == {
        "A_direct_naive": Verdict.NOT_APPLICABLE.value,
        "B_direct_native_idempotency": Verdict.NOT_APPLICABLE.value,
        "C_gateway_with_native_idempotency": Verdict.PASS.value,
        "D_gateway_naive_downstream": Verdict.PASS.value,
    }
    assert scenario.tier == "fast"
    assert scenario.configurations == (
        Configuration.GATEWAY_NATIVE,
        Configuration.GATEWAY_NAIVE,
    )
    assert "T03" in scenario.inapplicable_reason


def test_the_expected_map_records_a_reused_key_naming_a_different_payment():
    """T23: the same key, with only the payment changed, after a settled refund.

    The gateway refuses the mismatch on REST invoke, /mcp/messages and /mcp
    before any further downstream effect, in both gateway configurations, and
    the native baseline refuses it by operation id. The naive baseline executes
    a second refund against the other payment, which is observed, not judged.
    The HTTP status of each refusal is recorded against IETF draft-09; that
    comparison does not decide the verdict. The expectation and the documentation
    (docs/failure-lab-suite.md, "T23 and a reused key naming a different
    payment") move together.
    """
    scenario = get_scenario("T23")
    assert scenario.expected == {
        "A_direct_naive": Verdict.OBSERVED.value,
        "B_direct_native_idempotency": Verdict.PASS.value,
        "C_gateway_with_native_idempotency": Verdict.PASS.value,
        "D_gateway_naive_downstream": Verdict.PASS.value,
    }
    assert scenario.tier == "fast"
    assert scenario.configurations == ALL_CONFIGURATIONS


@pytest.mark.anyio
async def test_a_scenario_runs_end_to_end_and_matches_its_documentation(
    tmp_path, clean_database, strict_trust_mode
):
    """Execute the headline scenario for real, in the deployed trust posture."""
    from app.main import app

    scenario = get_scenario("T03")
    env = LabEnvironment(run_dir=tmp_path, app=app, admin_api_key="test-key")
    result = await scenario.run(env)

    assert result.verdict is not Verdict.ERROR, [
        entry.error for entry in result.configurations if entry.error
    ]
    assert result.matches_expectation, result.mismatches()

    for entry in result.configurations:
        assert entry.observation.strip(), f"{entry.configuration} reported nothing"
        # Downstream effects are counted by the tool's own ledger; a scenario
        # that reports them without any being observed is not measuring.
        if entry.verdict in (Verdict.PASS.value, Verdict.OBSERVED.value):
            assert entry.counters.incoming_requests > 0

    # The independent instruments, not the gateway's own tables, are what make
    # this evidence. Both must have recorded something for the governed runs.
    governed = [
        entry
        for entry in result.configurations
        if entry.configuration.startswith(("C_", "D_"))
    ]
    assert governed
    for entry in governed:
        assert entry.downstream_effects, "the effect ledger recorded nothing"
        assert entry.crossings, "the fault layer observed no request crossing it"
        assert entry.counters.downstream_executions == 1
        assert entry.counters.gateway_dispatches == 1


@pytest.mark.anyio
async def test_t02_gateway_arms_carry_no_target_safety_fuse_record(
    tmp_path, clean_database, strict_trust_mode
):
    """C and D are deliberately unfused, so their evidence must not claim a fuse.

    On these arms the gateway's own refusal before dispatch is what T02
    measures. A fuse record here would say a check ran that did not.
    """
    from app.main import app

    scenario = get_scenario("T02")
    env = LabEnvironment(run_dir=tmp_path, app=app, admin_api_key="test-key")
    gateway_configurations = [
        configuration
        for configuration in ALL_CONFIGURATIONS
        if configuration.uses_gateway
    ]
    assert gateway_configurations

    result = await scenario.run(env, configurations=gateway_configurations)

    assert len(result.configurations) == len(gateway_configurations)
    for entry in result.configurations:
        assert entry.verdict is not Verdict.ERROR, entry.error
        assert entry.verdict.value == scenario.expected[entry.configuration]
        assert "target_safety_fuse" not in entry.as_dict()["extra"]


@pytest.mark.anyio
async def test_t01_final_read_distinguishes_a_late_receipt_without_regrading(
    tmp_path, clean_database, strict_trust_mode, monkeypatch
):
    """Delay visibility on one arm. Both wallets use the same business key."""
    from copy import deepcopy
    from dataclasses import replace

    from app.main import app

    from failure_lab.gateway import GatewayUnderTest
    from failure_lab.scenarios.t01_concurrent_identical_retry import receipt_timing_note

    original = GatewayUnderTest.snapshot
    hidden_wallet = None

    async def delay_first_wallet(self, tenant):
        nonlocal hidden_wallet
        snapshot = await original(self, tenant)
        if hidden_wallet is None:
            hidden_wallet = tenant.wallet_id
        if tenant.wallet_id == hidden_wallet:
            return replace(snapshot, receipts=[])
        return snapshot

    monkeypatch.setattr(GatewayUnderTest, "snapshot", delay_first_wallet)
    env = LabEnvironment(run_dir=tmp_path, app=app, admin_api_key="test-key")
    arms = [c for c in ALL_CONFIGURATIONS if c.uses_gateway]
    result = await get_scenario("T01", concurrency=2).run(env, configurations=arms)
    late, timely = result.configurations
    assert late.verdict == Verdict.FAIL and late.counters.receipts == 0
    assert timely.verdict == Verdict.PASS and timely.counters.receipts == 1
    before = deepcopy(result.as_dict())
    late_note = await receipt_timing_note(late)
    assert "first observed after measurement" in late_note
    assert "observed during measurement" in await receipt_timing_note(timely)
    assert "Key to receipt" in late_note and "completion to receipt" in late_note

    unrelated = replace(
        late, extra={**late.extra, "idempotency_key": "other-operation"}
    )
    assert "No linked receipt" in await receipt_timing_note(unrelated)

    for incomplete in (
        replace(late, verdict=Verdict.ERROR),
        replace(late, gateway={}),
        replace(late, extra={}),
        replace(late, extra={"idempotency_key": late.extra["idempotency_key"]}),
        replace(late, extra={"attempt_statuses": late.extra["attempt_statuses"]}),
    ):
        assert "incomplete measurement" in await receipt_timing_note(incomplete)

    for error in (TimeoutError, RuntimeError):

        def unavailable(error=error):
            raise error("diagnostic failure")

        with monkeypatch.context() as fault:
            fault.setattr("app.db.database.get_session_factory", unavailable)
            note = await receipt_timing_note(late)
            assert "timing unavailable" in note and error.__name__ in note
            assert "diagnostic failure" not in note
    assert result.as_dict() == before
    assert result.verdict == Verdict.FAIL and not result.matches_expectation


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("test_id", "verdict", "executions", "intended"),
    [
        ("T20", Verdict.PASS, 1, 1),
        ("T24", Verdict.PASS, 1, 1),
        ("T25", Verdict.PASS, 2, 2),
        ("T26", Verdict.FAIL, 2, 1),
    ],
)
async def test_signed_refund_restart_evidence(
    tmp_path, clean_database, strict_trust_mode, test_id, verdict, executions, intended
):
    """Check actual receipts, debits, bindings and independent effects in C and D."""
    import json

    from app.main import app
    from failure_lab.evidence import assert_no_secret_leak, build_evidence_bundle
    from tests.test_trust_helpers import BOOTSTRAP_HEADERS

    env = LabEnvironment(
        run_dir=tmp_path, app=app, admin_api_key=BOOTSTRAP_HEADERS["X-API-Key"]
    )
    previous = strict_trust_mode.MCP_INTENT_POLICIES
    scenario = get_scenario(test_id)
    assert scenario.tier == "fast"
    result = await scenario.run(env)
    assert strict_trust_mode.MCP_INTENT_POLICIES is previous
    assert result.matches_expectation, result.mismatches()
    rows = {row.configuration: row for row in result.configurations}
    assert len(rows) == len(result.configurations) == 4
    for direct in (Configuration.DIRECT_NAIVE, Configuration.DIRECT_NATIVE):
        assert rows[direct.value].verdict is Verdict.NOT_APPLICABLE
    for arm in (Configuration.GATEWAY_NATIVE, Configuration.GATEWAY_NAIVE):
        row = rows[arm.value]
        extra = row.extra
        assert row.verdict is verdict and extra["premise_established"]
        assert extra["first_attempt_fault_applied"]
        assert extra["effect_ledger_executions_before_restart"] == 1
        assert extra["idempotency_key_changed"] and extra["permit_changed"]
        assert extra["operation_id_changed"] == (test_id != "T20")
        assert (
            len(row.downstream_effects)
            == row.counters.downstream_executions
            == executions
        )
        assert len(row.crossings) == executions
        assert row.crossings[0]["reached_tool"] and not row.crossings[0]["delivered"]
        assert row.counters.gateway_debits == executions
        assert row.counters.gateway_refunds == 0
        assert row.counters.receipts == 2
        assert extra["duplicate_executions"] == executions - intended
        assert len({e["effect_id"] for e in row.downstream_effects}) == executions
        assert len({e["payment_id"] for e in row.downstream_effects}) == 1
        if test_id != "T20":
            assert (
                extra["captured_amount_minor_units"]
                == 2 * extra["refund_amount_minor_units"]
            )
            assert extra["intended_executions"] == intended
            assert extra["trusted_identity_lost"] == (test_id == "T26")
            assert extra["native_scope"] == (
                "request_key" if arm is Configuration.GATEWAY_NATIVE else None
            )
            assert (
                extra["operation_id"]
                != row.attempts[0]["identity"]["business_operation_id"]
            )
        left, right = extra["intent_grants"]
        assert left["grant_sha256"] != right["grant_sha256"]
        assert (left["intent_hash"] == right["intent_hash"]) == (executions == 1)
        assert (left["business_operation_id"] == right["business_operation_id"]) == (
            executions == 1
        )

        first, second = row.attempts
        assert first["receipt_outcome"] == "delivery_uncertain"
        assert first["receipt_id"] != second["receipt_id"]
        receipts = {r["receipt_id"]: r for r in row.receipts}
        if executions == 1:
            assert second["reason"] == "intent_already_used"
            assert second["receipt_outcome"] == "denied"
            assert receipts[second["receipt_id"]]["dispatch_attempt_id"] is None
            assert extra["fault_layer_requests_after_restart"] == 0
        else:
            assert second["receipt_outcome"] == "success"
            assert {e["operation_id"] for e in row.downstream_effects} == {
                extra["operation_id"],
                extra["restart_operation_id"],
            }
            assert len({e["amount"] for e in row.downstream_effects}) == 1
        for index in range(executions):
            grant = extra["intent_grants"][index]
            binding = extra["restart_intent_binding" if index else "intent_binding"]
            receipt = receipts[row.attempts[index]["receipt_id"]]
            assert binding["consumed"]
            assert binding["attempt_id"] == receipt["dispatch_attempt_id"]
            assert (
                binding["attempt_permit_id"]
                == grant["permit_id"]
                == receipt["permit_id"]
            )
            assert binding["grant_sha256"] == grant["grant_sha256"]
            assert binding["intent_hash"] == grant["intent_hash"]
        assert {r["ledger_entry_id"] for r in row.receipts if r["ledger_entry_id"]} == {
            debit["entry_id"] for debit in row.gateway["debits"]
        }

    # The real header, both signatures and encoded private keys of each pilot
    # are registered. Neither the unredacted result nor its bundle may leak one.
    assert len(env.scenario_secrets) >= 2 * (6 + 2 * 3)
    document = json.dumps(result.as_dict())
    assert not any(value in document for value in env.scenario_secrets)
    bundle = tmp_path / "evidence"
    build_evidence_bundle(
        bundle, [result], scenarios=[scenario], secret_values=env.scenario_secrets
    )
    assert assert_no_secret_leak(bundle, env.scenario_secrets) > 0


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        ("missed", "lost reply"),
        ("balance", "insufficient captured balance"),
        ("invalid_grant", "intent_required"),
        ("other_denial", "unrelated denial"),
        ("binding", "consumed binding"),
        ("swapped_debits", "does not belong to its dispatch"),
    ],
)
async def test_signed_refund_invalid_experiments_cannot_pass(
    tmp_path, clean_database, strict_trust_mode, monkeypatch, fault, reason
):
    from dataclasses import replace

    from app.main import app
    from failure_lab.faults import FaultInjector
    from failure_lab.gateway import GatewayUnderTest
    from failure_lab.intent import IntentPilot
    from failure_lab.refund_tool import SimulatedRefundService
    from tests.test_trust_helpers import BOOTSTRAP_HEADERS

    env = LabEnvironment(
        run_dir=tmp_path, app=app, admin_api_key=BOOTSTRAP_HEADERS["X-API-Key"]
    )
    previous = strict_trust_mode.MCP_INTENT_POLICIES
    scenario = get_scenario("T26" if fault == "swapped_debits" else "T24")
    if fault == "missed":
        monkeypatch.setattr(FaultInjector, "arm", lambda self, plan: plan)
    elif fault == "balance":
        original = SimulatedRefundService.shape_like_provider

        def depleted(self, *, native_scope, captured_amounts):
            original(
                self,
                native_scope=native_scope,
                captured_amounts={
                    key: amount // 2 for key, amount in captured_amounts.items()
                },
            )

        monkeypatch.setattr(SimulatedRefundService, "shape_like_provider", depleted)
    elif fault == "invalid_grant":
        sign = IntentPilot.sign

        def invalid(self, **args):
            return replace(sign(self, **args), header="")

        monkeypatch.setattr(IntentPilot, "sign", invalid)
    elif fault == "swapped_debits":
        exercise = scenario.exercise_restart

        async def swapped(target, log):
            attempts, measurements, extra = await exercise(target, log)
            left, right = measurements.receipts
            left["ledger_entry_id"], right["ledger_entry_id"] = (
                right["ledger_entry_id"],
                left["ledger_entry_id"],
            )
            return attempts, measurements, extra

        monkeypatch.setattr(scenario, "exercise_restart", swapped)
    elif fault == "other_denial":
        exercise = scenario.exercise_restart

        async def unrelated(target, log):
            attempts, measurements, extra = await exercise(target, log)
            attempts[1] = replace(attempts[1], reason="permit_expired")
            return attempts, measurements, extra

        monkeypatch.setattr(scenario, "exercise_restart", unrelated)
    else:
        read = GatewayUnderTest.intent_binding

        async def unconsumed(self, digest):
            binding = await read(self, digest)
            return {**binding, "consumed": False}

        monkeypatch.setattr(GatewayUnderTest, "intent_binding", unconsumed)

    result = await scenario.run(env, configurations=[Configuration.GATEWAY_NATIVE])
    assert strict_trust_mode.MCP_INTENT_POLICIES is previous
    row = result.configurations[0]
    assert row.verdict is Verdict.ERROR
    # Task groups may wrap setup errors. The nested cause remains in the trace.
    assert reason in row.observation or reason in (row.error or "")
