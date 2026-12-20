"""Exercise the runner and its exit codes without starting a lab or sandbox."""

import errno
import io
import json
import os
import runpy
import signal
import subprocess
import sys
import tarfile
import threading
import time
import types
from http import HTTPStatus
from pathlib import Path

import pytest

RUNNER = Path(__file__).resolve().parents[2] / "scripts/e2b/run_failure_tests"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )


def _crafted_repo_with_pack_symlink_to_credentials(tmp_path: Path) -> Path:
    """Build a monorepo where sdk/python is a committed symlink to credentials/.

    That layout is the High finding from #497: path.resolve() archives the
    filtered directory, then renaming to sdk/python/ drops the filtered name
    from the tar member so the secret filter never sees it.
    """
    root = tmp_path / "repo"
    (root / "credentials").mkdir(parents=True)
    (root / "credentials" / "leak.txt").write_text(
        "secret-material\n", encoding="utf-8"
    )
    scenarios = root / "gateway" / "failure_lab" / "scenarios"
    scenarios.mkdir(parents=True)
    (scenarios / "t01.py").write_text('test_id = "T01"\n', encoding="utf-8")
    (root / "sdk").mkdir(parents=True)
    (root / "sdk" / "python").symlink_to("../credentials")
    _git(root, "init")
    _git(root, "config", "user.email", "sel-679@example.com")
    _git(root, "config", "user.name", "SEL-679")
    _git(root, "add", "-A")
    _git(root, "commit", "-m", "crafted symlink pack path")
    return root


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

        monkeypatch.setitem(runner["main"].__globals__, "_local_command", replay)
        code = runner["main"](["--dry-run", "--test", test_id])
        output = capsys.readouterr().out
        row = next(line for line in output.splitlines() if line.startswith(test_id))
        return code, row.split()[2:5], output

    return invoke


def test_expected_failure_is_visible_even_when_runner_passes(dry_run):
    row = {"test_id": "T04", "verdict": "FAIL", "matches_expectation": True}
    code, fields, output = dry_run("T04", {"scenarios": [row], "exit_status": 0}, 0)
    assert code == 0
    assert fields == ["FAIL", "yes", "PASS"]
    assert "same key safe to retry" in output
    assert "0 PASS, 1 FAIL" in output
    assert "1 passed, 0 failed" in output


def test_t06_reports_the_limits_of_the_default_guard(dry_run):
    row = {"test_id": "T06", "verdict": "PASS", "matches_expectation": True}
    code, fields, output = dry_run("T06", {"scenarios": [row], "exit_status": 0}, 0)
    assert code == 0
    assert fields == ["PASS", "yes", "PASS"]
    for limit in ("new permits", "opt-outs", "altered payloads"):
        assert limit in output.lower()


@pytest.mark.parametrize(
    ("test_id", "verdict"), [("T03", "FAIL"), ("T06", "PASS"), ("T06", "FAIL")]
)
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


@pytest.mark.parametrize(
    "timeouts",
    [["--command-timeout", "100000"], ["--sandbox-timeout", "1"]],
)
def test_list_ignores_sandbox_timeout_check(monkeypatch, capsys, timeouts):
    runner = runpy.run_path(str(RUNNER))
    monkeypatch.delenv("E2B_API_KEY", raising=False)
    assert runner["main"](["--list", "--test", "T03", *timeouts]) == 0
    output = capsys.readouterr().out
    assert any(line.startswith("T03") for line in output.splitlines())
    assert "1 scenario(s)" in output


@pytest.mark.parametrize(
    "timeouts",
    [["--command-timeout", "100000"], ["--sandbox-timeout", "1"]],
)
def test_real_run_still_rejects_short_sandbox_timeout(monkeypatch, capsys, timeouts):
    runner = runpy.run_path(str(RUNNER))
    monkeypatch.delenv("E2B_API_KEY", raising=False)
    with pytest.raises(SystemExit) as excinfo:
        runner["main"](["--test", "T03", *timeouts])
    assert excinfo.value.code not in (0, None)
    assert "--sandbox-timeout must cover" in capsys.readouterr().err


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


def test_payload_refuses_pack_path_symlink_to_filtered_directory(tmp_path, capsys):
    """A pack-path symlink into credentials/ must refuse, not rename-and-upload.

    Fails on the buggy builder: it resolves sdk/python -> credentials, archives
    that tree, renames members to sdk/python/, and the basename filter never
    sees "credentials". The fix refuses symlink pack paths (and filters the
    committed git path before renaming).
    """
    runner = runpy.run_path(str(RUNNER))
    root = _crafted_repo_with_pack_symlink_to_credentials(tmp_path)
    layout = runner["LabLayout"](
        repo_root=root,
        work_dir=root / "gateway",
        style="monorepo",
        pack_paths=(root / "gateway", root / "sdk" / "python"),
    )

    with pytest.raises(SystemExit) as excinfo:
        runner["build_payload_tarball"](layout)

    assert excinfo.value.code == 2
    err = capsys.readouterr().err
    assert "symlink" in err.lower()
    assert "leak.txt" not in err


def test_sensitive_filter_matches_committed_path_not_only_renamed_member():
    """Document the rename bypass: credentials/ is filtered, sdk/python/ is not."""
    runner = runpy.run_path(str(RUNNER))
    assert runner["_is_sensitive_payload_path"]("credentials/leak.txt") is True
    assert runner["_is_sensitive_payload_path"]("sdk/python/leak.txt") is False


def test_payload_filters_committed_git_path_before_rename(tmp_path, monkeypatch):
    """Filter the committed git path before renaming into the tar member.

    Replays the old resolve-through-symlink archive shape: committed path
    credentials/leak.txt would be renamed to sdk/python/leak.txt. Filtering
    only the renamed member lets it through; filtering repo_rel excludes it.
    """
    runner = runpy.run_path(str(RUNNER))
    root = tmp_path / "repo"
    (root / "gateway" / "failure_lab" / "scenarios").mkdir(parents=True)
    (root / "gateway" / "failure_lab" / "scenarios" / "t01.py").write_text(
        'test_id = "T01"\n', encoding="utf-8"
    )
    (root / "sdk" / "python").mkdir(parents=True)
    (root / "sdk" / "python" / "ok.py").write_text("ok\n", encoding="utf-8")
    (root / "credentials").mkdir()
    (root / "credentials" / "leak.txt").write_text(
        "secret-material\n", encoding="utf-8"
    )
    _git(root, "init")
    _git(root, "config", "user.email", "sel-679@example.com")
    _git(root, "config", "user.name", "SEL-679")
    _git(root, "add", "-A")
    _git(root, "commit", "-m", "filter before rename fixture")

    def fake_committed(repo_root: Path, path: Path):
        # Match the buggy builder: archive the resolved credentials tree while
        # the pack path / arcname stay sdk/python.
        abs_path = path if path.is_absolute() else repo_root / path
        if abs_path.name == "python" and abs_path.parent.name == "sdk":
            return [("credentials/leak.txt", 0o644, b"secret-material\n")]
        if abs_path.name == "gateway":
            return [
                (
                    "gateway/failure_lab/scenarios/t01.py",
                    0o644,
                    b'test_id = "T01"\n',
                )
            ]
        return []

    monkeypatch.setitem(
        runner["build_payload_tarball"].__globals__,
        "_committed_files",
        fake_committed,
    )
    refuse = runner.get("_pack_path_traverses_symlink")
    if refuse is not None:
        monkeypatch.setitem(
            runner["build_payload_tarball"].__globals__,
            "_pack_path_traverses_symlink",
            lambda *_args, **_kwargs: False,
        )

    layout = runner["LabLayout"](
        repo_root=root,
        work_dir=root / "gateway",
        style="monorepo",
        pack_paths=(root / "gateway", root / "sdk" / "python"),
    )
    payload = runner["build_payload_tarball"](layout)
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
        names = archive.getnames()
    assert not any(name.endswith("leak.txt") for name in names), names
    assert not any("credentials" in name for name in names), names
    assert "gateway/failure_lab/scenarios/t01.py" in names


@pytest.mark.parametrize(
    "outcome",
    [
        "normal",
        "cancel",
        "configure_failure",
        "start_failure",
        "interrupt_before",
        "interrupt_after",
    ],
)
def test_watcher_releases_pipe_and_restores_signal_state(monkeypatch, outcome):
    runner = runpy.run_path(str(RUNNER))
    handlers = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGINT)}
    pipe = os.pipe()
    monkeypatch.setattr(os, "pipe", lambda: pipe)

    def unexpected_wakeup(*args, **kwargs):
        pytest.fail("the runner must leave an embedding event loop's wakeup fd alone")

    monkeypatch.setattr(signal, "set_wakeup_fd", unexpected_wakeup)
    start = threading.Thread.start

    def fail_start(thread):
        if outcome == "start_failure":
            raise RuntimeError("unable to start watcher")
        if outcome == "interrupt_after":
            start(thread)
        raise KeyboardInterrupt

    def fail_configure(*args):
        raise OSError("unable to configure pipe")

    try:
        if outcome == "configure_failure":
            monkeypatch.setattr(os, "set_blocking", fail_configure)
            with pytest.raises(OSError, match="unable to configure pipe"):
                runner["_install_signal_handlers"]()
        elif outcome in ("start_failure", "interrupt_before", "interrupt_after"):
            monkeypatch.setattr(threading.Thread, "start", fail_start)
            error = RuntimeError if outcome == "start_failure" else KeyboardInterrupt
            with pytest.raises(error):
                runner["_install_signal_handlers"]()
        else:
            runner["_install_signal_handlers"]()
            runner["_install_signal_handlers"]()
            if outcome == "cancel":
                runner["_begin_shutdown"]()
        runner["_stop_shutdown_watcher"]()
        runner["_stop_shutdown_watcher"]()
        assert not any(t.name == "e2b-signal-watcher" for t in threading.enumerate())
        for fd in pipe:
            with pytest.raises(OSError, match=f"Errno {errno.EBADF}"):
                os.fstat(fd)
        assert runner["_SHUTTING_DOWN"].is_set() is (outcome == "cancel")
        assert all(signal.getsignal(sig) == orig for sig, orig in handlers.items())
    finally:
        runner["_stop_shutdown_watcher"]()
        for sig, orig in handlers.items():
            signal.signal(sig, orig)


def test_shutdown_does_not_start_another_command(monkeypatch):
    runner = runpy.run_path(str(RUNNER))
    runner["_SHUTTING_DOWN"].set()
    layout = runner["resolve_layout"](RUNNER.parents[2])
    scenario = runner["discover_scenarios"](layout)[0]

    def unexpected(*args, **kwargs):
        pytest.fail("a worker launched a command after cancellation")

    monkeypatch.setattr(subprocess, "Popen", unexpected)
    result = runner["run_local"](layout, scenario, 30)
    assert result.status == "ERROR"
    assert "cancel" in result.error


def test_local_command_drains_both_pipes_across_shutdown_checks(tmp_path):
    runner = runpy.run_path(str(RUNNER))
    command = [
        sys.executable,
        "-c",
        "import sys, time; print('first', flush=True); time.sleep(0.5); "
        "print('last'); print('message', file=sys.stderr); sys.exit(3)",
    ]
    result = runner["_local_command"](command, cwd=tmp_path, timeout=5)
    assert result.returncode == 3
    assert result.stdout == "first\nlast\n"
    assert result.stderr == "message\n"


@pytest.mark.parametrize("timeout", ["0", "-1"])
def test_command_timeout_must_be_positive_except_for_list(timeout, monkeypatch):
    runner = runpy.run_path(str(RUNNER))
    args = ["--test", "T01", "--command-timeout", timeout]
    assert runner["main"](["--list", *args]) == 0

    def unexpected(*args, **kwargs):
        pytest.fail("invalid timeout reached execution")

    monkeypatch.setitem(
        runner["main"].__globals__, "_install_signal_handlers", unexpected
    )
    with pytest.raises(SystemExit) as exc:
        runner["main"](["--dry-run", *args])
    assert exc.value.code == 2
