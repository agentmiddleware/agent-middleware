"""Exercise T06 under the default guard and two explicit policy controls."""

from decimal import Decimal

import pytest

from app.core.config import DuplicateGuardMode, get_settings
from app.main import app
from failure_lab.claims import build_claims_manifest, supported_claims
from failure_lab.configurations import (
    ALL_CONFIGURATIONS,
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
        DuplicateGuardMode.AUTO,
        DuplicateGuardMode.LOG,
        DuplicateGuardMode.PROTECT_PENDING,
    ],
)
async def test_fresh_key_after_lost_response(tmp_path, clean_database, mode):
    """A restarted caller loses the key after the downstream committed the refund."""
    get_settings().MCP_UPSTREAM_DUPLICATE_GUARD = mode
    env = LabEnvironment(
        run_dir=tmp_path, app=app, admin_api_key=BOOTSTRAP_HEADERS["X-API-Key"]
    )
    # Only a full run can qualify a sentence for the public claims manifest.
    configurations = (
        ALL_CONFIGURATIONS
        if mode is DuplicateGuardMode.AUTO
        else GATEWAY_CONFIGURATIONS
    )
    result = await get_scenario("T06").run(env, configurations=configurations)
    if mode is DuplicateGuardMode.AUTO:
        manifest = build_claims_manifest([result], environment="local")
        assert supported_claims(manifest) == [
            "With the default duplicate guard, a restarted agent that retries an "
            "identical refund with a new key on the same permit within the duplicate "
            "window causes no second gateway dispatch or debit."
        ]

    gateway = [
        entry
        for entry in result.configurations
        if Configuration(entry.configuration) in GATEWAY_CONFIGURATIONS
    ]
    assert {entry.configuration for entry in gateway} == {
        Configuration.GATEWAY_NATIVE.value,
        Configuration.GATEWAY_NAIVE.value,
    }
    for entry in gateway:
        assert not entry.error, entry.error
        assert entry.expectation == Verdict.PASS.value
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
            assert entry.extra["business_property_held"] is False
            assert entry.extra["deduplicated_by"] == (
                "downstream" if native else "nothing"
            )
            assert repeated["outcome"] == "success"
            assert entry.counters.gateway_debits == 2
            assert entry.counters.gateway_dispatches == 2
            assert entry.counters.gateway_sent_attempts == 2
            assert entry.extra["fault_layer_requests_after_restart"] == 1
            assert entry.counters.downstream_executions == (1 if native else 2)
        else:
            assert entry.verdict is Verdict.PASS
            assert entry.extra["business_property_held"] is True
            assert entry.extra["deduplicated_by"] == "gateway"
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
            assert entry.counters.gateway_dispatches == 1
            assert entry.counters.gateway_sent_attempts == 1
            assert entry.extra["fault_layer_requests_after_restart"] == 0
            assert entry.counters.downstream_executions == 1
