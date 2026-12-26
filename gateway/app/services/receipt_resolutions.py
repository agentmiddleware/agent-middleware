"""Append-only, signed resolutions for delivery-uncertain receipts."""

from __future__ import annotations

import asyncio
import random
import json
import uuid
from typing import Any, NoReturn, cast

from sqlalchemy import desc, func, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement
from sqlmodel import col

from app.core.resilience import is_retryable_write_conflict
from app.core.time import utc_now
from app.db.database import get_session_factory
from app.db.models import (
    LedgerEntryModel,
    McpDispatchAttemptModel,
    ReceiptModel,
    ReceiptResolutionModel,
    ResolutionChainHeadModel,
)
from app.services.agent_money import get_agent_money
from app.services.mcp_dispatch_attempts import get_mcp_dispatch_attempt_service
from app.services.ownership import CallerIdentity
from app.services.permits import get_permit_service
from app.services.receipts import get_receipt_service
from app.services.resolution_links import (
    is_operator_resolution,
    operator_refund_intent,
    settlement_allowed,
    settlement_resolution,
)
from app.services.signing_keys import (
    canonical_json,
    get_signing_key_service,
    sha256_hex,
)

RESOLUTION_VERSION = "resolution-v0.2"
MAX_EVIDENCE_BYTES = 16384
RESOLUTION_OUTCOMES = frozenset({"confirmed_success", "confirmed_not_delivered"})


class ReceiptResolutionError(RuntimeError):
    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class _HeadConflict(Exception):
    """A competing append moved this wallet's chain head."""


def _signed_fields(model: ReceiptResolutionModel) -> dict[str, Any]:
    fields = {
        "version": RESOLUTION_VERSION if model.evidence_hash else "resolution-v0.1",
        "resolution_id": model.resolution_id,
        "receipt_id": model.receipt_id,
        "wallet_id": model.wallet_id,
        "sequence": model.sequence,
        "prev_hash": model.prev_hash,
        "receipt_hash": model.receipt_hash,
        "outcome": model.outcome,
        "created_at": model.created_at,
    }

    if model.evidence_hash is not None:
        fields["evidence_hash"] = model.evidence_hash
    return fields


def canonical_evidence(evidence: dict[str, Any]) -> tuple[str, str]:
    try:
        encoded = canonical_json(evidence)
        if (
            not isinstance(evidence, dict)
            or not evidence
            or len(encoded.encode("utf-8")) > MAX_EVIDENCE_BYTES
        ):
            raise ValueError("evidence size")
    except (ValueError, TypeError, RecursionError) as exc:
        raise ReceiptResolutionError("resolution_evidence_invalid") from exc
    return encoded, sha256_hex(encoded.encode("utf-8"))


def resolution_signing_input(
    model: ReceiptResolutionModel, key_id: str
) -> tuple[str, str]:
    """Return the exact bytes to sign and the pre-envelope payload hash."""
    payload = {**_signed_fields(model), "alg": "Ed25519", "kid": key_id}
    payload_hash = sha256_hex(payload)
    payload["payload_hash"] = payload_hash
    return canonical_json(payload), payload_hash


async def _receipt_input(
    session: AsyncSession, receipt_id: str
) -> tuple[ReceiptModel, str]:
    receipt = await session.get(ReceiptModel, receipt_id)
    if receipt is None:
        raise ReceiptResolutionError("receipt_not_found")
    if receipt.outcome != "delivery_uncertain":
        raise ReceiptResolutionError("receipt_not_delivery_uncertain")
    signing_input = await get_receipt_service().signing_input_for_model(
        receipt, session=session
    )
    if signing_input is None:
        raise ReceiptResolutionError("receipt_signature_invalid")
    return receipt, signing_input


async def _assert_valid_resolution(
    session: AsyncSession,
    model: ReceiptResolutionModel,
    *,
    expected_outcome: str | None = None,
) -> None:
    if model.evidence_hash is not None:
        try:
            encoded, digest = canonical_evidence(json.loads(model.evidence or "null"))
        except (ValueError, TypeError) as exc:
            raise ReceiptResolutionError("resolution_integrity_invalid") from exc
        if encoded != model.evidence or digest != model.evidence_hash:
            raise ReceiptResolutionError("resolution_integrity_invalid")
    elif model.evidence is not None:
        raise ReceiptResolutionError("resolution_integrity_invalid")
    receipt, receipt_input = await _receipt_input(session, model.receipt_id)
    if expected_outcome is not None and model.outcome != expected_outcome:
        raise ReceiptResolutionError("resolution_outcome_conflict")
    if (
        model.wallet_id != receipt.wallet_id
        or model.receipt_hash != sha256_hex(receipt_input.encode("utf-8"))
        or model.sequence < 1
        or model.outcome not in RESOLUTION_OUTCOMES
    ):
        raise ReceiptResolutionError("resolution_integrity_invalid")
    signing_input, payload_hash = resolution_signing_input(
        model, model.signature_key_id
    )
    if (
        model.signing_input != signing_input
        or model.payload_hash != payload_hash
        or model.resolution_hash != sha256_hex(signing_input.encode("utf-8"))
        or not await get_signing_key_service().verify_payload(
            {
                **_signed_fields(model),
                "alg": "Ed25519",
                "kid": model.signature_key_id,
                "payload_hash": payload_hash,
            },
            signature=model.signature,
            key_id=model.signature_key_id,
            session=session,
        )
    ):
        raise ReceiptResolutionError("resolution_integrity_invalid")


async def get_resolution(receipt_id: str) -> ReceiptResolutionModel | None:
    """Read after caller receipt-access checks, refusing damaged evidence."""
    factory = get_session_factory()
    async with factory() as session:
        model = (
            await session.execute(
                select(ReceiptResolutionModel).where(
                    cast(
                        ColumnElement[bool],
                        ReceiptResolutionModel.receipt_id == receipt_id,
                    )
                )
            )
        ).scalar_one_or_none()
        if model is not None:
            await _assert_valid_resolution(session, model)
        return model


async def list_wallet_resolutions(
    wallet_id: str, *, limit: int = 100, offset: int = 0
) -> tuple[list[ReceiptResolutionModel], int]:
    """Read a sequence page for an offline holder to assemble the full chain."""
    factory = get_session_factory()
    async with factory() as session:
        wallet_filter = cast(
            ColumnElement[bool], ReceiptResolutionModel.wallet_id == wallet_id
        )
        total = await session.scalar(
            cast(
                Any,
                select(func.count())
                .select_from(ReceiptResolutionModel)
                .where(wallet_filter),
            )
        )
        rows = (
            (
                await session.execute(
                    select(ReceiptResolutionModel)
                    .where(wallet_filter)
                    .order_by(cast(ColumnElement[Any], ReceiptResolutionModel.sequence))
                    .limit(limit)
                    .offset(offset)
                )
            )
            .scalars()
            .all()
        )
        previous_hash = None
        if rows and offset:
            predecessor = (
                await session.execute(
                    select(cast(Any, ReceiptResolutionModel.resolution_hash)).where(
                        wallet_filter,
                        cast(
                            ColumnElement[bool],
                            ReceiptResolutionModel.sequence == offset,
                        ),
                    )
                )
            ).scalar_one_or_none()
            if predecessor is None:
                raise ReceiptResolutionError("resolution_chain_invalid")
            previous_hash = predecessor
        for position, model in enumerate(rows, start=offset + 1):
            if model.sequence != position or model.prev_hash != previous_hash:
                raise ReceiptResolutionError("resolution_chain_invalid")
            await _assert_valid_resolution(session, model)
            previous_hash = model.resolution_hash
        return list(rows), int(total or 0)


async def _assert_head_matches(
    session: AsyncSession,
    wallet_id: str,
    head: ResolutionChainHeadModel | None,
) -> None:
    """Refuse an append if the durable head no longer names the wallet tail."""

    async def reject_or_retry() -> NoReturn:
        # A concurrent append can commit between reading the head and reading
        # its tail under PostgreSQL READ COMMITTED. Retry that race, but reject
        # a stable mismatch as damaged chain state.
        observed = None if head is None else (head.last_sequence, head.last_hash)
        fresh = (
            await session.execute(
                select(
                    cast(Any, ResolutionChainHeadModel.last_sequence),
                    cast(Any, ResolutionChainHeadModel.last_hash),
                ).where(
                    cast(
                        ColumnElement[bool],
                        ResolutionChainHeadModel.wallet_id == wallet_id,
                    )
                )
            )
        ).first()
        current = None if fresh is None else (fresh[0], fresh[1])
        if current != observed:
            raise _HeadConflict()
        raise ReceiptResolutionError("resolution_chain_invalid")

    wallet_filter = cast(
        ColumnElement[bool], ReceiptResolutionModel.wallet_id == wallet_id
    )
    latest = (
        await session.execute(
            select(ReceiptResolutionModel)
            .where(wallet_filter)
            .order_by(desc(cast(ColumnElement[Any], ReceiptResolutionModel.sequence)))
            .limit(1)
        )
    ).scalar_one_or_none()
    if head is None:
        if latest is not None:
            await reject_or_retry()
        return
    count = await session.scalar(
        cast(
            Any,
            select(func.count())
            .select_from(ReceiptResolutionModel)
            .where(wallet_filter),
        )
    )
    if (
        latest is None
        or latest.sequence != head.last_sequence
        or latest.resolution_hash != head.last_hash
        or count != head.last_sequence
    ):
        await reject_or_retry()
    if latest.sequence == 1:
        if latest.prev_hash is not None:
            await reject_or_retry()
    else:
        predecessor_hash = (
            await session.execute(
                select(cast(Any, ReceiptResolutionModel.resolution_hash)).where(
                    wallet_filter,
                    cast(
                        ColumnElement[bool],
                        ReceiptResolutionModel.sequence == latest.sequence - 1,
                    ),
                )
            )
        ).scalar_one_or_none()
        if latest.prev_hash != predecessor_hash:
            await reject_or_retry()


async def resolve_and_settle(
    receipt_id: str,
    outcome: str,
    *,
    abandon_in_flight_send: bool = False,
) -> ReceiptResolutionModel:
    """Append a signed resolution and settle the debit for that outcome.

    ``confirmed_success`` keeps the debit and only appends the resolution.
    ``confirmed_not_delivered`` appends first, then refunds the ledger debit
    and releases the permit reservation when a linked MCP dispatch attempt
    holds one. Existing resolutions are checked first so replays stay
    idempotent and conflicting outcomes raise ``resolution_outcome_conflict``
    even when settlement is unsupported. Settlement support is checked before
    a new append so an unsupported charged path cannot leave a durable
    resolution while keeping the debit. Replays of the same
    ``confirmed_not_delivered`` outcome re-run settlement when supported.

    ``abandon_in_flight_send`` lets a bootstrap operator clear a stranded
    ``wire_send_started_at`` on a parked ``delivery_uncertain`` attempt after
    the signed resolution commits and before refunding. Preflight only checks
    that abandon is allowed; it does not clear the stamp, so a failed append
    cannot unlock settlement. Stamp age alone never unlocks; a still-claimed
    attempt is refused. Existing ``confirmed_not_delivered`` rows may clear a
    stranded stamp so incomplete settlement recovery can finish.
    """
    if outcome not in RESOLUTION_OUTCOMES:
        raise ReceiptResolutionError("resolution_outcome_invalid")

    existing = await get_resolution(receipt_id)
    if existing is not None:
        if existing.outcome != outcome:
            raise ReceiptResolutionError("resolution_outcome_conflict")
        if outcome == "confirmed_not_delivered":
            if is_operator_resolution(existing):
                async with get_session_factory()() as session:
                    receipt = await session.get(ReceiptModel, receipt_id)
                    if receipt is None:
                        raise ReceiptResolutionError("receipt_not_found")
                    if not operator_refund_intent(existing, receipt):
                        raise ReceiptResolutionError("resolution_refund_conflict")
            try:
                # Durable not-delivered already exists: allow clearing a
                # stranded stamp so incomplete refund recovery can finish.
                await _assert_not_delivered_settlement_supported(
                    receipt_id,
                    abandon_in_flight_send=True,
                )
            except ReceiptResolutionError as exc:
                if exc.reason == "resolution_settlement_unsupported":
                    # Durable row already exists (for example a direct
                    # append_resolution). Replay must return it, not flip to
                    # settlement_unsupported.
                    return existing
                raise
            await _clear_parked_wire_send_stamp_for_receipt(receipt_id)
            await _settle_not_delivered(receipt_id)
        return existing

    if outcome == "confirmed_not_delivered":
        await _assert_not_delivered_settlement_supported(
            receipt_id,
            abandon_in_flight_send=abandon_in_flight_send,
        )
    resolution = await append_resolution(receipt_id, outcome)
    if outcome == "confirmed_not_delivered":
        # Clear only after the signed resolution exists so a failed append
        # cannot drop the fence and let a later settle refund mid-send.
        if abandon_in_flight_send:
            await _clear_parked_wire_send_stamp_for_receipt(receipt_id)
        await _settle_not_delivered(receipt_id)
    return resolution


async def _settlement_attempt_id(
    session: AsyncSession, receipt: ReceiptModel
) -> str | None:
    """Find the dispatch attempt, including historical operator-resolved receipts."""
    if receipt.dispatch_attempt_id is not None:
        return receipt.dispatch_attempt_id
    if receipt.idempotency_record_id is None:
        return None
    resolution = (
        await session.execute(
            select(ReceiptResolutionModel).where(
                col(ReceiptResolutionModel.receipt_id) == receipt.receipt_id
            )
        )
    ).scalar_one_or_none()
    if resolution is None or not is_operator_resolution(resolution):
        return None
    attempt = (
        await session.execute(
            select(McpDispatchAttemptModel).where(
                col(McpDispatchAttemptModel.idempotency_record_id)
                == receipt.idempotency_record_id
            )
        )
    ).scalar_one_or_none()
    if attempt is None:
        return None
    if (
        attempt.wallet_id != receipt.wallet_id
        or attempt.ledger_entry_id != receipt.ledger_entry_id
    ):
        raise ReceiptResolutionError("resolution_dispatch_linkage_invalid")
    return attempt.attempt_id


async def _assert_not_delivered_settlement_supported(
    receipt_id: str,
    *,
    abandon_in_flight_send: bool = False,
) -> None:
    """Refuse confirmed_not_delivered before signing when settlement cannot run.

    Charged receipts without an MCP dispatch attempt (for example AWI HTTP)
    have no reservation-release path here. Appending first would leave a
    durable confirmed_not_delivered row while the debit stayed charged.
    Also refuse while ``wire_send_started_at`` is set: the pre-call fence
    stamped send authority and the worker has not yet reached a terminal
    state, so a refund could race a delivery still on the wire. Age alone
    does not clear the stamp; a paused worker past the fence can still send.
    When ``abandon_in_flight_send`` is set, require the attempt to already be
    parked as ``delivery_uncertain`` but leave the stamp set until after the
    signed resolution commits.
    """
    factory = get_session_factory()
    async with factory() as session:
        receipt = await session.get(ReceiptModel, receipt_id)
        if receipt is None:
            raise ReceiptResolutionError("receipt_not_found")
        if receipt.outcome != "delivery_uncertain":
            raise ReceiptResolutionError("receipt_not_delivery_uncertain")
        linked_attempt_id = await _settlement_attempt_id(session, receipt)
        if linked_attempt_id is not None:
            attempt = await session.get(McpDispatchAttemptModel, linked_attempt_id)
            # Refuse while the pre-call_tool fence stamp is set unless the
            # operator abandons a parked send. Do not clear here: clearing
            # before append_resolution would unlock refunds if signing fails.
            if attempt is not None and attempt.wire_send_started_at is not None:
                if not abandon_in_flight_send:
                    raise ReceiptResolutionError("resolution_dispatch_in_flight")
                if attempt.state != "delivery_uncertain":
                    raise ReceiptResolutionError("resolution_abandon_send_not_parked")
            return
        if receipt.ledger_entry_id is not None:
            raise ReceiptResolutionError("resolution_settlement_unsupported")


async def _clear_parked_wire_send_stamp_for_receipt(receipt_id: str) -> None:
    """Clear ``wire_send_started_at`` only on a parked delivery_uncertain attempt."""
    factory = get_session_factory()
    async with factory() as session:
        async with session.begin():
            receipt = await session.get(ReceiptModel, receipt_id)
            if receipt is None:
                return
            linked_attempt_id = await _settlement_attempt_id(session, receipt)
            if linked_attempt_id is None:
                return
            attempt = await session.get(McpDispatchAttemptModel, linked_attempt_id)
            if (
                attempt is None
                or attempt.state != "delivery_uncertain"
                or attempt.wire_send_started_at is None
            ):
                return
            attempt.wire_send_started_at = None
            session.add(attempt)


async def _settle_not_delivered(receipt_id: str) -> None:
    """Refund and release budget after a durable confirmed_not_delivered row."""
    factory = get_session_factory()
    async with factory() as session:
        receipt = await session.get(ReceiptModel, receipt_id)
        if receipt is None:
            raise ReceiptResolutionError("receipt_not_found")
        if receipt.outcome != "delivery_uncertain":
            raise ReceiptResolutionError("receipt_not_delivery_uncertain")
        resolution = (
            await session.execute(
                select(ReceiptResolutionModel).where(
                    col(ReceiptResolutionModel.receipt_id) == receipt_id
                )
            )
        ).scalar_one_or_none()
        if resolution is not None and is_operator_resolution(resolution):
            await _assert_valid_resolution(session, resolution)
            if not settlement_allowed(resolution, receipt):
                raise ReceiptResolutionError("resolution_refund_conflict")
        attempt = None
        linked_attempt_id = await _settlement_attempt_id(session, receipt)
        if linked_attempt_id is not None:
            attempt = await session.get(McpDispatchAttemptModel, linked_attempt_id)
        if (
            resolution is not None
            and is_operator_resolution(resolution)
            and attempt is not None
            and (
                attempt.wallet_id != receipt.wallet_id
                or attempt.ledger_entry_id != receipt.ledger_entry_id
            )
        ):
            raise ReceiptResolutionError("resolution_dispatch_linkage_invalid")
        debit = None
        if attempt is not None and attempt.ledger_entry_id is not None:
            debit = await session.get(LedgerEntryModel, attempt.ledger_entry_id)
        elif receipt.ledger_entry_id is not None and attempt is None:
            # Charged without an MCP dispatch attempt (for example AWI HTTP).
            # Settlement of the reservation path is MCP-dispatch specific.
            # Preflight in resolve_and_settle should have refused already.
            raise ReceiptResolutionError("resolution_settlement_unsupported")
        elif receipt.ledger_entry_id is not None:
            debit = await session.get(LedgerEntryModel, receipt.ledger_entry_id)
        attempt_id = attempt.attempt_id if attempt is not None else None
        wallet_id = attempt.wallet_id if attempt is not None else None
        idempotency_record_id = (
            attempt.idempotency_record_id if attempt is not None else None
        )
        debit_entry_id = debit.entry_id if debit is not None else None
        debit_wallet_id = debit.wallet_id if debit is not None else None
        debit_action = debit.action if debit is not None else None
        debit_amount = debit.amount if debit is not None else None
        debit_refunded_at = attempt.debit_refunded_at if attempt is not None else None

    if attempt_id is None or wallet_id is None:
        # No reservation to release and no dispatch-linked debit to refund.
        return
    if debit_entry_id is not None:
        if (
            debit_wallet_id != wallet_id
            or debit_action != "debit"
            or debit_amount is None
            or debit_amount >= 0
        ):
            raise ReceiptResolutionError("resolution_settlement_debit_invalid")
        if debit_refunded_at is None:
            await get_agent_money().refund_charge(
                wallet_id=wallet_id,
                dispatch_record_id=idempotency_record_id,
                charge_entry_id=debit_entry_id,
                description=(
                    f"Settlement refund for delivery_uncertain dispatch {attempt_id}"
                ),
                caller=CallerIdentity.for_wallet(wallet_id),
            )
            await get_mcp_dispatch_attempt_service().mark_debit_refunded(
                attempt_id=attempt_id,
                ledger_entry_id=debit_entry_id,
            )
    await get_permit_service().release_dispatch_budget_once(
        attempt_id,
        compensating=True,
        caller=CallerIdentity.for_wallet(wallet_id),
    )


async def append_resolution(
    receipt_id: str, outcome: str, evidence: dict[str, Any] | None = None
) -> ReceiptResolutionModel:
    """Append immutable evidence; replay only an identical outcome and digest.

    Evidence-free calls retain the historical v0.1 format for compatibility.
    The operator boundary always supplies evidence.
    """
    encoded, digest = (
        canonical_evidence(evidence) if evidence is not None else (None, None)
    )
    if outcome not in RESOLUTION_OUTCOMES:
        raise ReceiptResolutionError("resolution_outcome_invalid")

    existing = await get_resolution(receipt_id)
    if existing is not None:
        if existing.outcome != outcome:
            raise ReceiptResolutionError("resolution_outcome_conflict")
        if existing.evidence_hash != digest:
            raise ReceiptResolutionError("resolution_evidence_conflict")
        return existing

    # Refuse invalid source receipts before provisioning a new signing key.
    async with get_session_factory()() as session:
        await _receipt_input(session, receipt_id)

    signing_keys = get_signing_key_service()
    factory = get_session_factory()
    integrity_failures = 0
    for attempt in range(32):
        session = factory()
        try:
            key = await signing_keys.ensure_active_key()
            async with session.begin():
                receipt, receipt_input = await _receipt_input(session, receipt_id)
                existing = (
                    await session.execute(
                        select(ReceiptResolutionModel).where(
                            cast(
                                ColumnElement[bool],
                                ReceiptResolutionModel.receipt_id == receipt_id,
                            )
                        )
                    )
                ).scalar_one_or_none()
                if existing is not None:
                    await _assert_valid_resolution(
                        session, existing, expected_outcome=outcome
                    )
                    if existing.evidence_hash != digest:
                        raise ReceiptResolutionError("resolution_evidence_conflict")
                    return existing

                await signing_keys.validate_prepared_signing_key(
                    key.key_id, session=session
                )
                head = await session.get(ResolutionChainHeadModel, receipt.wallet_id)
                await _assert_head_matches(session, receipt.wallet_id, head)
                observed_sequence = head.last_sequence if head else 0
                prev_hash = head.last_hash if head else None
                model = ReceiptResolutionModel(
                    resolution_id=f"rsl_{uuid.uuid4().hex}",
                    receipt_id=receipt_id,
                    wallet_id=receipt.wallet_id,
                    sequence=observed_sequence + 1,
                    prev_hash=prev_hash,
                    receipt_hash=sha256_hex(receipt_input.encode("utf-8")),
                    outcome=outcome,
                    evidence=encoded,
                    evidence_hash=digest,
                    created_at=utc_now(),
                    payload_hash="",
                    resolution_hash="",
                    signing_input="",
                    signature="",
                    signature_key_id=key.key_id,
                )
                model.signing_input, model.payload_hash = resolution_signing_input(
                    model, key.key_id
                )
                model.signature, _, signed_hash = signing_keys.sign_payload_with_key_id(
                    _signed_fields(model), key.key_id
                )
                if signed_hash != model.payload_hash:
                    raise ReceiptResolutionError("resolution_signing_input_mismatch")
                model.resolution_hash = sha256_hex(model.signing_input.encode("utf-8"))
                now = utc_now()
                if head is None:
                    session.add(
                        ResolutionChainHeadModel(
                            wallet_id=receipt.wallet_id,
                            last_sequence=model.sequence,
                            last_hash=model.resolution_hash,
                            updated_at=now,
                        )
                    )
                    await session.flush()
                else:
                    advanced = cast(
                        CursorResult[Any],
                        await session.execute(
                            update(ResolutionChainHeadModel)
                            .where(
                                cast(
                                    ColumnElement[bool],
                                    ResolutionChainHeadModel.wallet_id
                                    == receipt.wallet_id,
                                ),
                                cast(
                                    ColumnElement[bool],
                                    ResolutionChainHeadModel.last_sequence
                                    == observed_sequence,
                                ),
                            )
                            .values(
                                last_sequence=model.sequence,
                                last_hash=model.resolution_hash,
                                updated_at=now,
                            )
                        ),
                    )
                    if advanced.rowcount != 1:
                        raise _HeadConflict()
                session.add(model)
            return model
        except (_HeadConflict, IntegrityError, OperationalError) as exc:
            if isinstance(exc, OperationalError) and not is_retryable_write_conflict(
                exc
            ):
                raise
            if isinstance(exc, IntegrityError):
                integrity_failures += 1
                if integrity_failures > 2:
                    raise
            if attempt == 31:
                raise ReceiptResolutionError("resolution_chain_contended") from exc
            await asyncio.sleep(random.uniform(0.002, 0.02))
        finally:
            await session.close()
    raise AssertionError("resolution_retry_budget_invalid")


async def operator_refund_authorized(session: AsyncSession, attempt_id: str) -> bool:
    """Validate signed refund intent before releasing a reservation/checkpoint."""
    attempt = await session.get(McpDispatchAttemptModel, attempt_id)
    if attempt is None:
        return False
    receipt, resolution = await settlement_resolution(session, attempt)
    if receipt is None or resolution is None:
        return False
    await _assert_valid_resolution(session, resolution)
    return (
        resolution.outcome == "confirmed_not_delivered"
        and is_operator_resolution(resolution)
        and operator_refund_intent(resolution, receipt)
        and receipt.wallet_id == attempt.wallet_id
        and receipt.ledger_entry_id == attempt.ledger_entry_id
    )


async def dispatch_settlement_authorized(
    session: AsyncSession, attempt: McpDispatchAttemptModel
) -> bool:
    """Check either a v0.1 settlement or an operator's signed refund decision."""
    receipt, resolution = await settlement_resolution(session, attempt)
    if receipt is None or resolution is None:
        return False
    if not is_operator_resolution(resolution):
        return resolution.outcome == "confirmed_not_delivered"
    if not await operator_refund_authorized(session, attempt.attempt_id):
        return False
    refund = await session.get(LedgerEntryModel, f"refund-{attempt.ledger_entry_id}")
    return (
        refund is not None
        and refund.wallet_id == attempt.wallet_id
        and refund.action == "refund"
        and refund.correlation_id == attempt.ledger_entry_id
    )
