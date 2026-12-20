"""Real process trees, with no uv, account or provider involved."""

import os
import runpy
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

RUNNER = Path(__file__).resolve().parents[2] / "scripts/e2b/run_failure_tests"
pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX process groups")


def _tree_command(folder: Path) -> list[str]:
    # The grandchild holds the pipe open and ignores graceful termination.
    child = """
from pathlib import Path
import fcntl, signal, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
held = open("held", "w")
fcntl.flock(held, fcntl.LOCK_EX)
Path('started').touch()
time.sleep(1.8)
Path('orphan').touch()
"""
    parent = f"""
import subprocess, sys
subprocess.run([sys.executable, "-c", {child!r}], check=True)
"""
    return [sys.executable, "-c", parent]


def _assert_grandchild_released_lock(tmp_path):
    import fcntl

    with (tmp_path / "held").open("r+") as handle:
        deadline = time.monotonic() + 1
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    pytest.fail("the grandchild still holds the lock")
                time.sleep(0.01)


def test_timeout_stops_process_tree(tmp_path):
    runner = runpy.run_path(str(RUNNER))
    with pytest.raises(subprocess.TimeoutExpired):
        runner["_local_command"](_tree_command(tmp_path), cwd=tmp_path, timeout=1)
    assert (tmp_path / "started").is_file()
    _assert_grandchild_released_lock(tmp_path)
    time.sleep(1.9)
    assert not (tmp_path / "orphan").exists()


def test_timeout_keeps_bounded_partial_stdout(tmp_path, monkeypatch):
    runner = runpy.run_path(str(RUNNER))
    layout = runner["LabLayout"](tmp_path, tmp_path, "monorepo", ())
    scenario = runner["Scenario"]("T01", "timeout", "fast", RUNNER)
    command = [
        sys.executable,
        "-c",
        "import os, time; os.write(1, b'x' * 2200 + b'progress\\xe2'); time.sleep(30)",
    ]
    monkeypatch.setitem(
        runner["run_local"].__globals__, "failure_lab_command", lambda *_: command
    )
    result = runner["run_local"](layout, scenario, command_timeout_s=1)
    assert result.status == "TIMEOUT"
    assert len(result.log_excerpt) == 2000
    assert result.log_excerpt.endswith("progress\ufffd")


def test_shutdown_skips_queued_local_commands(tmp_path):
    runner = runpy.run_path(str(RUNNER))
    runner["_SHUTTING_DOWN"].set()
    with pytest.raises(InterruptedError):
        runner["_local_command"](_tree_command(tmp_path), cwd=tmp_path, timeout=10)
    assert not (tmp_path / "started").exists()


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_cancel_dry_run_stops_descendants_without_waiting_for_timeout(tmp_path, sig):
    # Exercise the CLI's own signal handler and real pool worker in isolation.
    script = f"""
import os, runpy, time
from pathlib import Path
real_killpg = os.killpg
def delayed_killpg(pid, sig):
    Path("stopping").touch()
    time.sleep(0.25)
    real_killpg(pid, sig)
os.killpg = delayed_killpg
runner = runpy.run_path({str(RUNNER)!r})
module = runner["main"].__globals__
module["failure_lab_command"] = lambda *a: {_tree_command(tmp_path)!r}
module["resolve_layout"] = lambda *a: runner["LabLayout"](Path.cwd(), Path.cwd(), "monorepo", ())
module["discover_scenarios"] = lambda *a: [runner["Scenario"]("T01", "local", "fast", Path.cwd())]
raise SystemExit(runner["main"](["--dry-run", "--command-timeout", "60"]))
"""
    with subprocess.Popen([sys.executable, "-c", script], cwd=tmp_path) as proc:
        try:
            deadline = time.monotonic() + 8
            while not (tmp_path / "started").exists():
                assert proc.poll() is None
                assert time.monotonic() < deadline
                time.sleep(0.02)
            proc.send_signal(sig)
            while not (tmp_path / "stopping").exists():
                assert proc.poll() is None
                assert time.monotonic() < deadline
                time.sleep(0.01)
            proc.send_signal(sig)
            assert proc.wait(timeout=5) == 128 + sig
        finally:
            if proc.poll() is None:
                proc.kill()
    _assert_grandchild_released_lock(tmp_path)
    time.sleep(1.9)
    assert not (tmp_path / "orphan").exists()


def test_interrupt_during_signal_registration_unblocks_watcher():
    # Isolate a non-daemon watcher leak so a regression cannot hang pytest.
    script = f"""
import runpy, signal, threading
runner = runpy.run_path({str(RUNNER)!r})
def interrupt(*args):
    raise KeyboardInterrupt
signal.signal = interrupt
try:
    runner["main"](["--dry-run", "--test", "T01"])
except KeyboardInterrupt:
    assert not any(t.name == "e2b-signal-watcher" for t in threading.enumerate())
else:
    raise AssertionError("signal registration did not run")
"""
    subprocess.run([sys.executable, "-c", script], timeout=8, check=True)
