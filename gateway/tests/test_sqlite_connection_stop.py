"""Closing an event loop must not hang on a half-closed aiosqlite connection.

When a request is cancelled while SQLAlchemy closes an invalidated connection,
SQLAlchemy leaves the graceful close running and also calls aiosqlite's
``Connection.stop()``. The connection's worker thread exits when it reaches
that stop. ``Connection.close()`` then calls ``stop()`` a second time and
awaits its future, which no thread is left to resolve. If the loop is torn
down while the SQLite close is still running, ``asyncio.Runner.close()``
cancels the graceful close once and waits for it forever. In CI this failed a
gateway job at teardown, after every test had passed.

``tests/conftest.py`` makes the second ``stop()`` return the future of the
first. The test below holds the SQLite close open until the loop is being torn
down, so the outcome does not depend on timing.
"""

from __future__ import annotations

import asyncio
import sqlite3
import threading
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

WAIT_SECONDS = 10.0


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
