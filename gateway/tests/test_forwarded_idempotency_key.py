"""Forwarded wallet-scoped idempotency key (fwd1-) construction and wiring."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import hashlib
import json
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from alembic import command
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, event, inspect, select
from sqlalchemy.engine import Engine

from app.db.database import get_session_factory
from app.db.models import (
    LedgerEntryModel,
    McpDispatchAttemptModel,
    ReceiptModel,
)
from app.main import app
from app.services.forwarded_idempotency_key import (
    FORWARDED_KEY_PREFIX,
    canonical_forwarded_key_json,
    derive_forwarded_idempotency_key,
    forwarded_idempotency_key_hash,
    validate_persisted_forwarded_key,
)
from app.services.idempotency import ACTION_MCP_IDEMPOTENCY_ENDPOINT
from app.services.mcp_dispatch_attempts import (
    DispatchAttemptConflictError,
    DispatchAttemptError,
    get_mcp_dispatch_attempt_service,
)
from app.services.mcp_dispatch_reconciliation import McpDispatchReconciliationService
from app.services.receipts import get_receipt_service
from app.services.signing_keys import sha256_hex
from app.services.upstream_mcp import UpstreamMcpAdapter
from tests.test_mcp_dispatch_breaks import (
    _configuration,
    _global_resolver,
    _mark_discovered,
    _scripted_upstream,
)
from tests.test_mcp_upstream_governed import (
    FakeUpstreamExecutor,
    _call_body,
    _register_upstream,
)
from tests.test_trust_helpers import create_tool_permit, provision_agent_wallet

ROOT = Path(__file__).resolve().parents[2]
VECTORS = ROOT / "spec" / "forwarded-key-v1" / "vectors.json"
BACKCOMPAT = ROOT / "spec" / "forwarded-key-v1" / "backcompat-37618e04.json"


@pytest.fixture
async def client() -> AsyncClient:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as value:
        yield value


def _load_vectors() -> list[dict[str, Any]]:
    return json.loads(VECTORS.read_text())["vectors"]


@pytest.mark.parametrize("vector", _load_vectors(), ids=lambda v: v["name"])
def test_vectors_reproduce_key_and_hash(vector: dict[str, Any]) -> None:
    inputs = vector["inputs"]
    canonical = canonical_forwarded_key_json(**inputs)
    key = derive_forwarded_idempotency_key(**inputs)
    digest = forwarded_idempotency_key_hash(key)
    assert canonical == vector["canonical_json"]
    assert key == vector["expected_key"]
    assert digest == vector["expected_key_hash"]
    assert key.startswith(FORWARDED_KEY_PREFIX)
    assert len(key) == 69


def test_stable_across_subprocess() -> None:
    inputs = {
        "wallet_id": "wallet-alice",
        "endpoint": "/mcp/governed-invocations",
        "idempotency_key": "caller-key-1",
        "request_hash": "a" * 64,
    }
    expected = derive_forwarded_idempotency_key(**inputs)
    script = (
        "import sys; sys.path.insert(0, 'app'); "
        "from services.forwarded_idempotency_key import "
        "derive_forwarded_idempotency_key; "
        f"print(derive_forwarded_idempotency_key(**{inputs!r}))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(ROOT / "gateway"),
        check=True,
        capture_output=True,
        text=True,
    )
    assert proc.stdout.strip() == expected


@pytest.mark.parametrize(
    "field",
    ["wallet_id", "endpoint", "idempotency_key", "request_hash"],
)
def test_input_change_changes_key(field: str) -> None:
    base = {
        "wallet_id": "wallet-alice",
        "endpoint": "/mcp/governed-invocations",
        "idempotency_key": "caller-key-1",
        "request_hash": "a" * 64,
    }
    changed = dict(base)
    if field == "request_hash":
        changed[field] = "b" * 64
    else:
        changed[field] = base[field] + "-x"
    assert derive_forwarded_idempotency_key(**base) != derive_forwarded_idempotency_key(
        **changed
    )


def test_args_reorder_whitespace_same_request_hash() -> None:
    base = {
        "tool_name": "partner.refund",
        "arguments": {"amount": "12.00", "order_id": "A1"},
        "wallet_id": "wallet-alice",
        "permit_id": "pmt-1",
    }
    reordered = {
        "tool_name": "partner.refund",
        "arguments": {"order_id": "A1", "amount": "12.00"},
        "wallet_id": "wallet-alice",
        "permit_id": "pmt-1",
    }
    rh_a = sha256_hex(base)
    rh_b = sha256_hex(reordered)
    assert rh_a == rh_b
    key_a = derive_forwarded_idempotency_key(
        wallet_id="wallet-alice",
        endpoint="/mcp/governed-invocations",
        idempotency_key="caller-key-1",
        request_hash=rh_a,
    )
    key_b = derive_forwarded_idempotency_key(
        wallet_id="wallet-alice",
        endpoint="/mcp/governed-invocations",
        idempotency_key="caller-key-1",
        request_hash=rh_b,
    )
    assert key_a == key_b


@pytest.mark.anyio
async def test_two_wallets_same_raw_key_forward_differ(
    client: AsyncClient,
    clean_database: None,
) -> None:
    first = await provision_agent_wallet(client)
    second = await provision_agent_wallet(client)
    tool_name = "partner-fwd-key-wallets"
    raw_key = "shared-caller-key"
    executor = FakeUpstreamExecutor("success")
    _register_upstream(tool_name, executor)

    for provisioned, suffix in ((first, "a"), (second, "b")):
        permit = await create_tool_permit(
            client,
            wallet_id=provisioned["agent_wallet_id"],
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            idem_key=f"permit-fwd-wallets-{suffix}",
        )
        body = _call_body(
            tool_name=tool_name,
            wallet_id=provisioned["agent_wallet_id"],
            permit_id=permit["permit_id"],
            idempotency_key=raw_key,
        )
        resp = await client.post(
            "/mcp/messages",
            json=body,
            headers=provisioned["agent_headers"],
        )
        assert resp.status_code == 200, resp.text
        assert "error" not in resp.json()

    assert len(executor.calls) == 2
    keys = [call["idempotency_key"] for call in executor.calls]
    assert all(k.startswith(FORWARDED_KEY_PREFIX) for k in keys)
    assert keys[0] != keys[1]
    assert raw_key not in keys


@pytest.mark.anyio
async def test_receipt_signs_forwarded_key_hash_not_raw_key(
    client: AsyncClient,
    clean_database: None,
) -> None:
    provisioned = await provision_agent_wallet(client)
    tool_name = "partner-fwd-key-receipt"
    raw_key = "caller-raw-key-for-receipt"
    executor = FakeUpstreamExecutor("success")
    _register_upstream(tool_name, executor)
    permit = await create_tool_permit(
        client,
        wallet_id=provisioned["agent_wallet_id"],
        key_id=provisioned["key_id"],
        tool_name=tool_name,
        idem_key="permit-fwd-receipt",
    )
    body = _call_body(
        tool_name=tool_name,
        wallet_id=provisioned["agent_wallet_id"],
        permit_id=permit["permit_id"],
        idempotency_key=raw_key,
    )
    resp = await client.post(
        "/mcp/messages",
        json=body,
        headers=provisioned["agent_headers"],
    )
    assert resp.status_code == 200, resp.text
    payload = resp.json()["result"]
    receipt = payload["receipt"]
    forwarded = executor.calls[0]["idempotency_key"]
    assert forwarded.startswith(FORWARDED_KEY_PREFIX)
    expected_hash = hashlib.sha256(forwarded.encode("utf-8")).hexdigest()
    assert receipt["forwarded_idempotency_key_hash"] == expected_hash
    receipt_json = json.dumps(receipt, default=str)
    assert raw_key not in receipt_json
    assert forwarded not in receipt_json
    signing = await get_receipt_service().signing_input(receipt["receipt_id"])
    assert signing is not None
    assert raw_key not in signing
    assert forwarded not in signing
    assert expected_hash in signing
    valid, reason, _ = await get_receipt_service().verify_receipt(receipt["receipt_id"])
    assert (valid, reason) == (True, None)


@pytest.mark.anyio
async def test_receipt_without_and_with_field_verify(
    client: AsyncClient,
    clean_database: None,
) -> None:
    provisioned = await provision_agent_wallet(client)
    permit = await create_tool_permit(
        client,
        wallet_id=provisioned["agent_wallet_id"],
        key_id=provisioned["key_id"],
        tool_name="fwd-verify-echo",
        idem_key="permit-fwd-verify",
    )
    without = await get_receipt_service().create_receipt(
        permit_id=permit["permit_id"],
        wallet_id=provisioned["agent_wallet_id"],
        key_id=provisioned["key_id"],
        tool="fwd-verify-echo",
        request_payload={"v": 1},
        response_payload={"ok": True},
        ledger_entry_id=None,
        credits_authorized=Decimal("1"),
        credits_charged=Decimal("0"),
        outcome="denied",
        reason_code="permit_denied",
        audit_event_id=None,
    )
    valid, reason, _ = await get_receipt_service().verify_receipt(without.receipt_id)
    assert (valid, reason) == (True, None)
    assert without.forwarded_idempotency_key_hash is None

    digest = "c" * 64
    with_field = await get_receipt_service().create_receipt(
        permit_id=permit["permit_id"],
        wallet_id=provisioned["agent_wallet_id"],
        key_id=provisioned["key_id"],
        tool="fwd-verify-echo",
        request_payload={"v": 2},
        response_payload={"ok": True},
        ledger_entry_id=None,
        credits_authorized=Decimal("1"),
        credits_charged=Decimal("1"),
        outcome="success",
        audit_event_id=None,
        forwarded_idempotency_key_hash=digest,
    )
    valid, reason, _ = await get_receipt_service().verify_receipt(with_field.receipt_id)
    assert (valid, reason) == (True, None)
    assert with_field.forwarded_idempotency_key_hash == digest

    factory = get_session_factory()
    async with factory() as session:
        model = await session.get(ReceiptModel, with_field.receipt_id)
        assert model is not None
        model.forwarded_idempotency_key_hash = "d" * 64
        session.add(model)
        await session.commit()
    valid, reason, _ = await get_receipt_service().verify_receipt(with_field.receipt_id)
    assert valid is False


@pytest.mark.anyio
async def test_backcompat_37618e04_verifies_without_forwarded_hash(
    client: AsyncClient,
    clean_database: None,
) -> None:
    doc = json.loads(BACKCOMPAT.read_text())
    payload = json.loads(doc["golden"]["signing_input"])
    assert "forwarded_idempotency_key_hash" not in payload

    provisioned = await provision_agent_wallet(client)
    permit = await create_tool_permit(
        client,
        wallet_id=provisioned["agent_wallet_id"],
        key_id=provisioned["key_id"],
        tool_name="fwd-backcompat-echo",
        idem_key="permit-fwd-backcompat",
    )
    # Fresh receipt without the field still verifies (same omission rule).
    receipt = await get_receipt_service().create_receipt(
        permit_id=permit["permit_id"],
        wallet_id=provisioned["agent_wallet_id"],
        key_id=provisioned["key_id"],
        tool="fwd-backcompat-echo",
        request_payload={"legacy": True},
        response_payload={"ok": True},
        ledger_entry_id=None,
        credits_authorized=Decimal("1"),
        credits_charged=Decimal("0"),
        outcome="denied",
        reason_code="permit_denied",
        audit_event_id=None,
    )
    valid, reason, _ = await get_receipt_service().verify_receipt(receipt.receipt_id)
    assert (valid, reason) == (True, None)
    signing = await get_receipt_service().signing_input(receipt.receipt_id)
    assert signing is not None
    assert "forwarded_idempotency_key_hash" not in json.loads(signing)

    # Offline golden signing_input itself must not name the new member.
    assert "forwarded_idempotency_key_hash" not in doc["golden"]["signing_input"]
    assert "forwarded_idempotency_key_hash" not in doc["bundle"]["signing_input"]

    from b2a_sdk.receipt_verifier import key_set_from_document, verify_bundle

    keys = key_set_from_document(
        json.loads((ROOT / "spec" / "test-vectors" / "keys.json").read_text())
    )
    verified = verify_bundle(doc["bundle"], keys)
    assert verified.ok is True
    fixture = (ROOT / doc["source_path"]).read_bytes()
    assert fixture == (json.dumps(doc["golden"], indent=2) + "\n").encode()


@contextlib.contextmanager
def _point_app_at_database(monkeypatch: pytest.MonkeyPatch, async_url: str):
    """Point Alembic and the product services at one disposable SQLite file.

    The suite engine stays open on pytest's event loop. This swaps the
    process-wide engine pointer so the test can open a second engine on
    ``async_url`` without disposing the suite engine from another loop.
    Close that temporary engine with ``close_db`` on the loop that created
    it before leaving this context.
    """
    from app.core.config import get_settings
    from app.db import database as database_module

    settings = get_settings()
    previous_url = settings.DATABASE_URL
    previous_engine = database_module._engine
    previous_factory = database_module._session_factory
    monkeypatch.setenv("DATABASE_URL", async_url)
    settings.DATABASE_URL = async_url
    database_module._engine = None
    database_module._session_factory = None
    try:
        yield
    finally:
        settings.DATABASE_URL = previous_url
        database_module._engine = previous_engine
        database_module._session_factory = previous_factory


def _alembic_config():
    from alembic.config import Config

    config = Config(str(ROOT / "gateway" / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "gateway" / "migrations"))
    return config


def test_migration_066_up_down(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    from alembic import command
    from alembic.script import ScriptDirectory
    from sqlalchemy import create_engine, inspect

    db_path = tmp_path / "fwd-key-migration.db"
    async_url = f"sqlite+aiosqlite:///{db_path}"
    sync_url = f"sqlite:///{db_path}"
    monkeypatch.setenv("DATABASE_URL", async_url)
    config = _alembic_config()

    command.upgrade(config, "065_receipt_langfuse_trace_id")
    command.upgrade(config, "066_receipt_forwarded_key_hash")
    engine = create_engine(sync_url)
    cols = {c["name"] for c in inspect(engine).get_columns("receipts")}
    attempt_cols = {
        c["name"] for c in inspect(engine).get_columns("mcp_dispatch_attempts")
    }
    assert "forwarded_idempotency_key_hash" in cols
    assert "forwarded_idempotency_key" in attempt_cols
    assert "upstream_send_started_at" in attempt_cols
    engine.dispose()

    command.downgrade(config, "065_receipt_langfuse_trace_id")
    engine = create_engine(sync_url)
    cols = {c["name"] for c in inspect(engine).get_columns("receipts")}
    attempt_cols = {
        c["name"] for c in inspect(engine).get_columns("mcp_dispatch_attempts")
    }
    assert "forwarded_idempotency_key_hash" not in cols
    assert "forwarded_idempotency_key" not in attempt_cols
    assert "upstream_send_started_at" not in attempt_cols
    engine.dispose()

    script = ScriptDirectory.from_config(config)
    assert script.get_heads() == ["067_resolution_evidence"]


def test_migration_066_populated_columns_refuse_downgrade(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Downgrade refuses once product services have stored provenance."""
    from alembic import command
    from sqlalchemy import create_engine, inspect

    from app.db.database import close_db
    from tests.test_mcp_dispatch_reconciliation import _seed_attempt

    db_path = tmp_path / "fwd-key-populated-downgrade.db"
    async_url = f"sqlite+aiosqlite:///{db_path}"
    sync_url = f"sqlite:///{db_path}"
    config = _alembic_config()

    async def _store_provenance() -> None:
        try:
            await _store_provenance_rows()
        finally:
            await close_db()

    async def _store_provenance_rows() -> None:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            provisioned = await provision_agent_wallet(client)
            permit = await create_tool_permit(
                client,
                wallet_id=provisioned["agent_wallet_id"],
                key_id=provisioned["key_id"],
                tool_name="fwd-066-downgrade",
                idem_key="permit-066-downgrade",
            )
            forwarded = derive_forwarded_idempotency_key(
                wallet_id=provisioned["agent_wallet_id"],
                endpoint="/mcp/messages",
                idempotency_key="caller-066-downgrade",
                request_hash="ab" * 32,
            )
            digest = forwarded_idempotency_key_hash(forwarded)
            receipt = await get_receipt_service().create_receipt(
                permit_id=permit["permit_id"],
                wallet_id=provisioned["agent_wallet_id"],
                key_id=provisioned["key_id"],
                tool="fwd-066-downgrade",
                request_payload={"v": 1},
                response_payload={"ok": True},
                ledger_entry_id=None,
                credits_authorized=Decimal("1"),
                credits_charged=Decimal("1"),
                outcome="success",
                audit_event_id=None,
                forwarded_idempotency_key_hash=digest,
            )
            assert receipt.forwarded_idempotency_key_hash == digest
            assert receipt.signature
            assert receipt.receipt_id

            seed = await _seed_attempt(
                client, suffix="066-populated-downgrade", state="prepared"
            )
            context = await get_mcp_dispatch_attempt_service().get_context(
                seed.attempt_id
            )
            assert context is not None
            claimed_key = derive_forwarded_idempotency_key(
                wallet_id=context.attempt.wallet_id,
                endpoint=context.endpoint,
                idempotency_key=context.idempotency_key,
                request_hash=context.attempt.request_hash,
            )
            claimed = await get_mcp_dispatch_attempt_service().claim_dispatch(
                seed.attempt_id,
                forwarded_idempotency_key=claimed_key,
            )
            assert claimed.forwarded_idempotency_key == claimed_key

    with _point_app_at_database(monkeypatch, async_url):
        command.upgrade(config, "066_receipt_forwarded_key_hash")
        asyncio.run(_store_provenance())
        with pytest.raises(RuntimeError, match="066 downgrade refused") as exc:
            command.downgrade(config, "065_receipt_langfuse_trace_id")
        message = str(exc.value)
        assert "receipt(s) carry signed forwarded_idempotency_key_hash" in message
        assert "dispatch attempt(s) store forwarded_idempotency_key" in message
        engine = create_engine(sync_url)
        cols = {column["name"] for column in inspect(engine).get_columns("receipts")}
        attempt_cols = {
            column["name"]
            for column in inspect(engine).get_columns("mcp_dispatch_attempts")
        }
        assert "forwarded_idempotency_key_hash" in cols
        assert "forwarded_idempotency_key" in attempt_cols
        assert "upstream_send_started_at" in attempt_cols
        engine.dispose()


def _load_migration_066():
    import importlib.util

    path = (
        ROOT
        / "gateway"
        / "migrations"
        / "versions"
        / "066_receipt_forwarded_key_hash.py"
    )
    spec = importlib.util.spec_from_file_location("migration_066_lock_order", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _capture_066_downgrade(
    monkeypatch: pytest.MonkeyPatch, dialect_name: str
) -> list[str]:
    """Run 066 downgrade against a fake connection and record statement order."""
    module = _load_migration_066()
    statements: list[str] = []

    class _Result:
        def scalar_one(self) -> int:
            return 0

    class _Connection:
        def __init__(self) -> None:
            self.dialect = SimpleNamespace(name=dialect_name)
            self.connection = SimpleNamespace(
                driver_connection=SimpleNamespace(in_transaction=False)
            )

        def execute(self, statement, *args, **kwargs):
            text = getattr(statement, "text", None)
            statements.append(text if isinstance(text, str) else str(statement))
            return _Result()

    class _Batch:
        def __init__(self, table: str) -> None:
            self.table = table

        def __enter__(self) -> _Batch:
            return self

        def __exit__(self, *exc: object) -> bool:
            return False

        def drop_column(self, column: str) -> None:
            statements.append(f"DROP COLUMN {self.table}.{column}")

    monkeypatch.setattr(module.op, "get_bind", lambda: _Connection())
    monkeypatch.setattr(module.op, "batch_alter_table", lambda table: _Batch(table))
    monkeypatch.setattr(
        module,
        "_columns",
        lambda table: {
            "receipts": {module.RECEIPT_COLUMN},
            "mcp_dispatch_attempts": {module.ATTEMPT_COLUMN},
        }[table],
    )
    module.downgrade()
    return statements


def test_066_postgres_downgrade_locks_before_populated_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load_migration_066()
    statements = _capture_066_downgrade(monkeypatch, "postgresql")
    lock_at = statements.index(
        "LOCK TABLE receipts, mcp_dispatch_attempts IN SHARE ROW EXCLUSIVE MODE"
    )
    receipt_check = (
        f"SELECT COUNT(*) FROM receipts WHERE {module.RECEIPT_COLUMN} IS NOT NULL"
    )
    attempt_check = (
        "SELECT COUNT(*) FROM mcp_dispatch_attempts "
        f"WHERE {module.ATTEMPT_COLUMN} IS NOT NULL"
    )
    assert statements == [
        "LOCK TABLE receipts, mcp_dispatch_attempts IN SHARE ROW EXCLUSIVE MODE",
        receipt_check,
        attempt_check,
        f"DROP COLUMN receipts.{module.RECEIPT_COLUMN}",
        f"DROP COLUMN mcp_dispatch_attempts.{module.ATTEMPT_COLUMN}",
    ]
    assert lock_at < statements.index(receipt_check)
    assert lock_at < statements.index(attempt_check)


def test_066_sqlite_downgrade_does_not_take_postgres_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load_migration_066()
    statements = _capture_066_downgrade(monkeypatch, "sqlite")
    assert all("LOCK" not in statement for statement in statements)
    receipt_check = (
        f"SELECT COUNT(*) FROM receipts WHERE {module.RECEIPT_COLUMN} IS NOT NULL"
    )
    attempt_check = (
        "SELECT COUNT(*) FROM mcp_dispatch_attempts "
        f"WHERE {module.ATTEMPT_COLUMN} IS NOT NULL"
    )
    assert statements == [
        "BEGIN IMMEDIATE",
        receipt_check,
        attempt_check,
        f"DROP COLUMN receipts.{module.RECEIPT_COLUMN}",
        f"DROP COLUMN mcp_dispatch_attempts.{module.ATTEMPT_COLUMN}",
    ]
    immediate_at = statements.index("BEGIN IMMEDIATE")
    assert immediate_at < statements.index(receipt_check)
    assert immediate_at < statements.index(attempt_check)


def test_066_sqlite_downgrade_blocks_provenance_write_between_check_and_drop(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A writer that arrives after the populated-column counts must not commit.

    Codex reproduced a shared-memory SQLite race: the counts ran under a
    deferred transaction, a second connection committed provenance, and the
    drops then discarded it. BEGIN IMMEDIATE holds the reserved lock across
    that gap, so the concurrent write is rejected with database is locked
    while the counts' transaction is still open.
    """
    import sqlite3
    import threading

    from alembic import command
    from sqlalchemy import create_engine, event, inspect
    from sqlalchemy.engine import Engine

    from app.db.database import close_db

    db_path = tmp_path / "fwd-key-sqlite-race.db"
    async_url = f"sqlite+aiosqlite:///{db_path}"
    config = _alembic_config()

    async def _seed_receipt() -> str:
        try:
            transport = ASGITransport(app=app)
            async with AsyncClient(
                transport=transport, base_url="http://test"
            ) as client:
                provisioned = await provision_agent_wallet(client)
                permit = await create_tool_permit(
                    client,
                    wallet_id=provisioned["agent_wallet_id"],
                    key_id=provisioned["key_id"],
                    tool_name="fwd-066-race",
                    idem_key="permit-066-race",
                )
                receipt = await get_receipt_service().create_receipt(
                    permit_id=permit["permit_id"],
                    wallet_id=provisioned["agent_wallet_id"],
                    key_id=provisioned["key_id"],
                    tool="fwd-066-race",
                    request_payload={"v": 1},
                    response_payload={"ok": True},
                    ledger_entry_id=None,
                    credits_authorized=Decimal("1"),
                    credits_charged=Decimal("0"),
                    outcome="denied",
                    reason_code="permit_denied",
                    audit_event_id=None,
                )
            assert receipt.forwarded_idempotency_key_hash is None
            assert receipt.receipt_id
            return receipt.receipt_id
        finally:
            await close_db()

    with _point_app_at_database(monkeypatch, async_url):
        command.upgrade(config, "066_receipt_forwarded_key_hash")
        receipt_id = asyncio.run(_seed_receipt())

        outcome: dict[str, object] = {"attempted": False, "immediate": False}

        def _after_cursor_execute(
            conn, cursor, statement, parameters, context, executemany
        ) -> None:
            normalized = " ".join(str(statement).split())
            if normalized == "BEGIN IMMEDIATE":
                outcome["immediate"] = True
            if outcome["attempted"]:
                return
            if (
                not normalized.startswith("SELECT COUNT(*) FROM mcp_dispatch_attempts")
                or "forwarded_idempotency_key IS NOT NULL" not in normalized
            ):
                return
            outcome["attempted"] = True

            def _write() -> None:
                race = sqlite3.connect(db_path, timeout=0)
                try:
                    race.execute("BEGIN IMMEDIATE")
                    race.execute(
                        """
                        UPDATE receipts
                        SET forwarded_idempotency_key_hash = ?
                        WHERE receipt_id = ?
                        """,
                        ("a" * 64, receipt_id),
                    )
                    race.commit()
                    outcome["result"] = "committed"
                except sqlite3.OperationalError as exc:
                    outcome["result"] = str(exc)
                finally:
                    race.close()

            writer = threading.Thread(target=_write)
            writer.start()
            writer.join(timeout=5)
            outcome["writer_finished"] = not writer.is_alive()

        event.listen(Engine, "after_cursor_execute", _after_cursor_execute)
        try:
            command.downgrade(config, "065_receipt_langfuse_trace_id")
        finally:
            event.remove(Engine, "after_cursor_execute", _after_cursor_execute)

        assert outcome["immediate"] is True
        assert outcome["attempted"] is True
        assert outcome["writer_finished"] is True
        assert outcome["result"] != "committed"
        assert "locked" in str(outcome["result"]).lower()

        engine = create_engine(f"sqlite:///{db_path}")
        cols = {column["name"] for column in inspect(engine).get_columns("receipts")}
        assert "forwarded_idempotency_key_hash" not in cols
        engine.dispose()


@pytest.mark.anyio
async def test_reconciliation_status_lookup_uses_fwd1(
    client: AsyncClient,
    clean_database: None,
) -> None:
    from app.services.mcp_dispatch_attempts import get_mcp_dispatch_attempt_service
    from tests.test_mcp_dispatch_status_lookup import (
        RecordingLookup,
        _reconciler,
        _seed_claimed,
    )

    seed = await _seed_claimed(client, "fwd-reconcile-lookup")
    context = await get_mcp_dispatch_attempt_service().get_context(seed.attempt_id)
    assert context is not None
    lookup = RecordingLookup(None)
    await _reconciler(lookup)._lookup_status(context)
    expected = derive_forwarded_idempotency_key(
        wallet_id=context.attempt.wallet_id,
        endpoint=context.endpoint,
        idempotency_key=context.idempotency_key,
        request_hash=context.attempt.request_hash,
    )
    assert lookup.queries[-1].forwarded_idempotency_key == expected
    assert context.attempt.forwarded_idempotency_key == expected


@pytest.mark.anyio
async def test_claim_rejects_raw_caller_key(
    client: AsyncClient,
    clean_database: None,
) -> None:
    from tests.test_mcp_dispatch_reconciliation import _seed_attempt

    seed = await _seed_attempt(client, suffix="fwd-raw-claim", state="prepared")
    with pytest.raises(DispatchAttemptError, match="forwarded_idempotency_key_invalid"):
        await get_mcp_dispatch_attempt_service().claim_dispatch(
            seed.attempt_id,
            forwarded_idempotency_key=seed.idempotency_key,
        )
    attempt = await get_mcp_dispatch_attempt_service().get_context(seed.attempt_id)
    assert attempt is not None
    assert attempt.attempt.state == "prepared"
    assert attempt.attempt.forwarded_idempotency_key is None
    with pytest.raises(ValueError, match="forwarded_idempotency_key_invalid"):
        validate_persisted_forwarded_key(seed.idempotency_key)


@pytest.mark.anyio
async def test_legacy_null_provenance_keeps_base_lookup_and_omits_hash(
    client: AsyncClient,
    clean_database: None,
) -> None:
    from tests.test_mcp_dispatch_status_lookup import (
        RecordingLookup,
        _reconciler,
        _seed_claimed,
    )

    seed = await _seed_claimed(client, "fwd-legacy-null")
    factory = get_session_factory()
    async with factory() as session:
        attempt = await session.get(McpDispatchAttemptModel, seed.attempt_id)
        assert attempt is not None
        attempt.forwarded_idempotency_key = None
        session.add(attempt)
        await session.commit()
    context = await get_mcp_dispatch_attempt_service().get_context(seed.attempt_id)
    assert context is not None
    assert context.attempt.forwarded_idempotency_key is None
    lookup = RecordingLookup(None)
    reconciler = _reconciler(lookup)
    assert await reconciler._lookup_status(context) is None
    assert lookup.queries[-1].forwarded_idempotency_key == context.idempotency_key

    action_context = dataclasses.replace(
        context, endpoint=ACTION_MCP_IDEMPOTENCY_ENDPOINT
    )
    assert await reconciler._lookup_status(action_context) is None
    assert lookup.queries[-1].forwarded_idempotency_key is None

    result = await McpDispatchReconciliationService(
        max_result_bytes=4096,
        status_lookups={},
    ).reconcile(idle_seconds=300)
    assert result.dispatched_uncertain == 1
    receipt = await get_receipt_service().get_receipt_by_idempotency_record_id(
        context.attempt.idempotency_record_id
    )
    assert receipt is not None
    assert receipt.forwarded_idempotency_key_hash is None
    signing = await get_receipt_service().signing_input(receipt.receipt_id)
    assert signing is not None
    assert "forwarded_idempotency_key_hash" not in signing
    assert seed.idempotency_key not in signing


@pytest.mark.anyio
async def test_claim_only_crash_recovery_omits_forwarded_key_hash(
    client: AsyncClient,
    clean_database: None,
) -> None:
    """Claim stores the key before call_tool; recovery must not sign it alone.

    A worker that dies between ``claim_dispatch`` and
    ``mark_upstream_send_started`` leaves ``dispatched_at`` and
    ``forwarded_idempotency_key`` set with a NULL send-started marker. Stale
    recovery manufactures ``delivery_uncertain``. The receipt contract signs
    the hash only when the send boundary was crossed (or status lookup proves
    delivery), so this path omits the member while keeping the persisted key
    for status lookup.
    """
    from app.services.service_registry import get_service_registry
    from tests.test_mcp_dispatch_status_lookup import _seed_claimed

    seed = await _seed_claimed(client, "fwd-claim-only-crash")
    sent = "fwd1-" + ("ab" * 32)
    factory = get_session_factory()
    async with factory() as session:
        attempt = await session.get(McpDispatchAttemptModel, seed.attempt_id)
        assert attempt is not None
        assert attempt.dispatched_at is not None
        assert attempt.upstream_send_started_at is None
        attempt.forwarded_idempotency_key = sent
        record_id = attempt.idempotency_record_id
        session.add(attempt)
        await session.commit()
    # Drop the executor so status lookup cannot prove placement.
    get_service_registry()._executor_registry.pop(seed.tool_name, None)
    result = await McpDispatchReconciliationService(
        max_result_bytes=4096,
        status_lookups={},
    ).reconcile(idle_seconds=300)
    assert result.dispatched_uncertain == 1
    recovered = await get_mcp_dispatch_attempt_service().get_context(seed.attempt_id)
    assert recovered is not None
    assert recovered.attempt.forwarded_idempotency_key == sent
    receipt = await get_receipt_service().get_receipt_by_idempotency_record_id(
        record_id
    )
    assert receipt is not None
    assert receipt.outcome == "delivery_uncertain"
    assert receipt.forwarded_idempotency_key_hash is None
    signing = await get_receipt_service().signing_input(receipt.receipt_id)
    assert signing is not None
    assert "forwarded_idempotency_key_hash" not in signing
    assert forwarded_idempotency_key_hash(sent) not in signing


@pytest.mark.anyio
async def test_send_started_uncertain_recovery_signs_forwarded_key_hash(
    client: AsyncClient,
    clean_database: None,
) -> None:
    """Post-send crash recovery keeps the hash when send-started is durable.

    After ``mark_upstream_send_started``, a worker that dies before the
    terminal commit still looks like ``dispatch_claimed``. Manufactured
    ``delivery_uncertain`` must sign the stored key because the send
    boundary was crossed.
    """
    from app.core.time import utc_now
    from app.services.service_registry import get_service_registry
    from tests.test_mcp_dispatch_status_lookup import _seed_claimed

    seed = await _seed_claimed(client, "fwd-send-started-uncertain")
    sent = "fwd1-" + ("ef" * 32)
    factory = get_session_factory()
    async with factory() as session:
        attempt = await session.get(McpDispatchAttemptModel, seed.attempt_id)
        assert attempt is not None
        attempt.forwarded_idempotency_key = sent
        attempt.upstream_send_started_at = utc_now()
        record_id = attempt.idempotency_record_id
        session.add(attempt)
        await session.commit()
    get_service_registry()._executor_registry.pop(seed.tool_name, None)
    result = await McpDispatchReconciliationService(
        max_result_bytes=4096,
        status_lookups={},
    ).reconcile(idle_seconds=300)
    assert result.dispatched_uncertain == 1
    receipt = await get_receipt_service().get_receipt_by_idempotency_record_id(
        record_id
    )
    assert receipt is not None
    assert receipt.outcome == "delivery_uncertain"
    assert receipt.forwarded_idempotency_key_hash == forwarded_idempotency_key_hash(
        sent
    )
    signing = await get_receipt_service().signing_input(receipt.receipt_id)
    assert signing is not None
    assert forwarded_idempotency_key_hash(sent) in signing
    assert sent not in signing


@pytest.mark.anyio
async def test_status_proven_recovery_signs_persisted_forwarded_key_hash(
    client: AsyncClient,
    clean_database: None,
) -> None:
    """When status lookup proves delivery, recovery may sign the stored key."""
    from app.services.mcp_dispatch_reconciliation import UpstreamDispatchStatus
    from tests.test_mcp_dispatch_status_lookup import (
        RecordingLookup,
        UPSTREAM_RESULT,
        _reconciler,
        _seed_claimed,
    )

    seed = await _seed_claimed(client, "fwd-status-proven-hash")
    sent = "fwd1-" + ("cd" * 32)
    factory = get_session_factory()
    async with factory() as session:
        attempt = await session.get(McpDispatchAttemptModel, seed.attempt_id)
        assert attempt is not None
        attempt.forwarded_idempotency_key = sent
        record_id = attempt.idempotency_record_id
        session.add(attempt)
        await session.commit()
    lookup = RecordingLookup(
        UpstreamDispatchStatus(delivered=True, result_payload=UPSTREAM_RESULT)
    )
    result = await _reconciler(lookup).reconcile(idle_seconds=300)
    assert result.status_resolved == 1
    assert lookup.queries[-1].forwarded_idempotency_key == sent
    receipt = await get_receipt_service().get_receipt_by_idempotency_record_id(
        record_id
    )
    assert receipt is not None
    assert receipt.outcome == "success"
    assert receipt.forwarded_idempotency_key_hash == forwarded_idempotency_key_hash(
        sent
    )
    signing = await get_receipt_service().signing_input(receipt.receipt_id)
    assert signing is not None
    assert forwarded_idempotency_key_hash(sent) in signing
    assert sent not in signing


@pytest.mark.parametrize("recovery", ["retry_upgrade", "downgrade"])
def test_migration_066_recovers_when_send_started_index_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recovery: str
) -> None:
    db_path = tmp_path / "fwd-key-partial-migration.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_path}")
    config = _alembic_config()
    index_name = "ix_mcp_dispatch_attempts_upstream_send_started_at"
    command.upgrade(config, "065_receipt_langfuse_trace_id")

    def interrupt_index(conn, cursor, statement, parameters, context, executemany):
        if (
            statement.lstrip().upper().startswith("CREATE INDEX")
            and index_name in statement
        ):
            raise RuntimeError("injected index creation failure")

    event.listen(Engine, "before_cursor_execute", interrupt_index)
    try:
        with pytest.raises(RuntimeError, match="injected index creation failure"):
            command.upgrade(config, "066_receipt_forwarded_key_hash")
    finally:
        event.remove(Engine, "before_cursor_execute", interrupt_index)

    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "upstream_send_started_at" in {
            c["name"] for c in inspect(engine).get_columns("mcp_dispatch_attempts")
        }
        assert index_name not in {
            i["name"] for i in inspect(engine).get_indexes("mcp_dispatch_attempts")
        }
        if recovery == "retry_upgrade":
            command.upgrade(config, "066_receipt_forwarded_key_hash")
            assert index_name in {
                i["name"] for i in inspect(engine).get_indexes("mcp_dispatch_attempts")
            }
        else:
            # Represent a database recorded at 066 whose index is absent.
            command.stamp(config, "066_receipt_forwarded_key_hash")
        command.downgrade(config, "065_receipt_langfuse_trace_id")
        assert "upstream_send_started_at" not in {
            c["name"] for c in inspect(engine).get_columns("mcp_dispatch_attempts")
        }
        assert "forwarded_idempotency_key" not in {
            c["name"] for c in inspect(engine).get_columns("mcp_dispatch_attempts")
        }
        assert "forwarded_idempotency_key_hash" not in {
            c["name"] for c in inspect(engine).get_columns("receipts")
        }
    finally:
        engine.dispose()


@pytest.mark.anyio
@pytest.mark.parametrize("failure", ["database", "conflict"])
async def test_marker_failure_after_claim_records_uncertain_without_sending(
    client: AsyncClient,
    clean_database: None,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    provisioned = await provision_agent_wallet(client)
    tool_name = "partner-fwd-marker-failure"
    http_client, seen = _scripted_upstream("unknown_method")
    adapter = UpstreamMcpAdapter(
        _configuration(), http_client=http_client, resolver=_global_resolver
    )
    _mark_discovered(adapter, output_schema=None)
    _register_upstream(tool_name, adapter)
    permit = await create_tool_permit(
        client,
        wallet_id=provisioned["agent_wallet_id"],
        key_id=provisioned["key_id"],
        tool_name=tool_name,
        idem_key="permit-fwd-marker-failure",
    )
    body = _call_body(
        tool_name=tool_name,
        wallet_id=provisioned["agent_wallet_id"],
        permit_id=permit["permit_id"],
        idempotency_key="caller-fwd-marker-failure",
    )

    def fail_marker(conn, cursor, statement, parameters, context, executemany):
        normalized = " ".join(statement.lower().split())
        if normalized.startswith("update mcp_dispatch_attempts set"):
            assignments = normalized.split(" where ", 1)[0]
            if "upstream_send_started_at=" in assignments.replace(" ", ""):
                raise RuntimeError("injected marker write failure")

    async def reject_marker(self, attempt_id: str):
        raise DispatchAttemptConflictError("dispatch_send_started_state_invalid")

    if failure == "database":
        event.listen(Engine, "before_cursor_execute", fail_marker)
    else:
        service = get_mcp_dispatch_attempt_service()
        monkeypatch.setattr(type(service), "mark_upstream_send_started", reject_marker)
    try:
        resp = await client.post(
            "/mcp/messages", json=body, headers=provisioned["agent_headers"]
        )
    finally:
        if failure == "database":
            event.remove(Engine, "before_cursor_execute", fail_marker)
        await http_client.aclose()

    assert "tools/call" not in [entry["method"] for entry in seen]
    assert "delivery_uncertain" in resp.text, resp.text
    assert "idempotency_in_progress" not in resp.text, resp.text

    factory = get_session_factory()
    async with factory() as session:
        attempt = (
            await session.execute(
                select(McpDispatchAttemptModel).where(
                    McpDispatchAttemptModel.wallet_id == provisioned["agent_wallet_id"]
                )
            )
        ).scalar_one()
        assert attempt.state == "delivery_uncertain"
        assert attempt.upstream_send_started_at is None
        assert attempt.forwarded_idempotency_key is not None
        ledger = list(
            (
                await session.execute(
                    select(LedgerEntryModel).where(
                        LedgerEntryModel.operation_key == attempt.idempotency_record_id
                    )
                )
            ).scalars()
        )
        assert [entry.action for entry in ledger] == ["debit"]
        record_id = attempt.idempotency_record_id

    receipt = await get_receipt_service().get_receipt_by_idempotency_record_id(
        record_id
    )
    assert receipt is not None
    assert receipt.outcome == "delivery_uncertain"
    assert receipt.forwarded_idempotency_key_hash is None
    valid, reason, _ = await get_receipt_service().verify_receipt(receipt.receipt_id)
    assert (valid, reason) == (True, None)

    replay = await client.post(
        "/mcp/messages", json=body, headers=provisioned["agent_headers"]
    )
    assert "delivery_uncertain" in replay.text, replay.text
    assert "tools/call" not in [entry["method"] for entry in seen]
