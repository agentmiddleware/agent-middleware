"""Exercise the runner and its exit codes without starting a lab or sandbox."""

import json
import runpy
import subprocess
import sys
import types
from http import HTTPStatus
from pathlib import Path

import pytest

RUNNER = Path(__file__).resolve().parents[2] / "scripts/e2b/run_failure_tests"


@pytest.fixture
def dry_run(monkeypatch, capsys):
    runner = runpy.run_path(str(RUNNER))
    monkeypatch.delenv("E2B_API_KEY", raising=False)
    monkeypatch.setitem(
        runner["main"].__globals__, "_install_signal_handlers", lambda: None
    )

    def invoke(test_id, document, returncode):
        def replay(command, **kwargs):
            assert command[command.index("--test") + 1] == test_id
            return subprocess.CompletedProcess(
                command, returncode, json.dumps(document), ""
            )

        monkeypatch.setattr(subprocess, "run", replay)
        code = runner["main"](["--dry-run", "--test", test_id])
        output = capsys.readouterr().out
        row = next(line for line in output.splitlines() if line.startswith(test_id))
        return code, row.split()[2:5], output

    return invoke


@pytest.mark.parametrize(
    ("test_id", "explanation"),
    [("T04", "same key safe to retry"), ("T06", "second charge")],
)
def test_expected_failure_is_visible_even_when_runner_passes(
    dry_run, test_id, explanation
):
    row = {"test_id": test_id, "verdict": "FAIL", "matches_expectation": True}
    code, fields, output = dry_run(test_id, {"scenarios": [row], "exit_status": 0}, 0)
    assert code == 0
    assert fields == ["FAIL", "yes", "PASS"]
    assert explanation in output
    assert "0 PASS, 1 FAIL" in output
    assert "1 passed, 0 failed" in output


@pytest.mark.parametrize(("test_id", "verdict"), [("T03", "FAIL"), ("T06", "PASS")])
@pytest.mark.parametrize("returncode", [0, 1])
def test_divergence_keeps_verdict_and_fails_runner(
    dry_run, test_id, verdict, returncode
):
    row = {"test_id": test_id, "verdict": verdict, "matches_expectation": False}
    code, fields, output = dry_run(
        test_id, {"scenarios": [row], "exit_status": 1}, returncode
    )
    assert code == 1
    assert fields == [verdict, "no", "FAIL"]
    assert "0 passed, 1 failed" in output
    assert "second charge" not in output


def test_failed_process_cannot_turn_a_matching_report_into_a_pass(dry_run):
    row = {"test_id": "T03", "verdict": "PASS", "matches_expectation": True}
    code, fields, _ = dry_run("T03", {"scenarios": [row], "exit_status": 0}, 1)
    assert code == 1
    assert fields == ["PASS", "yes", "FAIL"]


def test_missing_report_has_no_observed_verdict(dry_run):
    code, fields, _ = dry_run("T03", {}, 0)
    assert code == 1
    assert fields == ["unavailable", "unknown", "FAIL"]


def test_killed_process_reports_exit_code_instead_of_missing_report(dry_run):
    code, fields, output = dry_run("T01", {}, 137)
    assert code == 1
    assert fields == ["unavailable", "unknown", "FAIL"]
    assert "command exited with status 137" in output
    assert "out of memory" in output


def test_nonzero_exit_without_report_prefers_exit_status(dry_run):
    code, fields, output = dry_run("T03", {}, 1)
    assert code == 1
    assert fields == ["unavailable", "unknown", "FAIL"]
    assert "command exited with status 1" in output
    assert "no scenario report" not in output


def test_command_result_helpers_match_oom_contract():
    runner = runpy.run_path(str(RUNNER))
    status, matches, verdict, error = runner["_command_result"](None, "T01", 137)
    assert status == "FAIL"
    assert matches is None
    assert verdict is None
    assert error == (
        "command exited with status 137 "
        "(likely out of memory; process received SIGKILL)"
    )
    assert runner["_should_retry_oom"](137, 0) is True
    assert runner["_should_retry_oom"](137, 1) is False
    assert runner["_should_retry_oom"](1, 0) is False
    assert runner["_exit_status_error"](1) == "command exited with status 1"


def test_report_diagnostic_survives_nonzero_exit(dry_run):
    document = {
        "scenarios": [
            {"test_id": "T99", "verdict": "PASS", "matches_expectation": True}
        ],
        "exit_status": 0,
    }
    code, fields, output = dry_run("T03", document, 1)
    assert code == 1
    assert fields == ["unavailable", "unknown", "FAIL"]
    assert "report is for T99, expected T03" in output
    assert "command exited with status 1" in output


@pytest.fixture
def create_twice(monkeypatch):
    """Run two scenarios against one slot with a Sandbox.create that raises."""
    runner = runpy.run_path(str(RUNNER))

    class SandboxException(Exception):
        def __init__(self, *args, status_code=None):
            super().__init__(*args)
            self.status_code = status_code

    class TimeoutException(SandboxException):
        pass

    class InvalidArgumentException(SandboxException):
        pass

    class AuthenticationException(Exception):
        pass

    class Sandbox:
        fault = None
        calls = 0

        @classmethod
        def create(cls, **kwargs):
            cls.calls += 1
            raise cls.fault

    sdk = types.ModuleType("e2b")
    sdk.Sandbox = Sandbox
    sdk.SandboxException = SandboxException
    sdk.TimeoutException = TimeoutException
    sdk.InvalidArgumentException = InvalidArgumentException
    sdk.AuthenticationException = AuthenticationException
    monkeypatch.setitem(sys.modules, "e2b", sdk)

    def invoke(make_fault):
        Sandbox.fault = make_fault(sdk)
        runner["_init_slots"](1)
        scenario = runner["Scenario"]("T01", "title", "tier", RUNNER)
        results = [
            runner["run_in_e2b"](
                None,
                scenario,
                b"",
                sandbox_timeout_s=60,
                command_timeout_s=60,
                api_key="injected-key",
            )
            for _ in range(2)
        ]
        return [result.error for result in results], Sandbox.calls

    return invoke


@pytest.mark.parametrize(
    "make_fault",
    [
        lambda sdk: sdk.AuthenticationException("401: Unauthorized"),
        lambda sdk: sdk.InvalidArgumentException("bad idempotency key"),
    ],
    ids=["authentication", "invalid-argument"],
)
def test_refused_create_releases_the_sandbox_slot(create_twice, make_fault):
    errors, calls = create_twice(make_fault)
    assert calls == 2
    assert errors[0] == errors[1]
    assert "no free sandbox slot" not in errors[1]


@pytest.mark.parametrize(
    "make_fault",
    [
        lambda sdk: sdk.TimeoutException("request timed out"),
        lambda sdk: sdk.TimeoutException(
            "request timed out", status_code=HTTPStatus.BAD_REQUEST
        ),
        lambda sdk: ConnectionResetError("connection reset by peer"),
        # The SDK sets status_code to an http.HTTPStatus, so the fakes do too.
        lambda sdk: sdk.SandboxException(
            "400: bad template", status_code=HTTPStatus.BAD_REQUEST
        ),
        lambda sdk: sdk.SandboxException(
            "404: no template", status_code=HTTPStatus.NOT_FOUND
        ),
        lambda sdk: sdk.SandboxException(
            "500: internal", status_code=HTTPStatus.INTERNAL_SERVER_ERROR
        ),
        lambda sdk: sdk.SandboxException(
            "429: rate limit", status_code=HTTPStatus.TOO_MANY_REQUESTS
        ),
        lambda sdk: sdk.SandboxException("request failed"),
        lambda sdk: RuntimeError("Body of the request is None"),
    ],
    ids=[
        "timeout",
        "timeout-with-status",
        "connection-reset",
        "status-400",
        "status-404",
        "status-500",
        "status-429",
        "no-status",
        "unknown-type",
    ],
)
def test_create_with_unknown_outcome_keeps_the_sandbox_slot(create_twice, make_fault):
    errors, calls = create_twice(make_fault)
    assert calls == 1
    assert errors[1] == "no free sandbox slot: earlier sandboxes could not be killed"


def test_default_sandbox_timeout_covers_oom_retry():
    runner = runpy.run_path(str(RUNNER))
    command = runner["DEFAULT_COMMAND_TIMEOUT_S"]
    retries = runner["OOM_COMMAND_RETRIES"]
    assert runner["DEFAULT_SANDBOX_TIMEOUT_S"] == ((2 + retries) * command) + 60
