"""Closing an event loop must not hang on a half-closed aiosqlite connection.

When a request is cancelled while SQLAlchemy closes an invalidated connection,
SQLAlchemy leaves the graceful close running and also calls aiosqlite's
``Connection.stop()``. The connection's worker thread exits when it reaches
that stop. ``Connection.close()`` then calls ``stop()`` a second time and
awaits its future, which no thread is left to resolve. If the loop is torn
down while the SQLite close is still running, ``asyncio.Runner.close()``
cancels the graceful close once and waits for it forever. In CI this failed a
gateway job at teardown, after every test had passed.

The gateway's own engine avoids this in ``app/db/database.py``, and
``tests/conftest.py`` does the same for every other connection in the test
process. The gateway engine's tests run in a fresh interpreter, so that the
``conftest.py`` patch cannot hide a missing fix.

The teardown tests hold the SQLite close open until the loop is being torn
down, so the outcome does not depend on timing.
"""

from __future__ import annotations

import asyncio
import os
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

WAIT_SECONDS = 10.0
GATEWAY_ROOT = Path(__file__).resolve().parent.parent

# faulthandler ends a hung interpreter with exit code 1 and prints where it
# was waiting. The wait starts after the imports, so a slow import does not
# use it up. CHILD_WAIT_SECONDS bounds the whole child, including a stall
# before faulthandler starts.
CHILD_WAIT_SECONDS = 60.0
CANCELLED_CLOSE_SCRIPT = """
import asyncio, faulthandler, threading
from sqlalchemy import event
from app.db.database import get_engine

WAIT_SECONDS = 10.0
close_started = threading.Event()
teardown_started = threading.Event()
engine = get_engine()


@event.listens_for(engine.sync_engine, "do_connect")
def hold_the_close_open(dialect, record, args, kwargs):
    class SlowClosingConnection(kwargs["factory"]):
        def close(self):
            close_started.set()
            teardown_started.wait(WAIT_SECONDS)
            super().close()

    kwargs["factory"] = SlowClosingConnection


async def release_close_at_teardown():
    try:
        await asyncio.Future()
    finally:
        teardown_started.set()


async def cancel_during_terminate():
    releaser = asyncio.create_task(release_close_at_teardown())
    connection = await engine.connect()
    request = asyncio.create_task(connection.invalidate())
    assert await asyncio.to_thread(close_started.wait, WAIT_SECONDS)
    request.cancel()
    try:
        await request
    except asyncio.CancelledError:
        pass
    else:
        raise AssertionError("the request was not cancelled")
    assert not releaser.done()
    assert not teardown_started.is_set()


faulthandler.dump_traceback_later(WAIT_SECONDS, exit=True)
asyncio.run(cancel_during_terminate())
assert teardown_started.is_set()
print("loop closed")
"""

UNCLOSED_CONNECTION_SCRIPT = """
import asyncio, faulthandler
from app.db.database import get_engine


async def connect_without_closing():
    return await get_engine().connect()


faulthandler.dump_traceback_later(10.0, exit=True)
connection = asyncio.run(connect_without_closing())
print("loop closed")
"""


def _run_in_fresh_interpreter(
    script: str, tmp_path: Path
) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["DATABASE_URL"] = f"sqlite+aiosqlite:///{tmp_path / 'gateway.db'}"
    env["ENVIRONMENT"] = "test"
    return subprocess.run(
        [sys.executable, "-c", script],
        cwd=GATEWAY_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=CHILD_WAIT_SECONDS,
    )


def test_gateway_engine_finishes_a_connection_close_that_was_cancelled(
    tmp_path: Path,
) -> None:
    result = _run_in_fresh_interpreter(CANCELLED_CLOSE_SCRIPT, tmp_path)

    assert result.returncode == 0, result.stderr
    assert "loop closed" in result.stdout


def test_gateway_engine_connection_left_open_does_not_block_exit(
    tmp_path: Path,
) -> None:
    result = _run_in_fresh_interpreter(UNCLOSED_CONNECTION_SCRIPT, tmp_path)

    assert result.returncode == 0, result.stderr
    assert "loop closed" in result.stdout


def test_loop_teardown_finishes_a_connection_close_that_was_cancelled(
    tmp_path: Path,
) -> None:
    close_started = threading.Event()
    teardown_started = threading.Event()
    errors: list[BaseException] = []

    class SlowClosingConnection(sqlite3.Connection):
        def close(self) -> None:
            close_started.set()
            teardown_started.wait(WAIT_SECONDS)
            super().close()

    async def release_close_at_teardown() -> None:
        # Nothing cancels this task except asyncio.Runner.close(), which
        # cancels every pending task before it runs the loop again.
        try:
            await asyncio.Future()
        finally:
            teardown_started.set()

    async def cancel_during_terminate() -> None:
        engine = create_async_engine(
            f"sqlite+aiosqlite:///{tmp_path / 'stop.db'}",
            connect_args={"factory": SlowClosingConnection},
        )
        releaser = asyncio.create_task(release_close_at_teardown())
        connection = await engine.connect()
        request = asyncio.create_task(connection.invalidate())
        assert await asyncio.to_thread(close_started.wait, WAIT_SECONDS)
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        assert not releaser.done()
        assert not teardown_started.is_set()

    def run_and_tear_down_loop() -> None:
        try:
            asyncio.run(cancel_during_terminate())
        except BaseException as error:
            errors.append(error)

    # A daemon thread, so that a hang fails this test instead of blocking the
    # suite, with or without pytest-timeout installed.
    thread = threading.Thread(target=run_and_tear_down_loop, daemon=True)
    thread.start()
    thread.join(2 * WAIT_SECONDS)

    assert errors == []
    assert teardown_started.is_set()
    assert not thread.is_alive(), "asyncio.Runner.close() never returned"
