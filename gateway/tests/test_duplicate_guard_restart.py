"""Exercise T06 and T17 to T20 under the duplicate guard policies.

``auto`` is the configured default, so its result is the one T06's documented
expectation records; ``log`` shows the gap the guard closes. T17 and T18
record what ``auto`` does not close: a restart under a new permit, or with a
regenerated operation id.
"""

import json
import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest

from app.core.config import DuplicateGuardMode, get_settings
from app.main import app
from failure_lab.configurations import (
    GATEWAY_CONFIGURATIONS,
    Configuration,
    LabEnvironment,
)
from failure_lab.scenarios import get_scenario
from failure_lab.scenarios.base import Verdict
from tests.test_failure_lab_scenarios import strict_trust_mode  # noqa: F401
from tests.test_trust_helpers import BOOTSTRAP_HEADERS


@pytest.mark.anyio
@pytest.mark.usefixtures("strict_trust_mode")
@pytest.mark.parametrize(
    "mode",
    [
        DuplicateGuardMode.LOG,
        DuplicateGuardMode.PROTECT_PENDING,
        DuplicateGuardMode.AUTO,
    ],
)
async def test_fresh_key_after_lost_response(tmp_path, clean_database, mode):
    """A restarted caller loses the key after the downstream committed the refund."""
    get_settings().MCP_UPSTREAM_DUPLICATE_GUARD = mode
    env = LabEnvironment(
        run_dir=tmp_path, app=app, admin_api_key=BOOTSTRAP_HEADERS["X-API-Key"]
    )
    result = await get_scenario("T06").run(env, configurations=GATEWAY_CONFIGURATIONS)
    assert {entry.configuration for entry in result.configurations} == {
        Configuration.GATEWAY_NATIVE.value,
        Configuration.GATEWAY_NAIVE.value,
    }
    for entry in result.configurations:
        assert not entry.error, entry.error
        assert entry.extra["first_attempt_fault_applied"]
        assert entry.extra["effect_ledger_executions_before_restart"] == 1
        assert entry.extra["caller_rebuilt_after_restart"]
        assert entry.extra["idempotency_key_changed"]
        assert entry.extra["business_operation_id_unchanged"]
        first, restart = entry.attempts
        assert first["status"] == "delivery_uncertain"
        assert entry.extra["distinct_receipt_ids"]
        receipts = {r["receipt_id"]: r for r in entry.receipts}
        original = receipts[first["receipt_id"]]
        repeated = receipts[restart["receipt_id"]]
        assert original["outcome"] == "delivery_uncertain"
        assert original["permit_id"] == repeated["permit_id"]
        assert original["request_hash"] == repeated["request_hash"]
        assert entry.counters.gateway_refunds == 0

        if mode is DuplicateGuardMode.LOG:
            # A native downstream can hide a second charge by absorbing the retry.
            native = entry.configuration == Configuration.GATEWAY_NATIVE.value
            assert entry.verdict is Verdict.FAIL
            assert repeated["outcome"] == "success"
            assert entry.counters.gateway_debits == 2
            assert entry.counters.gateway_sent_attempts == 2
            assert entry.extra["fault_layer_requests_after_restart"] == 1
            assert entry.counters.downstream_executions == (1 if native else 2)
            assert entry.extra["refused_by_duplicate_guard"] is False
            assert "duplicate guard matched" not in entry.observation
        else:
            assert entry.verdict is Verdict.PASS
            assert restart["status"] == repeated["outcome"] == "denied"
            assert (
                restart["reason"]
                == repeated["reason_code"]
                == "duplicate_request_new_key"
            )
            assert Decimal(repeated["credits_charged"]) == 0
            assert repeated["ledger_entry_id"] is None
            assert repeated["dispatch_attempt_id"] is None
            assert entry.counters.gateway_debits == 1
            assert entry.counters.gateway_sent_attempts == 1
            assert entry.extra["fault_layer_requests_after_restart"] == 0
            assert entry.counters.downstream_executions == 1
            assert entry.extra["refused_by_duplicate_guard"] is True
            assert "duplicate guard matched" in entry.observation

        if mode is DuplicateGuardMode.AUTO:
            # The default is what T06's documented expectation describes.
            expected = get_scenario("T06").expected[entry.configuration]
            assert entry.verdict.value == expected


@pytest.mark.anyio
@pytest.mark.usefixtures("strict_trust_mode")
@pytest.mark.parametrize("test_id", ["T17", "T18"])
async def test_restart_under_a_new_permit_or_operation_id_escapes_the_guard(
    tmp_path, clean_database, test_id
):
    """T17 and T18: the default guard matches on permit and request hash.

    T17's replan comes back under a new permit; T18's regenerates its
    operation_id. The request hash covers the permit and every argument, so
    the guard matches neither and the gateway dispatches and charges again.
    """
    get_settings().MCP_UPSTREAM_DUPLICATE_GUARD = DuplicateGuardMode.AUTO
    env = LabEnvironment(
        run_dir=tmp_path, app=app, admin_api_key=BOOTSTRAP_HEADERS["X-API-Key"]
    )
    scenario = get_scenario(test_id)
    result = await scenario.run(env, configurations=GATEWAY_CONFIGURATIONS)
    assert {entry.configuration for entry in result.configurations} == {
        Configuration.GATEWAY_NATIVE.value,
        Configuration.GATEWAY_NAIVE.value,
    }
    for entry in result.configurations:
        assert not entry.error, entry.error
        native = entry.configuration == Configuration.GATEWAY_NATIVE.value
        extra = entry.extra
        # The premise: the first attempt executed and its response was lost.
        assert extra["premise_established"] is True
        assert extra["first_attempt_fault_applied"]
        assert extra["effect_ledger_executions_before_restart"] == 1
        assert extra["first_attempt_status"] == "delivery_uncertain"
        assert extra["idempotency_key_changed"]
        assert extra["caller_rebuilt_after_restart"]
        # The guard did not match: the replan was dispatched and charged.
        assert extra["restart_attempt_status"] == "success"
        assert extra["refused_by_duplicate_guard"] is False
        assert extra["fault_layer_requests_after_restart"] == 1
        assert entry.counters.gateway_debits == 2
        assert entry.counters.gateway_refunds == 0
        assert entry.counters.gateway_net_debits == 2
        assert entry.counters.gateway_sent_attempts == 2
        assert extra["business_property_held"] is False
        receipts = {r["receipt_id"]: r for r in entry.receipts}
        original = receipts[extra["first_attempt_receipt_id"]]
        repeated = receipts[extra["restart_attempt_receipt_id"]]
        assert original["outcome"] == "delivery_uncertain"
        assert repeated["outcome"] == "success"
        # The request hash covers the permit and every argument
        # (app/routers/mcp.py), so it differs under either change.
        assert original["request_hash"] != repeated["request_hash"]
        if test_id == "T17":
            assert extra["permit_changed"] and not extra["operation_id_changed"]
            assert original["permit_id"] != repeated["permit_id"]
            # Only a native downstream absorbs the unchanged operation_id.
            assert entry.counters.downstream_executions == (1 if native else 2)
            assert extra["deduplicated_by"] == ("downstream" if native else "nothing")
        else:
            assert extra["operation_id_changed"] and not extra["permit_changed"]
            assert original["permit_id"] == repeated["permit_id"]
            assert entry.counters.downstream_executions == 2
            assert extra["deduplicated_by"] == "nothing"
        assert extra["duplicate_executions"] == entry.counters.downstream_executions - 1
        assert entry.verdict is Verdict.FAIL
        assert entry.verdict.value == scenario.expected[entry.configuration]


@pytest.mark.anyio
@pytest.mark.usefixtures("strict_trust_mode")
async def test_the_guard_stops_a_restart_a_provider_shaped_downstream_executes(
    tmp_path, clean_database
):
    """T19: the gateway refuses a replan the documented provider model runs.

    The downstream dedupes on the forwarded request key, so the restart's new
    key reaches it as a new request on the direct path. Behind the gateway the
    guard matches permit and request hash and refuses before dispatch.
    """
    get_settings().MCP_UPSTREAM_DUPLICATE_GUARD = DuplicateGuardMode.AUTO
    env = LabEnvironment(
        run_dir=tmp_path, app=app, admin_api_key=BOOTSTRAP_HEADERS["X-API-Key"]
    )
    scenario = get_scenario("T19")
    result = await scenario.run(
        env,
        configurations=(Configuration.DIRECT_NATIVE, *GATEWAY_CONFIGURATIONS),
    )
    by_configuration = {entry.configuration: entry for entry in result.configurations}
    for entry in by_configuration.values():
        assert not entry.error, entry.error
        extra = entry.extra
        assert extra["premise_established"] is True
        assert extra["first_attempt_fault_applied"]
        assert extra["effect_ledger_executions_before_restart"] == 1
        assert extra["idempotency_key_changed"]
        assert not extra["permit_changed"] and not extra["operation_id_changed"]
        assert extra["captured_amount_minor_units"] == 10_000
        assert extra["refund_amount_minor_units"] == 5000
        assert entry.verdict.value == scenario.expected[entry.configuration]

    baseline = by_configuration[Configuration.DIRECT_NATIVE.value]
    # The reshaped columns are labelled as such on the real result rows.
    assert baseline.label.startswith("Provider-shaped"), baseline.label
    assert by_configuration[Configuration.GATEWAY_NATIVE.value].label.startswith(
        "Provider-shaped"
    )
    assert baseline.extra["native_scope"] == "request_key"
    assert baseline.counters.downstream_executions == 2
    assert baseline.extra["deduplicated_by"] == "nothing"
    assert baseline.verdict is Verdict.FAIL

    for configuration in GATEWAY_CONFIGURATIONS:
        entry = by_configuration[configuration.value]
        extra = entry.extra
        native = configuration is Configuration.GATEWAY_NATIVE
        assert extra["native_scope"] == ("request_key" if native else None)
        assert extra["restart_attempt_status"] == "denied"
        assert extra["restart_attempt_reason"] == "duplicate_request_new_key"
        assert extra["refused_by_duplicate_guard"] is True
        assert extra["deduplicated_by"] == "gateway"
        assert extra["fault_layer_requests_after_restart"] == 0
        assert entry.counters.downstream_executions == 1
        assert entry.counters.gateway_debits == 1
        assert entry.counters.gateway_sent_attempts == 1
        receipts = {r["receipt_id"]: r for r in entry.receipts}
        repeated = receipts[extra["restart_attempt_receipt_id"]]
        assert repeated["outcome"] == "denied"
        assert Decimal(repeated["credits_charged"]) == 0
        assert entry.verdict is Verdict.PASS
        # The denial receipt names the replan a duplicate, so the report must
        # not call the two receipts silent about it.
        assert not any("collectively silent" in r for r in entry.remaining_risks)
        assert "gateway regression" in extra["gateway_guarantee_scope"]


@pytest.mark.anyio
@pytest.mark.usefixtures("strict_trust_mode")
async def test_the_signed_intent_pilot_stops_the_restart_the_guard_misses(
    tmp_path, clean_database
):
    """T20: T17's restart under a new permit, with the pilot on for the tool.

    The duplicate guard is per permit and misses this replan (T17). With the
    pilot on, the gateway reserved the operation at the first attempt and
    refuses the second grant with intent_already_used before dispatch.
    """
    get_settings().MCP_UPSTREAM_DUPLICATE_GUARD = DuplicateGuardMode.AUTO
    env = LabEnvironment(
        run_dir=tmp_path, app=app, admin_api_key=BOOTSTRAP_HEADERS["X-API-Key"]
    )
    scenario = get_scenario("T20")
    result = await scenario.run(env, configurations=GATEWAY_CONFIGURATIONS)
    for entry in result.configurations:
        assert not entry.error, entry.error
        extra = entry.extra
        assert extra["premise_established"] is True
        assert extra["first_attempt_status"] == "delivery_uncertain"
        assert extra["permit_changed"] and not extra["operation_id_changed"]
        assert extra["restart_attempt_status"] == "denied"
        assert extra["restart_attempt_reason"] == "intent_already_used"
        assert extra["refused_by"] == "the signed intent pilot"
        assert extra["refused_by_duplicate_guard"] is False
        assert extra["intent_pilot_exercised"] is True
        binding = extra["intent_binding"]
        assert binding["consumed"] is True
        assert binding["attempt_permit_id"] == extra["first_permit_id"]
        assert len(extra["intent_grants"]) == 2
        # The consumed binding is the first grant's, tied by its hash.
        assert binding["grant_sha256"] == extra["intent_grants"][0]["grant_sha256"]
        assert binding["grant_sha256"] != extra["intent_grants"][1]["grant_sha256"]
        # The pilot's denial does not name the first attempt, so the risk that
        # the receipts do not link themselves stays.
        assert any(
            "names neither the first attempt" in risk for risk in entry.remaining_risks
        )
        assert {g["permit_id"] for g in extra["intent_grants"]} == {
            extra["first_permit_id"],
            extra["restart_permit_id"],
        }
        assert entry.counters.downstream_executions == 1
        assert entry.counters.gateway_debits == 1
        assert entry.counters.gateway_refunds == 0
        assert extra["fault_layer_requests_after_restart"] == 0
        assert entry.verdict is Verdict.PASS
        assert entry.verdict.value == scenario.expected[entry.configuration]
        assert "signed intent pilot on" in entry.label

    # The pilot was on for T20's own configurations only.
    assert get_settings().MCP_INTENT_POLICIES == {}
    # Keys, headers and signatures were registered for the leak scan, and
    # none of them reached the results.
    assert len(env.scenario_secrets) >= 2 * (6 + 2 * 3)
    published = json.dumps(result.as_dict())
    assert not [value for value in env.scenario_secrets if value in published]


def test_auto_is_the_configured_default():
    """T06's expectation describes ``auto``; it only holds while that is the default."""
    field = type(get_settings()).model_fields["MCP_UPSTREAM_DUPLICATE_GUARD"]
    assert field.default is DuplicateGuardMode.AUTO


def test_a_suite_run_pins_the_default_guard(tmp_path):
    """Ambient guard settings must not flip T06 in ``python -m failure_lab run``."""
    env = {
        **os.environ,
        "MCP_UPSTREAM_DUPLICATE_GUARD": "log",
        "MCP_UPSTREAM_DUPLICATE_WINDOW_SECONDS": "1",
    }
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "failure_lab",
            "run",
            "--test",
            "T06",
            "--source",
            "internal_test",
            "--no-telemetry",
            "--output",
            str(tmp_path / "run"),
        ],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert done.returncode == 0, done.stdout[-4000:] + done.stderr[-4000:]
