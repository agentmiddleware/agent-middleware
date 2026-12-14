"""Adversarial checks for audit hash-chain tamper and sequence gaps.

These tests mutate stored rows the way a database writer can: delete a
link, renumber seq, drop the head, or split the wallet-less chain. They
do not call the network.
"""

from __future__ import annotations

import importlib.util
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import delete, select

from app.core.time import utc_now
from app.db.database import get_engine, get_session_factory
from app.db.models import AuditChainHeadModel, ControlPlaneAuditEventModel
from app.services.audit_chain import (
    AuditChainContendedError,
    AuditChainHeadMissingError,
    _clone_audit_intent,
    _sign_with_previous,
    append_chained_audit_event,
    is_pending_unsigned_audit_event,
    persist_unsigned_audit_event,
    verify_audit_chain,
    verify_audit_event_link,
)
from app.services.audit_log import record_audit_event
from app.services.signing_keys import get_signing_key_service, sha256_hex
from tests.test_audit_chain import _payload_without_seq


@pytest.mark.anyio
async def test_middle_deletion_breaks_the_hash_link(clean_database):
    """Removing a middle link must not leave a valid chain.

    The survivor's previous hash still names the deleted link, so the
    walk cannot close. This was already rejected before the sequence
    check; the test pins that reason.
    """
    wallet_id = "wlt-middle-delete"
    for n in range(3):
        await record_audit_event(
            event="trust.middle", wallet_id=wallet_id, metadata={"n": n}
        )

    factory = get_session_factory()
    async with factory() as session:
        middle = (
            (
                await session.execute(
                    select(ControlPlaneAuditEventModel)
                    .where(ControlPlaneAuditEventModel.wallet_id == wallet_id)
                    .order_by(ControlPlaneAuditEventModel.seq)
                )
            )
            .scalars()
            .all()
        )[1]
        await session.delete(middle)
        await session.commit()

    result = await verify_audit_chain(wallet_id=wallet_id)
    assert result.valid is False
    assert result.reason == "audit_previous_hash_mismatch"


@pytest.mark.anyio
@pytest.mark.parametrize("deleted_seqs", [(4,), (3,), (3, 4), (2,)])
async def test_windowed_verify_finds_deleted_legacy_and_modern_links(
    clean_database, deleted_seqs
):
    wallet_id = f"wlt-{uuid4()}"
    base = utc_now()
    for seq in range(1, 7):
        await record_audit_event(
            event="trust.window-link",
            wallet_id=wallet_id,
            created_at=base + timedelta(seconds=seq),
            metadata={"seq": seq},
        )

    factory = get_session_factory()
    async with factory() as session:
        rows = (
            (
                await session.execute(
                    select(ControlPlaneAuditEventModel)
                    .where(ControlPlaneAuditEventModel.wallet_id == wallet_id)
                    .order_by(ControlPlaneAuditEventModel.seq)
                )
            )
            .scalars()
            .all()
        )
        assert [row.seq for row in rows] == list(range(1, 7))
        previous_hash = None
        for row in rows[:3]:
            row.previous_hash = previous_hash
            payload = _payload_without_seq(row)
            row.payload_hash = sha256_hex(payload)
            payload["payload_hash"] = row.payload_hash
            assert row.signature_key_id is not None
            row.signature, row.signature_key_id, _ = (
                get_signing_key_service().sign_payload_with_key_id(
                    payload, row.signature_key_id
                )
            )
            row.chain_hash = sha256_hex(
                {
                    "previous_hash": previous_hash,
                    "payload_hash": row.payload_hash,
                    "signature": row.signature,
                }
            )
            previous_hash = row.chain_hash
        for row in rows[3:]:
            assert row.signature_key_id is not None
            _sign_with_previous(row, previous_hash, signing_key_id=row.signature_key_id)
            previous_hash = row.chain_hash
        head = await session.get(AuditChainHeadModel, wallet_id)
        assert head is not None
        head.last_chain_hash = previous_hash
        await session.commit()

    window = {"created_after": rows[-1].created_at}
    intact = await verify_audit_chain(wallet_id=wallet_id, **window)
    assert intact.valid is True, intact
    assert intact.checked_events == 1
    assert intact.first_event_id == intact.last_event_id == rows[-1].event_id

    async with factory() as session:
        for row in rows:
            if row.seq in deleted_seqs:
                stored = await session.get(ControlPlaneAuditEventModel, row.event_id)
                assert stored is not None
                await session.delete(stored)
        await session.commit()

    result = await verify_audit_chain(wallet_id=wallet_id, **window)
    assert result.valid is False
    assert result.reason == "audit_previous_hash_mismatch"
    assert result.broken_event_id == rows[max(deleted_seqs)].event_id

    if deleted_seqs == (3,):
        # A writer can repair linkage and re-sign the modern suffix. The
        # first seq-signed row must still reveal the gap after legacy rows.
        async with factory() as session:
            survivors = (
                (
                    await session.execute(
                        select(ControlPlaneAuditEventModel)
                        .where(ControlPlaneAuditEventModel.wallet_id == wallet_id)
                        .order_by(ControlPlaneAuditEventModel.seq)
                    )
                )
                .scalars()
                .all()
            )
            previous_hash = survivors[1].chain_hash
            for row in survivors[2:]:
                assert row.signature_key_id is not None
                _sign_with_previous(
                    row, previous_hash, signing_key_id=row.signature_key_id
                )
                previous_hash = row.chain_hash
            head = await session.get(AuditChainHeadModel, wallet_id)
            assert head is not None
            head.last_chain_hash = previous_hash
            await session.commit()

        relinked = await verify_audit_chain(wallet_id=wallet_id, **window)
        assert relinked.valid is False
        assert relinked.reason == "audit_sequence_gap"
        assert relinked.broken_event_id == rows[3].event_id


@pytest.mark.anyio
async def test_renumbered_sequence_gap_is_rejected(clean_database):
    """Renumbering breaks a signature; a signed gap breaks contiguity."""
    wallet_id = "wlt-seq-gap"
    for n in range(3):
        await record_audit_event(
            event="trust.gap", wallet_id=wallet_id, metadata={"n": n}
        )

    factory = get_session_factory()
    async with factory() as session:
        rows = (
            (
                await session.execute(
                    select(ControlPlaneAuditEventModel)
                    .where(ControlPlaneAuditEventModel.wallet_id == wallet_id)
                    .order_by(ControlPlaneAuditEventModel.seq)
                )
            )
            .scalars()
            .all()
        )
        rows[-1].seq += 1
        head = await session.get(AuditChainHeadModel, wallet_id)
        assert head is not None
        head.last_seq = rows[-1].seq
        session.add(rows[-1])
        session.add(head)
        await session.commit()

    result = await verify_audit_chain(wallet_id=wallet_id)
    assert result.valid is False
    assert result.reason == "audit_payload_hash_mismatch"

    async with factory() as session:
        rows = (
            (
                await session.execute(
                    select(ControlPlaneAuditEventModel)
                    .where(ControlPlaneAuditEventModel.wallet_id == wallet_id)
                    .order_by(ControlPlaneAuditEventModel.seq)
                )
            )
            .scalars()
            .all()
        )
        tail = rows[-1]
        assert tail.signature_key_id is not None
        # Seq-less signatures are exempt; only a valid seq-signed gap reaches
        # the contiguity check.
        _sign_with_previous(
            tail, rows[-2].chain_hash, signing_key_id=tail.signature_key_id
        )
        head = await session.get(AuditChainHeadModel, wallet_id)
        assert head is not None
        head.last_chain_hash = tail.chain_hash
        await session.commit()

    result = await verify_audit_chain(wallet_id=wallet_id)
    assert result.valid is False
    assert result.reason == "audit_sequence_gap"
    assert result.broken_event_id is not None

    windowed = await verify_audit_chain(
        wallet_id=wallet_id,
        created_after=datetime(2000, 1, 1),
    )
    assert windowed.valid is False
    assert windowed.reason == "audit_sequence_gap"


@pytest.mark.anyio
async def test_duplicate_sequence_is_rejected(clean_database):
    """A duplicate breaks its signature and, if re-signed, contiguity."""
    wallet_id = "wlt-dup-seq"
    base = utc_now()
    for n in range(3):
        await record_audit_event(
            event="trust.dup",
            wallet_id=wallet_id,
            created_at=base + timedelta(seconds=n),
            metadata={"n": n},
        )

    factory = get_session_factory()
    async with factory() as session:
        rows = (
            (
                await session.execute(
                    select(ControlPlaneAuditEventModel)
                    .where(ControlPlaneAuditEventModel.wallet_id == wallet_id)
                    .order_by(ControlPlaneAuditEventModel.seq)
                )
            )
            .scalars()
            .all()
        )
        rows[-1].seq = rows[-2].seq
        head = await session.get(AuditChainHeadModel, wallet_id)
        assert head is not None
        head.last_seq = rows[-1].seq
        head.last_chain_hash = rows[-1].chain_hash
        session.add(rows[-1])
        session.add(head)
        await session.commit()

    result = await verify_audit_chain(wallet_id=wallet_id)
    assert result.valid is False
    assert result.reason == "audit_payload_hash_mismatch"

    async with factory() as session:
        rows = (
            (
                await session.execute(
                    select(ControlPlaneAuditEventModel)
                    .where(ControlPlaneAuditEventModel.wallet_id == wallet_id)
                    .order_by(
                        ControlPlaneAuditEventModel.seq,
                        ControlPlaneAuditEventModel.created_at,
                    )
                )
            )
            .scalars()
            .all()
        )
        tail = rows[-1]
        assert tail.signature_key_id is not None
        _sign_with_previous(
            tail, rows[-2].chain_hash, signing_key_id=tail.signature_key_id
        )
        head = await session.get(AuditChainHeadModel, wallet_id)
        assert head is not None
        head.last_chain_hash = tail.chain_hash
        await session.commit()

    result = await verify_audit_chain(wallet_id=wallet_id)
    assert result.valid is False
    assert result.reason == "audit_sequence_gap"


@pytest.mark.anyio
@pytest.mark.parametrize(
    "window",
    [
        {"created_after": datetime(2000, 1, 1)},
        {"created_before": datetime(2099, 1, 1)},
        {
            "created_after": datetime(2000, 1, 1),
            "created_before": datetime(2099, 1, 1),
        },
    ],
)
async def test_time_window_does_not_hide_a_deleted_tail(clean_database, window):
    """A wide time window must not skip the head anchor.

    Deleting the tail leaves a hash-valid prefix. Verification used to
    load the head only when both time filters were absent, so any window
    that still covered the survivors returned valid.
    """
    wallet_id = "wlt-window-tail"
    for n in range(3):
        await record_audit_event(
            event="trust.windowtail", wallet_id=wallet_id, metadata={"n": n}
        )

    factory = get_session_factory()
    async with factory() as session:
        last = (
            (
                await session.execute(
                    select(ControlPlaneAuditEventModel)
                    .where(ControlPlaneAuditEventModel.wallet_id == wallet_id)
                    .order_by(ControlPlaneAuditEventModel.seq.desc())
                )
            )
            .scalars()
            .first()
        )
        await session.delete(last)
        await session.commit()

    plain = await verify_audit_chain(wallet_id=wallet_id)
    assert plain.valid is False
    assert plain.reason == "audit_chain_truncated"

    windowed = await verify_audit_chain(wallet_id=wallet_id, **window)
    assert windowed.valid is False
    assert windowed.reason == "audit_chain_truncated"


@pytest.mark.anyio
async def test_window_that_excludes_every_event_keeps_a_valid_chain(clean_database):
    """An empty window is not a truncated chain when the full chain is intact."""
    wallet_id = "wlt-window-empty"
    await record_audit_event(event="trust.keep", wallet_id=wallet_id)
    result = await verify_audit_chain(
        wallet_id=wallet_id,
        created_before=datetime(2000, 1, 1),
    )
    assert result.valid is True
    assert result.checked_events == 0


@pytest.mark.anyio
async def test_missing_head_on_a_modern_chain_is_rejected(clean_database):
    """Dropping the head row must not make the remaining events look complete.

    The head is the anchor for tail deletion. With the row gone, the old
    verifier skipped that check and returned valid.
    """
    wallet_id = "wlt-head-gone"
    for n in range(2):
        await record_audit_event(
            event="trust.head", wallet_id=wallet_id, metadata={"n": n}
        )

    factory = get_session_factory()
    async with factory() as session:
        head = await session.get(AuditChainHeadModel, wallet_id)
        assert head is not None
        await session.delete(head)
        await session.commit()

    result = await verify_audit_chain(wallet_id=wallet_id)
    assert result.valid is False
    assert result.reason == "audit_chain_head_missing"


@pytest.mark.anyio
async def test_append_refuses_to_start_a_new_genesis_when_the_head_is_gone(
    clean_database,
):
    """The next append must not sign a fresh genesis over a live chain.

    Without a head the append treated the wallet as empty, stored seq 1
    with an empty previous hash, and left the older links unverifiable.
    """
    wallet_id = "wlt-head-append"
    for n in range(2):
        await record_audit_event(
            event="trust.headappend", wallet_id=wallet_id, metadata={"n": n}
        )

    factory = get_session_factory()
    async with factory() as session:
        head = await session.get(AuditChainHeadModel, wallet_id)
        assert head is not None
        await session.delete(head)
        await session.commit()

    with pytest.raises(AuditChainHeadMissingError, match="audit_chain_head_missing"):
        await record_audit_event(
            event="trust.headappend", wallet_id=wallet_id, metadata={"n": 2}
        )

    async with factory() as session:
        count = (
            (
                await session.execute(
                    select(ControlPlaneAuditEventModel).where(
                        ControlPlaneAuditEventModel.wallet_id == wallet_id
                    )
                )
            )
            .scalars()
            .all()
        )
    assert len(count) == 2
    result = await verify_audit_chain(wallet_id=wallet_id)
    assert result.valid is False
    assert result.reason == "audit_chain_head_missing"


@pytest.mark.anyio
async def test_missing_head_error_is_non_retryable(clean_database, monkeypatch):
    wallet_id = f"wlt-{uuid4()}"
    await record_audit_event(event="trust.headappend", wallet_id=wallet_id)

    factory = get_session_factory()
    async with factory() as session:
        head = await session.get(AuditChainHeadModel, wallet_id)
        assert head is not None
        await session.delete(head)
        await session.commit()

    from app.services import audit_chain

    attempts = 0

    def counted_factory():
        nonlocal attempts
        attempts += 1
        return factory()

    monkeypatch.setattr(audit_chain, "get_session_factory", lambda: counted_factory)
    with pytest.raises(AuditChainHeadMissingError) as excinfo:
        await record_audit_event(event="trust.headappend", wallet_id=wallet_id)

    assert excinfo.value.reason == "audit_chain_head_missing"
    assert not isinstance(excinfo.value, AuditChainContendedError)
    assert attempts == 1


@pytest.mark.anyio
async def test_blank_wallet_id_shares_the_wallet_less_chain(clean_database):
    """NULL and "" are one chain, because they already share one head key.

    Verification used to walk them separately. Each half then failed: the
    NULL side looked truncated, and the blank side did not link to genesis.
    """
    await record_audit_event(event="system.a", wallet_id=None, metadata={"n": 1})
    await record_audit_event(event="system.b", wallet_id="", metadata={"n": 2})

    global_result = await verify_audit_chain(wallet_id=None)
    assert global_result.valid is True, global_result
    assert global_result.checked_events == 2

    blank = await verify_audit_chain(wallet_id="")
    assert blank.valid is True, blank
    assert blank.checked_events == 2


async def _make_legacy_chain(wallet_id: str | None, count: int = 2) -> str | None:
    """Rewrite ``count`` real events as a chain from before seq existed.

    Migration 017 stamped existing events with seq 0 and signed them without
    seq. Returns the terminal chain hash. The wallet's head row is removed,
    which is the state migration 058 starts from.
    """
    base = utc_now()
    for n in range(count):
        await record_audit_event(
            event="trust.legacy",
            wallet_id=wallet_id,
            created_at=base + timedelta(seconds=n),
            metadata={"n": n},
        )
    factory = get_session_factory()
    async with factory() as session:
        rows = (
            (
                await session.execute(
                    select(ControlPlaneAuditEventModel)
                    .where(
                        ControlPlaneAuditEventModel.wallet_id == wallet_id
                        if wallet_id
                        else ControlPlaneAuditEventModel.wallet_id.is_(None)
                    )
                    .order_by(ControlPlaneAuditEventModel.created_at)
                )
            )
            .scalars()
            .all()
        )
        previous_hash = None
        for row in rows:
            row.seq = 0
            row.previous_hash = previous_hash
            payload = _payload_without_seq(row)
            row.payload_hash = sha256_hex(payload)
            payload["payload_hash"] = row.payload_hash
            assert row.signature_key_id is not None
            row.signature, row.signature_key_id, _ = (
                get_signing_key_service().sign_payload_with_key_id(
                    payload, row.signature_key_id
                )
            )
            row.chain_hash = sha256_hex(
                {
                    "previous_hash": previous_hash,
                    "payload_hash": row.payload_hash,
                    "signature": row.signature,
                }
            )
            previous_hash = row.chain_hash
            session.add(row)
        head = await session.get(AuditChainHeadModel, wallet_id or "")
        assert head is not None
        await session.delete(head)
        await session.commit()
    return previous_hash


async def _run_seal_migration() -> None:
    """Run migration 058's upgrade against the test database."""
    path = (
        Path(__file__).resolve().parents[1]
        / "migrations"
        / "versions"
        / "058_seal_legacy_audit_chains.py"
    )
    spec = importlib.util.spec_from_file_location("seal_legacy_audit_chains", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def apply(sync_connection) -> None:  # noqa: ANN001
        with Operations.context(MigrationContext.configure(sync_connection)):
            module.upgrade()

    engine = get_engine()
    assert engine is not None
    async with engine.begin() as connection:
        await connection.run_sync(apply)


@pytest.mark.anyio
async def test_legacy_seq_zero_chain_without_a_head_is_missing_its_head(
    clean_database,
):
    """A chain of seq 0 rows with no head is a deleted head, not a legacy chain.

    Migration 058 gives every real pre-seq chain a head, so the verifier no
    longer excuses a head-less chain, and the writer no longer re-anchors it.
    """
    wallet_id = "wlt-legacy-seq0"
    await _make_legacy_chain(wallet_id)

    result = await verify_audit_chain(wallet_id=wallet_id)
    assert result.valid is False, result
    assert result.reason == "audit_chain_head_missing"

    with pytest.raises(AuditChainHeadMissingError, match="audit_chain_head_missing"):
        await record_audit_event(
            event="trust.legacy", wallet_id=wallet_id, metadata={"n": 2}
        )
    factory = get_session_factory()
    async with factory() as session:
        stored = (
            (
                await session.execute(
                    select(ControlPlaneAuditEventModel).where(
                        ControlPlaneAuditEventModel.wallet_id == wallet_id
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(stored) == 2
        assert await session.get(AuditChainHeadModel, wallet_id) is None


@pytest.mark.anyio
async def test_migration_058_seals_a_legacy_chain_and_the_writer_continues_it(
    clean_database,
):
    wallet_id = "wlt-legacy-sealed"
    terminal_hash = await _make_legacy_chain(wallet_id)

    await _run_seal_migration()

    factory = get_session_factory()
    async with factory() as session:
        head = await session.get(AuditChainHeadModel, wallet_id)
        assert head is not None
        assert (head.last_seq, head.last_chain_hash) == (0, terminal_hash)
    sealed = await verify_audit_chain(wallet_id=wallet_id)
    assert sealed.valid is True, sealed
    assert sealed.checked_events == 2

    # The next append continues from the sealed head, as it continued from the
    # terminal legacy event before.
    await record_audit_event(
        event="trust.legacy", wallet_id=wallet_id, metadata={"n": 2}
    )
    async with factory() as session:
        appended = (
            await session.execute(
                select(ControlPlaneAuditEventModel).where(
                    ControlPlaneAuditEventModel.wallet_id == wallet_id,
                    ControlPlaneAuditEventModel.seq == 1,
                )
            )
        ).scalar_one()
        assert appended.previous_hash == terminal_hash
        head = await session.get(AuditChainHeadModel, wallet_id)
        assert head is not None
        assert (head.last_seq, head.last_chain_hash) == (1, appended.chain_hash)
    result = await verify_audit_chain(wallet_id=wallet_id)
    assert result.valid is True, result
    assert result.checked_events == 3


async def _rewrite_as_sealed_legacy_chain(wallet_id: str) -> str:
    """Resign recorded rows as a pre-sequence chain and seal the head.

    Returns the chain hash of the legacy tail. The head represents the
    migration-058 anchor and is the predecessor a later recovery must keep.
    """
    factory = get_session_factory()
    async with factory() as session:
        rows = (
            (
                await session.execute(
                    select(ControlPlaneAuditEventModel)
                    .where(ControlPlaneAuditEventModel.wallet_id == wallet_id)
                    .order_by(ControlPlaneAuditEventModel.created_at)
                )
            )
            .scalars()
            .all()
        )
        previous_hash = None
        tail_hash = ""
        for row in rows:
            row.seq = 0
            row.previous_hash = previous_hash
            payload = _payload_without_seq(row)
            row.payload_hash = sha256_hex(payload)
            payload["payload_hash"] = row.payload_hash
            assert row.signature_key_id is not None
            row.signature, row.signature_key_id, _ = (
                get_signing_key_service().sign_payload_with_key_id(
                    payload, row.signature_key_id
                )
            )
            row.chain_hash = sha256_hex(
                {
                    "previous_hash": previous_hash,
                    "payload_hash": row.payload_hash,
                    "signature": row.signature,
                }
            )
            previous_hash = row.chain_hash
            tail_hash = row.chain_hash
            session.add(row)
        head = await session.get(AuditChainHeadModel, wallet_id)
        assert head is not None
        head.last_seq = 0
        head.last_chain_hash = tail_hash
        await session.commit()
    return tail_hash


@pytest.mark.anyio
async def test_pending_recovery_continues_a_sealed_legacy_chain(clean_database):
    """A newer unsigned row must not become the predecessor of a legacy tail.

    Legacy rows all store seq 0 and the migration-sealed head anchors their
    tail. A signing outage then records an unsigned event, and a second newer
    unsigned row is still waiting when recovery signs the first. Predecessor
    selection has to ignore both unsigned rows.
    """
    wallet_id = "wlt-legacy-pending-recovery"
    base = utc_now()
    for n in range(2):
        await record_audit_event(
            event="trust.legacy",
            wallet_id=wallet_id,
            created_at=base + timedelta(seconds=n),
            metadata={"n": n},
        )
    tail_hash = await _rewrite_as_sealed_legacy_chain(wallet_id)

    outage = ControlPlaneAuditEventModel(
        event_id="audit-legacy-outage",
        created_at=base + timedelta(seconds=10),
        event="mcp.refund_reconciliation.resolved",
        wallet_id=wallet_id,
        ok=True,
        metadata_json="{}",
    )
    await persist_unsigned_audit_event(outage)
    still_pending = ControlPlaneAuditEventModel(
        event_id="audit-legacy-still-pending",
        created_at=base + timedelta(seconds=11),
        event="mcp.refund_reconciliation.resolved",
        wallet_id=wallet_id,
        ok=True,
        metadata_json='{"later": true}',
    )
    await persist_unsigned_audit_event(still_pending)

    recovered = await append_chained_audit_event(_clone_audit_intent(outage))
    assert recovered.seq == 1
    assert recovered.previous_hash == tail_hash
    assert recovered.signature
    assert is_pending_unsigned_audit_event(recovered) is False

    factory = get_session_factory()
    async with factory() as session:
        waiting = await session.get(ControlPlaneAuditEventModel, still_pending.event_id)
    assert waiting is not None
    assert is_pending_unsigned_audit_event(waiting) is True

    link = await verify_audit_event_link(recovered)
    assert link.valid is True, link
    chain = await verify_audit_chain(wallet_id=wallet_id)
    assert chain.valid is True, chain
    assert chain.checked_events == 3


@pytest.mark.anyio
async def test_stripped_legacy_genesis_is_not_a_pending_commitment(clean_database):
    """Clearing legacy signing evidence must not make the chain look empty.

    A legacy genesis payload already omits seq and has no previous hash.
    Removing its signature, signing key, and chain hash used to leave a
    payload hash that matched the unsigned commitment, so verification
    skipped the only event and reported a valid chain.
    """
    wallet_id = "wlt-legacy-genesis-stripped"
    await record_audit_event(
        event="trust.legacy",
        wallet_id=wallet_id,
        metadata={"n": 0},
    )
    await _rewrite_as_sealed_legacy_chain(wallet_id)

    factory = get_session_factory()
    async with factory() as session:
        event = (
            await session.execute(
                select(ControlPlaneAuditEventModel).where(
                    ControlPlaneAuditEventModel.wallet_id == wallet_id
                )
            )
        ).scalar_one()
        event.signature = None
        event.signature_key_id = None
        event.chain_hash = None
        session.add(event)
        await session.commit()
        stored_id = event.event_id

    async with factory() as session:
        damaged = await session.get(ControlPlaneAuditEventModel, stored_id)
    assert damaged is not None
    # The stored hash is still the legacy genesis body. That body is what
    # an unsigned commitment used to hash, so recognition must not use it.
    assert damaged.seq == 0
    assert damaged.previous_hash is None
    assert damaged.payload_hash == sha256_hex(_payload_without_seq(damaged))
    assert is_pending_unsigned_audit_event(damaged) is False

    chain = await verify_audit_chain(wallet_id=wallet_id)
    assert chain.valid is False
    assert chain.reason == "audit_signature_missing"
    assert chain.broken_event_id == stored_id

    link = await verify_audit_event_link(damaged)
    assert link.valid is False
    assert link.reason == "audit_signature_missing"
    assert link.broken_event_id == stored_id


@pytest.mark.anyio
async def test_deleting_the_tail_and_the_head_of_a_sealed_chain_is_detected(
    clean_database,
):
    """The case in issue 277: every later event and the head row are deleted."""
    wallet_id = "wlt-legacy-tail-deleted"
    await _make_legacy_chain(wallet_id)
    factory = get_session_factory()
    async with factory() as session:
        legacy_event_id = (
            await session.execute(
                select(ControlPlaneAuditEventModel.event_id)
                .where(ControlPlaneAuditEventModel.wallet_id == wallet_id)
                .order_by(ControlPlaneAuditEventModel.created_at)
                .limit(1)
            )
        ).scalar_one()
    await _run_seal_migration()
    for n in range(2):
        await record_audit_event(
            event="trust.modern", wallet_id=wallet_id, metadata={"n": n}
        )
    assert (await verify_audit_chain(wallet_id=wallet_id)).valid is True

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

    full = await verify_audit_chain(wallet_id=wallet_id)
    assert full.valid is False, full
    assert full.reason == "audit_chain_head_missing"
    resumed = await verify_audit_chain(
        wallet_id=wallet_id, after_seq=0, after_event_id=legacy_event_id
    )
    assert resumed.valid is False, resumed
    assert resumed.reason == "audit_chain_head_missing"


@pytest.mark.anyio
async def test_migration_058_leaves_heads_and_deleted_heads_alone(clean_database):
    """Sealing covers only a legacy chain with no head and no modern event."""
    kept = "wlt-legacy-has-head"
    modern_no_head = "wlt-modern-head-deleted"
    await _make_legacy_chain(kept)
    assert await _head_snapshot(kept) is None
    # Seal once, then run the migration again: a chain that already has a head
    # is not touched.
    await _run_seal_migration()
    first = await _head_snapshot(kept)
    assert first is not None
    await _run_seal_migration()
    assert await _head_snapshot(kept) == first

    for n in range(2):
        await record_audit_event(
            event="trust.modern", wallet_id=modern_no_head, metadata={"n": n}
        )
    factory = get_session_factory()
    async with factory() as session:
        await session.execute(
            delete(AuditChainHeadModel).where(
                AuditChainHeadModel.wallet_key == modern_no_head
            )
        )
        await session.commit()
    await _run_seal_migration()
    assert await _head_snapshot(modern_no_head) is None
    result = await verify_audit_chain(wallet_id=modern_no_head)
    assert result.valid is False
    assert result.reason == "audit_chain_head_missing"


@pytest.mark.anyio
async def test_migration_058_seals_the_wallet_less_chain_under_one_key(
    clean_database,
):
    terminal_hash = await _make_legacy_chain(None)

    await _run_seal_migration()

    assert await _head_snapshot("") == (0, terminal_hash)
    result = await verify_audit_chain(wallet_id=None)
    assert result.valid is True, result
    assert result.checked_events == 2


async def _head_snapshot(wallet_key: str) -> tuple[int, str | None] | None:
    factory = get_session_factory()
    async with factory() as session:
        head = await session.get(AuditChainHeadModel, wallet_key)
        return None if head is None else (head.last_seq, head.last_chain_hash)
