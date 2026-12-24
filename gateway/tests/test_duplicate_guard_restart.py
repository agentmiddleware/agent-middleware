"""Exercise T06 under the duplicate guard policies.

``auto`` is the configured default, so its result is the one T06's documented
expectation records; ``log`` shows the gap the guard closes.
"""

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
