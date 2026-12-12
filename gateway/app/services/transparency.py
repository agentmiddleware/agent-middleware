"""Commit receipt and denial digests transactionally. Sealing is asynchronous."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from datetime import timezone
from typing import Any, Literal

from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col

from app.core.config import get_settings
from app.core.time import utc_now
from app.db.database import get_session_factory
from app.db.models import AuditChainHeadModel
from app.db.transparency_models import (
    TransparencyCheckpoint,
    TransparencyHead,
    TransparencyLeaf,
)
from app.services.signing_keys import (
    canonical_json,
    get_signing_key_service,
    sha256_hex,
)

logger = logging.getLogger(__name__)
BATCH_SECONDS = 600


def current_period() -> int:
    epoch = int(utc_now().replace(tzinfo=timezone.utc).timestamp())
    return epoch - epoch % BATCH_SECONDS


async def append_leaf(
    session: AsyncSession,
    *,
    wallet_id: str,
    kind: Literal["denial", "receipt", "outcome"],
    record_id: str,
    digest: str,
    action_hash: str | None,
) -> None:
    """Inside the artifact transaction only. Never publish or contact a witness here."""
    if not get_settings().TRANSPARENCY_ENABLED:
        return
    # SQLite and Postgres serialize this upsert with the sealer's UPDATE.
    # Take max(writer, next open period, last assigned period) in both
    # dialects. A delayed writer must not split a newer unsealed batch.
    row = (
        await session.execute(
            text("""
        INSERT INTO transparency_heads
            (wallet_key, last_seq, last_period, next_period, sealed_seq)
        VALUES (:wallet, 1, :period, :period, 0)
        ON CONFLICT (wallet_key) DO UPDATE SET
            last_seq = transparency_heads.last_seq + 1,
            last_period = CASE
              WHEN transparency_heads.next_period > :period
                AND transparency_heads.next_period >= transparency_heads.last_period
                THEN transparency_heads.next_period
              WHEN transparency_heads.last_period > :period
                THEN transparency_heads.last_period
              ELSE :period END
        RETURNING last_seq, last_period
        """),
            {"wallet": wallet_id, "period": current_period()},
        )
    ).one()
    session.add(
        TransparencyLeaf(
            wallet_key=wallet_id,
            seq=row.last_seq,
            period=row.last_period,
            kind=kind,
            record_id=record_id,
            digest=digest,
            action_hash=action_hash,
        )
    )
    await session.flush()


async def _entries(
    session: AsyncSession, wallet: str, period: int
) -> list[dict[str, Any]]:
    records = (
        await session.execute(
            select(TransparencyLeaf)
            .where(
                col(TransparencyLeaf.wallet_key) == wallet,
                col(TransparencyLeaf.period) == period,
            )
            .order_by(col(TransparencyLeaf.seq))
        )
    ).scalars()
    return [row.model_dump(exclude={"wallet_key", "period"}) for row in records]


async def _seal(wallet: str, cutoff: int, key_id: str) -> bool:
    from b2a_sdk.transparency import VERSION, merkle_root

    async with get_session_factory().begin() as session:
        signer = get_signing_key_service()
        await signer.validate_prepared_signing_key(key_id, session=session)
        # No-op UPDATE obtains a write lock on both SQLite and PostgreSQL.
        head = (
            await session.execute(
                update(TransparencyHead)
                .where(
                    col(TransparencyHead.wallet_key) == wallet,
                    col(TransparencyHead.next_period) < cutoff,
                )
                .values(sealed_seq=col(TransparencyHead.sealed_seq))
                .returning(TransparencyHead)
            )
        ).scalar_one_or_none()
        if head is None:
            return False
        period = head.next_period
        if head.previous:
            prior = await session.get(
                TransparencyCheckpoint, (wallet, period - BATCH_SECONDS)
            )
            if prior is None or sha256_hex(prior.signing_input) != head.previous:
                raise ValueError("transparency_checkpoint_gap")
        entries = await _entries(session, wallet, period)
        end_seq = head.sealed_seq + len(entries)
        if any(
            item["seq"] != seq for seq, item in enumerate(entries, head.sealed_seq + 1)
        ):
            raise ValueError("transparency_sequence_gap")
        if end_seq > head.last_seq or (
            head.last_period <= period and end_seq != head.last_seq
        ):
            raise ValueError("transparency_tail_missing")
        if end_seq < head.last_seq:
            following = await session.get(TransparencyLeaf, (wallet, end_seq + 1))
            if following is None or following.period <= period:
                raise ValueError("transparency_sequence_gap")
        audit = await session.get(AuditChainHeadModel, wallet)
        claims = {
            "version": VERSION,
            "wallet_id": wallet,
            "start": period,
            "end": period + BATCH_SECONDS,
            "offset": head.sealed_seq,
            "count": len(entries),
            "previous": head.previous,
            "root": merkle_root(entries),
            "audit_seq_at_seal": audit.last_seq if audit else 0,
            "audit_hash_at_seal": audit.last_chain_hash if audit else None,
            "alg": "Ed25519",
            "kid": key_id,
        }
        signature, _, payload_hash = signer.sign_payload_with_key_id(claims, key_id)
        raw = canonical_json({**claims, "payload_hash": payload_hash})
        session.add(
            TransparencyCheckpoint(
                wallet_key=wallet,
                period=period,
                signing_input=raw,
                signature=signature,
            )
        )
        head.previous = sha256_hex(raw)
        head.sealed_seq = end_seq
        head.next_period += BATCH_SECONDS
        return True


async def seal_due_batches() -> int:
    """Close elapsed intervals, including empty periods. Bounded catch-up per tick."""
    if not get_settings().TRANSPARENCY_ENABLED:
        return 0
    cutoff = current_period()
    async with get_session_factory()() as session:
        wallets = (
            (
                await session.execute(
                    select(col(TransparencyHead.wallet_key))
                    .where(col(TransparencyHead.next_period) < cutoff)
                    .order_by(col(TransparencyHead.next_period))
                )
            )
            .scalars()
            .all()
        )
    if not wallets:
        return 0
    key = await get_signing_key_service().ensure_active_key()
    sealed = 0
    for wallet in wallets:
        try:
            for _ in range(12):
                if not await _seal(wallet, cutoff, key.key_id):
                    break
                sealed += 1
        except Exception as exc:
            # Keep other wallets sealing and leave the failed interval pending.
            logger.warning("Transparency seal deferred (%s)", type(exc).__name__)
    return sealed


async def export_batch(wallet: str, period: int) -> dict[str, Any] | None:
    async with get_session_factory()() as session:
        row = await session.get(TransparencyCheckpoint, (wallet, period))
        if row is None:
            return None
        return {
            **row.model_dump(exclude={"wallet_key", "period"}),
            "leaves": await _entries(session, wallet, period),
        }


async def attest_batch(wallet: str, period: int, witness: str, timestamp: str) -> bool:
    """Accept external evidence once, only after independent verification."""
    from b2a_sdk.transparency import IncompleteProofError, verify_transparency

    proof = await export_batch(wallet, period)
    if not proof:
        raise LookupError("checkpoint_not_found")
    if proof["witness_signature"]:
        return (
            proof["witness_signature"] == witness
            and proof["timestamp_response"] == timestamp
        )
    settings = get_settings()
    key = await get_signing_key_service().get_public_key(
        json.loads(proof["signing_input"])["kid"]
    )
    if (
        not key
        or key.status == "disabled"
        or not settings.TRANSPARENCY_WITNESS_PUBLIC_KEY_B64
    ):
        raise IncompleteProofError("missing trusted signer")
    proof.update(witness_signature=witness, timestamp_response=timestamp)
    await asyncio.to_thread(
        verify_transparency,
        proof,
        {key.key_id: base64.b64decode(key.public_key_b64, validate=True)},
        wallet_id=wallet,
        period=period,
        witness_key=base64.b64decode(
            settings.TRANSPARENCY_WITNESS_PUBLIC_KEY_B64, validate=True
        ),
        tsa_ca=settings.TRANSPARENCY_TSA_CA_FILE,
    )
    async with get_session_factory().begin() as session:
        saved = (
            await session.execute(
                update(TransparencyCheckpoint)
                .where(
                    col(TransparencyCheckpoint.wallet_key) == wallet,
                    col(TransparencyCheckpoint.period) == period,
                    col(TransparencyCheckpoint.signing_input) == proof["signing_input"],
                    col(TransparencyCheckpoint.signature) == proof["signature"],
                    col(TransparencyCheckpoint.witness_signature).is_(None),
                )
                .values(witness_signature=witness, timestamp_response=timestamp)
                .returning(col(TransparencyCheckpoint.period))
            )
        ).scalar_one_or_none()
    if saved is not None:
        return True

    # Another verifier may have committed while we checked the signatures.
    # Read its committed row in a fresh transaction, outside the prior
    # session's identity map. An identical retry must bind the same checkpoint.
    async with get_session_factory()() as reader:
        current = await reader.get(TransparencyCheckpoint, (wallet, period))
        return (
            current is not None
            and current.signing_input == proof["signing_input"]
            and current.signature == proof["signature"]
            and current.witness_signature == witness
            and current.timestamp_response == timestamp
        )
