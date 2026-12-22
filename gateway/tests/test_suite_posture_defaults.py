"""Pin the gap between the default test posture and production posture.

The default suite runs permissive on purpose (legacy unpermitted MCP
allowed, no rate limits) so old tests exercise MCP paths without permits.
That means "all tests pass" overstates production readiness unless three
things stay true: production defaults stay strict, the strict-mode CI run
keeps content, and the Postgres concurrency CI job keeps existing. This
test fails loudly if any of those drift.
"""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
CI_WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"


def test_suite_trust_defaults_are_permissive_while_production_is_strict():
    """The suite opts out of strict mode; production must not follow it."""
    from app.core.config import Settings

    assert os.environ.get("TRUST_MODE_ENABLED") == "false"
    assert os.environ.get("ALLOW_LEGACY_UNPERMITTED_MCP") == "true"
    assert Settings.model_fields["TRUST_MODE_ENABLED"].default is True
    assert Settings.model_fields["ALLOW_LEGACY_UNPERMITTED_MCP"].default is False


def test_suite_rate_limit_is_disabled_while_production_limits():
    """The suite default removes throttling; production keeps 120/min.

    Real limit behavior is covered only by tests that build their own
    middleware (test_runtime_degradation, test_rate_limit_threshold), so
    this pin keeps the exemption from leaking into production config.
    """
    from app.core.config import Settings

    assert os.environ.get("RATE_LIMIT_PER_MINUTE") == "1000000"
    assert Settings.model_fields["RATE_LIMIT_PER_MINUTE"].default == 120


def test_strict_mode_ci_run_has_content():
    """The production_trust CI run must keep proving the strict posture."""
    posture = (
        Path(__file__).resolve().parent / "test_production_trust_posture.py"
    ).read_text()
    strict_tests = posture.count("pytest.mark.production_trust")
    assert strict_tests >= 5, (
        f"only {strict_tests} production_trust marks left; the strict-mode "
        f"CI run is losing coverage"
    )
    workflow = CI_WORKFLOW.read_text()
    assert "TRUST_MODE_ENABLED=true" in workflow
    assert "ALLOW_LEGACY_UNPERMITTED_MCP=false" in workflow


def test_postgres_proof_ci_jobs_exist():
    """Real database and crash coverage must execute in required CI."""
    workflow = CI_WORKFLOW.read_text()
    assert "postgres-concurrency" in workflow
    assert "postgres-proofs" in workflow
    assert 'CI_STRICT: "1"' in workflow
    assert "RUN_POSTGRES_CONCURRENCY_TESTS" in workflow
    assert "test_action_postgres.py" in workflow
    assert "test_mcp_postgres_multiprocess.py" in workflow
    assert "test_action_multiprocess.py" in workflow
    assert "Prove gated tests actually ran" in workflow


def test_postgres_trust_regressions_run_in_proofs():
    """The asyncpg trust loop and concurrent accounting must not skip in CI."""
    workflow = CI_WORKFLOW.read_text()
    assert "TEST_POSTGRES_URL" in workflow
    assert "test_postgres_datetime_binding.py" in workflow
    assert (
        "test_security_fuzz_battery.py::test_rapid_fire_invokes_all_accounted"
        in workflow
    )
    assert "RUN_POSTGRES_CONCURRENCY_TESTS" in workflow
    assert "proof-logs-accounting" in workflow


def test_unsigned_refund_suites_run_together_on_postgres():
    """Both suites must share the migrated database and pooled connection loop."""
    import yaml

    steps = yaml.safe_load(CI_WORKFLOW.read_text())["jobs"]["postgres-proofs"]["steps"]
    (proof,) = [
        step
        for step in steps
        if "tests/test_refund_reconciliation_unsigned.py" in step.get("run", "")
    ]
    assert proof["env"]["DATABASE_URL"].startswith("postgresql+asyncpg://")
    command = proof["run"]
    assert "tests/test_unsigned_pending_refund_followups.py" in command
    assert "asyncio_default_fixture_loop_scope=session" in command
    assert "asyncio_default_test_loop_scope=session" in command
    assert "proof-logs-refunds.txt" in command
    (gate,) = [
        step["run"] for step in steps if "proof_log_gate.py" in step.get("run", "")
    ]
    assert "refunds" in gate


def test_trust_release_gate_contributes_to_required_ci_result():
    """Trust checks block CI when they run and fail, with path skips preserved."""
    import json
    import subprocess

    import yaml

    jobs = yaml.safe_load(CI_WORKFLOW.read_text())["jobs"]
    gate = jobs["trust_release_gate"]
    assert gate["name"] == "Trust release gate"
    assert "needs.detect.outputs.gateway == 'true'" in gate["if"]
    assert "needs.detect.outputs.shared == 'true'" in gate["if"]

    release, latency = [step for step in gate["steps"] if "run" in step]
    assert release["run"] == "scripts/trust_release_gate.sh"
    assert release["env"]["UV_PYTHON"] == "3.12"
    assert latency["env"]["ACP_CHECKOUT_MEDIAN_BUDGET_S"] == "0.045"
    assert (
        "tests/test_acp_bridge.py::test_acp_checkout_end_to_end_latency_budget"
        in latency["run"]
    )

    aggregate = jobs["ci-result"]
    assert "trust_release_gate" in aggregate["needs"]
    assert "gateway-image-smoke" in aggregate["needs"]
    (step,) = aggregate["steps"]
    assert step["env"]["RESULTS"] == "${{ toJSON(needs.*.result) }}"
    for result, expected in (
        ("success", 0),
        ("skipped", 0),
        ("failure", 1),
        ("cancelled", 1),
    ):
        completed = subprocess.run(
            ["bash", "-c", step["run"]],
            env={
                **os.environ,
                "RESULTS": json.dumps(
                    {"lint": "success", "trust_release_gate": result}
                ),
            },
            capture_output=True,
            check=False,
        )
        assert completed.returncode == expected, completed.stderr

    makefile = (ROOT / "gateway" / "Makefile").read_text()
    assert "\ncheck-railway-iac:" in makefile
