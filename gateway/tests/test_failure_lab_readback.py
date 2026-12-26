"""The independent read back and the two effect faults it was built to catch.

Unit checks pin the verdict rule, the read only lookup and the ledger's
injected effect fates. Two end to end runs, in the deployed trust posture,
pin what the checker concludes against the effect ledger and that the
resolution records it signs verify with the SDK only when its own key is
supplied.
"""

from __future__ import annotations

import copy
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from amw import VerificationStatus, key_set_from_document, verify_resolution

from failure_lab.configurations import (
    GATEWAY_CONFIGURATIONS,
    Configuration,
    LabEnvironment,
    configured_target,
)
from failure_lab.effect_ledger import (
    EFFECT_FATE_RESULT_ONLY,
    EFFECT_FATE_UNCOMMITTED,
    EffectLedger,
)
from failure_lab.gateway import DOWNSTREAM_BASE_URL
from failure_lab.readback import (
    EFFECT_ABSENT,
    EFFECT_CONFIRMED,
    EFFECT_DUPLICATED,
    EFFECT_MISMATCH,
    GRADING_NOTE,
    READBACK_KEY,
    UNVERIFIED,
    decide,
    summarize,
)
from failure_lab.refund_tool import REST_PATH, RefundRequest
from failure_lab.scenarios import get_scenario
from failure_lab.scenarios.base import Verdict

TEST_SIGNING_KEY = "dGVzdC1zaWduaW5nLWtleS1tYXRlcmlhbC0zMmJ5dGU="

ARGUMENTS = {
    "operation_id": "refund:pay_rb",
    "customer_id": "cus_rb",
    "payment_id": "pay_rb",
    "amount": 5000,
    "currency": "USD",
}


@pytest.fixture
def strict_trust_mode(monkeypatch):
    """The posture a production deployment boots with, as in the scenario tests."""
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


# -- the verdict rule ---------------------------------------------------------


def test_decide_covers_every_verdict():
    row = {
        key: ARGUMENTS[key]
        for key in ("amount", "currency", "customer_id", "payment_id")
    }
    assert decide([], ARGUMENTS)[0] == EFFECT_ABSENT
    assert decide([row], ARGUMENTS)[0] == EFFECT_CONFIRMED
    assert decide([{**row, "amount": 9500}], ARGUMENTS)[0] == EFFECT_MISMATCH
    assert "amount" in decide([{**row, "amount": 9500}], ARGUMENTS)[1]
    assert decide([row, row], ARGUMENTS)[0] == EFFECT_DUPLICATED


# -- the ledger's injected effect fates --------------------------------------


def _execute(ledger: EffectLedger, *, fate: str | None, native: bool):
    return ledger.execute(
        operation_id=ARGUMENTS["operation_id"],
        request_id="req-1",
        idempotency_key="idem-1",
        amount=ARGUMENTS["amount"],
        currency=ARGUMENTS["currency"],
        customer_id=ARGUMENTS["customer_id"],
        payment_id=ARGUMENTS["payment_id"],
        configuration="unit",
        native_fingerprint="fp" if native else None,
        effect_fate=fate,
    )


def test_uncommitted_fate_answers_success_and_keeps_nothing(tmp_path):
    ledger = EffectLedger(tmp_path / "effects.db")
    outcome = _execute(ledger, fate=EFFECT_FATE_UNCOMMITTED, native=True)
    assert outcome.record is None
    assert outcome.replayed is False
    assert outcome.result["execution_ordinal"] == 1
    assert ledger.effects(ARGUMENTS["operation_id"]) == []
    # Nothing was stored either, so the next call executes for real.
    again = _execute(ledger, fate=None, native=True)
    assert again.replayed is False
    assert ledger.execution_count(ARGUMENTS["operation_id"]) == 1


def test_result_only_fate_stores_a_success_with_no_effect(tmp_path):
    ledger = EffectLedger(tmp_path / "effects.db")
    first = _execute(ledger, fate=EFFECT_FATE_RESULT_ONLY, native=True)
    assert first.record is None
    replay = _execute(ledger, fate=None, native=True)
    assert replay.replayed is True
    assert replay.result["effect_id"] == first.result["effect_id"]
    assert ledger.effects(ARGUMENTS["operation_id"]) == []


def test_unknown_fate_is_refused(tmp_path):
    ledger = EffectLedger(tmp_path / "effects.db")
    with pytest.raises(ValueError, match="unknown effect_fate"):
        _execute(ledger, fate="lost", native=False)


# -- the read only lookup -----------------------------------------------------


@pytest.mark.anyio
async def test_refund_lookup_is_read_only_scoped_and_hides_grading_fields(tmp_path):
    from app.main import app

    env = LabEnvironment(run_dir=tmp_path, app=app, admin_api_key="test-key")
    async with configured_target(env, Configuration.DIRECT_NAIVE) as target:
        target.downstream.service.execute(
            RefundRequest.from_mapping(ARGUMENTS),
            request_id="req-1",
            idempotency_key="idem-1",
        )
        transport = httpx.ASGITransport(app=target.downstream.asgi)
        async with httpx.AsyncClient(
            transport=transport, base_url=DOWNSTREAM_BASE_URL
        ) as anonymous:
            denied = await anonymous.get(
                REST_PATH, params={"operation_id": ARGUMENTS["operation_id"]}
            )
        assert denied.status_code == 401
        async with httpx.AsyncClient(
            transport=transport,
            base_url=DOWNSTREAM_BASE_URL,
            headers={"Authorization": f"Bearer {target.downstream.bearer_token}"},
        ) as client:
            listed = await client.get(
                REST_PATH, params={"operation_id": ARGUMENTS["operation_id"]}
            )
            assert listed.status_code == 200
            body = listed.json()
            assert body["object"] == "list"
            assert len(body["data"]) == 1
            refund = body["data"][0]
            for hidden in ("execution_ordinal", "worker_pid", "configuration"):
                assert hidden not in refund
            # Reading never executes the tool.
            assert target.ledger.execution_count(ARGUMENTS["operation_id"]) == 1
            assert target.injector.dispatch_count(ARGUMENTS["operation_id"]) == 0
            target.injector.crashed = True
            down = await client.get(
                REST_PATH, params={"operation_id": ARGUMENTS["operation_id"]}
            )
            assert down.status_code == 503


# -- end to end -----------------------------------------------------------------


def _readback(result, configuration: Configuration) -> dict:
    entry = next(
        c for c in result.configurations if c.configuration == configuration.value
    )
    return entry.extra[READBACK_KEY]


@pytest.mark.anyio
async def test_success_without_effect_is_caught_only_by_the_read_back(
    tmp_path, clean_database, strict_trust_mode
):
    from app.main import app

    scenario = get_scenario("T15")
    env = LabEnvironment(
        run_dir=tmp_path, app=app, admin_api_key="test-key", readback=True
    )
    result = await scenario.run(env)

    assert result.verdict is not Verdict.ERROR, [
        entry.error for entry in result.configurations if entry.error
    ]
    assert result.matches_expectation, result.mismatches()
    for configuration in GATEWAY_CONFIGURATIONS:
        report = _readback(result, configuration)
        assert "error" not in report, report
        [entry] = report["entries"]
        assert entry["receipt_signature"] == "ESTABLISHED"
        assert entry["receipt_outcome"] == "success"
        downstream = entry["lab_verifier"]["claims"][2]
        assert downstream["claim"] == "DOWNSTREAM_EXECUTION_ESTABLISHED"
        assert downstream["status"] == "FAILED"
        assert entry["request_hash_bound"] is True
        assert entry["verdict"] == EFFECT_ABSENT
        assert entry["agrees_with_receipt"] is False
        assert entry["resolution"] is None
        assert entry["correct"] is True
        assert report["grading"]["wrong"] == 0


@pytest.mark.anyio
async def test_a_retried_operation_is_not_pinned_on_one_receipt(
    tmp_path, clean_database, strict_trust_mode
):
    """T04: a failed attempt and its successful retry share one refund.

    The refund row names no dispatch, so the read back must not call the
    accurate failed_refunded receipt contradicted, must not establish a
    downstream execution for either receipt, and must not sign.
    """
    from app.main import app

    scenario = get_scenario("T04")
    env = LabEnvironment(
        run_dir=tmp_path, app=app, admin_api_key="test-key", readback=True
    )
    result = await scenario.run(env)

    assert result.verdict is not Verdict.ERROR
    shared_seen = 0
    for configuration in GATEWAY_CONFIGURATIONS:
        report = _readback(result, configuration)
        assert "error" not in report, report
        assert report["grading"]["wrong"] == 0
        for entry in report["entries"]:
            if entry.get("receipts_for_operation", 1) > 1:
                shared_seen += 1
                downstream = entry["lab_verifier"]["claims"][2]
                assert downstream["claim"] == "DOWNSTREAM_EXECUTION_ESTABLISHED"
                assert downstream["status"] == "NOT_ESTABLISHED"
                assert entry["agrees_with_receipt"] is None
                assert entry["resolution"] is None
            elif entry.get("receipt_outcome") == "failed_refunded":
                assert entry["agrees_with_receipt"] is True
    assert shared_seen > 0


@pytest.mark.anyio
async def test_lost_response_resolution_is_signed_by_the_checker_key(
    tmp_path, clean_database, strict_trust_mode
):
    from app.main import app

    scenario = get_scenario("T03")
    env = LabEnvironment(
        run_dir=tmp_path, app=app, admin_api_key="test-key", readback=True
    )
    result = await scenario.run(env)

    assert result.matches_expectation, result.mismatches()
    report = _readback(result, Configuration.GATEWAY_NAIVE)
    assert report["grading"]["wrong"] == 0
    uncertain = [
        e for e in report["entries"] if e.get("receipt_outcome") == "delivery_uncertain"
    ]
    assert len(uncertain) == 1
    entry = uncertain[0]
    assert entry["verdict"] == EFFECT_CONFIRMED
    assert entry["correct"] is True
    assert entry["lab_verifier"]["claims"][2]["status"] == "ESTABLISHED"
    record = entry["resolution"]
    assert record["outcome"] == "confirmed_success"
    assert record["kid"] == report["checker"]["kid"]
    assert (
        entry["resolution_verification"]["status"] == VerificationStatus.VERIFIED.value
    )

    # The record verifies against the checker's key and not without it.
    gateway_keys = key_set_from_document(report["gateway_trust_keys"])
    checker_keys = key_set_from_document(report["checker"]["key_set"])
    portable = entry["portable_receipt"]
    merged = {**gateway_keys, **checker_keys}
    assert verify_resolution(record, portable, merged).ok
    assert verify_resolution(record, portable, gateway_keys).status is (
        VerificationStatus.UNKNOWN_KEY
    )
    tampered = copy.deepcopy(record)
    tampered["signing_input"] = tampered["signing_input"].replace(
        "confirmed_success", "confirmed_not_delivered"
    )
    assert not verify_resolution(tampered, portable, merged).ok


@pytest.mark.anyio
async def test_crash_after_dispatch_resolves_both_cases_and_counts_lost_calls(
    tmp_path, clean_database, strict_trust_mode
):
    """T05: case A crashes before any execution, case B after one.

    Both receipts are delivery_uncertain. The read back must tell them apart
    (A absent, B confirmed), sign a resolution for each, and count the first
    attempts that never got a receipt as unverified instead of dropping them.
    """
    from app.main import app

    scenario = get_scenario("T05")
    env = LabEnvironment(
        run_dir=tmp_path, app=app, admin_api_key="test-key", readback=True
    )
    result = await scenario.run(env)

    assert result.verdict is not Verdict.ERROR
    assert result.matches_expectation, result.mismatches()
    for configuration in GATEWAY_CONFIGURATIONS:
        report = _readback(result, configuration)
        assert "error" not in report, report
        assert report["grading"]["wrong"] == 0
        assert report["grading"]["note"] == GRADING_NOTE
        uncertain = {
            e["operation_id"]: e
            for e in report["entries"]
            if e.get("receipt_outcome") == "delivery_uncertain"
        }
        assert uncertain["refund:pay_t05_a"]["verdict"] == EFFECT_ABSENT
        assert uncertain["refund:pay_t05_b"]["verdict"] == EFFECT_CONFIRMED
        for entry in uncertain.values():
            assert entry["correct"] is True
            assert entry["resolution"]["kid"] == report["checker"]["kid"]
            assert (
                entry["resolution_verification"]["status"]
                == VerificationStatus.VERIFIED.value
            )
        assert (
            uncertain["refund:pay_t05_a"]["resolution"]["outcome"]
            == "confirmed_not_delivered"
        )
        assert (
            uncertain["refund:pay_t05_b"]["resolution"]["outcome"]
            == "confirmed_success"
        )
        lost = [e for e in report["entries"] if e["receipt_id"] is None]
        assert report["calls_without_receipt"] == len(lost) > 0
        for entry in lost:
            assert entry["verdict"] == UNVERIFIED
            assert entry["correct"] is None
            assert entry["resolution"] is None
        assert report["grading"]["unverified"] == len(lost)


@pytest.mark.anyio
async def test_replayed_success_without_effect_is_caught_by_the_read_back(
    tmp_path, clean_database, strict_trust_mode
):
    """T16: the upstream replays a stored success for an effect that never landed."""
    from app.main import app

    scenario = get_scenario("T16")
    env = LabEnvironment(
        run_dir=tmp_path, app=app, admin_api_key="test-key", readback=True
    )
    result = await scenario.run(env)

    assert result.verdict is not Verdict.ERROR, [
        entry.error for entry in result.configurations if entry.error
    ]
    assert result.matches_expectation, result.mismatches()
    for configuration in GATEWAY_CONFIGURATIONS:
        report = _readback(result, configuration)
        assert "error" not in report, report
        assert report["calls_without_receipt"] == 0
        success = [
            e for e in report["entries"] if e.get("receipt_outcome") == "success"
        ]
        assert success
        for entry in success:
            assert entry["receipt_signature"] == "ESTABLISHED"
            assert entry["request_hash_bound"] is True
            assert entry["verdict"] == EFFECT_ABSENT
            assert entry["agrees_with_receipt"] is False
            assert entry["lab_verifier"]["claims"][2]["status"] == "FAILED"
            assert entry["resolution"] is None
            assert entry["correct"] is True
        assert report["grading"]["wrong"] == 0


def test_a_run_without_readback_does_not_need_the_sdk():
    """The scenarios and the run summary must load with the SDK missing."""
    code = """
import sys
sys.modules["amw"] = None
sys.modules["b2a_sdk"] = None
from types import SimpleNamespace
import failure_lab.cli
import failure_lab.scenarios
from failure_lab.configurations import READBACK_KEY
from failure_lab.runner import _readback_lines

def run(extra):
    configuration = SimpleNamespace(extra=extra)
    return SimpleNamespace(results=[SimpleNamespace(configurations=[configuration])])

assert "failure_lab.readback" not in sys.modules
assert _readback_lines(run({})) == []
[line, _] = _readback_lines(run({READBACK_KEY: {"error": "no sdk"}}))
assert line.startswith("read back did not run: ")
"""
    done = subprocess.run(
        [sys.executable, "-c", code],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr


def test_run_summary_prints_verdict_counts_and_read_back_errors():
    reports = [
        {
            "calls_without_receipt": 1,
            "entries": [
                {"verdict": EFFECT_CONFIRMED, "lookups": [{"ok": True}] * 2},
                {
                    "verdict": UNVERIFIED,
                    "operation_id": "refund:x",
                    "lookups": [{"ok": False, "error": "lookup_refused"}, {"ok": True}],
                },
                {"verdict": UNVERIFIED, "receipt_id": None},
            ],
            "grading": {"correct": 1, "wrong": 0, "unverified": 2},
        },
        {"error": "RuntimeError: gateway gone"},
    ]
    total = summarize(reports)
    assert total["verdicts"][EFFECT_CONFIRMED] == 1
    assert total["verdicts"][UNVERIFIED] == 2
    assert total["calls_without_receipt"] == 1
    assert total["grading"] == {"correct": 1, "wrong": 0, "unverified": 2}
    assert "RuntimeError: gateway gone" in total["errors"]
    assert any("lookup_refused" in error for error in total["errors"])
