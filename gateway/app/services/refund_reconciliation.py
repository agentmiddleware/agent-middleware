"""Exact-once operator repair for failed governed MCP charge refunds."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import json
import logging
from typing import Any, Literal, cast

from sqlalchemy import and_, or_, select, update as sa_update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.core.resilience import run_with_write_conflict_retry
from app.core.time import utc_now
from app.db.database import get_session_factory
from app.db.models import (
    HumanApprovalModel,
    IdempotencyRecordModel,
    LedgerEntryModel,
    McpDispatchAttemptModel,
    PermitModel,
    ReceiptModel,
    WalletModel,
)
from app.db.sql_expressions import clamped_decrement
from app.schemas.trust import RefundReconciliationItem
from app.schemas.trust import ReceiptResponse
from app.services.permits import get_permit_service
from app.services.receipts import get_receipt_service
from app.services.refund_ownership import (
    UNSIGNED_RECEIPT_KEY,
    UNSIGNED_RECEIPT_VERSION,
    _unsigned_marker,
    lock_refund_checkpoint,
)
from app.services.signing_keys import (
    SigningKeyError,
    get_signing_key_service,
    sha256_hex,
)

logger = logging.getLogger(__name__)


RECONCILIATION_KIND = "mcp_failed_refund"
RECONCILIATION_VERSION = 1


class RefundReconciliationError(RuntimeError):
    """Fail-closed reconciliation state or linkage error."""

    def __init__(self, reason: str, *, status_code: int = 409) -> None:
        self.reason = reason
        self.status_code = status_code
        super().__init__(reason)


class RefundReconciliationContendedError(RuntimeError):
    """``create_pending`` lost write conflicts for its whole restart budget.

    Nothing is durable: the receipt, the work item and the record update share
    one transaction, so every exhausted attempt rolled back whole. The same
    budget bounds the restart on a signing key retired under an attempt, so
    this is also what a rotation that lands under every attempt ends in.

    It is deliberately its own type rather than a reuse of
    ``ReceiptWriteContendedError``, which is the closest-looking fit and would
    be actively dangerous here. This site is only ever reached *after* the tool
    ran, the caller was charged and the refund already failed, and the routers
    treat that neighbouring type as the pre-effect, retryable one: the legacy
    REST ladder answers it ``409`` with "retry this key", and the unwind in
    ``_execute_registered_tool`` abandons the in-progress idempotency record to
    make that advice true. Both are correct for a receipt lost before any
    effects and catastrophic for a charge already taken -- together they would
    free the key and invite a second execution of a call the caller has already
    paid for.

    Nothing in the routers catches this type, which is the point: it reaches
    ``_finalize_unrefunded_failure``, the one caller, and is re-typed there to
    the non-retryable ``TerminalRecordContendedError``. Left uncaught by
    accident it would fall to the unclassified channel -- the bug this replaces
    -- which is bad but never unsafe, so the failure mode of forgetting the
    re-type is the honest one rather than the double-charge.
    """

    reason = "refund_reconciliation_write_contended"

    def __init__(self) -> None:
        super().__init__(self.reason)


def build_pending_refund_reconciliation(
    *,
    receipt_id: str | None,
    wallet_id: str,
    permit_id: str,
    ledger_entry_id: str,
    credits: Decimal,
) -> dict[str, Any]:
    """Build the durable work-item embedded in the original replay record."""
    return {
        "kind": RECONCILIATION_KIND,
        "version": RECONCILIATION_VERSION,
        "status": "pending",
        "receipt_id": receipt_id,
        "wallet_id": wallet_id,
        "permit_id": permit_id,
        "ledger_entry_id": ledger_entry_id,
        "refund_entry_id": f"refund-{ledger_entry_id}",
        "credits": str(credits),
        "resolved_at": None,
    }


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _timestamp_in_current_period(
    timestamp: datetime,
    period_start: datetime | None,
) -> bool:
    return period_start is None or _as_utc(timestamp) >= _as_utc(period_start)


class RefundReconciliationService:
    """Resolve pending failed refunds against one locked durable work item.

    The process-local lock makes SQLite tests and a single worker deterministic.
    PostgreSQL's row locks remain the cross-process correctness boundary.
    """

    _process_lock = asyncio.Lock()

    @staticmethod
    async def _assert_approval_binding(
        session: AsyncSession,
        *,
        record: IdempotencyRecordModel,
        permit: PermitModel,
        approval_id: str | None,
        wallet_id: str,
        tool_name: str,
    ) -> None:
        """Reject unsigned or mismatched approval evidence before receipt signing."""
        if not permit.requires_human_approval:
            if approval_id is not None:
                raise RefundReconciliationError(
                    "refund_reconciliation_approval_linkage_invalid"
                )
            return
        if approval_id is None:
            raise RefundReconciliationError("refund_reconciliation_approval_required")
        approval = await session.get(HumanApprovalModel, approval_id)
        if (
            approval is None
            or approval.wallet_id != wallet_id
            or approval.permit_id != permit.permit_id
            or approval.tool != tool_name
            or approval.idempotency_key != record.idempotency_key
            or approval.status != "consumed"
        ):
            raise RefundReconciliationError(
                "refund_reconciliation_approval_linkage_invalid"
            )

    async def create_pending(
        self,
        *,
        wallet_id: str,
        endpoint: str,
        idempotency_key: str,
        permit_id: str,
        key_id: str | None,
        tool_name: str,
        request_payload: dict[str, Any] | None,
        ledger_entry_id: str,
        credits_authorized: Decimal,
        credits_charged: Decimal,
        audit_event_id: str | None,
        reason: str,
        dispatch_attempt_id: str | None = None,
        approval_id: str | None = None,
        response_payload: dict[str, Any] | None = None,
        response_hash_override: str | None = None,
        counterparty: str | None = None,
        request_hash: str | None = None,
        forwarded_idempotency_key_hash: str | None = None,
        _from_unsigned: bool = False,
    ) -> tuple[ReceiptResponse | None, dict[str, Any]]:
        """Atomically insert the receipt ID and durable pending work item.

        When the receipt cannot be signed (any ``SigningKeyError`` that is not
        the one restart reason, for example a key retired or disabled after
        the call was admitted), the debt is still recorded: the stored
        response carries the pending work item with ``receipt_id`` ``None``
        and an ``unsigned_receipt`` marker holding everything needed to sign
        the receipt later. The receipt is then ``None`` in the return value.
        ``sign_unsigned_pending`` signs it from a replica whose key can sign,
        through this same method with ``_from_unsigned=True``, which accepts
        that marker as the checkpoint instead of an empty response.
        """
        if (request_payload is None) == (request_hash is None):
            raise RefundReconciliationError("refund_reconciliation_request_invalid")

        async def validated_checkpoint(
            session: AsyncSession,
            *,
            lock: bool = False,
        ) -> IdempotencyRecordModel:
            query = select(IdempotencyRecordModel).where(
                cast(
                    ColumnElement[bool],
                    IdempotencyRecordModel.wallet_id == wallet_id,
                ),
                cast(
                    ColumnElement[bool],
                    IdempotencyRecordModel.endpoint == endpoint,
                ),
                cast(
                    ColumnElement[bool],
                    IdempotencyRecordModel.idempotency_key == idempotency_key,
                ),
            )
            if lock:
                query = query.with_for_update()
            record = (await session.execute(query)).scalar_one_or_none()
            if (
                record is None
                or record.ledger_entry_id != ledger_entry_id
                or record.response_reference is not None
            ):
                raise RefundReconciliationError(
                    "refund_reconciliation_checkpoint_invalid"
                )
            # A fresh checkpoint has no stored response yet; signing an
            # unsigned pending item later starts from its marker instead.
            if _from_unsigned:
                if _unsigned_marker(record) is None:
                    raise RefundReconciliationError(
                        "refund_reconciliation_checkpoint_invalid"
                    )
            elif record.response_json is not None:
                raise RefundReconciliationError(
                    "refund_reconciliation_checkpoint_invalid"
                )
            permit = await session.get(PermitModel, permit_id)
            if permit is None:
                raise RefundReconciliationError(
                    "refund_reconciliation_checkpoint_invalid"
                )
            await self._assert_approval_binding(
                session,
                record=record,
                permit=permit,
                approval_id=approval_id,
                wallet_id=wallet_id,
                tool_name=tool_name,
            )
            return record

        factory = get_session_factory()
        async with factory() as preflight_session:
            await validated_checkpoint(preflight_session)

        async def checkpoint_for_signature(
            session: AsyncSession,
        ) -> IdempotencyRecordModel:
            record = await validated_checkpoint(session, lock=True)
            if not _from_unsigned and dispatch_attempt_id:
                # A competing dispatch can settle while the signer is unavailable.
                # Fence fresh signed writes just like the unsigned fallback.
                if session.get_bind().dialect.name == "sqlite":
                    await lock_refund_checkpoint(session, record.record_id)
                    record = await validated_checkpoint(session, lock=True)
                landed, released = await self._refund_and_release_state(
                    session,
                    {
                        "dispatch_attempt_id": dispatch_attempt_id,
                        "ledger_entry_id": ledger_entry_id,
                    },
                    lock_attempt=True,
                )
                if landed and released:
                    raise RefundReconciliationError(
                        "refund_reconciliation_already_settled"
                    )
            return record

        async def attempt() -> tuple[ReceiptResponse, dict[str, Any]]:
            """One whole transaction: locked read, receipt, work item, record.

            Everything the restart has to replay lives inside this session, so
            a losing attempt leaves nothing behind for the next one to trip
            over.

            The active key is resolved per attempt rather than once outside the
            loop, because a key resolved before the loop can retire during it.
            ``create_receipt`` revalidates a prepared key under a row lock and
            rejects a retired one with ``signing_key_not_active``. Resolving
            per attempt costs a read in the common case:
            ``ensure_active_key`` writes only when the key is not already
            active.

            It is resolved before the transaction opens because it owns its own
            session, and opening that while holding this one risks deadlocking
            the write against itself. That ordering leaves a gap of its own: a
            rotation can commit after the key is resolved and before the row
            lock, and the rejection it earns is a ``SigningKeyError``, not an
            ``OperationalError``, so the restart loop would not retry it by
            itself. ``retired_under_the_attempt`` names that one rejection as
            a restart, and the restart lands back here to resolve afresh.
            """
            signing_key = await get_signing_key_service().ensure_active_key()
            async with factory() as session:

                class _AdoptedAfterCallerRollback(Exception):
                    """SQLite IntegrityError adopt rolled back session.begin()."""

                    def __init__(
                        self, adopted: ReceiptResponse, record_id: str
                    ) -> None:
                        super().__init__(adopted.receipt_id)
                        self.adopted = adopted
                        self.record_id = record_id

                def finalize_record(
                    record: IdempotencyRecordModel, receipt: ReceiptResponse
                ) -> dict[str, Any]:
                    reconciliation = build_pending_refund_reconciliation(
                        receipt_id=receipt.receipt_id,
                        wallet_id=wallet_id,
                        permit_id=permit_id,
                        ledger_entry_id=ledger_entry_id,
                        credits=credits_charged,
                    )
                    receipt_payload = receipt.model_dump(mode="json")
                    record.response_reference = receipt.receipt_id
                    record.response_json = json.dumps(
                        {
                            "content": [],
                            "isError": True,
                            "error": reason,
                            "receipt": receipt_payload,
                            "refund_reconciliation": reconciliation,
                        },
                        default=str,
                    )
                    record.status_code = 500
                    session.add(record)
                    return reconciliation

                try:
                    async with session.begin():
                        record = await checkpoint_for_signature(session)
                        # Capture before create_receipt: SQLite IntegrityError adopt
                        # rolls back this begin() and expires the ORM record.
                        record_id = record.record_id
                        receipt = await get_receipt_service().create_receipt(
                            permit_id=permit_id,
                            wallet_id=wallet_id,
                            key_id=key_id,
                            tool=tool_name,
                            request_payload=request_payload,
                            request_hash=request_hash,
                            response_payload=response_payload or {"error": reason},
                            ledger_entry_id=ledger_entry_id,
                            credits_authorized=credits_authorized,
                            credits_charged=credits_charged,
                            outcome="failed_unrefunded",
                            audit_event_id=audit_event_id,
                            reason_code="refund_failed",
                            idempotency_record_id=record_id,
                            dispatch_attempt_id=dispatch_attempt_id,
                            approval_id=approval_id,
                            response_hash_override=response_hash_override,
                            counterparty=counterparty,
                            forwarded_idempotency_key_hash=forwarded_idempotency_key_hash,
                            session=session,
                            prepared_signing_key_id=signing_key.key_id,
                        )
                        # SQLite IntegrityError adopt rolls back this begin().
                        # Exit the context and finalize in a fresh transaction.
                        if not session.in_transaction():
                            raise _AdoptedAfterCallerRollback(receipt, record_id)
                        reconciliation = finalize_record(record, receipt)
                        await session.flush()
                        return receipt, reconciliation
                except _AdoptedAfterCallerRollback as pending:
                    async with session.begin():
                        record = await checkpoint_for_signature(session)
                        if record.record_id != pending.record_id:
                            raise RefundReconciliationError(
                                "refund_reconciliation_checkpoint_invalid"
                            )
                        reconciliation = finalize_record(record, pending.adopted)
                        await session.flush()
                        return pending.adopted, reconciliation

        def retired_under_the_attempt(exc: BaseException) -> bool:
            """Whether ``create_receipt`` refused the key this attempt prepared.

            ``validate_prepared_signing_key`` answers with this one reason for
            a key that was active when ``ensure_active_key`` returned and is
            not by the time the receipt locks its row: a rotation committed in
            the gap, and a restart cures it by resolving the key again. No
            other reason is a restart. A missing, mismatched or disabled key is
            a configuration fault every attempt would repeat, and it has to
            fail on the first one rather than surface after the whole budget
            as a contention it was not.
            """
            return isinstance(exc, SigningKeyError) and str(exc) == (
                "signing_key_not_active"
            )

        try:
            return await run_with_write_conflict_retry(
                attempt,
                on_exhausted=lambda exc: RefundReconciliationContendedError(),
                restart_on=retired_under_the_attempt,
            )
        except SigningKeyError as exc:
            if _from_unsigned:
                # Signing later on a replica that still cannot sign: leave the
                # unsigned item in place for the next pass.
                raise
            effective_payload = response_payload or {"error": reason}
            inputs: dict[str, Any] = {
                "wallet_id": wallet_id,
                "endpoint": endpoint,
                "idempotency_key": idempotency_key,
                "permit_id": permit_id,
                "key_id": key_id,
                "tool_name": tool_name,
                "request_hash": (
                    request_hash
                    if request_hash is not None
                    else sha256_hex(cast(dict[str, Any], request_payload))
                ),
                "ledger_entry_id": ledger_entry_id,
                "credits_authorized": str(credits_authorized),
                "credits_charged": str(credits_charged),
                "audit_event_id": audit_event_id,
                "reason": reason,
                "dispatch_attempt_id": dispatch_attempt_id,
                "approval_id": approval_id,
                "response_payload": effective_payload,
                "response_hash_override": response_hash_override,
                "counterparty": counterparty,
                # Preserve for delayed signing. Older markers omit it; get()
                # below keeps those compatible.
                "forwarded_idempotency_key_hash": forwarded_idempotency_key_hash,
            }
            reconciliation = await self._record_unsigned_pending(
                validated_checkpoint=validated_checkpoint,
                inputs=inputs,
                response_hash=sha256_hex(effective_payload),
                signing_error=str(exc),
            )
            if reconciliation is None:
                # Nothing is owed any more (see _record_unsigned_pending), so
                # no work item is stored. The signing error stands as it did
                # before unsigned items existed: the record stays open and the
                # dispatch reconciler writes the failed_refunded receipt from
                # a replica whose key can sign.
                logger.warning(
                    "refund_reconciliation_unsigned_not_recorded_already_refunded",
                    extra={
                        "ledger_entry_id": ledger_entry_id,
                        "dispatch_attempt_id": dispatch_attempt_id,
                    },
                )
                raise
            return None, reconciliation

    @staticmethod
    async def _refund_and_release_state(
        session: AsyncSession,
        inputs: dict[str, Any],
        *,
        lock_attempt: bool = False,
    ) -> tuple[bool, bool]:
        """``(refund landed, reservation released)`` for this charge.

        The reservation counts as released when the dispatch attempt says so.
        Without a dispatch attempt nothing but the operator retry releases it.
        ``lock_attempt`` reads the attempt under a row lock, so that a caller
        about to write on the strength of the answer does not race the
        checkpoint and release writes, which take the same row.
        """
        # Lock before checking the ledger. A missing refund must not let the
        # writer skip the attempt lock while another replica commits a release.
        attempt_id = inputs.get("dispatch_attempt_id")
        attempt = None
        if attempt_id:
            attempt = await session.get(
                McpDispatchAttemptModel, attempt_id, with_for_update=lock_attempt
            )
        ledger_entry_id = inputs["ledger_entry_id"]
        refund = (
            await session.execute(
                select(cast(Any, LedgerEntryModel.entry_id))
                .where(
                    cast(
                        ColumnElement[bool],
                        LedgerEntryModel.correlation_id == ledger_entry_id,
                    ),
                    cast(
                        ColumnElement[bool],
                        LedgerEntryModel.action == "refund",
                    ),
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if (
            refund is None
            and (await session.get(LedgerEntryModel, f"refund-{ledger_entry_id}"))
            is None
        ):
            return False, False
        return True, attempt is not None and attempt.budget_released_at is not None

    @staticmethod
    async def _refund_landed_and_budget_released(inputs: dict[str, Any]) -> bool:
        """Whether this charge was refunded *and* its reservation released.

        Only that combination makes the unsigned item wrong to sign. A refund
        row with the reservation still held is the lost acknowledgement case:
        the live path refunded the charge, then failed to checkpoint it on the
        dispatch attempt (``mark_debit_refunded``), and went down the
        refund-failed path. Nothing else releases that reservation (the
        dispatch sweep skips an attempt whose refund was never checkpointed
        while its debit stands), so the item is signed as usual and the
        operator retry, finding the refund row, releases the reservation once
        without refunding again.
        """
        factory = get_session_factory()
        async with factory() as session:
            state = RefundReconciliationService._refund_and_release_state
            landed, released = await state(session, inputs)
        if landed and not released and inputs.get("dispatch_attempt_id"):
            logger.warning(
                "refund_reconciliation_unsigned_refund_unacknowledged",
                extra={
                    "ledger_entry_id": inputs["ledger_entry_id"],
                    "dispatch_attempt_id": inputs["dispatch_attempt_id"],
                },
            )
        return landed and released

    async def _record_unsigned_pending(
        self,
        *,
        validated_checkpoint: Any,
        inputs: dict[str, Any],
        response_hash: str,
        signing_error: str,
    ) -> dict[str, Any] | None:
        """Store the pending refund without a receipt, in one transaction.

        The work item names no receipt yet (``receipt_id`` ``None``) and the
        marker beside it keeps the receipt inputs. ``response_hash`` is the hash
        of the response payload as it was handed in, so signing later can
        refuse a payload the JSON round trip changed instead of signing a
        different hash. The record is completed with status 500, so a replay
        of the same key never runs the tool again; it is refused or given
        the stored answer (docs/failure-semantics.md).

        Returns ``None`` and stores nothing when the charge was already
        refunded and its reservation released (issue #435). The dispatch
        reconciler can get to the attempt between the failed live refund and
        this write, through a retry of the same key or through its sweep, and
        give both back while the record is still open. An item stored after
        that would list a debt that is gone: no receipt could ever be signed
        for it, and it would keep the reconciler from writing the
        ``failed_refunded`` receipt. The check runs inside the write's
        transaction, after the record lock and with the attempt locked, so
        each restart repeats it and a release that already committed is
        always seen.
        """
        factory = get_session_factory()

        async def attempt() -> dict[str, Any] | None:
            async with factory() as session:
                async with session.begin():
                    record = await validated_checkpoint(session, lock=True)
                    if session.get_bind().dialect.name == "sqlite":
                        # SQLite ignores FOR UPDATE. Reserve the writer slot
                        # before reading refund state and recheck the record.
                        await lock_refund_checkpoint(session, record.record_id)
                        record = await validated_checkpoint(session, lock=True)
                    landed, released = await self._refund_and_release_state(
                        session, inputs, lock_attempt=True
                    )
                    if landed and released:
                        return None
                    reconciliation = build_pending_refund_reconciliation(
                        receipt_id=None,
                        wallet_id=inputs["wallet_id"],
                        permit_id=inputs["permit_id"],
                        ledger_entry_id=inputs["ledger_entry_id"],
                        credits=Decimal(inputs["credits_charged"]),
                    )
                    reconciliation["receipt_status"] = "unsigned"
                    record.response_json = json.dumps(
                        {
                            "content": [],
                            "isError": True,
                            "error": inputs["reason"],
                            "receipt": None,
                            "refund_reconciliation": reconciliation,
                            UNSIGNED_RECEIPT_KEY: {
                                "version": UNSIGNED_RECEIPT_VERSION,
                                "signing_error": signing_error,
                                "recorded_at": utc_now().isoformat(),
                                "response_hash": response_hash,
                                "inputs": inputs,
                            },
                        },
                        default=str,
                    )
                    record.status_code = 500
                    session.add(record)
                    await session.flush()
                    return reconciliation

        return await run_with_write_conflict_retry(
            attempt,
            on_exhausted=lambda exc: RefundReconciliationContendedError(),
        )

    @staticmethod
    async def _unsigned_page(
        *, after: tuple[Any, str] | None, limit: int
    ) -> list[IdempotencyRecordModel]:
        """One page of unsigned pending refunds, oldest first, after ``after``.

        Keyset order on ``(created_at, record_id)``, so a caller that advances
        past every record it has seen never reads the same one twice in a pass,
        whether or not that record could be signed.

        An unsigned pending refund is only ever recorded on a charged record
        with no receipt reference (``create_pending`` validates that checkpoint
        first), so the page asks for exactly that before it looks at the stored
        text. The text alone is not enough: a caller chooses text that other
        stored responses repeat, for example the tool name in a ``Tool not
        found`` denial, which the shipped trust flags record at no charge. The
        match is escaped because ``_`` is a LIKE wildcard.

        The lower bound on ``created_at`` repeats what the keyset condition
        already implies. It lets the database seek into the ``created_at``
        index instead of reading it from the oldest record on every page.
        """
        created = cast(Any, IdempotencyRecordModel.created_at)
        record_id = cast(Any, IdempotencyRecordModel.record_id)
        conditions = [
            cast(Any, IdempotencyRecordModel.response_reference).is_(None),
            cast(Any, IdempotencyRecordModel.ledger_entry_id).is_not(None),
            cast(Any, IdempotencyRecordModel.response_json).contains(
                f'"{UNSIGNED_RECEIPT_KEY}"', autoescape=True
            ),
        ]
        if after is not None:
            conditions.append(created >= after[0])
            conditions.append(
                or_(
                    created > after[0],
                    and_(created == after[0], record_id > after[1]),
                )
            )
        factory = get_session_factory()
        async with factory() as session:
            return list(
                (
                    await session.execute(
                        select(IdempotencyRecordModel)
                        .where(*conditions)
                        .order_by(created, record_id)
                        .limit(limit)
                    )
                )
                .scalars()
                .all()
            )

    async def sign_unsigned_pending(self, *, limit: int = 50) -> tuple[int, int]:
        """Sign the receipts of pending refunds recorded without one.

        Runs from the periodic cleanup on every replica. A replica whose key
        cannot sign leaves each item as it is; one whose key can sign writes
        the ``failed_unrefunded`` receipt and turns the item into an ordinary
        pending work item (the same shape ``create_pending`` writes when it
        can sign), which the operator list and ``retry`` then see. Concurrent
        signers are safe: the checkpoint is re-read under a row lock and the
        second signer finds it already signed.

        Every unsigned item is visited once per pass, in pages of ``limit``.
        An item that is refused or cannot be signed stays unsigned and the scan
        moves past it, so items that can never be signed (a refund that already
        landed and was released, a payload that no longer matches its hash)
        cannot keep newer items from being signed.

        Returns ``(signed, still_unsigned)`` for the whole pass.
        """
        if limit < 1:
            raise ValueError("limit must be positive")
        signed = 0
        still_unsigned = 0
        after: tuple[Any, str] | None = None
        while True:
            records = await self._unsigned_page(after=after, limit=limit)
            if not records:
                break
            after = (records[-1].created_at, records[-1].record_id)
            for record in records:
                try:
                    marker = _unsigned_marker(record)
                    if marker is None:
                        continue
                    inputs = dict(marker["inputs"])
                    if await self._refund_landed_and_budget_released(inputs):
                        # The money already came back and the permit reservation was
                        # already given back, by another path (for example a dispatch
                        # reconciler pass that ran before it learned to leave these
                        # items alone). A failed_unrefunded receipt would then claim a
                        # debt that no longer exists, and the operator retry would
                        # release the permit budget a second time. Leave it for an
                        # operator, loudly.
                        logger.error(
                            "refund_reconciliation_unsigned_already_refunded",
                            extra={
                                "record_id": record.record_id,
                                "ledger_entry_id": inputs["ledger_entry_id"],
                            },
                        )
                        still_unsigned += 1
                        continue
                    if sha256_hex(inputs["response_payload"]) != marker.get(
                        "response_hash"
                    ):
                        # The stored payload no longer hashes to what the caller's
                        # response was; signing it would sign a different response.
                        logger.error(
                            "refund_reconciliation_unsigned_payload_mismatch",
                            extra={"record_id": record.record_id},
                        )
                        still_unsigned += 1
                        continue
                    await self.create_pending(
                        wallet_id=inputs["wallet_id"],
                        endpoint=inputs["endpoint"],
                        idempotency_key=inputs["idempotency_key"],
                        permit_id=inputs["permit_id"],
                        key_id=inputs["key_id"],
                        tool_name=inputs["tool_name"],
                        request_payload=None,
                        request_hash=inputs["request_hash"],
                        ledger_entry_id=inputs["ledger_entry_id"],
                        credits_authorized=Decimal(inputs["credits_authorized"]),
                        credits_charged=Decimal(inputs["credits_charged"]),
                        audit_event_id=inputs["audit_event_id"],
                        reason=inputs["reason"],
                        dispatch_attempt_id=inputs["dispatch_attempt_id"],
                        approval_id=inputs["approval_id"],
                        response_payload=inputs["response_payload"],
                        response_hash_override=inputs["response_hash_override"],
                        counterparty=inputs["counterparty"],
                        forwarded_idempotency_key_hash=inputs.get(
                            "forwarded_idempotency_key_hash"
                        ),
                        _from_unsigned=True,
                    )
                except SigningKeyError:
                    still_unsigned += 1
                    continue
                except (RefundReconciliationError, RefundReconciliationContendedError):
                    # Signed concurrently by another replica, or contended: the
                    # next pass reads it again.
                    logger.info(
                        "refund_reconciliation_unsigned_skipped",
                        extra={"record_id": record.record_id},
                        exc_info=True,
                    )
                    still_unsigned += 1
                    continue
                except Exception as exc:
                    # One broken item must not block newer refunds. Exception
                    # text may contain stored inputs, so log only its type.
                    logger.error(
                        "refund_reconciliation_unsigned_error",
                        extra={
                            "record_id": record.record_id,
                            "error_type": type(exc).__name__,
                        },
                    )
                    still_unsigned += 1
                    continue
                signed += 1
        return signed, still_unsigned

    @staticmethod
    def _decode_response(record: IdempotencyRecordModel) -> dict[str, Any]:
        try:
            payload = json.loads(record.response_json or "")
        except (json.JSONDecodeError, TypeError) as exc:
            raise RefundReconciliationError(
                "refund_reconciliation_state_invalid"
            ) from exc
        if not isinstance(payload, dict):
            raise RefundReconciliationError("refund_reconciliation_state_invalid")
        return payload

    @staticmethod
    def _parse_item(
        *,
        record: IdempotencyRecordModel,
        receipt: ReceiptModel,
        payload: dict[str, Any],
    ) -> RefundReconciliationItem:
        state = payload.get("refund_reconciliation")
        if not isinstance(state, dict):
            raise RefundReconciliationError("refund_reconciliation_state_invalid")
        if (
            state.get("kind") != RECONCILIATION_KIND
            or state.get("version") != RECONCILIATION_VERSION
        ):
            raise RefundReconciliationError("refund_reconciliation_state_invalid")
        status = state.get("status")
        if status not in {"pending", "resolved"}:
            raise RefundReconciliationError("refund_reconciliation_state_invalid")
        try:
            credits = Decimal(str(state["credits"]))
        except (KeyError, InvalidOperation, ValueError) as exc:
            raise RefundReconciliationError(
                "refund_reconciliation_state_invalid"
            ) from exc
        if not credits.is_finite() or credits <= 0:
            raise RefundReconciliationError("refund_reconciliation_state_invalid")

        receipt_id = state.get("receipt_id")
        wallet_id = state.get("wallet_id")
        permit_id = state.get("permit_id")
        ledger_entry_id = state.get("ledger_entry_id")
        refund_entry_id = state.get("refund_entry_id")
        expected_refund_id = f"refund-{ledger_entry_id}"
        if (
            receipt.outcome != "failed_unrefunded"
            or receipt_id != receipt.receipt_id
            or record.response_reference != receipt.receipt_id
            or wallet_id != receipt.wallet_id
            or wallet_id != record.wallet_id
            or permit_id != receipt.permit_id
            or ledger_entry_id != receipt.ledger_entry_id
            or ledger_entry_id != record.ledger_entry_id
            or refund_entry_id != expected_refund_id
            or receipt.credits_charged != credits
            or receipt.credits_authorized != credits
        ):
            raise RefundReconciliationError("refund_reconciliation_linkage_invalid")

        resolved_at = state.get("resolved_at")
        if status == "resolved" and not isinstance(resolved_at, str):
            raise RefundReconciliationError("refund_reconciliation_state_invalid")
        if status == "pending" and resolved_at is not None:
            raise RefundReconciliationError("refund_reconciliation_state_invalid")

        return RefundReconciliationItem(
            record_id=record.record_id,
            receipt_id=receipt.receipt_id,
            wallet_id=receipt.wallet_id,
            permit_id=receipt.permit_id,
            ledger_entry_id=cast(str, receipt.ledger_entry_id),
            refund_entry_id=cast(str, refund_entry_id),
            credits=credits,
            status=cast(Literal["pending", "resolved"], status),
            created_at=record.created_at,
            resolved_at=resolved_at,
        )

    async def list_items(
        self,
        *,
        status: Literal["pending", "resolved"] | None = "pending",
        wallet_id: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[RefundReconciliationItem], int]:
        """List failed-refund work items, optionally for one wallet.

        ``wallet_id`` narrows the view to a single tenant so a wallet key can
        see money owed back to *it* without an operator key. Applied before
        pagination, so a wallet's own totals are its own.
        """
        factory = get_session_factory()
        async with factory() as session:
            rows = (
                await session.execute(
                    select(IdempotencyRecordModel, ReceiptModel)
                    .join(
                        ReceiptModel,
                        cast(
                            ColumnElement[bool],
                            ReceiptModel.receipt_id
                            == IdempotencyRecordModel.response_reference,
                        ),
                    )
                    .where(
                        cast(
                            ColumnElement[bool],
                            ReceiptModel.outcome == "failed_unrefunded",
                        )
                    )
                    .order_by(
                        cast(
                            ColumnElement[Any], IdempotencyRecordModel.created_at
                        ).desc()
                    )
                )
            ).all()
            items = [
                self._parse_item(
                    record=record,
                    receipt=receipt,
                    payload=self._decode_response(record),
                )
                for record, receipt in rows
            ]
            if wallet_id is not None:
                items = [item for item in items if item.wallet_id == wallet_id]
            if status is not None:
                items = [item for item in items if item.status == status]
            for item in items:
                if item.status == "resolved":
                    await self.validate_resolved_claim(
                        item=item,
                        session=session,
                    )

        total = len(items)
        return items[offset : offset + limit], total

    async def _load_item(
        self,
        session: AsyncSession,
        receipt_id: str,
    ) -> RefundReconciliationItem:
        row = (
            await session.execute(
                select(IdempotencyRecordModel, ReceiptModel)
                .join(
                    ReceiptModel,
                    cast(
                        ColumnElement[bool],
                        ReceiptModel.receipt_id
                        == IdempotencyRecordModel.response_reference,
                    ),
                )
                .where(
                    cast(
                        ColumnElement[bool],
                        ReceiptModel.receipt_id == receipt_id,
                    )
                )
            )
        ).one_or_none()
        if row is None:
            raise RefundReconciliationError(
                "refund_reconciliation_not_found", status_code=404
            )
        record, receipt = row
        return self._parse_item(
            record=record,
            receipt=receipt,
            payload=self._decode_response(record),
        )

    async def validate_resolved_claim(
        self,
        *,
        receipt_id: str | None = None,
        item: RefundReconciliationItem | None = None,
        session: AsyncSession | None = None,
    ) -> RefundReconciliationItem:
        """Require a resolved claim to be backed by one exact ledger refund.

        Loaded operator items can reuse their read or retry transaction. Agent
        replay handling can supply only the persisted receipt reference and
        gets the same read-only validation without invoking repair.
        """
        if item is not None and receipt_id is not None:
            if item.receipt_id != receipt_id:
                raise RefundReconciliationError("refund_reconciliation_linkage_invalid")

        if session is None:
            factory = get_session_factory()
            async with factory() as owned_session:
                return await self.validate_resolved_claim(
                    receipt_id=receipt_id,
                    item=item,
                    session=owned_session,
                )

        if item is None:
            if not receipt_id:
                raise RefundReconciliationError("refund_reconciliation_linkage_invalid")
            item = await self._load_item(session, receipt_id)
        if item.status != "resolved":
            raise RefundReconciliationError("refund_reconciliation_resolution_invalid")

        receipt = await session.get(ReceiptModel, item.receipt_id)
        if receipt is None:
            raise RefundReconciliationError("refund_reconciliation_linkage_invalid")
        if not await get_receipt_service().verify_model(receipt, session=session):
            raise RefundReconciliationError("refund_reconciliation_receipt_invalid")

        correlated_refunds = (
            (
                await session.execute(
                    select(LedgerEntryModel).where(
                        cast(
                            ColumnElement[bool],
                            LedgerEntryModel.correlation_id == item.ledger_entry_id,
                        ),
                        cast(
                            ColumnElement[bool],
                            LedgerEntryModel.action == "refund",
                        ),
                    )
                )
            )
            .scalars()
            .all()
        )
        refund_by_id = await session.get(LedgerEntryModel, item.refund_entry_id)
        candidates = {
            refund.entry_id: refund
            for refund in [*correlated_refunds, refund_by_id]
            if refund is not None
        }
        refund = candidates.get(item.refund_entry_id)
        if (
            len(candidates) != 1
            or refund is None
            or refund.wallet_id != item.wallet_id
            or refund.action != "refund"
            or refund.correlation_id != item.ledger_entry_id
            or refund.amount != item.credits
        ):
            raise RefundReconciliationError("refund_reconciliation_resolution_invalid")
        return item

    async def get_item(self, receipt_id: str) -> RefundReconciliationItem:
        factory = get_session_factory()
        async with factory() as session:
            item = await self._load_item(session, receipt_id)
            if item.status == "resolved":
                await self.validate_resolved_claim(item=item, session=session)
            return item

    async def retry(self, receipt_id: str) -> tuple[RefundReconciliationItem, bool]:
        async with self._process_lock:
            return await self._retry_locked(receipt_id)

    async def _retry_locked(
        self, receipt_id: str
    ) -> tuple[RefundReconciliationItem, bool]:
        factory = get_session_factory()
        async with factory() as session:
            async with session.begin():
                records = (
                    (
                        await session.execute(
                            select(IdempotencyRecordModel)
                            .where(
                                cast(
                                    ColumnElement[bool],
                                    IdempotencyRecordModel.response_reference
                                    == receipt_id,
                                )
                            )
                            .with_for_update()
                        )
                    )
                    .scalars()
                    .all()
                )
                if not records:
                    raise RefundReconciliationError(
                        "refund_reconciliation_not_found", status_code=404
                    )
                if len(records) != 1:
                    raise RefundReconciliationError(
                        "refund_reconciliation_linkage_invalid"
                    )
                record = records[0]
                receipt = await session.get(
                    ReceiptModel,
                    receipt_id,
                    with_for_update=True,
                )
                if receipt is None:
                    raise RefundReconciliationError(
                        "refund_reconciliation_not_found", status_code=404
                    )
                payload = self._decode_response(record)
                item = self._parse_item(
                    record=record,
                    receipt=receipt,
                    payload=payload,
                )
                if not await get_receipt_service().verify_model(
                    receipt,
                    session=session,
                ):
                    raise RefundReconciliationError(
                        "refund_reconciliation_receipt_invalid"
                    )

                if item.status == "resolved":
                    await self.validate_resolved_claim(item=item, session=session)
                    return item, True

                # Match BillingEngine.refund_charge's lock order: wallet before
                # charge. The work-item lock precedes both and is unique to this
                # operator workflow, so it cannot invert the billing path.
                wallet = await session.get(
                    WalletModel,
                    item.wallet_id,
                    with_for_update=True,
                )
                charge = await session.get(
                    LedgerEntryModel,
                    item.ledger_entry_id,
                    with_for_update=True,
                )
                # Locked before the permit, the order
                # release_dispatch_budget_once takes them in (attempt, then
                # permit), so this retry and the sweep cannot deadlock.
                attempt = await self._dispatch_attempt_for_item(
                    session,
                    record=record,
                    receipt=receipt,
                    item=item,
                )
                permit = await session.get(
                    PermitModel,
                    item.permit_id,
                    with_for_update=True,
                )
                if wallet is None or charge is None or permit is None:
                    raise RefundReconciliationError(
                        "refund_reconciliation_linkage_invalid"
                    )
                if not await get_permit_service().verify_signature(
                    permit,
                    session=session,
                ):
                    raise RefundReconciliationError(
                        "refund_reconciliation_permit_invalid"
                    )
                if (
                    charge.wallet_id != item.wallet_id
                    or charge.action != "debit"
                    or charge.amount >= 0
                    or abs(charge.amount) != item.credits
                    or permit.subject_wallet_id != item.wallet_id
                ):
                    raise RefundReconciliationError(
                        "refund_reconciliation_linkage_invalid"
                    )

                correlated_refunds = (
                    (
                        await session.execute(
                            select(LedgerEntryModel).where(
                                cast(
                                    ColumnElement[bool],
                                    LedgerEntryModel.correlation_id
                                    == item.ledger_entry_id,
                                ),
                                cast(
                                    ColumnElement[bool],
                                    LedgerEntryModel.action == "refund",
                                ),
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                refund_by_id = await session.get(
                    LedgerEntryModel,
                    item.refund_entry_id,
                    with_for_update=True,
                )
                existing_candidates = {
                    refund.entry_id: refund
                    for refund in [*correlated_refunds, refund_by_id]
                    if refund is not None
                }
                existing_refund = next(iter(existing_candidates.values()), None)
                if existing_refund is not None and (
                    len(existing_candidates) != 1
                    or existing_refund.entry_id != item.refund_entry_id
                    or existing_refund.wallet_id != item.wallet_id
                    or existing_refund.action != "refund"
                    or existing_refund.correlation_id != item.ledger_entry_id
                    or existing_refund.amount != item.credits
                ):
                    raise RefundReconciliationError(
                        "refund_reconciliation_state_conflict"
                    )
                # A governed upstream call's reservation is keyed by its
                # dispatch attempt, and the live path, the dispatch reconciler
                # and the budget-only sweep all give it back through
                # release_dispatch_budget_once, which sets budget_released_at.
                # When one of them already did, this retry must not decrement
                # again: that second release is what let a permit admit one
                # call's cost past max_credits (issue #434). It also must not
                # refuse the item as a budget conflict, or an item whose
                # reservation is already back would stay pending for good.
                release_reservation = (
                    attempt is None or attempt.budget_released_at is None
                )
                release_credits = (
                    item.credits if attempt is None else attempt.credits_authorized
                )
                if release_reservation and permit.spent_credits < release_credits:
                    raise RefundReconciliationError(
                        "refund_reconciliation_budget_conflict"
                    )

                refund = existing_refund
                if refund is None:
                    await self._apply_refund(session, wallet, charge, item.credits)
                    refund = LedgerEntryModel(
                        entry_id=item.refund_entry_id,
                        wallet_id=item.wallet_id,
                        action="refund",
                        amount=item.credits,
                        balance_after=wallet.balance,
                        service_category=charge.service_category,
                        description=f"Operator refund for {charge.description}",
                        request_path=charge.request_path,
                        compute_cost=Decimal("0"),
                        margin=Decimal("0"),
                        metadata_json=json.dumps(
                            {
                                "refund_reconciliation": {
                                    "record_id": item.record_id,
                                    "receipt_id": item.receipt_id,
                                    "permit_id": item.permit_id,
                                    "credits_released": str(item.credits),
                                    "status": "resolved",
                                }
                            }
                        ),
                        correlation_id=item.ledger_entry_id,
                    )
                    session.add(refund)
                if attempt is not None and release_reservation:
                    # The same once-only gate as release_dispatch_budget_once,
                    # in this transaction: exactly one caller can flip
                    # budget_released_at from NULL, on every engine (FOR
                    # UPDATE is a no-op on SQLite). Setting it here is what
                    # stops a later sweep or reconcile from releasing this
                    # reservation a second time.
                    released_at = utc_now()
                    claimed = await session.execute(
                        sa_update(McpDispatchAttemptModel)
                        .where(
                            cast(
                                ColumnElement[bool],
                                McpDispatchAttemptModel.attempt_id
                                == attempt.attempt_id,
                            ),
                            cast(
                                ColumnElement[bool],
                                cast(
                                    Any, McpDispatchAttemptModel.budget_released_at
                                ).is_(None),
                            ),
                        )
                        .values(budget_released_at=released_at, updated_at=released_at)
                        .execution_options(synchronize_session=False)
                    )
                    if (cast(Any, claimed).rowcount or 0) == 1:
                        # Give back exactly what release_dispatch_budget_once
                        # gives back, through the same code: the credits and,
                        # for an attempt that never dispatched, its
                        # max_calls_per_tool slot. Once budget_released_at is
                        # set no other path releases this attempt, so a slot
                        # skipped here would stay consumed for good. A
                        # contended slot update raises and rolls the whole
                        # retry back, claim included; the item stays pending.
                        await get_permit_service().release_claimed_dispatch_reservation(
                            session, attempt, now=released_at
                        )
                elif release_reservation:
                    # A local tool call has no dispatch attempt; the operator
                    # retry is its only release. Release the permit
                    # reservation with a clamped relative
                    # UPDATE for the same reason: ``permits.py`` guarantees
                    # that every ``spent_credits`` write is decided by the
                    # database, and that guarantee is only as good as its
                    # weakest caller. This one sat outside that module and
                    # wrote back a value read earlier.
                    await session.execute(
                        sa_update(PermitModel)
                        .where(
                            cast(
                                ColumnElement[bool],
                                PermitModel.permit_id == permit.permit_id,
                            )
                        )
                        .values(
                            spent_credits=clamped_decrement(
                                PermitModel.spent_credits, item.credits
                            ),
                            updated_at=utc_now(),
                        )
                        .execution_options(synchronize_session=False)
                    )
                await session.refresh(permit)
                resolved_at = utc_now().isoformat()
                state = cast(dict[str, Any], payload["refund_reconciliation"])
                state["status"] = "resolved"
                state["resolved_at"] = resolved_at
                record.response_json = json.dumps(payload, default=str)
                # `permit` was updated by the guarded statement above, not the ORM.
                session.add(record)
                await session.flush()

                resolved = self._parse_item(
                    record=record,
                    receipt=receipt,
                    payload=payload,
                )
            return resolved, False

    @staticmethod
    async def _dispatch_attempt_for_item(
        session: AsyncSession,
        *,
        record: IdempotencyRecordModel,
        receipt: ReceiptModel,
        item: RefundReconciliationItem,
    ) -> McpDispatchAttemptModel | None:
        """Lock the dispatch attempt that holds this item's reservation, if any.

        A local tool call has no dispatch attempt; its reservation is released
        only by the operator retry, as before. A governed upstream call has
        exactly one, bound to the same idempotency record, and the receipt
        names it. Any disagreement between the two fails closed.
        """
        attempt = (
            await session.execute(
                select(McpDispatchAttemptModel)
                .where(
                    cast(
                        ColumnElement[bool],
                        McpDispatchAttemptModel.idempotency_record_id
                        == record.record_id,
                    )
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if attempt is None:
            if receipt.dispatch_attempt_id is not None:
                raise RefundReconciliationError("refund_reconciliation_linkage_invalid")
            return None
        if (
            (
                receipt.dispatch_attempt_id is not None
                and receipt.dispatch_attempt_id != attempt.attempt_id
            )
            or attempt.permit_id != item.permit_id
            or attempt.wallet_id != item.wallet_id
            or (
                attempt.ledger_entry_id is not None
                and attempt.ledger_entry_id != item.ledger_entry_id
            )
        ):
            raise RefundReconciliationError("refund_reconciliation_linkage_invalid")
        return attempt

    async def _apply_refund(
        self,
        session: AsyncSession,
        wallet: WalletModel,
        charge: LedgerEntryModel,
        amount: Decimal,
    ) -> None:
        """Credit a refund back to the wallet in a single relative statement.

        Reading each counter and writing back read±amount is a read-modify-write
        serialized only by a row lock, and ``SELECT ... FOR UPDATE`` is a silent
        no-op on SQLite. Two refunds reconciled together each computed a total
        from the same observed balance, so one credit was lost outright — and a
        lost credit here is the customer's money, not a metric.
        """
        values: dict[str, Any] = {
            "balance": WalletModel.balance + amount,
            "lifetime_debits": clamped_decrement(WalletModel.lifetime_debits, amount),
            "updated_at": utc_now(),
        }
        if _timestamp_in_current_period(charge.timestamp, wallet.hourly_reset_at):
            values["hourly_spent"] = clamped_decrement(WalletModel.hourly_spent, amount)
        if _timestamp_in_current_period(charge.timestamp, wallet.daily_reset_at):
            values["daily_spent"] = clamped_decrement(WalletModel.daily_spent, amount)
        await session.execute(
            sa_update(WalletModel)
            .where(
                cast(
                    ColumnElement[bool],
                    WalletModel.wallet_id == wallet.wallet_id,
                )
            )
            .values(**values)
            .execution_options(synchronize_session=False)
        )
        await session.refresh(wallet)


_service: RefundReconciliationService | None = None


def get_refund_reconciliation_service() -> RefundReconciliationService:
    global _service
    if _service is None:
        _service = RefundReconciliationService()
    return _service
