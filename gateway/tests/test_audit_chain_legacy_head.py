"""A chain of pre-sequence rows needs its head row like any other chain.

Rows signed before sequence numbers all store ``seq=0``. A chain of only such
rows used to be legitimate without a head, so deleting every seq-signed event
and the head left a state the verifier could not tell from an untouched legacy
chain. Migration 059 gives those chains a head. From then on a chain with
events and no head is never clean. These tests do not call the network.
"""

from __future__ import annotations

import importlib.util
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import delete, select

from app.core.time import utc_now
from app.db.database import get_session_factory
from app.db.models import AuditChainHeadModel, ControlPlaneAuditEventModel
from app.services.audit_chain import (
    AuditChainHeadMissingError,
    verify_audit_chain,
)
from app.services.audit_log import record_audit_event
from app.services.signing_keys import get_signing_key_service, sha256_hex
from tests.test_audit_chain import _payload_without_seq

_MIGRATION_PATH = (
    Path(__file__).resolve().parents[1]
    / "migrations"
    / "versions"
    / "059_audit_chain_legacy_heads.py"
)


def _load_migration():
    spec = importlib.util.spec_from_file_location(
        "migration_059_audit_chain_legacy_heads", _MIGRATION_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def _run_backfill() -> None:
    """Run the migration's backfill on the test database, as upgrade() does."""
    migration = _load_migration()
    factory = get_session_factory()
    async with factory() as session:
        connection = await session.connection()
        await connection.run_sync(migration.backfill_legacy_heads)
        await session.commit()


async def _seed_legacy_rows(wallet_id: str | None, count: int, prefix: str) -> list:
    """Store a chain signed before seq existed: seq=0 rows and no head row."""
    service = get_signing_key_service()
    key = await service.ensure_active_key()
    start = utc_now() - timedelta(minutes=5)
    previous_hash = None
    rows = []
    for n in range(count):
        row = ControlPlaneAuditEventModel(
            event_id=f"audit-{prefix}-{n:03d}",
            created_at=start + timedelta(milliseconds=n),
            seq=0,
            event="trust.legacy",
            wallet_id=wallet_id,
            ok=True,
            metadata_json="{}",
        )
        row.previous_hash = previous_hash
        payload = _payload_without_seq(row)
        row.payload_hash = sha256_hex(payload)
        payload["payload_hash"] = row.payload_hash
        row.signature, row.signature_key_id, _ = service.sign_payload_with_key_id(
            payload, key.key_id
        )
        row.chain_hash = sha256_hex(
            {
                "previous_hash": previous_hash,
                "payload_hash": row.payload_hash,
                "signature": row.signature,
            }
        )
        previous_hash = row.chain_hash
        rows.append(row)
    factory = get_session_factory()
    async with factory() as session:
        session.add_all(rows)
        await session.commit()
    return [(row.event_id, row.chain_hash) for row in rows]


async def _head(wallet_key: str) -> AuditChainHeadModel | None:
    factory = get_session_factory()
    async with factory() as session:
        return await session.get(AuditChainHeadModel, wallet_key)


async def _delete_modern_tail_and_head(wallet_id: str) -> None:
    factory = get_session_factory()
    async with factory() as session:
        await session.execute(
            delete(ControlPlaneAuditEventModel).where(
                ControlPlaneAuditEventModel.wallet_id == wallet_id,
                ControlPlaneAuditEventModel.seq > 0,
            )
        )
        await session.execute(
            delete(AuditChainHeadModel).where(
                AuditChainHeadModel.wallet_key == wallet_id
            )
        )
        await session.commit()


async def _legacy_chain_with_modern_tail(wallet_id: str, prefix: str) -> list:
    """A migrated legacy chain that has since recorded seq-signed events."""
    legacy = await _seed_legacy_rows(wallet_id, 3, prefix)
    await _run_backfill()
    for n in range(2):
        await record_audit_event(
            event="trust.modern", wallet_id=wallet_id, metadata={"n": n}
        )
    intact = await verify_audit_chain(wallet_id=wallet_id)
    assert intact.valid is True and intact.complete is True, intact
    assert intact.checked_events == 5
    return legacy


@pytest.mark.anyio
async def test_deleted_modern_tail_and_head_fail_a_full_walk(clean_database):
    wallet_id = "wlt-anchor-full"
    legacy = await _legacy_chain_with_modern_tail(wallet_id, "full")

    await _delete_modern_tail_and_head(wallet_id)

    result = await verify_audit_chain(wallet_id=wallet_id)
    assert result.valid is False
    assert result.reason == "audit_chain_head_missing"
    # Every surviving link is sound; the last one is where the chain stops.
    assert result.broken_event_id == legacy[-1][0]
    assert result.complete is True

    everything = await verify_audit_chain(wallet_id=None)
    assert everything.valid is False
    assert everything.reason == "audit_chain_head_missing"


@pytest.mark.anyio
@pytest.mark.parametrize("resume_index", [0, 2])
async def test_deleted_modern_tail_and_head_fail_a_walk_resumed_at_seq_zero(
    clean_database, resume_index
):
    """A seq=0 cursor is evidence too, even with nothing left to walk after it."""
    wallet_id = "wlt-anchor-resume"
    legacy = await _legacy_chain_with_modern_tail(wallet_id, "resume")

    await _delete_modern_tail_and_head(wallet_id)

    resumed = await verify_audit_chain(
        wallet_id=wallet_id, after_seq=0, after_event_id=legacy[resume_index][0]
    )
    assert resumed.valid is False
    assert resumed.reason == "audit_chain_head_missing"


@pytest.mark.anyio
async def test_append_does_not_rebuild_the_head_over_a_deleted_tail(clean_database):
    """The next append must not write a new head and hide the deletion."""
    wallet_id = "wlt-anchor-append"
    await _legacy_chain_with_modern_tail(wallet_id, "append")

    await _delete_modern_tail_and_head(wallet_id)

    with pytest.raises(AuditChainHeadMissingError, match="audit_chain_head_missing"):
        await record_audit_event(event="trust.modern", wallet_id=wallet_id)

    assert await _head(wallet_id) is None
    factory = get_session_factory()
    async with factory() as session:
        stored = (
            (
                await session.execute(
                    select(ControlPlaneAuditEventModel.seq).where(
                        ControlPlaneAuditEventModel.wallet_id == wallet_id
                    )
                )
            )
            .scalars()
            .all()
        )
    assert stored == [0, 0, 0]
    result = await verify_audit_chain(wallet_id=wallet_id)
    assert result.valid is False
    assert result.reason == "audit_chain_head_missing"


@pytest.mark.anyio
async def test_legacy_chain_without_a_head_is_not_a_clean_pass(clean_database):
    """Before the backfill runs, a head-less legacy chain is not vouched for."""
    wallet_id = "wlt-anchor-unmigrated"
    await _seed_legacy_rows(wallet_id, 2, "unmigrated")

    result = await verify_audit_chain(wallet_id=wallet_id)
    assert result.valid is False
    assert result.reason == "audit_chain_head_missing"
    with pytest.raises(AuditChainHeadMissingError):
        await record_audit_event(event="trust.modern", wallet_id=wallet_id)


@pytest.mark.anyio
async def test_backfill_gives_each_legacy_chain_a_head_it_can_continue_from(
    clean_database,
):
    wallet_id = "wlt-anchor-backfill"
    legacy = await _seed_legacy_rows(wallet_id, 3, "backfill")
    wallet_less = await _seed_legacy_rows(None, 2, "walletless")

    await _run_backfill()

    head = await _head(wallet_id)
    assert head is not None
    assert (head.last_seq, head.last_chain_hash) == (0, legacy[-1][1])
    wallet_less_head = await _head("")
    assert wallet_less_head is not None
    assert (wallet_less_head.last_seq, wallet_less_head.last_chain_hash) == (
        0,
        wallet_less[-1][1],
    )

    for chain, events in ((wallet_id, 3), ("", 2)):
        result = await verify_audit_chain(wallet_id=chain)
        assert result.valid is True and result.complete is True, result
        assert result.checked_events == events

    appended = await record_audit_event(event="trust.modern", wallet_id=wallet_id)
    factory = get_session_factory()
    async with factory() as session:
        stored = await session.get(ControlPlaneAuditEventModel, appended.event_id)
        assert stored is not None
        assert stored.seq == 1
        assert stored.previous_hash == legacy[-1][1]
    head = await _head(wallet_id)
    assert head is not None
    assert (head.last_seq, head.last_chain_hash) == (1, stored.chain_hash)
    result = await verify_audit_chain(wallet_id=wallet_id)
    assert result.valid is True and result.complete is True, result
    assert result.checked_events == 4


@pytest.mark.anyio
async def test_backfill_leaves_other_chains_alone_and_can_run_again(clean_database):
    legacy_wallet = "wlt-anchor-rerun"
    legacy = await _seed_legacy_rows(legacy_wallet, 2, "rerun")
    # A seq-signed chain whose head is gone is already a reported defect. The
    # backfill must not paper over it.
    headless_modern = "wlt-anchor-headless-modern"
    await record_audit_event(event="trust.modern", wallet_id=headless_modern)
    intact_modern = "wlt-anchor-intact-modern"
    await record_audit_event(event="trust.modern", wallet_id=intact_modern)
    intact_before = await _head(intact_modern)
    assert intact_before is not None
    factory = get_session_factory()
    async with factory() as session:
        await session.execute(
            delete(AuditChainHeadModel).where(
                AuditChainHeadModel.wallet_key == headless_modern
            )
        )
        await session.commit()

    await _run_backfill()
    await record_audit_event(event="trust.modern", wallet_id=legacy_wallet)
    advanced = await _head(legacy_wallet)
    assert advanced is not None and advanced.last_seq == 1
    await _run_backfill()

    assert await _head(headless_modern) is None
    result = await verify_audit_chain(wallet_id=headless_modern)
    assert result.reason == "audit_chain_head_missing"
    intact_after = await _head(intact_modern)
    assert intact_after is not None
    assert (intact_after.last_seq, intact_after.last_chain_hash) == (
        intact_before.last_seq,
        intact_before.last_chain_hash,
    )
    rerun = await _head(legacy_wallet)
    assert rerun is not None
    assert (rerun.last_seq, rerun.last_chain_hash) == (
        advanced.last_seq,
        advanced.last_chain_hash,
    )
    assert rerun.last_chain_hash != legacy[-1][1]
    result = await verify_audit_chain(wallet_id=legacy_wallet)
    assert result.valid is True and result.complete is True, result
