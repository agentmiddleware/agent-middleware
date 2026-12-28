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
import signal, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
Path('started').touch()
time.sleep(1.8)
Path('orphan').touch()
"""
    parent = f"""
import subprocess, sys
subprocess.run([sys.executable, "-c", {child!r}], check=True)
"""
    return [sys.executable, "-c", parent]


def _pipe_holding_tree_command(folder: Path) -> list[str]:
    """Parent plus descendant that ignore SIGTERM and keep both pipes open.

    Models the #502 hang: timeout kills only the wrapper, the descendant keeps
    stdout/stderr open, and an unbounded drain blocks past --command-timeout.
    """
    child = f"""
from pathlib import Path
import os, signal, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
Path({str(folder / "child.pid")!r}).write_text(str(os.getpid()))
Path({str(folder / "started")!r}).touch()
# Keep writing so the parent's communicate readers stay interested in both pipes.
for _ in range(600):
    sys.stdout.write("out\\n")
    sys.stdout.flush()
    sys.stderr.write("err\\n")
    sys.stderr.flush()
    time.sleep(0.05)
Path({str(folder / "orphan")!r}).touch()
"""
    parent = f"""
from pathlib import Path
import os, signal, subprocess, sys
signal.signal(signal.SIGTERM, signal.SIG_IGN)
Path({str(folder / "parent.pid")!r}).write_text(str(os.getpid()))
subprocess.run([sys.executable, "-c", {child!r}], check=True)
"""
    return [sys.executable, "-c", parent]


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def test_timeout_stops_process_tree(tmp_path):
    runner = runpy.run_path(str(RUNNER))
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        runner["_local_command"](_tree_command(tmp_path), cwd=tmp_path, timeout=1)
    # Cleanup must finish soon after the timeout, not hang on open pipes.
    assert time.monotonic() - started < 3.5
    assert (tmp_path / "started").is_file()
    time.sleep(1.9)
    assert not (tmp_path / "orphan").exists()


def test_timeout_kills_descendant_holding_stdout_and_stderr(tmp_path, monkeypatch):
    """Regression for #502: open descendant pipes must not hang past timeout."""
    runner = runpy.run_path(str(RUNNER))
    layout = runner["LabLayout"](tmp_path, tmp_path, "monorepo", ())
    scenario = runner["Scenario"]("T01", "pipe-hold", "fast", RUNNER)
    command = _pipe_holding_tree_command(tmp_path)
    monkeypatch.setitem(
        runner["run_local"].__globals__, "failure_lab_command", lambda *_: command
    )
    timeout_s = 1
    started = time.monotonic()
    result = runner["run_local"](layout, scenario, command_timeout_s=timeout_s)
    elapsed = time.monotonic() - started

    assert result.status == "TIMEOUT"
    assert result.exit_code is None
    assert "exceeded" in (result.error or "")
    # Prompt return: timeout plus bounded process-group cleanup, not a pipe drain.
    assert elapsed < timeout_s + 2.5
    assert (tmp_path / "started").is_file()
    parent_pid = int((tmp_path / "parent.pid").read_text())
    child_pid = int((tmp_path / "child.pid").read_text())
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and (
        _pid_alive(parent_pid) or _pid_alive(child_pid)
    ):
        time.sleep(0.05)
    assert not _pid_alive(parent_pid), f"parent {parent_pid} still running"
    assert not _pid_alive(child_pid), f"descendant {child_pid} still running"
    time.sleep(1.0)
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
