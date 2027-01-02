"""The additive permit intent schema preserves durable authorization evidence."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from io import StringIO
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from alembic.util import CommandError
from sqlalchemy import create_engine, func, insert, inspect, select, text
from sqlalchemy.exc import IntegrityError

from slack_hub.db import PermitIntent, Task
from slack_hub.ids import new_task_id
from slack_hub.tasks import fingerprint_payload

from .conftest import NOW
from .permit_db_fixture import race_db as race_db

ROOT = Path(__file__).resolve().parents[2]
PREVIOUS_HEAD = "0004_slack_transcript_retry"
INTENT_HEAD = "0005_slack_permit_intents"


def _task_values(task_id=None):
    task_id = task_id or new_task_id()
    return {
        "task_id": task_id,
        "slack_team_id": "T_TEST",
        "amw_tenant_id": "tenant-test",
        "org_id": "T_TEST",
        "channel_id": "C_CONNECT",
        "requester_user_id": "U_REQUESTER",
        "assigned_bot_id": "worker-bot",
        "title": "permit intent fixture",
        "input_text": "test request",
        "state": "received",
        "requires_approval": False,
        "budget_credits": Decimal("1"),
        "spent_credits": Decimal("0"),
        "max_turns": 3,
        "turn_count": 0,
        "deadline_at": NOW + timedelta(hours=1),
        "idempotency_key": f"task-{task_id}",
        "version": 0,
        "created_at": NOW,
        "updated_at": NOW,
    }


def _intent_values(task_id: str, **overrides):
    # A non-secret, fake request is supplied only to schema tests.
    request = {"task_id": task_id, "tenant": "tenant-test", "scope": "worker-bot"}
    return {
        "task_id": task_id,
        "idempotency_key": f"hub-task-{task_id}",
        "request_json": request,
        "request_hash": fingerprint_payload(request),
        "task_version": 0,
        "status": "pending",
        "created_at": NOW,
        "updated_at": NOW,
        **overrides,
    }


def _config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    path = tmp_path / "hub.db"
    url = f"sqlite+aiosqlite:///{path}"
    monkeypatch.setenv("DATABASE_URL", url)
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", url)
    return config, create_engine(f"sqlite:///{path}")


def test_additive_upgrade_preserves_existing_tasks_and_empty_downgrade(tmp_path, monkeypatch):
    config, engine = _config(tmp_path, monkeypatch)
    try:
        assert ScriptDirectory.from_config(config).get_heads() == [INTENT_HEAD]
        command.upgrade(config, PREVIOUS_HEAD)
        with engine.begin() as conn:
            old_task = _task_values()
            old_task.update(state="queued", version=2, permit_id="test-existing-permit")
            conn.execute(insert(Task), old_task)
            before = conn.execute(select(Task.__table__)).all()
        command.upgrade(config, "head")
        with engine.connect() as conn:
            assert conn.execute(select(Task.__table__)).all() == before
            assert conn.scalar(select(func.count()).select_from(PermitIntent)) == 0
            reflected = inspect(conn)
            assert {c["name"] for c in reflected.get_columns("permit_intents")} == {
                c.name for c in PermitIntent.__table__.columns
            }
            assert {c["name"] for c in reflected.get_check_constraints("permit_intents")} == {
                c.name
                for c in PermitIntent.__table__.constraints
                if getattr(c, "sqltext", None) is not None
            }
            assert {i["name"] for i in reflected.get_indexes("permit_intents")} == {
                i.name for i in PermitIntent.__table__.indexes
            }
        command.downgrade(config, PREVIOUS_HEAD)
        with engine.connect() as conn:
            assert not inspect(conn).has_table("permit_intents")
            assert conn.execute(select(Task.__table__)).all() == before
        command.upgrade(config, "head")
        with engine.connect() as conn:
            assert conn.scalar(select(func.count()).select_from(PermitIntent)) == 0
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    ("status", "permit_id"),
    [
        ("pending", None),
        ("held", None),
        ("quarantined", "test-orphan-permit"),
        ("issued", "test-permit"),
    ],
)
def test_downgrade_refuses_to_destroy_intent_history(tmp_path, monkeypatch, status, permit_id):
    config, engine = _config(tmp_path, monkeypatch)
    try:
        command.upgrade(config, "head")
        with engine.begin() as conn:
            task = _task_values()
            conn.execute(insert(Task), task)
            intent = _intent_values(task["task_id"], status=status, permit_id=permit_id)
            conn.execute(insert(PermitIntent), intent)
            before = conn.execute(select(PermitIntent.__table__)).all()
        with pytest.raises(CommandError, match="permit issuance history"):
            command.downgrade(config, PREVIOUS_HEAD)
        with engine.connect() as conn:
            assert conn.execute(select(PermitIntent.__table__)).all() == before
            assert (
                conn.scalar(text("SELECT version_num FROM slack_hub_alembic_version"))
                == INTENT_HEAD
            )
    finally:
        engine.dispose()


def test_postgres_offline_upgrade_sql_includes_permit_intent_structure(monkeypatch):
    url = "postgresql://user:pass@localhost/hub"
    output = StringIO()
    config = Config(str(ROOT / "alembic.ini"), output_buffer=output)
    config.set_main_option("script_location", str(ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", url)
    monkeypatch.setenv("DATABASE_URL", url)
    command.upgrade(config, f"{PREVIOUS_HEAD}:head", sql=True)
    sql = output.getvalue()
    assert "CREATE TABLE permit_intents" in sql
    assert "FOREIGN KEY(task_id) REFERENCES tasks (task_id) ON DELETE RESTRICT" in sql
    assert "uq_permit_intents_idempotency" in sql
    assert "ck_permit_intents_claim" in sql and "ck_permit_intents_result" in sql
    assert "ix_permit_intents_pending" in sql and "ix_permit_intents_expiry" in sql
    assert INTENT_HEAD in sql

    # Static SQL cannot verify the prerequisite for destroying issuance history.
    with pytest.raises(CommandError, match="live, quiescent hub"):
        command.downgrade(config, f"{INTENT_HEAD}:{PREVIOUS_HEAD}", sql=True)


async def test_permit_intent_constraints_and_quarantine_persist_on_disposable_db(race_db):
    _, factory = race_db
    first, second = _task_values(), _task_values()
    first_id, second_id = first["task_id"], second["task_id"]
    original = _intent_values(first_id)
    async with factory.begin() as session:
        await session.execute(insert(Task), [first, second])
        await session.execute(insert(PermitIntent), original)

    invalid_rows = [
        _intent_values(first_id, idempotency_key=f"new-{first_id}"),
        _intent_values(second_id, idempotency_key=original["idempotency_key"]),
        _intent_values(new_task_id()),  # foreign-key violation
        _intent_values(second_id, status="unknown"),
        _intent_values(second_id, idempotency_key=""),
        _intent_values(second_id, request_hash="not-a-hash"),
        _intent_values(second_id, task_version=-1),
        _intent_values(second_id, attempts=-1),
        _intent_values(second_id, status="issuing"),
        _intent_values(second_id, status="issuing", claim_token="token"),
        _intent_values(
            second_id,
            status="issuing",
            claim_token=" ",
            claim_expires_at=NOW,
        ),
        _intent_values(second_id, status="issued"),
        _intent_values(second_id, status="issued", permit_id=" "),
    ]
    for row in invalid_rows:
        with pytest.raises(IntegrityError):
            async with factory.begin() as session:
                await session.execute(insert(PermitIntent), row)
    # Preserve a known returned ID for reconciliation without marking it issued.
    async with factory.begin() as session:
        await session.execute(
            insert(PermitIntent),
            _intent_values(
                second_id, status="quarantined", permit_id="test-orphan-permit", attempts=1
            ),
        )
    async with factory() as session:
        first_result = await session.get(PermitIntent, first_id)
        second_result = await session.get(PermitIntent, second_id)
        assert first_result is not None and second_result is not None
        assert first_result.request_json == original["request_json"]
        assert first_result.request_hash == original["request_hash"]
        assert first_result.attempts == 0
        assert second_result.status == "quarantined"
        assert second_result.permit_id == "test-orphan-permit"
        assert await session.scalar(select(func.count()).select_from(PermitIntent)) == 2
