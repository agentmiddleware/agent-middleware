"""Resolution evidence migration proofs on PostgreSQL and SQLite."""

from __future__ import annotations

import asyncio
import os
import sqlite3
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import event, text
from sqlalchemy.engine import Engine
from sqlalchemy.ext.asyncio import create_async_engine

from tests.support import db_gate
from tests.support.action_database_guard import (
    require_action_database_url,
    require_action_test_environment,
)


@db_gate.collection_mark(
    url_env="RESOLUTION_MIGRATION_DATABASE_URL",
    reason="requires fresh disposable migration PostgreSQL",
)
def test_resolution_evidence_migration_roundtrip(monkeypatch):
    target = os.environ["RESOLUTION_MIGRATION_DATABASE_URL"]
    require_action_database_url(target)
    require_action_test_environment(os.environ.get("ENVIRONMENT"))
    monkeypatch.setenv("DATABASE_URL", target)
    root = Path(__file__).resolve().parents[1]
    config = Config(str(root / "alembic.ini"))
    config.set_main_option("script_location", str(root / "migrations"))

    async def query(statement):
        engine = create_async_engine(target)
        try:
            async with engine.begin() as connection:
                result = await connection.execute(text(statement))
                return result.all()
        finally:
            await engine.dispose()

    def sql(statement):
        return asyncio.run(query(statement))

    assert sql("SELECT tablename FROM pg_tables WHERE schemaname='public'") == [], (
        "refuse reused database"
    )
    command.upgrade(config, "066_receipt_forwarded_key_hash")
    for _ in range(2):
        command.upgrade(config, "067_resolution_evidence")
        assert sql(
            "SELECT column_name, is_nullable FROM information_schema.columns WHERE table_name='receipt_resolutions' AND column_name IN ('evidence','evidence_hash') ORDER BY column_name"
        ) == [("evidence", "YES"), ("evidence_hash", "YES")]
        command.downgrade(config, "066_receipt_forwarded_key_hash")
        assert (
            sql(
                "SELECT column_name FROM information_schema.columns WHERE table_name='receipt_resolutions' AND column_name IN ('evidence','evidence_hash')"
            )
            == []
        )
    command.upgrade(config, "head")


def _sqlite_config(tmp_path, monkeypatch):
    db_path = tmp_path / "resolution-evidence.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_path}")
    root = Path(__file__).resolve().parents[1]
    config = Config(str(root / "alembic.ini"))
    config.set_main_option("script_location", str(root / "migrations"))
    return db_path, config


def _resolution_columns(db_path):
    connection = sqlite3.connect(db_path)
    try:
        return {
            row[1]
            for row in connection.execute("PRAGMA table_info(receipt_resolutions)")
        }
    finally:
        connection.close()


def test_resolution_evidence_sqlite_downgrade_blocks_concurrent_writer(
    tmp_path, monkeypatch
):
    db_path, config = _sqlite_config(tmp_path, monkeypatch)
    command.upgrade(config, "head")
    outcome: dict[str, str] = {}

    def _after_cursor_execute(
        conn, cursor, statement, parameters, context, executemany
    ) -> None:
        if outcome or not str(statement).startswith(
            "SELECT COUNT(*) FROM receipt_resolutions"
        ):
            return
        writer = sqlite3.connect(db_path, timeout=0)
        try:
            writer.execute("BEGIN IMMEDIATE")
            writer.rollback()
            outcome["result"] = "acquired"
        except sqlite3.OperationalError as exc:
            outcome["result"] = str(exc)
        finally:
            writer.close()

    event.listen(Engine, "after_cursor_execute", _after_cursor_execute)
    try:
        command.downgrade(config, "066_receipt_forwarded_key_hash")
    finally:
        event.remove(Engine, "after_cursor_execute", _after_cursor_execute)

    assert "locked" in outcome["result"].lower()
    assert not {"evidence", "evidence_hash"} & _resolution_columns(db_path)


def test_resolution_evidence_sqlite_downgrade_continues_past_066(tmp_path, monkeypatch):
    db_path, config = _sqlite_config(tmp_path, monkeypatch)
    command.upgrade(config, "head")
    command.downgrade(config, "065_receipt_langfuse_trace_id")
    assert not {"evidence", "evidence_hash"} & _resolution_columns(db_path)
    command.upgrade(config, "head")
    assert {"evidence", "evidence_hash"} <= _resolution_columns(db_path)
