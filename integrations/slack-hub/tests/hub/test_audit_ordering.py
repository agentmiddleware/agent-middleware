"""Regression tests for the Slack Hub's single audit chain."""

from __future__ import annotations

from unittest.mock import Mock

import pytest

from slack_hub import ids
from slack_hub.audit import append_audit, verify_chain

from .conftest import NOW


async def _append(session):
    return await append_audit(
        session, at=NOW, actor_type="system", actor_id="hub", action="task.created"
    )


@pytest.mark.parametrize("offset", [0, -60], ids=["same-millisecond", "clock-rollback"])
async def test_audit_order_preserves_random_suffixes(factory, monkeypatch, offset):
    # Inject clock and entropy inputs, leaving ID generation and hashing intact.
    seconds = NOW.timestamp()
    suffixes = ["f" * 16, "8" * 16, "1" * 16]
    monkeypatch.setattr(
        ids, "time", Mock(time=Mock(side_effect=[seconds, seconds + offset, seconds + offset]))
    )
    monkeypatch.setattr(ids, "secrets", Mock(token_hex=Mock(side_effect=suffixes)))
    async with factory.begin() as session:
        rows = [await _append(session) for _ in suffixes]
        keys = [row.audit_id for row in rows]
        assert keys[0] < keys[1] < keys[2]
        assert [key[-16:] for key in keys] == suffixes
        assert all(len(key) == 32 and key.startswith("aud_") for key in keys)
        assert [row.prev_hash for row in rows] == [None, rows[0].row_hash, rows[1].row_hash]
    async with factory() as session:
        assert await verify_chain(session)


async def test_reused_session_ignores_rollback_and_sees_other_commits(factory):
    async with factory() as reused:
        await _append(reused)
        await reused.rollback()
        async with reused.begin():
            first = await _append(reused)
            assert first.prev_hash is None
        async with factory.begin() as other:
            second = await _append(other)
            assert second.prev_hash == first.row_hash
        async with reused.begin():
            third = await _append(reused)
            assert third.prev_hash == second.row_hash
    async with factory() as session:
        assert await verify_chain(session)


async def test_savepoint_rollback_keeps_outer_audit_tail(factory):
    async with factory.begin() as session:
        first = await _append(session)
        savepoint = await session.begin_nested()
        await _append(session)
        await savepoint.rollback()
        last = await _append(session)
        assert last.prev_hash == first.row_hash
    async with factory() as session:
        assert await verify_chain(session)
