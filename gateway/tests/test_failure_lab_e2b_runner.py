"""Exercise the runner and its exit codes without starting a lab or sandbox."""

import json
import runpy
import signal
import subprocess
import threading
import time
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


def test_default_sandbox_timeout_covers_oom_retry():
    runner = runpy.run_path(str(RUNNER))
    command = runner["DEFAULT_COMMAND_TIMEOUT_S"]
    retries = runner["OOM_COMMAND_RETRIES"]
    assert runner["DEFAULT_SANDBOX_TIMEOUT_S"] == ((2 + retries) * command) + 60


class _FakeSandbox:
    def __init__(self, sandbox_id: str, kills: list[str]) -> None:
        self.sandbox_id = sandbox_id
        self._kills = kills

    def kill(self) -> None:
        self._kills.append(self.sandbox_id)


def test_second_signal_between_flag_and_thread_still_kills(monkeypatch):
    """Two back-to-back shutdown requests must still run the kill pass.

    On the buggy path, _begin_shutdown set _KILL_PASS_STARTED and then started
    a cleanup thread. A second signal between those steps saw the flag and
    returned; if the first Thread.start never resumed, tracked sandboxes leaked.
    With the fix, the handler only wakes a startup watcher. Simulate the race by
    delivering a second shutdown as soon as the kill pass begins, and assert
    every tracked sandbox is still killed exactly once.
    """
    runner = runpy.run_path(str(RUNNER))
    kills: list[str] = []
    for sandbox_id in ("sbx-a", "sbx-b"):
        runner["_LIVE_SANDBOXES"].add(_FakeSandbox(sandbox_id, kills))

    real_kill = runner["_kill_live_sandboxes"]
    injected = {"done": False}

    def _kill_with_second_signal(*args, **kwargs):
        if not injected["done"]:
            injected["done"] = True
            # Second SIGTERM/SIGINT while the first kill pass is starting.
            runner["_begin_shutdown"]()
        return real_kill(*args, **kwargs)

    # runpy.run_path returns a shallow copy; patch the function's real globals.
    monkeypatch.setitem(
        runner["_shutdown_watcher"].__globals__,
        "_kill_live_sandboxes",
        _kill_with_second_signal,
    )
    runner["_install_signal_handlers"]()
    try:
        runner["_begin_shutdown"]()

        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and sorted(kills) != ["sbx-a", "sbx-b"]:
            time.sleep(0.01)
        assert sorted(kills) == ["sbx-a", "sbx-b"]
        assert kills.count("sbx-a") == 1
        assert kills.count("sbx-b") == 1
        assert runner["_KILL_PASS_STARTED"].is_set()
        assert injected["done"] is True
    finally:
        runner["_stop_shutdown_watcher"]()


def test_signal_handler_does_not_start_threads_or_take_locks(monkeypatch):
    """Handler must stay async-signal-safe: no Thread.start, no lock acquire."""
    runner = runpy.run_path(str(RUNNER))
    runner["_install_signal_handlers"]()
    try:
        handler = signal.getsignal(signal.SIGTERM)
        assert callable(handler)

        thread_names: list[str] = []
        real_start = threading.Thread.start

        def _track_start(self, *args, **kwargs):
            thread_names.append(self.name)
            return real_start(self, *args, **kwargs)

        monkeypatch.setattr(threading.Thread, "start", _track_start)
        lock = runner["_LIVE_SANDBOXES_LOCK"]
        assert lock.acquire(blocking=False)

        done = threading.Event()
        raised: list[BaseException] = []

        def _call_handler() -> None:
            try:
                handler(signal.SIGTERM, None)
            except SystemExit as exc:
                raised.append(exc)
            finally:
                done.set()

        try:
            caller = threading.Thread(target=_call_handler, name="handler-caller")
            # Use real start so tracking does not recurse on the caller thread.
            real_start(caller)
            assert done.wait(timeout=2.0), "signal handler hung while lock held"
        finally:
            lock.release()

        assert any(isinstance(exc, SystemExit) for exc in raised)
        assert "e2b-kill-pass" not in thread_names
    finally:
        runner["_stop_shutdown_watcher"]()


def test_double_shutdown_request_runs_kill_pass_once():
    """Install watcher, request shutdown twice, every sandbox is killed once."""
    runner = runpy.run_path(str(RUNNER))
    kills: list[str] = []
    for sandbox_id in ("sbx-1", "sbx-2", "sbx-3"):
        runner["_LIVE_SANDBOXES"].add(_FakeSandbox(sandbox_id, kills))

    runner["_install_signal_handlers"]()
    try:
        runner["_begin_shutdown"]()
        runner["_begin_shutdown"]()

        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and sorted(kills) != [
            "sbx-1",
            "sbx-2",
            "sbx-3",
        ]:
            time.sleep(0.01)
        assert sorted(kills) == ["sbx-1", "sbx-2", "sbx-3"]
        assert kills.count("sbx-1") == 1
        assert kills.count("sbx-2") == 1
        assert kills.count("sbx-3") == 1
    finally:
        runner["_stop_shutdown_watcher"]()


def test_normal_exit_unblocks_signal_watcher():
    """Closing the wakeup pipe must let the non-daemon watcher exit promptly."""
    runner = runpy.run_path(str(RUNNER))
    runner["_install_signal_handlers"]()
    watchers = [t for t in threading.enumerate() if t.name == "e2b-signal-watcher"]
    try:
        assert len(watchers) == 1
        runner["_stop_shutdown_watcher"]()
        watchers[0].join(timeout=2.0)
        assert not watchers[0].is_alive()
    finally:
        runner["_stop_shutdown_watcher"]()
        for watcher in watchers:
            watcher.join(timeout=2.0)


def test_die_after_install_unblocks_signal_watcher():
    """die() after install must stop the watcher so exit 2 cannot hang."""
    runner = runpy.run_path(str(RUNNER))
    runner["_install_signal_handlers"]()
    watchers = [t for t in threading.enumerate() if t.name == "e2b-signal-watcher"]
    try:
        assert len(watchers) == 1
        with pytest.raises(SystemExit) as exc_info:
            runner["die"]("forced failure after install", code=2)
        assert exc_info.value.code == 2
        watchers[0].join(timeout=2.0)
        assert not watchers[0].is_alive()
    finally:
        runner["_stop_shutdown_watcher"]()
        for watcher in watchers:
            watcher.join(timeout=2.0)
