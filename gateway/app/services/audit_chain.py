from __future__ import annotations

import asyncio
import json
import random
import re
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from sqlalchemy import and_, asc, desc, literal, or_, select, true, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.orm import aliased

from app.core.config import get_settings
from app.core.resilience import is_retryable_write_conflict
from app.core.time import to_naive_utc, utc_now
from app.db.database import get_session_factory
from app.db.models import (
    AuditChainHeadModel,
    ControlPlaneAuditEventModel,
    SigningKeyModel,
)
from app.services.signing_keys import (
    get_signing_key_service,
    payload_hash_matches,
    sha256_hex,
)


def audit_payload(
    *,
    event_id: str,
    created_at: datetime,
    event: str,
    wallet_id: str | None,
    tool: str | None,
    endpoint: str | None,
    auth_source: str | None,
    key_id: str | None,
    policy_decision_id: str | None,
    request_id: str | None,
    ok: bool,
    error: str | None,
    metadata_json: str | None,
    previous_hash: str | None,
    seq: int | None = None,
) -> dict[str, Any]:
    payload = {
        "event_id": event_id,
        "created_at": created_at,
        "event": event,
        "wallet_id": wallet_id,
        "tool": tool,
        "endpoint": endpoint,
        "auth_source": auth_source,
        "key_id": key_id,
        "policy_decision_id": policy_decision_id,
        "request_id": request_id,
        "ok": ok,
        "error": error,
        "metadata_json": metadata_json,
        "previous_hash": previous_hash,
    }
    # None omits the field. Sequence 0 is a real stored value on rows signed
    # before seq was covered, so it must not mean "leave seq out".
    if seq is not None:
        payload["seq"] = seq
    return payload


def _event_audit_payload(
    event: ControlPlaneAuditEventModel,
    *,
    seq: int | None,
) -> dict[str, Any]:
    return audit_payload(
        event_id=event.event_id,
        created_at=event.created_at,
        event=event.event,
        wallet_id=event.wallet_id,
        tool=event.tool,
        endpoint=event.endpoint,
        auth_source=event.auth_source,
        key_id=event.key_id,
        policy_decision_id=event.policy_decision_id,
        request_id=event.request_id,
        ok=event.ok,
        error=event.error,
        metadata_json=event.metadata_json,
        previous_hash=event.previous_hash,
        seq=seq,
    )


def _payload_matching_stored_hash(
    event: ControlPlaneAuditEventModel,
) -> dict[str, Any] | None:
    """Return the body that produces ``event.payload_hash``, or None.

    New signatures include ``seq``. Rows signed before that still match the
    body that omits it. A rewritten sequence on a new signature matches
    neither, which is what makes the number tamper-evident.
    """
    stored = event.payload_hash
    if not stored:
        return None
    current = _event_audit_payload(event, seq=event.seq)
    if payload_hash_matches(current, stored):
        return current
    legacy = _event_audit_payload(event, seq=None)
    if payload_hash_matches(legacy, stored):
        return legacy
    return None


def _chain_wallet_filter(wallet_id: str | None) -> ColumnElement[bool]:
    """Rows that belong to one wallet chain.

    The head table stores "" for a missing wallet id. A blank string is
    the same chain as NULL. Walking those rows apart made each half look
    truncated or unlinked.
    """
    column = cast(ColumnElement[str | None], ControlPlaneAuditEventModel.wallet_id)
    if wallet_id:
        return cast(ColumnElement[bool], column == wallet_id)
    return cast(ColumnElement[bool], or_(column.is_(None), column == ""))


def _sign_with_previous(
    model: ControlPlaneAuditEventModel,
    previous_hash: str | None,
    *,
    signing_key_id: str,
) -> None:
    """Sign ``model`` as the successor of ``previous_hash`` (seq set by caller).

    Pure (no DB I/O) so it can run inside an open chain-head transaction. The
    active signing key must be ensured by the caller beforehand. ``model.seq``
    is part of the signed payload, so a later edit of the sequence number
    fails verification. Rows signed before seq was covered still verify:
    their payload hash omits it, and verification accepts that older shape.
    """
    # The caller passes the predecessor. Copy it onto the model before hashing
    # so a retry against a newer head does not sign the previous attempt.
    model.previous_hash = previous_hash
    payload = _event_audit_payload(model, seq=model.seq)
    payload_hash = sha256_hex(payload)
    payload["payload_hash"] = payload_hash
    signature, signature_key_id, _ = get_signing_key_service().sign_payload_with_key_id(
        payload, signing_key_id
    )
    model.payload_hash = payload_hash
    model.chain_hash = sha256_hex(
        {
            "previous_hash": previous_hash,
            "payload_hash": payload_hash,
            "signature": signature,
        }
    )
    model.signature = signature
    model.signature_key_id = signature_key_id


async def sign_audit_model(model: ControlPlaneAuditEventModel) -> None:
    """Sign an audit event by reading the current chain head (no insert).

    Self-contained convenience used outside the append path; the persisted
    write path uses :func:`append_chained_audit_event`, which serializes
    concurrent writers.
    """
    key = await get_signing_key_service().ensure_active_key()
    factory = get_session_factory()
    async with factory() as session:
        result = await session.execute(
            select(ControlPlaneAuditEventModel)
            .where(_chain_wallet_filter(model.wallet_id), _chain_link_clause())
            .order_by(
                desc(cast(ColumnElement[Any], ControlPlaneAuditEventModel.seq)),
                desc(cast(ColumnElement[Any], ControlPlaneAuditEventModel.created_at)),
            )
            .limit(1)
        )
        previous = result.scalar_one_or_none()
    previous_hash = previous.chain_hash if previous else None
    model.seq = (previous.seq + 1) if previous else 1
    _sign_with_previous(model, previous_hash, signing_key_id=key.key_id)


class _HeadConflict(Exception):
    """A concurrent writer advanced the chain head; the append must retry."""


class AuditEventConflictError(RuntimeError):
    """A caller reused an audit event identity for different signed evidence."""


class AuditChainHeadMissingError(RuntimeError):
    """Events are stored for this chain but the head row is gone.

    Appending would sign a new genesis (empty previous hash, seq 1) and
    split the links that are already there. Callers get this instead.
    """

    reason = "audit_chain_head_missing"


class AuditChainContendedError(RuntimeError):
    """The per-wallet chain head stayed contended for the whole retry budget.

    Distinct from :class:`AuditEventConflictError`, which is a caller mistake.
    This is a transient loss: the event is signed and valid, and an append that
    reconverges on a quieter head would still record it. It exists so the
    failure leaves this module as a named, public type -- ``_HeadConflict`` is
    private and a bare ``OperationalError`` says nothing about which write lost
    -- and so a caller can tell "the chain was busy" from a substantive
    integrity fault, which is deliberately left to propagate as itself.
    """

    reason = "audit_chain_head_contention"


_AUDIT_INTENT_FIELDS = (
    "event_id",
    "created_at",
    "event",
    "wallet_id",
    "tool",
    "endpoint",
    "auth_source",
    "key_id",
    "policy_decision_id",
    "request_id",
    "ok",
    "error",
    "metadata_json",
)


def _intent_matches(
    existing: ControlPlaneAuditEventModel,
    intended: ControlPlaneAuditEventModel,
) -> bool:
    return all(
        getattr(existing, field) == getattr(intended, field)
        for field in _AUDIT_INTENT_FIELDS
    )


# Distinct from a signed audit payload. A legacy genesis body also omits
# seq and stores previous_hash None, so hashing that body alone would accept
# a genesis row whose signature and chain hash had been cleared.
_UNSIGNED_AUDIT_DOMAIN = "amw.control_plane_audit.unsigned.v1"


def unsigned_audit_commitment(event: ControlPlaneAuditEventModel) -> str:
    """Hash the event body with no chain link and no sequence.

    A replica that cannot sign stores this commitment. Later signing checks
    it before the event joins the chain, so an edited body is not signed.
    The domain keeps the hash off the signed-payload space: a legacy genesis
    payload is the same body, and must not verify as this commitment.
    """
    return sha256_hex(
        {
            "domain": _UNSIGNED_AUDIT_DOMAIN,
            "payload": audit_payload(
                event_id=event.event_id,
                created_at=event.created_at,
                event=event.event,
                wallet_id=event.wallet_id,
                tool=event.tool,
                endpoint=event.endpoint,
                auth_source=event.auth_source,
                key_id=event.key_id,
                policy_decision_id=event.policy_decision_id,
                request_id=event.request_id,
                ok=event.ok,
                error=event.error,
                metadata_json=event.metadata_json,
                previous_hash=None,
                seq=None,
            ),
        }
    )


def _chain_link_clause() -> ColumnElement[bool]:
    """Rows that already carry a chain link.

    An unsigned commitment stores seq 0 and empty link fields. Selecting
    one as the predecessor signs the next event with no previous hash.
    A damaged legacy genesis shares that empty shape and is not a
    predecessor either. Its payload hash does not match the unsigned
    domain, so verification still reports it.
    """
    model = ControlPlaneAuditEventModel
    signature_col = cast(ColumnElement[Any], model.signature)
    signature_key_col = cast(ColumnElement[Any], model.signature_key_id)
    chain_hash_col = cast(ColumnElement[Any], model.chain_hash)
    previous_hash_col = cast(ColumnElement[Any], model.previous_hash)
    return cast(
        ColumnElement[bool],
        or_(
            cast(ColumnElement[bool], model.seq != 0),
            cast(ColumnElement[bool], signature_col.is_not(None)),
            cast(ColumnElement[bool], signature_key_col.is_not(None)),
            cast(ColumnElement[bool], chain_hash_col.is_not(None)),
            cast(ColumnElement[bool], previous_hash_col.is_not(None)),
        ),
    )


def is_pending_unsigned_audit_event(event: ControlPlaneAuditEventModel) -> bool:
    """True when the row is a durable unsigned event waiting to be signed.

    Chain verification skips this shape. Clearing the signature of a signed
    row does not match this commitment, including a legacy genesis whose
    body otherwise looks unsigned, so that row stays a defect.
    """
    if (
        event.seq != 0
        or event.signature is not None
        or event.signature_key_id is not None
        or event.chain_hash is not None
        or event.previous_hash is not None
        or not event.payload_hash
    ):
        return False
    return event.payload_hash == unsigned_audit_commitment(event)


def _assert_same_audit_intent(
    existing: ControlPlaneAuditEventModel,
    intended: ControlPlaneAuditEventModel,
) -> None:
    """Adopt an existing event only when its complete signed intent matches.

    The sequence and chain fields are assigned by the winning append, so they
    are deliberately excluded from the caller intent comparison. Their hashes
    are still checked below before the persisted event is returned.
    """
    if not _intent_matches(existing, intended):
        raise AuditEventConflictError("audit_event_id_conflict")

    if (
        _payload_matching_stored_hash(existing) is None
        or existing.signature is None
        or existing.signature_key_id is None
        or existing.chain_hash
        != sha256_hex(
            {
                "previous_hash": existing.previous_hash,
                "payload_hash": existing.payload_hash,
                "signature": existing.signature,
            }
        )
    ):
        raise AuditEventConflictError("audit_event_integrity_conflict")


async def append_chained_audit_event(
    model: ControlPlaneAuditEventModel,
) -> ControlPlaneAuditEventModel:
    """Sign and persist ``model`` as the next link in its wallet's audit chain.

    Concurrency is handled with optimistic control on the per-wallet head row:
    the new ``seq``/``previous_hash`` are derived from the head, then the head
    is advanced with a conditional ``UPDATE ... WHERE last_seq = <observed>``.
    If a concurrent writer advanced the head first the update matches no rows
    and the append retries against the new head. This works identically on
    SQLite and Postgres (no reliance on ``SELECT ... FOR UPDATE``), so two
    racing writers can never share a predecessor and fork the chain.
    """
    wallet_key = model.wallet_id or ""
    # Provision the active signing key before the transaction so signing inside
    # it is pure crypto (no nested DB write / lock).
    key = await get_signing_key_service().ensure_active_key()
    factory = get_session_factory()
    # Optimistic-concurrency retry budget. Audit events are integrity records
    # and must not be dropped, so the budget is generous; backoff is a small
    # flat jitter (not growing) so contended writers reconverge quickly without
    # inflating tail latency on slow/CPU-bound runners.
    attempts = 64
    # Both races an IntegrityError can represent -- two writers inserting the
    # first head row for a wallet, or two writers inserting the same
    # deterministic event id -- are resolved by the very next pass, which
    # observes the winner's row and either returns it or updates against it. So
    # a violation that survives a couple of retries is not a race at all, and
    # spending the full budget on it only delays the real error.
    integrity_race_attempts = 2
    integrity_failures = 0
    for attempt in range(attempts):
        session = factory()
        try:
            async with session.begin():
                # A deterministic event id is the durable uniqueness claim for
                # dispatch reconciliation. Check it inside the same optimistic
                # chain-head transaction: a racing writer either sees this row
                # now or loses the head update and sees it on the next retry.
                existing = await session.get(
                    ControlPlaneAuditEventModel,
                    model.event_id,
                )
                target = model
                if existing is not None:
                    if is_pending_unsigned_audit_event(existing):
                        # Same event id, still unsigned: sign this row in
                        # place. Inserting another row would collide, and
                        # returning it unsigned would drop the signature the
                        # caller can produce now.
                        if not _intent_matches(existing, model):
                            raise AuditEventConflictError("audit_event_id_conflict")
                        target = existing
                    else:
                        _assert_same_audit_intent(existing, model)
                        return existing

                row = (
                    await session.execute(
                        select(
                            cast(Any, AuditChainHeadModel.last_seq),
                            cast(Any, AuditChainHeadModel.last_chain_hash),
                        ).where(
                            cast(
                                ColumnElement[bool],
                                AuditChainHeadModel.wallet_key == wallet_key,
                            )
                        )
                    )
                ).first()
                observed_seq = row[0] if row else 0
                previous_hash = row[1] if row else None
                if row is None:
                    # No head does not mean an empty chain. A genesis signed
                    # over rows that are already stored splits the hash links.
                    existing_rows = (
                        await session.execute(
                            select(ControlPlaneAuditEventModel).where(
                                _chain_wallet_filter(model.wallet_id)
                            )
                        )
                    ).scalars()
                    if any(
                        not is_pending_unsigned_audit_event(existing)
                        for existing in existing_rows
                    ):
                        # A first writer may have committed between the head
                        # and event reads. Only that race warrants a retry.
                        if await session.get(AuditChainHeadModel, wallet_key):
                            raise _HeadConflict()
                        # Rows exist but the head is gone. Migration 058 gives
                        # every pre-seq chain a head, so a head-less chain is
                        # a deleted head whether its rows are seq-signed or
                        # not. Refuse rather than guess and re-anchor a chain
                        # whose tail may have been removed.
                        raise AuditChainHeadMissingError("audit_chain_head_missing")
                target.seq = observed_seq + 1
                _sign_with_previous(target, previous_hash, signing_key_id=key.key_id)
                now = utc_now()
                if row is None:
                    # First event for this wallet; a unique PK collision means a
                    # concurrent writer won the race — retry against their head.
                    session.add(
                        AuditChainHeadModel(
                            wallet_key=wallet_key,
                            last_seq=target.seq,
                            last_chain_hash=target.chain_hash,
                            updated_at=now,
                        )
                    )
                    await session.flush()
                else:
                    # An UPDATE statement always yields a CursorResult at runtime;
                    # the cast()-wrapped where() clauses above erase that from the
                    # static type, so make it explicit for `.rowcount` below.
                    result = cast(
                        CursorResult[Any],
                        await session.execute(
                            update(AuditChainHeadModel)
                            .where(
                                cast(
                                    ColumnElement[bool],
                                    AuditChainHeadModel.wallet_key == wallet_key,
                                ),
                                cast(
                                    ColumnElement[bool],
                                    AuditChainHeadModel.last_seq == observed_seq,
                                ),
                            )
                            .values(
                                last_seq=target.seq,
                                last_chain_hash=target.chain_hash,
                                updated_at=now,
                            )
                        ),
                    )
                    if result.rowcount == 0:
                        raise _HeadConflict()
                session.add(target)
                if not target.ok and get_settings().TRANSPARENCY_ENABLED:
                    from app.services.transparency import append_leaf

                    metadata = json.loads(target.metadata_json or "{}")
                    action = (
                        metadata.get("request_hash")
                        if isinstance(metadata, dict)
                        else None
                    )
                    if not isinstance(action, str) or not re.fullmatch(
                        "[0-9a-f]{64}", action
                    ):
                        action = None
                    assert target.chain_hash is not None
                    await append_leaf(
                        session,
                        wallet_id=wallet_key,
                        kind="denial",
                        record_id=target.event_id,
                        digest=target.chain_hash,
                        action_hash=action,
                    )
            return target
        except (_HeadConflict, IntegrityError, OperationalError) as exc:
            # Classify before spending any of the budget. A fault no retry could
            # clear -- `no such table`, a disconnected pool -- used to burn all
            # 64 attempts and their backoff before propagating unchanged, so a
            # deterministic error arrived as a stall.
            if isinstance(exc, OperationalError) and not is_retryable_write_conflict(
                exc
            ):
                raise
            if isinstance(exc, IntegrityError):
                integrity_failures += 1
                if integrity_failures > integrity_race_attempts:
                    # Past the point where a race explains it. Re-raised with
                    # its own type: calling a real constraint violation
                    # "contended" would send a reader looking for a busy writer
                    # that never existed.
                    raise
            if attempt == attempts - 1:
                # Only a genuine contention loss is renamed, and by here the
                # exception is either a head conflict or a retryable write
                # conflict -- everything else left through the raises above.
                if isinstance(exc, IntegrityError):
                    raise
                raise AuditChainContendedError("audit_chain_head_contention") from exc
            await asyncio.sleep(random.uniform(0.002, 0.02))
        finally:
            await session.close()
    # Unreachable: attempts is a positive constant, so the loop either returns
    # or raises on its final pass. Kept as an assertion rather than the bare
    # `raise RuntimeError("audit_chain_head_contention")` that stood here, which
    # advertised a reason code no caller could ever actually receive.
    raise AssertionError("audit_chain_retry_budget_invalid")


def _clone_audit_intent(
    source: ControlPlaneAuditEventModel,
) -> ControlPlaneAuditEventModel:
    """Copy the caller intent without chain fields from a possibly half-signed row."""
    return ControlPlaneAuditEventModel(
        event_id=source.event_id,
        created_at=source.created_at,
        event=source.event,
        wallet_id=source.wallet_id,
        tool=source.tool,
        endpoint=source.endpoint,
        auth_source=source.auth_source,
        key_id=source.key_id,
        policy_decision_id=source.policy_decision_id,
        request_id=source.request_id,
        ok=source.ok,
        error=source.error,
        metadata_json=source.metadata_json,
        seq=0,
    )


async def persist_unsigned_audit_event(
    source: ControlPlaneAuditEventModel,
) -> ControlPlaneAuditEventModel:
    """Store ``source`` without a signature so a later signer can append it.

    The row is not a chain link. Verification ignores it until
    :func:`sign_pending_audit_events` (or another append of the same event
    id) signs it onto the wallet head.
    """
    stored = _clone_audit_intent(source)
    stored.payload_hash = unsigned_audit_commitment(stored)
    factory = get_session_factory()
    async with factory() as session:
        async with session.begin():
            existing = await session.get(ControlPlaneAuditEventModel, stored.event_id)
            if existing is not None:
                if is_pending_unsigned_audit_event(existing) and _intent_matches(
                    existing, stored
                ):
                    return existing
                raise AuditEventConflictError("audit_event_id_conflict")
            session.add(stored)
    return stored


async def sign_pending_audit_events(*, wallet_id: str | None = None) -> int:
    """Sign unsigned audit events recorded while this replica could not sign.

    ``wallet_id`` limits the pass to one chain. ``None`` signs every wallet.
    A row whose stored commitment no longer matches its body is not signed.
    """
    factory = get_session_factory()
    async with factory() as session:
        signature_col = cast(ColumnElement[Any], ControlPlaneAuditEventModel.signature)
        chain_hash_col = cast(
            ColumnElement[Any], ControlPlaneAuditEventModel.chain_hash
        )
        previous_hash_col = cast(
            ColumnElement[Any], ControlPlaneAuditEventModel.previous_hash
        )
        stmt = select(ControlPlaneAuditEventModel).where(
            cast(ColumnElement[bool], ControlPlaneAuditEventModel.seq == 0),
            cast(ColumnElement[bool], signature_col.is_(None)),
            cast(ColumnElement[bool], chain_hash_col.is_(None)),
            cast(ColumnElement[bool], previous_hash_col.is_(None)),
        )
        if wallet_id is not None:
            stmt = stmt.where(
                cast(
                    ColumnElement[bool],
                    ControlPlaneAuditEventModel.wallet_id == wallet_id,
                )
            )
        rows = (await session.execute(stmt)).scalars().all()
        pending = [row for row in rows if is_pending_unsigned_audit_event(row)]
        # Copy intent out of this session before append opens its own.
        clones = [_clone_audit_intent(row) for row in pending]
    signed = 0
    for clone in clones:
        await append_chained_audit_event(clone)
        signed += 1
    return signed


# Rows loaded by one statement while verifying. Memory is bounded by this page,
# not by the length of the chain.
_VERIFY_PAGE_SIZE = 250


@dataclass(frozen=True)
class AuditChainAnchor:
    """A nonempty audit head supplied by an independently verified witness."""

    wallet_id: str
    seq: int
    chain_hash: str

    def __post_init__(self) -> None:
        if (
            not isinstance(self.wallet_id, str)
            or type(self.seq) is not int
            or self.seq < 0
            or not isinstance(self.chain_hash, str)
            or not re.fullmatch(r"[0-9a-f]{64}", self.chain_hash)
        ):
            raise ValueError("invalid_audit_anchor")


@dataclass(frozen=True)
class AuditChainVerification:
    """Verdict over the span of a chain that one call actually walked.

    ``valid`` means no defect was found in that span. ``complete`` is true only
    when the walk reached the end of the chain and ran the head and deleted-tail
    checks. A capped walk returns ``complete=False`` and, for a single chain, the
    ``next_after_seq`` cursor to resume from. Legacy rows all store ``seq=0``,
    so the cursor also carries ``next_after_event_id``; pass both back. Never read ``valid=True`` with
    ``complete=False`` as a full-chain pass.
    """

    valid: bool
    checked_events: int
    first_event_id: str | None = None
    last_event_id: str | None = None
    reason: str | None = None
    broken_event_id: str | None = None
    complete: bool = True
    next_after_seq: int | None = None
    next_after_event_id: str | None = None


def effective_verify_limit(limit: int | None) -> int:
    """Events one verification call may walk: the request, clamped to the cap."""
    cap = get_settings().AUDIT_VERIFY_MAX_EVENTS
    if limit is None:
        return cap
    return max(1, min(limit, cap))


async def verify_audit_chain(
    *,
    wallet_id: str | None,
    created_after: datetime | None = None,
    created_before: datetime | None = None,
    after_seq: int | None = None,
    after_event_id: str | None = None,
    limit: int | None = None,
    trusted_anchor: AuditChainAnchor | None = None,
) -> AuditChainVerification:
    """Verify at most ``AUDIT_VERIFY_MAX_EVENTS`` events of each wallet chain.

    ``after_seq`` (with ``after_event_id``) resumes a single chain after that
    event: the ``next_after_seq`` and ``next_after_event_id`` of a partial
    verdict. ``after_event_id`` is required when ``after_seq`` is 0, because
    every pre-sequence row stores ``seq=0``. ``limit`` lowers the cap for
    this call and is clamped to it.

    For an unfiltered single wallet, pass the same independently authenticated
    ``trusted_anchor`` on every call, starting at genesis. The present event
    must match the witnessed sequence and chain hash even on a capped page.
    Only the walk itself checks signatures, so finish every page.
    """
    if trusted_anchor is not None:
        if wallet_id is None or wallet_id != trusted_anchor.wallet_id:
            raise ValueError("audit_anchor_wallet_mismatch")
        if created_after is not None or created_before is not None:
            raise ValueError("audit_anchor_requires_unfiltered_chain")
    max_events = effective_verify_limit(limit)
    if wallet_id is None:
        if after_seq is not None or after_event_id is not None:
            raise ValueError("audit_after_seq_requires_wallet")
        # Global verification: walk every per-wallet chain, INCLUDING the
        # wallet-less chain (events whose wallet_id IS NULL -- system and
        # denied-action records, chained under wallet_key ""). Previously the
        # NULL chain was silently dropped from the distinct list, so tampering
        # a wallet-less event returned valid=True.
        factory = get_session_factory()
        async with factory() as session:
            wallet_ids_result = await session.execute(
                select(cast(Any, ControlPlaneAuditEventModel.wallet_id)).distinct()
            )
            # Blank wallet ids share the "" head with NULL. Fold them into
            # one entry so this walk does not count that chain twice.
            event_wallets = {
                (None if not row[0] else row[0]) for row in wallet_ids_result.all()
            }
            # Also enumerate wallets from the chain-head table. Deriving the list
            # from events alone let an attacker who deleted ALL of a wallet's
            # events erase that wallet from the check entirely: with no events it
            # never appears in distinct_wallets, so _verify_single_chain (which
            # would flag the surviving head as audit_chain_truncated) is never
            # called for it. The head row is the durable anchor, so a wallet with
            # a head must always be verified even when its events are gone. Head
            # keys use "" for the wallet-less chain; map it back to NULL.
            head_keys_result = await session.execute(
                select(cast(Any, AuditChainHeadModel.wallet_key)).distinct()
            )
            head_wallets = {
                (row[0] if row[0] != "" else None) for row in head_keys_result.all()
            }
            distinct_wallets = event_wallets | head_wallets
        checked = 0
        all_complete = True
        first_event_id: str | None = None
        last_event_id: str | None = None
        for current_wallet_id in distinct_wallets:
            chain_result = await _verify_single_chain(
                wallet_id=current_wallet_id,
                created_after=created_after,
                created_before=created_before,
                after_seq=None,
                after_event_id=None,
                max_events=max_events,
            )
            checked += chain_result.checked_events
            first_event_id = first_event_id or chain_result.first_event_id
            last_event_id = chain_result.last_event_id or last_event_id
            if not chain_result.valid:
                return AuditChainVerification(
                    False,
                    checked,
                    first_event_id,
                    last_event_id,
                    chain_result.reason,
                    chain_result.broken_event_id,
                    complete=False,
                )
            all_complete = all_complete and chain_result.complete
        # No single cursor spans several chains. A partial global verdict says
        # so with complete=False; resume per wallet with after_seq.
        return AuditChainVerification(
            True,
            checked,
            first_event_id,
            last_event_id,
            complete=all_complete,
        )

    return await _verify_single_chain(
        wallet_id=wallet_id,
        created_after=created_after,
        created_before=created_before,
        after_seq=after_seq,
        after_event_id=after_event_id,
        max_events=max_events,
        trusted_anchor=trusted_anchor,
    )


async def _event_defect(
    event: ControlPlaneAuditEventModel,
    *,
    expected_previous_hash: str | None,
    check_signature: bool,
    session: AsyncSession | None = None,
    key_cache: dict[str, SigningKeyModel | None] | None = None,
) -> tuple[str | None, dict[str, Any] | None]:
    """``(reason, payload)``: the first defect's reason, or None if sound.

    Check order is the verifier's contract: payload hash, previous-hash link,
    signature, then the chain hash that binds all three.
    """
    payload = _payload_matching_stored_hash(event)
    if payload is None:
        return "audit_payload_hash_mismatch", None
    if event.previous_hash != expected_previous_hash:
        return "audit_previous_hash_mismatch", payload
    if check_signature:
        if not event.signature or not event.signature_key_id:
            return "audit_signature_missing", payload
        signed_payload = {
            **payload,
            "payload_hash": event.payload_hash,
            "alg": "Ed25519",
            "kid": event.signature_key_id,
        }
        service = get_signing_key_service()
        if key_cache is None:
            ok = await service.verify_payload(
                signed_payload,
                signature=event.signature,
                key_id=event.signature_key_id,
                session=session,
            )
        else:
            # One chain walk can check thousands of events signed by a handful
            # of keys. Read each key row once per walk, not once per event.
            if event.signature_key_id not in key_cache:
                key_cache[event.signature_key_id] = await service.get_public_key(
                    event.signature_key_id, session=session
                )
            ok = service.verify_payload_with_key(
                signed_payload,
                signature=event.signature,
                key=key_cache[event.signature_key_id],
            )
        if not ok:
            return "audit_signature_invalid", payload
    expected_chain_hash = sha256_hex(
        {
            "previous_hash": event.previous_hash,
            "payload_hash": event.payload_hash,
            "signature": event.signature,
        }
    )
    if event.chain_hash != expected_chain_hash:
        return "audit_chain_hash_mismatch", payload
    return None, payload


def _after_cursor(cursor: tuple[int, datetime, str]) -> ColumnElement[bool]:
    """Rows strictly after ``(seq, created_at, event_id)`` in walk order."""
    seq, created_at, event_id = cursor
    model = ControlPlaneAuditEventModel
    return cast(
        ColumnElement[bool],
        or_(
            cast(Any, model.seq) > seq,
            and_(
                cast(Any, model.seq) == seq,
                or_(
                    cast(Any, model.created_at) > created_at,
                    and_(
                        cast(Any, model.created_at) == created_at,
                        cast(Any, model.event_id) > event_id,
                    ),
                ),
            ),
        ),
    )


async def verify_audit_event_link(
    event: ControlPlaneAuditEventModel,
    *,
    session: AsyncSession | None = None,
) -> AuditChainVerification:
    """Verify one event and its link to its immediate predecessor.

    Checks the payload hash, the signature, the chain hash, and that
    ``previous_hash`` equals the chain hash of the closest earlier event of the
    same wallet chain (or that none exists when it is None). Reads one row, so
    its cost does not depend on the chain length. It is NOT a chain walk:
    ``complete`` is always False, and sequence holes or a deleted tail are
    outside its scope.
    """
    if is_pending_unsigned_audit_event(event):
        return AuditChainVerification(
            False,
            1,
            event.event_id,
            event.event_id,
            "audit_signature_pending",
            event.event_id,
            complete=False,
        )
    chain_filter = _chain_wallet_filter(event.wallet_id)
    # The idempotency repair sweep already holds an owner lock. Reuse its
    # session for the predecessor and signing key even on a one-slot pool.
    context = nullcontext(session) if session is not None else get_session_factory()()
    async with context as db:
        if event.seq > 0:
            result = await db.execute(
                select(cast(Any, ControlPlaneAuditEventModel.chain_hash))
                .where(
                    chain_filter,
                    cast(
                        ColumnElement[bool], ControlPlaneAuditEventModel.seq < event.seq
                    ),
                    _chain_link_clause(),
                )
                .order_by(
                    desc(cast(ColumnElement[Any], ControlPlaneAuditEventModel.seq)),
                    desc(
                        cast(ColumnElement[Any], ControlPlaneAuditEventModel.created_at)
                    ),
                )
                .limit(1)
            )
        elif event.previous_hash is not None:
            # Rows signed before sequence numbers all store seq=0, so order
            # cannot name the predecessor. Find the row whose chain hash this
            # event claims as its previous hash; none means the link is broken.
            result = await db.execute(
                select(cast(Any, ControlPlaneAuditEventModel.chain_hash))
                .where(
                    chain_filter,
                    cast(
                        ColumnElement[bool],
                        ControlPlaneAuditEventModel.chain_hash == event.previous_hash,
                    ),
                )
                .limit(1)
            )
        else:
            result = None
        predecessor = result.first() if result is not None else None
        expected_previous = predecessor[0] if predecessor else None
        reason, _ = await _event_defect(
            event,
            expected_previous_hash=expected_previous,
            check_signature=True,
            session=db,
        )
    return AuditChainVerification(
        reason is None,
        1,
        event.event_id,
        event.event_id,
        reason,
        event.event_id if reason else None,
        complete=False,
    )


async def _verify_single_chain(
    *,
    wallet_id: str | None,
    created_after: datetime | None = None,
    created_before: datetime | None = None,
    after_seq: int | None = None,
    after_event_id: str | None = None,
    max_events: int | None = None,
    trusted_anchor: AuditChainAnchor | None = None,
) -> AuditChainVerification:
    """Verify one wallet's audit chain, walking at most ``max_events`` events.

    ``wallet_id=None`` and ``wallet_id=""`` are the wallet-less chain
    (NULL and blank ids together). The walk pages by the keyset ``(seq, created_at,
    event_id)``, so rows sharing ``seq=0`` (pre-sequence rows) page correctly, carrying
    the previous chain hash across pages, so memory is bounded by the page size.
    """
    if max_events is None:
        max_events = effective_verify_limit(None)
    created_after = to_naive_utc(created_after) if created_after else None
    created_before = to_naive_utc(created_before) if created_before else None
    chain_filter = _chain_wallet_filter(wallet_id)
    seq_col = cast(ColumnElement[Any], ControlPlaneAuditEventModel.seq)
    factory = get_session_factory()

    previous_hash: str | None = None
    # Keyset position of the last walked event: (seq, created_at, event_id).
    cursor: tuple[int, datetime, str] | None = None
    expected_seq = 1
    # First event the head-missing check can name: the resume cursor event, or
    # the first event walked. Any stored event proves the chain has a head.
    first_evidence: str | None = None
    # Last walked event as (event_id, seq, chain_hash); seeded from the cursor.
    last_walked: tuple[str, int, str | None] | None = None
    if after_seq is not None or after_event_id is not None:
        anchor_stmt = select(
            cast(Any, ControlPlaneAuditEventModel.event_id),
            cast(Any, ControlPlaneAuditEventModel.chain_hash),
            cast(Any, ControlPlaneAuditEventModel.seq),
            cast(Any, ControlPlaneAuditEventModel.created_at),
        ).where(chain_filter)
        if after_event_id is not None:
            anchor_stmt = anchor_stmt.where(
                cast(
                    ColumnElement[bool],
                    ControlPlaneAuditEventModel.event_id == after_event_id,
                )
            )
        if after_seq is not None:
            anchor_stmt = anchor_stmt.where(seq_col == after_seq)
        async with factory() as session:
            anchors = (await session.execute(anchor_stmt.limit(2))).all()
        if not anchors:
            return AuditChainVerification(
                False, 0, reason="audit_cursor_event_missing", complete=False
            )
        if len(anchors) > 1:
            # Several rows share the cursor's seq. Only legacy rows (seq 0) may;
            # elsewhere a duplicate seq is itself a defect.
            legacy = anchors[0][2] == 0
            return AuditChainVerification(
                False,
                0,
                reason="audit_cursor_ambiguous" if legacy else "audit_sequence_gap",
                broken_event_id=None if legacy else anchors[1][0],
                complete=False,
            )
        anchor_id, anchor_hash, anchor_seq, anchor_created = anchors[0]
        previous_hash = anchor_hash
        cursor = (anchor_seq, anchor_created, anchor_id)
        last_walked = (anchor_id, anchor_seq, anchor_hash)
        expected_seq = anchor_seq + 1
        # The cursor event is evidence for the head-missing check below. Without
        # it, deleting every later event and the head row would leave nothing to
        # walk, and a resumed verification would report a clean, complete pass.
        first_evidence = anchor_id

    walked = 0
    checked = 0
    # Signing key rows by key_id, read once for this walk (see _event_defect).
    key_cache: dict[str, SigningKeyModel | None] = {}
    first_walked_id: str | None = None
    first_event_id: str | None = None
    last_event_id: str | None = None
    first_seq_break: str | None = None
    head: AuditChainHeadModel | None = None
    reached_end = False

    # Keep the external checkpoint comparison in the same snapshot as each
    # page and its head. A separate query could see a different database
    # state. A later append is fine if the witnessed link still exists.
    anchor_match: ColumnElement[bool] = true()
    if trusted_anchor is not None:
        hash_col = cast(ColumnElement[str], ControlPlaneAuditEventModel.chain_hash)
        anchor_match = (
            select(literal(1))
            .where(
                chain_filter,
                seq_col == trusted_anchor.seq,
                hash_col == trusted_anchor.chain_hash,
            )
            .exists()
        )

    while True:
        page_size = min(_VERIFY_PAGE_SIZE, max_events - walked)
        page_stmt = select(ControlPlaneAuditEventModel).where(chain_filter)
        if cursor is not None:
            page_stmt = page_stmt.where(_after_cursor(cursor))
        page_stmt = page_stmt.order_by(
            asc(seq_col),
            asc(cast(ColumnElement[Any], ControlPlaneAuditEventModel.created_at)),
            asc(cast(ColumnElement[Any], ControlPlaneAuditEventModel.event_id)),
        ).limit(page_size)

        async with factory() as session:
            # One statement gives this page and the head the same database
            # snapshot. A separate head SELECT could see a legitimate concurrent
            # append and label the earlier event snapshot as a truncated chain.
            # Anchor the outer joins to one row so an empty or deleted event
            # set still loads its head and truncation remains detectable.
            anchor = select(anchor_match.label("present")).subquery()
            event_rows = aliased(ControlPlaneAuditEventModel, page_stmt.subquery())
            head_rows = aliased(
                AuditChainHeadModel,
                select(AuditChainHeadModel)
                .where(
                    cast(
                        ColumnElement[bool],
                        AuditChainHeadModel.wallet_key == (wallet_id or ""),
                    )
                )
                .subquery(),
            )
            snapshot = await session.execute(
                select(event_rows, head_rows, anchor.c.present)
                .select_from(anchor)
                .outerjoin(event_rows, true())
                .outerjoin(head_rows, true())
                .order_by(
                    cast(ColumnElement[Any], event_rows.seq),
                    cast(ColumnElement[Any], event_rows.created_at),
                    cast(ColumnElement[Any], event_rows.event_id),
                )
            )
            rows = snapshot.all()
        if trusted_anchor is not None and (not rows or not rows[0][2]):
            return AuditChainVerification(
                False,
                checked,
                first_event_id,
                last_event_id,
                reason="audit_anchor_missing",
                complete=False,
            )
        page = [row[0] for row in rows if row[0] is not None]
        head = rows[0][1] if rows else None

        for event in page:
            # Not a chain link yet. Skipping it keeps a missing signing key
            # from failing verification of events that are already signed.
            if is_pending_unsigned_audit_event(event):
                continue
            in_window = (
                created_after is None or event.created_at >= created_after
            ) and (created_before is None or event.created_at <= created_before)
            if in_window:
                checked += 1
                first_event_id = first_event_id or event.event_id
                last_event_id = event.event_id
            if first_walked_id is None:
                first_walked_id = event.event_id
            defect, payload = await _event_defect(
                event,
                expected_previous_hash=previous_hash,
                check_signature=in_window,
                key_cache=key_cache,
            )
            if defect is not None:
                return AuditChainVerification(
                    False,
                    checked,
                    first_event_id,
                    last_event_id,
                    defect,
                    event.event_id,
                    complete=False,
                )
            if payload is not None and "seq" not in payload:
                # Legacy signature: stored seq cannot prove contiguity.
                expected_seq = event.seq + 1
            else:
                if first_seq_break is None and event.seq != expected_seq:
                    first_seq_break = event.event_id
                expected_seq = event.seq + 1
            if first_evidence is None:
                first_evidence = event.event_id
            previous_hash = event.chain_hash
            last_walked = (event.event_id, event.seq, event.chain_hash)

        walked += len(page)
        if page:
            cursor = (page[-1].seq, page[-1].created_at, page[-1].event_id)
        if len(page) < page_size:
            reached_end = True
            break
        # A full page: more rows may follow. A second row sharing the last seq
        # sorts after the cursor and is walked next, where the sequence check
        # flags it. Only at the cap does the walk stop, so ask whether anything
        # remains beyond the last walked event.
        if walked >= max_events:
            assert cursor is not None
            async with factory() as session:
                more = (
                    await session.execute(
                        select(cast(Any, ControlPlaneAuditEventModel.event_id))
                        .where(chain_filter, _after_cursor(cursor))
                        .limit(1)
                    )
                ).first()
            reached_end = more is None
            break

    def head_level_failure(reason: str, broken: str | None) -> AuditChainVerification:
        return AuditChainVerification(
            False,
            walked,
            first_walked_id,
            last_walked[0] if last_walked else None,
            reason,
            broken,
            complete=reached_end,
        )

    # The head and sequence also belong to the chain. Skipping them when the
    # head row is gone lets a deleted tail or renumbered seq verify. The
    # deleted-tail comparison needs the end of the chain, so it runs only when
    # the walk reached it.
    if head is None:
        if first_evidence is not None:
            return head_level_failure("audit_chain_head_missing", first_evidence)
    else:
        if reached_end and (
            last_walked is None
            or last_walked[1] != head.last_seq
            or last_walked[2] != head.last_chain_hash
        ):
            return head_level_failure(
                "audit_chain_truncated", last_walked[0] if last_walked else None
            )
        if first_seq_break is not None:
            return head_level_failure("audit_sequence_gap", first_seq_break)

    return AuditChainVerification(
        True,
        checked,
        first_event_id,
        last_event_id,
        complete=reached_end,
        next_after_seq=None if reached_end or cursor is None else cursor[0],
        next_after_event_id=None if reached_end or cursor is None else cursor[2],
    )
