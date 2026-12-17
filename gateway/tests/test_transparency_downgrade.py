"""Revision 061 must preserve every surviving transparency record."""

from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory

from app.core.config import get_settings
from app.db.database import get_session_factory
from app.db.transparency_models import (
    TransparencyCheckpoint,
    TransparencyHead,
    TransparencyLeaf,
)
from app.services import transparency
from app.services.audit_log import record_audit_event

MODELS = (TransparencyHead, TransparencyLeaf, TransparencyCheckpoint)
TABLES = {model.__tablename__ for model in MODELS}


@pytest.fixture
def registry():
    """Only the throwaway copy is ever subject to Alembic DDL."""
    scripts = ScriptDirectory(str(Path(__file__).resolve().parents[1] / "migrations"))
    migration = scripts.get_revision("061_transparency").module
    engine = sa.create_engine("sqlite://")
    try:
        with engine.connect() as db, Operations.context(MigrationContext.configure(db)):
            migration.upgrade()
            db.commit()
            assert set(sa.inspect(db).get_table_names()) == TABLES
            yield db, migration
    finally:
        engine.dispose()


@pytest.mark.anyio
@pytest.mark.parametrize("model", MODELS)
async def test_refuses_to_erase_a_single_surviving_record(
    registry, model, clean_database, monkeypatch
):
    # Generate a real signed denial and checkpoint, then simulate partial loss
    # by copying just one of the three tables into the disposable registry.
    monkeypatch.setattr(get_settings(), "TRANSPARENCY_ENABLED", True)
    period = transparency.current_period()
    monkeypatch.setattr(transparency, "current_period", lambda: period)
    await record_audit_event(event="mcp.invoke", ok=False, error="permit_required")
    monkeypatch.setattr(
        transparency, "current_period", lambda: period + transparency.BATCH_SECONDS
    )
    assert await transparency.seal_due_batches() == 1
    async with get_session_factory()() as session:
        record = (await session.execute(sa.select(model))).scalar_one().model_dump()

    db, migration = registry
    table = model.__table__
    db.execute(table.insert(), record)
    db.commit()
    with pytest.raises(RuntimeError, match="061 downgrade refused"):
        migration.downgrade()
    assert not db.connection.driver_connection.in_transaction
    assert set(sa.inspect(db).get_table_names()) == TABLES
    assert db.execute(table.select()).mappings().one() == record


@pytest.mark.parametrize("missing", MODELS)
def test_incomplete_registry_never_drops_remaining_tables(registry, missing):
    db, migration = registry
    missing.__table__.drop(db)
    db.commit()
    with pytest.raises(RuntimeError, match="061 downgrade refused"):
        migration.downgrade()
    assert set(sa.inspect(db).get_table_names()) == TABLES - {missing.__tablename__}


def test_empty_complete_registry_can_downgrade(registry):
    db, migration = registry
    migration.downgrade()
    db.commit()
    assert sa.inspect(db).get_table_names() == []


def test_refusal_preserves_an_existing_caller_transaction(registry):
    db, migration = registry
    db.exec_driver_sql("BEGIN IMMEDIATE")
    db.exec_driver_sql("CREATE TABLE caller_work (id INTEGER)")
    db.exec_driver_sql("DROP TABLE transparency_leaves")
    with pytest.raises(RuntimeError, match="incomplete"):
        migration.downgrade()
    assert db.connection.driver_connection.in_transaction
    assert sa.inspect(db).has_table("caller_work")
    db.rollback()
    assert set(sa.inspect(db).get_table_names()) == TABLES


def test_failed_drop_releases_only_migration_owned_locks(registry, monkeypatch):
    db, migration = registry
    drop = migration.op.drop_table

    def fail_after_drop(name):
        drop(name)
        raise RuntimeError("interrupted downgrade")

    monkeypatch.setattr(migration.op, "drop_table", fail_after_drop)
    with pytest.raises(RuntimeError, match="interrupted downgrade"):
        migration.downgrade()
    assert not db.connection.driver_connection.in_transaction
    assert set(sa.inspect(db).get_table_names()) == TABLES


def test_alembic_downgrade_commits_schema_and_revision_together(tmp_path):
    """Use the real async migration runner and a fresh connection after each run."""
    import os
    import subprocess
    import sys

    path = tmp_path / "transparency.db"
    env = {**os.environ, "DATABASE_URL": f"sqlite+aiosqlite:///{path}"}

    def migrate(direction, revision):
        subprocess.run(
            [sys.executable, "-m", "alembic", direction, revision],
            cwd=Path(__file__).resolve().parents[1],
            env=env,
            timeout=120,
            check=True,
        )
        engine = sa.create_engine(f"sqlite:///{path}", connect_args={"timeout": 0})
        try:
            with engine.begin() as db:
                # A fresh writer cannot start while the original still holds its lock.
                db.exec_driver_sql("BEGIN IMMEDIATE")
                assert (
                    db.scalar(sa.text("SELECT version_num FROM alembic_version"))
                    == revision
                )
                return TABLES.intersection(sa.inspect(db).get_table_names())
        finally:
            engine.dispose()

    assert migrate("upgrade", "061_transparency") == TABLES
    assert migrate("downgrade", "060_outcomes") == set()
    assert migrate("upgrade", "061_transparency") == TABLES


def test_success_can_be_rolled_back_by_the_migration_runner(registry):
    db, migration = registry
    migration.downgrade()
    assert not sa.inspect(db).get_table_names()
    db.rollback()
    assert set(sa.inspect(db).get_table_names()) == TABLES
