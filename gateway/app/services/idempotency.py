from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, cast

from fastapi.encoders import jsonable_encoder
from sqlalchemy import and_, delete, or_, select, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement
from sqlmodel import col

from app.core.resilience import run_with_write_conflict_retry
from app.core.config import get_settings
from app.core.time import to_naive_utc, utc_now
from app.db.database import get_session_factory
from app.db.models import (
    ControlPlaneAuditEventModel,
    HumanApprovalModel,
    IdempotencyRecordModel,
    LedgerEntryModel,
    McpDispatchAttemptModel,
    ReceiptModel,
    PermitModel,
)
from app.services.signing_keys import sha256_hex
from app.services.action_permits import ActionExecutionIdentity

ACP_CHECKOUT_ENDPOINT = "/v1/billing/acp/checkout"
# Internal evidence only. No client route can claim this namespace.
ACP_LOST_SETTLEMENT_ENDPOINT = "/internal/acp/charge-owner-lost"
ACP_PREPARING = "acp_preparing"
ACP_DISPATCHED = "acp_dispatched"
GOVERNED_MCP_IDEMPOTENCY_ENDPOINT = "/mcp/invoke"
ACTION_MCP_IDEMPOTENCY_ENDPOINT = "/mcp/action/v1"
# Internal archival namespace. No invoke transport can address this endpoint.
DENIAL_HISTORY_ENDPOINT = "/mcp/denial-history/v1"


async def _lock_action_cleanup(session: AsyncSession, endpoint: str) -> None:
    if (
        endpoint == ACTION_MCP_IDEMPOTENCY_ENDPOINT
        and session.get_bind().dialect.name == "sqlite"
    ):
        from sqlalchemy import update

        await session.execute(
            update(IdempotencyRecordModel)
            .where(col(IdempotencyRecordModel.endpoint) == endpoint)
            .values(status_code=IdempotencyRecordModel.status_code)
        )


async def may_abandon_action_owner(
    record: IdempotencyRecordModel, session: AsyncSession
) -> bool:
    """Prove this locked owner never reached accepted preparation.

    Callers hold the owner lock through deletion. Missing registry/permit data
    is uncertainty, not permission to discard an execution identity.
    """
    if (
        record.endpoint != ACTION_MCP_IDEMPOTENCY_ENDPOINT
        or record.operation_kind != "upstream_mcp"
        or record.response_json is not None
        or record.response_reference is not None
        or record.ledger_entry_id is not None
    ):
        return False
    for model, column in (
        (McpDispatchAttemptModel, McpDispatchAttemptModel.idempotency_record_id),
        (ReceiptModel, ReceiptModel.idempotency_record_id),
        (LedgerEntryModel, LedgerEntryModel.operation_key),
    ):
        if (
            await session.scalar(
                select(model).where(cast(Any, column) == record.record_id)
            )
            is not None
        ):
            return False
    from app.services.action_permits import action_execution_identity
    from app.services.service_registry import get_service_registry

    permits = (
        (
            await session.execute(
                select(PermitModel)
                .where(
                    col(PermitModel.subject_wallet_id) == record.wallet_id,
                    col(PermitModel.action_contract_version) == 1,
                )
                .with_for_update()
            )
        )
        .scalars()
        .all()
    )
    registry = get_service_registry()
    for permit in permits:
        service = await registry.get(permit.action_public_tool_id or "")
        binding = registry.get_action_binding(service) if service else None
        if binding is None:
            continue
        try:
            identity = action_execution_identity(permit, binding)
        except ValueError:
            continue
        if identity.idempotency_key != record.idempotency_key:
            continue
        # updated_at survives reservation release and is conservative evidence
        # of prior accounting. Never infer non-acceptance from a zero balance.
        return (
            record.request_hash == sha256_hex(identity.request_payload)
            and permit.spent_credits == 0
            and not json.loads(permit.tool_call_counts_json or "{}")
            and permit.updated_at is None
        )
    return False


class IdempotencyConflictError(RuntimeError):
    """Raised when an idempotency key is reused for a different request."""


class IdempotencyInProgressError(RuntimeError):
    """Raised when an idempotency key is already executing without a result."""


class ACPSettlementPendingError(IdempotencyInProgressError):
    """A charged attempt lost its owner and requires operator reconciliation."""


class IdempotencyFenceLostError(IdempotencyInProgressError):
    """The fencing record named by ``fence`` is gone or now belongs to another
    holder, so the new record was not written. Callers treat it as in progress:
    the current holder owns the work."""


# (endpoint, idempotency_key, record_id) of a lock row the writer must still
# own, in the same wallet, for a new record to be inserted.
IdempotencyFence = tuple[str, str, str]


class IdempotencyCreationDisabledError(RuntimeError):
    """Raised when only existing requests may be replayed."""


# Caller-supplied replay keys are stored verbatim in the
# idempotency_records.idempotency_key column, a String(128) since migration
# 016, so 128 is the durable limit; the Python SDK enforces the same bound
# before sending. Accepting a longer key would pass on SQLite in tests and be
# refused by PostgreSQL mid-call, after the caller's retry protection had
# already been promised.
MAX_CLIENT_IDEMPOTENCY_KEY_LENGTH = 128
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")


class InvalidIdempotencyKeyError(ValueError):
    """A caller explicitly supplied a replay key the gateway cannot honor.

    This is distinct from an absent key. Absence means an un-keyed call, and
    the transports document what that costs. Presence with an unusable value
    means the caller asked for retry protection and would silently not get
    it, so the call is refused before any permit, debit, or dispatch.
    """

    def __init__(self, reason_code: str, message: str, *, source: str) -> None:
        super().__init__(message)
        self.reason_code = reason_code
        self.source = source

    def as_error_data(self) -> dict[str, Any]:
        """Machine-actionable detail for the transport's error envelope."""
        return {
            "error": "invalid_idempotency_key",
            "reason_code": self.reason_code,
            "source": self.source,
            "remediation": {
                "type": "retry_with_valid_idempotency_key",
                "detail": (
                    "Send exactly one idempotency key: a non-blank string of at "
                    f"most {MAX_CLIENT_IDEMPOTENCY_KEY_LENGTH} characters with no "
                    "control characters (UTF-8 bytes when sent as a header), or "
                    "the same key in every source. Nothing was minted, charged, "
                    "or dispatched."
                ),
            },
        }


def validate_client_idempotency_key(value: object, *, source: str) -> str:
    """Return ``value`` exactly as supplied or raise ``InvalidIdempotencyKeyError``.

    A usable key is a JSON string with at least one non-whitespace character,
    at most ``MAX_CLIENT_IDEMPOTENCY_KEY_LENGTH`` characters, and no C0 control
    characters or DEL. The value is never stripped, truncated, stringified,
    or otherwise normalized: two distinct valid keys must stay two distinct
    keys, and the key the caller sent is the key the ledger records.
    """
    if not isinstance(value, str):
        raise InvalidIdempotencyKeyError(
            "idempotency_key_not_a_string",
            f"invalid_idempotency_key: {source} must be a JSON string",
            source=source,
        )
    if not value.strip():
        raise InvalidIdempotencyKeyError(
            "idempotency_key_blank",
            f"invalid_idempotency_key: {source} must contain a non-whitespace "
            "character",
            source=source,
        )
    if len(value) > MAX_CLIENT_IDEMPOTENCY_KEY_LENGTH:
        raise InvalidIdempotencyKeyError(
            "idempotency_key_too_long",
            f"invalid_idempotency_key: {source} must be at most "
            f"{MAX_CLIENT_IDEMPOTENCY_KEY_LENGTH} characters",
            source=source,
        )
    if _CONTROL_CHARACTERS.search(value):
        raise InvalidIdempotencyKeyError(
            "idempotency_key_control_characters",
            f"invalid_idempotency_key: {source} must not contain control characters",
            source=source,
        )
    return value


IDEMPOTENCY_KEY_HEADER_SOURCE = "Idempotency-Key header"


def decode_idempotency_key_header(line: str) -> str:
    """Return an ``Idempotency-Key`` header line as the text the client sent.

    Header bytes reach the application decoded as latin-1, so a key a client
    sent as UTF-8 would otherwise arrive as mojibake: it would not equal the
    same key sent in the body, and UTF-8 continuation bytes in 0x80-0x9F
    would read as C1 control characters. The line is re-read as UTF-8 and
    nothing else, so every wire value has at most one reading and two
    different byte sequences can never alias to one key; bytes that are not
    valid UTF-8 are refused (``idempotency_key_not_utf8``) rather than kept
    as latin-1 text.
    """
    try:
        return line.encode("latin-1").decode("utf-8")
    except UnicodeError as exc:
        raise InvalidIdempotencyKeyError(
            "idempotency_key_not_utf8",
            f"invalid_idempotency_key: {IDEMPOTENCY_KEY_HEADER_SOURCE} must be "
            "valid UTF-8",
            source=IDEMPOTENCY_KEY_HEADER_SOURCE,
        ) from exc


def resolve_client_idempotency_key(
    sources: Sequence[tuple[str, object]],
) -> str | None:
    """Reduce every explicitly supplied key source to the one key to honor.

    ``sources`` holds ``(source_name, value)`` for each source the caller
    actually sent; absent sources are simply not listed. Every present value
    must validate, and when more than one source is present they must agree
    exactly. Disagreement is refused as ambiguous rather than letting one
    source silently win. Returns ``None`` only when no source was supplied.
    """
    validated: list[tuple[str, str]] = []
    for source, value in sources:
        validated.append(
            (source, validate_client_idempotency_key(value, source=source))
        )
    if not validated:
        return None
    first_source, first_key = validated[0]
    for source, key in validated[1:]:
        if key != first_key:
            raise InvalidIdempotencyKeyError(
                "idempotency_key_conflict",
                f"invalid_idempotency_key: {first_source} and {source} disagree; "
                "send one key, or the same key in both",
                source=f"{first_source}, {source}",
            )
    return first_key


class InvalidIntentIdError(ValueError):
    """A caller explicitly supplied an intent_id the gateway cannot honor.

    Distinct from an absent intent_id. Absence leaves today's behavior
    unchanged. Presence with an unusable value is refused before debit or
    dispatch so the caller knows the binding was not recorded.
    """

    def __init__(self, reason_code: str, message: str, *, source: str) -> None:
        super().__init__(message)
        self.reason_code = reason_code
        self.source = source

    def as_error_data(self) -> dict[str, Any]:
        return {
            "error": "invalid_intent_id",
            "reason_code": self.reason_code,
            "source": self.source,
            "remediation": {
                "type": "retry_with_valid_intent_id",
                "detail": (
                    "Send exactly one intent_id: a non-blank string of at "
                    f"most {MAX_CLIENT_IDEMPOTENCY_KEY_LENGTH} characters with no "
                    "control characters, or the same value in every source. "
                    "Nothing was minted, charged, or dispatched."
                ),
            },
        }


def validate_caller_intent_id(value: object, *, source: str) -> str:
    """Return ``value`` exactly as supplied or raise ``InvalidIntentIdError``.

    Same hygiene as request keys: JSON string, at least one non-whitespace
    character, at most ``MAX_CLIENT_IDEMPOTENCY_KEY_LENGTH`` characters, no C0
    control characters or DEL. Never stripped, truncated, or normalized.
    """
    if not isinstance(value, str):
        raise InvalidIntentIdError(
            "intent_id_not_a_string",
            f"invalid_intent_id: {source} must be a JSON string",
            source=source,
        )
    if not value.strip():
        raise InvalidIntentIdError(
            "intent_id_blank",
            f"invalid_intent_id: {source} must contain a non-whitespace character",
            source=source,
        )
    if len(value) > MAX_CLIENT_IDEMPOTENCY_KEY_LENGTH:
        raise InvalidIntentIdError(
            "intent_id_too_long",
            f"invalid_intent_id: {source} must be at most "
            f"{MAX_CLIENT_IDEMPOTENCY_KEY_LENGTH} characters",
            source=source,
        )
    if _CONTROL_CHARACTERS.search(value):
        raise InvalidIntentIdError(
            "intent_id_control_characters",
            f"invalid_intent_id: {source} must not contain control characters",
            source=source,
        )
    return value


def resolve_caller_intent_id(
    sources: Sequence[tuple[str, object]],
) -> str | None:
    """Reduce every explicitly supplied intent_id source to one value.

    Returns ``None`` only when no source was supplied. Multiple sources must
    agree exactly.
    """
    validated: list[tuple[str, str]] = []
    for source, value in sources:
        validated.append((source, validate_caller_intent_id(value, source=source)))
    if not validated:
        return None
    first_source, first_value = validated[0]
    for source, value in validated[1:]:
        if value != first_value:
            raise InvalidIntentIdError(
                "intent_id_conflict",
                f"invalid_intent_id: {first_source} and {source} disagree; "
                "send one intent_id, or the same value in both",
                source=f"{first_source}, {source}",
            )
    return first_value


@dataclass(frozen=True)
class IdempotencyReplay:
    response_reference: str | None
    response_json: dict[str, Any] | None
    status_code: int


@dataclass(frozen=True)
class IdempotencyBegin:
    """Identity and replay result for one idempotent request."""

    record_id: str
    request_hash: str
    replay: IdempotencyReplay | None


def _idempotency_predicates(
    wallet_id: str, endpoint: str, idempotency_key: str
) -> tuple[ColumnElement[bool], ...]:
    return (
        cast(ColumnElement[bool], IdempotencyRecordModel.wallet_id == wallet_id),
        cast(ColumnElement[bool], IdempotencyRecordModel.endpoint == endpoint),
        cast(
            ColumnElement[bool],
            IdempotencyRecordModel.idempotency_key == idempotency_key,
        ),
    )


def _acp_handoff(wallet_id: str, intent_id: str) -> ColumnElement[bool]:
    return (
        select(IdempotencyRecordModel)
        .where(
            *_idempotency_predicates(wallet_id, ACP_LOST_SETTLEMENT_ENDPOINT, intent_id)
        )
        .exists()
    )


def _acp_guard(wallet_id: str, intent_id: str, owner_id: str) -> ColumnElement[bool]:
    return and_(
        *_idempotency_predicates(wallet_id, ACP_LOST_SETTLEMENT_ENDPOINT, intent_id),
        col(IdempotencyRecordModel.record_id) == f"lost-{owner_id}",
    )


async def _retire_acp_guard(
    session: AsyncSession, wallet_id: str, intent_id: str, owner_id: str
) -> None:
    # Retire the dispatch guard in the transaction that stores the terminal response.
    await session.execute(
        delete(IdempotencyRecordModel)
        .where(_acp_guard(wallet_id, intent_id, owner_id))
        .execution_options(synchronize_session=False)
    )


async def _update_owner(
    session: AsyncSession,
    wallet_id: str,
    endpoint: str,
    idempotency_key: str,
    record_id: str,
    **values: Any,
) -> bool:
    """Commit a checkpoint only if this record still owns the key."""
    result = await session.execute(
        update(IdempotencyRecordModel)
        .where(
            *_idempotency_predicates(wallet_id, endpoint, idempotency_key),
            col(IdempotencyRecordModel.record_id) == record_id,
        )
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    if cast(Any, result).rowcount != 1:
        return False
    if endpoint == ACP_CHECKOUT_ENDPOINT:
        if values.get("response_json") is not None:
            await _retire_acp_guard(session, wallet_id, idempotency_key, record_id)
        elif values.get("ledger_entry_id") is not None:
            # Keep the provider reference even if the in-flight owner is lost
            # between this checkpoint and the signed receipt.
            await session.execute(
                update(IdempotencyRecordModel)
                .where(_acp_guard(wallet_id, idempotency_key, record_id))
                .values(ledger_entry_id=values["ledger_entry_id"])
                .execution_options(synchronize_session=False)
            )
    await session.commit()
    return True


def _replay_from_record(
    existing: IdempotencyRecordModel, request_hash: str
) -> IdempotencyReplay | None:
    if existing.request_hash != request_hash:
        raise IdempotencyConflictError("idempotency_key_reused")
    if existing.response_json:
        try:
            decoded = json.loads(existing.response_json)
        except json.JSONDecodeError:
            decoded = None
        if isinstance(decoded, dict):
            return IdempotencyReplay(
                response_reference=existing.response_reference,
                response_json=decoded,
                status_code=existing.status_code,
            )
    raise IdempotencyInProgressError("idempotency_in_progress")


async def is_releasable_denial(
    record: IdempotencyRecordModel, *, key_id: str | None, session: AsyncSession
) -> bool:
    """Check signed evidence, never infer non-delivery from a stored error.

    A completed pre-dispatch refusal may release its caller key. An action
    owner, ambiguous send, debit (even refunded), or spent human approval
    permanently excludes the owner. This predicate is also safe for read-only
    preflight. Writers must hold the owner lock through archival.
    """
    if (
        record.endpoint != GOVERNED_MCP_IDEMPOTENCY_ENDPOINT
        or record.ledger_entry_id is not None
        or not record.response_reference
        or not record.response_json
        or record.status_code < 400
    ):
        return False
    # Recovery knows the denial, but cannot establish that the interrupted
    # owner ever returned it. Preserve the original response for the retry.
    try:
        response = json.loads(record.response_json)
    except ValueError:
        return False
    if not isinstance(response, dict) or response.get("recovered_local_denial"):
        return False
    receipt = await session.get(ReceiptModel, record.response_reference)
    if (
        receipt is None
        or receipt.wallet_id != record.wallet_id
        or receipt.key_id != key_id
        or receipt.idempotency_record_id != record.record_id
        or receipt.request_hash != record.request_hash
        or receipt.ledger_entry_id is not None
        or receipt.credits_charged != 0
        or receipt.approval_digest is not None
        or receipt.reason_code == "human_approval_consumed"
        or receipt.outcome not in {"denied", "insufficient_funds", "failed_refunded"}
    ):
        return False
    from app.services.receipts import get_receipt_service

    if not await get_receipt_service().verify_model(receipt, session=session):
        return False
    # Also check the unique invocation coordinates. A missing approval link
    # is insufficient proof that no single-use approval was consumed.
    approval = await session.scalar(
        select(HumanApprovalModel).where(
            col(HumanApprovalModel.wallet_id) == record.wallet_id,
            col(HumanApprovalModel.permit_id) == receipt.permit_id,
            col(HumanApprovalModel.tool) == receipt.tool,
            col(HumanApprovalModel.idempotency_key) == record.idempotency_key,
        )
    )
    if approval is not None and approval.status == "consumed":
        return False
    if receipt.approval_id is not None and (
        approval is None
        or approval.approval_id != receipt.approval_id
        or approval.status not in {"expired", "rejected"}
        or receipt.reason_code != f"human_approval_{approval.status}"
    ):
        return False
    # A crash after the debit can leave both ledger linkage columns empty.
    if (
        await session.scalar(
            select(col(LedgerEntryModel.entry_id)).where(
                col(LedgerEntryModel.operation_key) == record.record_id
            )
        )
        is not None
    ):
        return False
    attempt = await session.scalar(
        select(McpDispatchAttemptModel).where(
            col(McpDispatchAttemptModel.idempotency_record_id) == record.record_id
        )
    )
    if attempt is None:
        return receipt.dispatch_attempt_id is None and (
            receipt.outcome in {"denied", "insufficient_funds"}
            or receipt.reason_code == "upstream_prepare_failed"
        )
    # Only fully compensated, never-claimed pre-dispatch failures qualify.
    return (
        receipt.dispatch_attempt_id == attempt.attempt_id
        and receipt.outcome == "failed_refunded"
        and receipt.reason_code
        in {
            "insufficient_funds",
            "wallet_frozen",
            "wallet_expired",
            "upstream_pre_dispatch_failed",
            "failed_refunded",
        }
        and attempt.wallet_id == record.wallet_id
        and attempt.permit_id == receipt.permit_id
        and attempt.key_id == key_id
        and attempt.request_hash == record.request_hash
        and attempt.state == "returned_error"
        and attempt.error_code != "upstream_returned_error"
        and attempt.execution_ref is None
        and attempt.completed_at is not None
        and attempt.budget_released_at is not None
        and attempt.ledger_entry_id is None
        and attempt.approval_id is None
        and attempt.credits_charged == 0
        and attempt.debit_refunded_at is None
        and attempt.dispatch_claim_hash is None
        and attempt.dispatched_at is None
    )


async def _recover_local_denial(
    record: IdempotencyRecordModel, receipt: ReceiptModel, session: AsyncSession
) -> bool:
    """Bind a terminal refusal to its signed invocation, never infer from cost."""
    from app.services.audit_chain import verify_audit_event_link
    from app.services.mcp_replay import (
        governed_error_payload,
        receipt_response_payload,
        stable_receipt_reason,
    )
    from app.services.receipts import get_receipt_service, receipt_model_to_response

    if (
        record.response_reference is not None
        or receipt.idempotency_record_id != record.record_id
        or receipt.wallet_id != record.wallet_id
        or receipt.request_hash != record.request_hash
        or receipt.dispatch_attempt_id is not None
        or receipt.ledger_entry_id is not None
        or receipt.credits_charged != 0
        or receipt.outcome not in {"denied", "insufficient_funds"}
        or not receipt.audit_event_id
        or not await get_receipt_service().verify_model(receipt, session=session)
    ):
        return False

    # Neither an upstream checkpoint nor any ledger movement belongs on this
    # path, even if its link on the receipt or owner is missing.
    if (
        await session.scalar(
            select(col(McpDispatchAttemptModel.attempt_id)).where(
                col(McpDispatchAttemptModel.idempotency_record_id) == record.record_id
            )
        )
        is not None
        or await session.scalar(
            select(col(LedgerEntryModel.entry_id)).where(
                col(LedgerEntryModel.operation_key) == record.record_id
            )
        )
        is not None
    ):
        return False

    # The owner only stores the request hash. Corroborate the caller, tool,
    # original key and exact error using the independently signed audit event.
    event = await session.get(ControlPlaneAuditEventModel, receipt.audit_event_id)
    if (
        event is None
        or event.event != "mcp.invoke"
        or event.ok
        or event.wallet_id != record.wallet_id
        or event.key_id != receipt.key_id
        or event.tool != receipt.tool
        or not event.error
        or stable_receipt_reason(event.error) != receipt.reason_code
        or (event.error == "insufficient_funds")
        != (receipt.outcome == "insufficient_funds")
        or sha256_hex({"error": event.error}) != receipt.response_hash
        or not (await verify_audit_event_link(event, session=session)).valid
    ):
        return False
    try:
        metadata = json.loads(event.metadata_json or "null")
    except ValueError:
        return False
    if (
        not isinstance(metadata, dict)
        or metadata.get("idempotency_key") != record.idempotency_key
        or metadata.get("permit_id") != receipt.permit_id
        or metadata.get("request_hash") != record.request_hash
    ):
        return False

    payload = governed_error_payload(
        event.error,
        receipt_response_payload(receipt_model_to_response(receipt)),
        extra_data={"recovered_local_denial": True},
    )
    record.response_json = json.dumps(payload)
    record.status_code = 402 if receipt.outcome == "insufficient_funds" else 403
    record.response_reference = receipt.receipt_id
    return True


def _archive_denial(record: IdempotencyRecordModel) -> None:
    # Keep the original primary key and signed receipt/attempt FKs intact.
    # The normalized unique index still protects all three live transports.
    record.endpoint = DENIAL_HISTORY_ENDPOINT
    record.idempotency_key = record.record_id


class IdempotencyService:
    async def _try_reconcile_and_replay(
        self,
        session: AsyncSession,
        *,
        existing: IdempotencyRecordModel,
        request_hash: str,
        wallet_id: str,
        endpoint: str,
        idempotency_key: str,
        wait_timeout_seconds: float,
        poll_interval_seconds: float,
    ) -> IdempotencyBegin:
        """Return the identity and result from the same durable record.

        Reconciliation or a wait can expire the original ORM instance. If a
        released key was reclaimed, only the new row owns its replay.
        """
        # Check if there's a dispatch attempt linked to this idempotency record
        # that is either dispatched (ambiguous) or terminal but not finalized.
        dispatch_attempt = (
            await session.execute(
                select(McpDispatchAttemptModel).where(
                    cast(
                        ColumnElement[bool],
                        McpDispatchAttemptModel.idempotency_record_id
                        == existing.record_id,
                    )
                )
            )
        ).scalar_one_or_none()

        if dispatch_attempt is not None:
            # Import here to avoid circular dependency
            from app.services.mcp_dispatch_attempts import (
                DISPATCH_TERMINAL_STATES,
                dispatch_reconciliation_idle_seconds,
            )
            from app.services.mcp_dispatch_reconciliation import (
                get_mcp_dispatch_reconciliation_service,
            )

            # Terminal rows own no send authority. Repair their missing receipt
            # or replay immediately; the long idle window exists only to avoid
            # stealing a live prepared/claimed attempt.
            if dispatch_attempt.state in DISPATCH_TERMINAL_STATES:
                if existing.response_json is not None:
                    replay = _replay_from_record(existing, request_hash)
                    if replay is not None:
                        return IdempotencyBegin(
                            record_id=existing.record_id,
                            request_hash=request_hash,
                            replay=replay,
                        )
                should_reconcile = True
                reconcile_idle_seconds: int | None = None
            else:
                should_reconcile = False
                reconcile_idle_seconds = None

            # Only reconcile active attempts that are truly stale, using the
            # same globally conservative idle window as the periodic sweep.
            # Live attempts with active owners must wait, not be stolen.
            # Check staleness using updated_at (last state change), matching
            # list_stale_contexts logic in mcp_dispatch_attempts.py
            if (
                dispatch_attempt.state not in DISPATCH_TERMINAL_STATES
                and dispatch_attempt.updated_at is not None
            ):
                settings = get_settings()
                stale_idle_seconds = dispatch_reconciliation_idle_seconds(
                    connect_timeout_seconds=(
                        settings.MCP_UPSTREAM_CONNECT_TIMEOUT_SECONDS
                    ),
                    call_timeout_seconds=settings.MCP_UPSTREAM_CALL_TIMEOUT_SECONDS,
                )
                cutoff = to_naive_utc(utc_now() - timedelta(seconds=stale_idle_seconds))
                updated_naive = to_naive_utc(dispatch_attempt.updated_at)
                is_stale = updated_naive < cutoff

                if is_stale:
                    # Attempt exceeded the configured live-call window.
                    should_reconcile = True
                    reconcile_idle_seconds = stale_idle_seconds
                # else: fresh update, assume live owner, wait

            if should_reconcile:
                reconciler = get_mcp_dispatch_reconciliation_service()
                attempt_id = dispatch_attempt.attempt_id
                # The lookup transaction otherwise retains the application's
                # only pooled connection while reconciliation opens its own
                # session. Release it before crossing that service boundary.
                await session.rollback()
                session.expire_all()
                try:
                    await reconciler.reconcile_attempt(
                        attempt_id,
                        prepared_error_code="reconciled_stale_prepared",
                        idle_seconds=reconcile_idle_seconds,
                    )
                except Exception:
                    # Reconciliation failed; fall through to normal wait path
                    pass
                else:
                    # Reconciliation succeeded; re-read the record
                    fresh = (
                        await session.execute(
                            select(IdempotencyRecordModel).where(
                                *_idempotency_predicates(
                                    wallet_id,
                                    endpoint,
                                    idempotency_key,
                                )
                            )
                        )
                    ).scalar_one_or_none()
                    if fresh is not None and fresh.response_json is not None:
                        replay = _replay_from_record(fresh, request_hash)
                        if replay is not None:
                            return IdempotencyBegin(
                                record_id=fresh.record_id,
                                request_hash=request_hash,
                                replay=replay,
                            )

        # No dispatch attempt or reconciliation failed/incomplete; wait normally
        if wait_timeout_seconds <= 0:
            raise IdempotencyInProgressError("idempotency_in_progress")
        return await self._wait_for_replay(
            session,
            wallet_id=wallet_id,
            endpoint=endpoint,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            timeout_seconds=wait_timeout_seconds,
            poll_interval_seconds=poll_interval_seconds,
        )

    async def _wait_for_replay(
        self,
        session: AsyncSession,
        *,
        wallet_id: str,
        endpoint: str,
        idempotency_key: str,
        request_hash: str,
        timeout_seconds: float,
        poll_interval_seconds: float,
    ) -> IdempotencyBegin:
        """Wait boundedly for an identical concurrent request to finalize."""
        deadline = time.monotonic() + timeout_seconds
        # Repeated reads from many waiters can starve the request writing
        # the result. Keep the first two polls fast, then back off to 200 ms
        # without shortening a caller's longer interval or extending the wait.
        interval = poll_interval_seconds
        max_interval = max(interval, 0.2)
        first_poll = True
        while time.monotonic() < deadline:
            await session.rollback()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            await asyncio.sleep(min(remaining, interval))
            session.expire_all()
            existing = (
                await session.execute(
                    select(IdempotencyRecordModel).where(
                        *_idempotency_predicates(
                            wallet_id,
                            endpoint,
                            idempotency_key,
                        )
                    )
                )
            ).scalar_one_or_none()
            if existing is None:
                raise IdempotencyInProgressError("idempotency_in_progress")
            try:
                replay = _replay_from_record(existing, request_hash)
            except IdempotencyInProgressError:
                # The last sleep used the entire remaining budget. Do not
                # schedule another read for a fractional clock remainder.
                if remaining <= interval:
                    break
                if not first_poll:
                    interval = min(max_interval, interval * 2)
                first_poll = False
                continue
            assert replay is not None
            return IdempotencyBegin(
                record_id=existing.record_id, request_hash=request_hash, replay=replay
            )
        raise IdempotencyInProgressError("idempotency_in_progress")

    async def begin_with_record(
        self,
        *,
        wallet_id: str,
        endpoint: str,
        idempotency_key: str,
        request_payload: dict[str, Any],
        operation_kind: str | None = None,
        wait_timeout_seconds: float = 0.0,
        poll_interval_seconds: float = 0.05,
        allow_new_record: bool = True,
        fence: IdempotencyFence | None = None,
    ) -> IdempotencyBegin:
        """Claim (or replay) one idempotency record.

        ``fence`` makes creating a NEW record conditional on the caller still
        owning a lock row: inside the same transaction as the insert, the
        fence row is claimed with a conditional no-op ``UPDATE`` that matches
        only our open lock row (rowcount 1). The write takes the PostgreSQL
        row lock and the SQLite database write lock until commit, so a
        concurrent stale-lock takeover cannot delete it in between on either
        backend; SQLite ignores ``FOR UPDATE``, so it is not relied on. A missing or
        re-issued fence row raises :class:`IdempotencyFenceLostError` and
        nothing is written. Replaying an existing record is not fenced.
        """
        if wait_timeout_seconds < 0 or poll_interval_seconds <= 0:
            raise ValueError("idempotency_wait_invalid")
        request_hash = sha256_hex(request_payload)
        factory = get_session_factory()
        async with factory() as session:
            if endpoint == ACP_CHECKOUT_ENDPOINT:
                # Read the active owner and handoff together. Preserve replay
                # of a completed checkout, but never start another payment.
                rows = await session.scalars(
                    select(IdempotencyRecordModel).where(
                        col(IdempotencyRecordModel.wallet_id) == wallet_id,
                        col(IdempotencyRecordModel.idempotency_key) == idempotency_key,
                        col(IdempotencyRecordModel.endpoint).in_(
                            [endpoint, ACP_LOST_SETTLEMENT_ENDPOINT]
                        ),
                    )
                )
                owners = {row.endpoint: row for row in rows}
                existing = owners.get(endpoint)
                guard = owners.get(ACP_LOST_SETTLEMENT_ENDPOINT)
                if guard is not None and (
                    existing is None or guard.record_id != f"lost-{existing.record_id}"
                ):
                    raise ACPSettlementPendingError("idempotency_in_progress")
            else:
                result = await session.execute(
                    select(IdempotencyRecordModel).where(
                        *_idempotency_predicates(wallet_id, endpoint, idempotency_key)
                    )
                )
                existing = result.scalar_one_or_none()
            if existing:
                try:
                    replay = _replay_from_record(existing, request_hash)
                except IdempotencyInProgressError:
                    # Before declaring in-progress, check if there's a terminal or
                    # dispatched attempt that can be reconciled immediately.
                    return await self._try_reconcile_and_replay(
                        session,
                        existing=existing,
                        request_hash=request_hash,
                        wallet_id=wallet_id,
                        endpoint=endpoint,
                        idempotency_key=idempotency_key,
                        wait_timeout_seconds=wait_timeout_seconds,
                        poll_interval_seconds=poll_interval_seconds,
                    )
                return IdempotencyBegin(
                    record_id=existing.record_id,
                    request_hash=request_hash,
                    replay=replay,
                )

            if not allow_new_record:
                raise IdempotencyCreationDisabledError("idempotency_creation_disabled")

            if fence is not None:
                fence_endpoint, fence_key, fence_record_id = fence
                # Claim the fence with a conditional write, not SELECT ...
                # FOR UPDATE (SQLite ignores FOR UPDATE). The no-op UPDATE
                # matches only while our lock row is still ours and open; it
                # takes the PostgreSQL row lock and the SQLite write lock in
                # this transaction, so a stale-lock takeover (DELETE) cannot
                # land before this insert commits. rowcount 0 => lost.
                try:
                    claimed = await session.execute(
                        update(IdempotencyRecordModel)
                        .where(
                            *_idempotency_predicates(
                                wallet_id, fence_endpoint, fence_key
                            ),
                            col(IdempotencyRecordModel.record_id) == fence_record_id,
                            col(IdempotencyRecordModel.response_json).is_(None),
                        )
                        .values(request_hash=IdempotencyRecordModel.request_hash)
                        .execution_options(synchronize_session=False)
                    )
                except OperationalError as exc:
                    # SQLite lock timeout while another writer (e.g. a
                    # takeover) holds the database: the current holder owns
                    # the work, so this is retryable in-progress, not a 500.
                    if "database is locked" not in str(exc):
                        raise
                    await session.rollback()
                    raise IdempotencyInProgressError(
                        "idempotency_in_progress"
                    ) from None
                if cast(Any, claimed).rowcount != 1:
                    await session.rollback()
                    raise IdempotencyFenceLostError("idempotency_in_progress")

            record = IdempotencyRecordModel(
                record_id=f"idm-{uuid.uuid4().hex[:16]}",
                wallet_id=wallet_id,
                endpoint=endpoint,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                operation_kind=operation_kind,
            )
            session.add(record)
            try:
                await session.commit()
            except IntegrityError:
                # Lost a race to a concurrent identical request: the other
                # request's row already landed under the unique constraint.
                # Treat it the same as finding it on the initial SELECT
                # instead of surfacing a raw 500 to the caller.
                await session.rollback()
                result = await session.execute(
                    select(IdempotencyRecordModel).where(
                        *_idempotency_predicates(wallet_id, endpoint, idempotency_key)
                    )
                )
                existing = result.scalar_one_or_none()
                if existing is None:
                    raise
                try:
                    replay = _replay_from_record(existing, request_hash)
                except IdempotencyInProgressError:
                    return await self._try_reconcile_and_replay(
                        session,
                        existing=existing,
                        request_hash=request_hash,
                        wallet_id=wallet_id,
                        endpoint=endpoint,
                        idempotency_key=idempotency_key,
                        wait_timeout_seconds=wait_timeout_seconds,
                        poll_interval_seconds=poll_interval_seconds,
                    )
                return IdempotencyBegin(
                    record_id=existing.record_id,
                    request_hash=request_hash,
                    replay=replay,
                )
            except OperationalError as exc:
                # SQLite can report a write-contention race as "database is
                # locked" instead of a unique-key IntegrityError. Preserve the
                # same bounded replay behavior and never expose a raw 500.
                if "database is locked" not in str(exc):
                    raise
                await session.rollback()
                result = await session.execute(
                    select(IdempotencyRecordModel).where(
                        *_idempotency_predicates(
                            wallet_id,
                            endpoint,
                            idempotency_key,
                        )
                    )
                )
                existing = result.scalar_one_or_none()
                if existing is None:
                    raise IdempotencyInProgressError("idempotency_in_progress")
                try:
                    replay = _replay_from_record(existing, request_hash)
                except IdempotencyInProgressError:
                    return await self._try_reconcile_and_replay(
                        session,
                        existing=existing,
                        request_hash=request_hash,
                        wallet_id=wallet_id,
                        endpoint=endpoint,
                        idempotency_key=idempotency_key,
                        wait_timeout_seconds=wait_timeout_seconds,
                        poll_interval_seconds=poll_interval_seconds,
                    )
                return IdempotencyBegin(
                    record_id=existing.record_id,
                    request_hash=request_hash,
                    replay=replay,
                )
            return IdempotencyBegin(
                record_id=record.record_id,
                request_hash=request_hash,
                replay=None,
            )

    async def begin(
        self,
        *,
        wallet_id: str,
        endpoint: str,
        idempotency_key: str,
        request_payload: dict[str, Any],
        allow_new_record: bool = True,
        compatible_request_payload: dict[str, Any] | None = None,
        fence: IdempotencyFence | None = None,
    ) -> IdempotencyReplay | None:
        """Replay an explicitly supplied historical shape without writing that shape."""
        begun = await self.begin_with_compatible_record(
            wallet_id=wallet_id,
            endpoint=endpoint,
            idempotency_key=idempotency_key,
            request_payload=request_payload,
            allow_new_record=allow_new_record,
            compatible_request_payload=compatible_request_payload,
            fence=fence,
        )
        return begun.replay

    async def begin_with_compatible_record(
        self,
        *,
        wallet_id: str,
        endpoint: str,
        idempotency_key: str,
        request_payload: dict[str, Any],
        allow_new_record: bool = True,
        compatible_request_payload: dict[str, Any] | None = None,
        fence: IdempotencyFence | None = None,
    ) -> IdempotencyBegin:
        """Keep the granted identity while permitting historical-shape replay."""
        try:
            begun = await self.begin_with_record(
                wallet_id=wallet_id,
                endpoint=endpoint,
                idempotency_key=idempotency_key,
                request_payload=request_payload,
                allow_new_record=allow_new_record,
                fence=fence,
            )
        except IdempotencyConflictError as conflict:
            if compatible_request_payload is None:
                raise
            try:
                begun = await self.begin_with_record(
                    wallet_id=wallet_id,
                    endpoint=endpoint,
                    idempotency_key=idempotency_key,
                    request_payload=compatible_request_payload,
                    allow_new_record=False,
                )
            except IdempotencyCreationDisabledError:
                # A record removed between reads must not mint under the old hash.
                raise conflict
        return begun

    async def get_record(
        self,
        *,
        wallet_id: str,
        endpoint: str,
        idempotency_key: str,
    ) -> IdempotencyRecordModel | None:
        factory = get_session_factory()
        async with factory() as session:
            return (
                await session.execute(
                    select(IdempotencyRecordModel).where(
                        *_idempotency_predicates(
                            wallet_id,
                            endpoint,
                            idempotency_key,
                        )
                    )
                )
            ).scalar_one_or_none()

    async def get_action_record(
        self, *, wallet_id: str, internal_key: str
    ) -> IdempotencyRecordModel | None:
        """Look up only the dedicated owner; never adopt transport/legacy rows."""
        return await self.get_record(
            wallet_id=wallet_id,
            endpoint=ACTION_MCP_IDEMPOTENCY_ENDPOINT,
            idempotency_key=internal_key,
        )

    async def begin_action_with_record(
        self,
        *,
        wallet_id: str,
        identity: ActionExecutionIdentity,
        wait_timeout_seconds: float = 0.0,
        poll_interval_seconds: float = 0.05,
        allow_new_record: bool = True,
    ) -> IdempotencyBegin:
        if identity.endpoint != ACTION_MCP_IDEMPOTENCY_ENDPOINT:
            raise ValueError("invalid_action_execution_namespace")
        if identity.request_payload.get("subject_wallet_id") != wallet_id:
            raise ValueError("action_execution_wallet_mismatch")
        return await self.begin_with_record(
            wallet_id=wallet_id,
            endpoint=ACTION_MCP_IDEMPOTENCY_ENDPOINT,
            idempotency_key=identity.idempotency_key,
            request_payload=identity.request_payload,
            operation_kind="upstream_mcp",
            wait_timeout_seconds=wait_timeout_seconds,
            poll_interval_seconds=poll_interval_seconds,
            allow_new_record=allow_new_record,
        )

    async def complete_action(
        self,
        *,
        wallet_id: str,
        internal_key: str,
        response_reference: str | None,
        response_json: dict[str, Any] | None,
        status_code: int = 200,
    ) -> None:
        await self.complete(
            wallet_id=wallet_id,
            endpoint=ACTION_MCP_IDEMPOTENCY_ENDPOINT,
            idempotency_key=internal_key,
            response_reference=response_reference,
            response_json=response_json,
            status_code=status_code,
        )

    async def get_governed_mcp_record(
        self,
        *,
        wallet_id: str,
        idempotency_key: str,
    ) -> IdempotencyRecordModel | None:
        """Return the one row protected by the normalized MCP identity index."""
        factory = get_session_factory()
        async with factory() as session:
            return (
                await session.execute(
                    select(IdempotencyRecordModel).where(
                        col(IdempotencyRecordModel.wallet_id) == wallet_id,
                        col(IdempotencyRecordModel.idempotency_key) == idempotency_key,
                        or_(
                            col(IdempotencyRecordModel.endpoint)
                            == GOVERNED_MCP_IDEMPOTENCY_ENDPOINT,
                            col(IdempotencyRecordModel.endpoint) == "/mcp/messages",
                            col(IdempotencyRecordModel.endpoint).like(
                                "/mcp/tools/%/invoke"
                            ),
                        ),
                    )
                )
            ).scalar_one_or_none()

    async def release_stored_denial(
        self, *, record: IdempotencyRecordModel, key_id: str | None
    ) -> bool:
        """Recheck a historical refusal before comparing the new fingerprint."""
        if (
            not get_settings().MCP_RELEASE_EFFECT_FREE_DENIALS
            or record.endpoint != GOVERNED_MCP_IDEMPOTENCY_ENDPOINT
            or record.status_code < 400
            or not record.response_reference
            or record.ledger_entry_id is not None
        ):
            return False

        async def _once() -> bool:
            async with get_session_factory()() as session, session.begin():
                # A conditional write takes the SQLite writer lock too. A
                # competing retry may already have replaced this exact owner.
                locked = await session.execute(
                    update(IdempotencyRecordModel)
                    .where(
                        *_idempotency_predicates(
                            record.wallet_id, record.endpoint, record.idempotency_key
                        ),
                        col(IdempotencyRecordModel.record_id) == record.record_id,
                        col(IdempotencyRecordModel.response_reference)
                        == record.response_reference,
                    )
                    .values(status_code=IdempotencyRecordModel.status_code)
                    .execution_options(synchronize_session=False)
                )
                if cast(Any, locked).rowcount != 1:
                    return False
                owner = await session.get(IdempotencyRecordModel, record.record_id)
                if owner is None or not await is_releasable_denial(
                    owner, key_id=key_id, session=session
                ):
                    return False
                _archive_denial(owner)
                return True

        return await run_with_write_conflict_retry(
            _once,
            on_exhausted=lambda exc: IdempotencyInProgressError(
                "idempotency_in_progress"
            ),
        )

    async def release_stale_permit_expired_denial(
        self,
        *,
        record: IdempotencyRecordModel,
        key_id: str | None,
        presented_permit_id: str | None,
    ) -> bool:
        """Recheck a stored ``permit_expired`` denial against the live permit.

        A ``permit_expired`` denial asserts a time-bound fact: when the
        denial was stored, the permit was past ``expires_at``. Renewal --
        extending that permit, or presenting its replacement -- can make
        the fact false, and a same-key retry must then be re-evaluated
        instead of replaying the stored denial (or, when the replacement
        permit changed the request fingerprint, refusing
        ``idempotency_key_reused``).

        This is deliberately narrower than ``release_stored_denial`` and is
        not gated by ``MCP_RELEASE_EFFECT_FREE_DENIALS``: it applies only
        when the signed denial receipt's reason is exactly
        ``permit_expired`` and the permit presented on the retry is
        currently active and unexpired. The stored record itself captures
        nothing about the permit's state at denial time; the staleness
        signal is the signed receipt's reason plus the presented permit's
        live state, which is all the record and the permit row carry.
        Every ``is_releasable_denial`` invariant must also hold (signed
        receipt verifies, no ledger entry, no dispatch, no spent
        approval), so a charged or dispatched call can never be freed
        here, and any other stored denial keeps the configured policy.
        """
        if (
            record.endpoint != GOVERNED_MCP_IDEMPOTENCY_ENDPOINT
            or record.status_code < 400
            or not record.response_reference
            or record.ledger_entry_id is not None
            or not presented_permit_id
        ):
            return False

        async def _once() -> bool:
            async with get_session_factory()() as session, session.begin():
                # A conditional write takes the SQLite writer lock too. A
                # competing retry may already have replaced this exact owner.
                locked = await session.execute(
                    update(IdempotencyRecordModel)
                    .where(
                        *_idempotency_predicates(
                            record.wallet_id, record.endpoint, record.idempotency_key
                        ),
                        col(IdempotencyRecordModel.record_id) == record.record_id,
                        col(IdempotencyRecordModel.response_reference)
                        == record.response_reference,
                    )
                    .values(status_code=IdempotencyRecordModel.status_code)
                    .execution_options(synchronize_session=False)
                )
                if cast(Any, locked).rowcount != 1:
                    return False
                owner = await session.get(IdempotencyRecordModel, record.record_id)
                if owner is None or not await is_releasable_denial(
                    owner, key_id=key_id, session=session
                ):
                    return False
                receipt = await session.get(ReceiptModel, owner.response_reference)
                if receipt is None or receipt.reason_code != "permit_expired":
                    return False
                permit = await session.get(PermitModel, presented_permit_id)
                if (
                    permit is None
                    or permit.subject_wallet_id != owner.wallet_id
                    or permit.status != "active"
                    or to_naive_utc(permit.expires_at) <= utc_now()
                ):
                    return False
                _archive_denial(owner)
                return True

        return await run_with_write_conflict_retry(
            _once,
            on_exhausted=lambda exc: IdempotencyInProgressError(
                "idempotency_in_progress"
            ),
        )

    async def complete(
        self,
        *,
        wallet_id: str,
        endpoint: str,
        idempotency_key: str,
        response_reference: str | None,
        response_json: dict[str, Any] | None,
        status_code: int = 200,
        expected_record_id: str | None = None,
        release_denial: bool = False,
        key_id: str | None = None,
    ) -> None:
        """Persist the replay response, restarting a contended transaction.

        A receipt or charge may already be committed. Retry only this response
        write, never the caller's action, and use a fresh session so a stale
        SQLite WAL snapshot cannot poison the next attempt.
        """

        def encode_response() -> str | None:
            # Match the JSON FastAPI sends. Using default=str alone turns
            # Decimal amounts into strings on transfer replay.
            return (
                json.dumps(jsonable_encoder(response_json), default=str)
                if response_json
                else None
            )

        async def _once() -> None:
            factory = get_session_factory()
            async with factory() as session:
                # Checkout knows the owner from begin or verified recovery.
                # The UPDATE takes the write lock and checks ownership in one
                # statement. Denial retirement still needs the locked row.
                if (
                    endpoint == ACP_CHECKOUT_ENDPOINT
                    and expected_record_id is not None
                    and not release_denial
                ):
                    await _update_owner(
                        session,
                        wallet_id,
                        endpoint,
                        idempotency_key,
                        expected_record_id,
                        response_reference=response_reference,
                        response_json=encode_response(),
                        status_code=status_code,
                    )
                    return
                lookup = select(IdempotencyRecordModel).where(
                    *_idempotency_predicates(wallet_id, endpoint, idempotency_key)
                )
                if expected_record_id is not None:
                    # Serialize with historical retirement. A delayed
                    # completion cannot overwrite an archived response.
                    lookup = lookup.where(
                        col(IdempotencyRecordModel.record_id) == expected_record_id
                    ).with_for_update()
                result = await session.execute(lookup)
                record = result.scalar_one_or_none()
                if not record:
                    return
                record.response_reference = response_reference
                record.response_json = encode_response()
                record.status_code = status_code
                if (
                    release_denial
                    and expected_record_id is not None
                    and get_settings().MCP_RELEASE_EFFECT_FREE_DENIALS
                ):
                    # Flush locks the exact owner. The response and its
                    # retirement commit together, leaving no replay window.
                    await session.flush()
                    if await is_releasable_denial(
                        record, key_id=key_id, session=session
                    ):
                        _archive_denial(record)
                session.add(record)
                await session.commit()

        # Exhaustion must not invent a completed outcome or release the key:
        # the caller may have already committed effects before reaching here.
        await run_with_write_conflict_retry(_once, on_exhausted=lambda exc: exc)

    async def preserve_acp_settlement(
        self,
        *,
        wallet_id: str,
        intent_id: str,
        owner: IdempotencyBegin,
        permit_id: str,
        payment_intent_id: str,
    ) -> None:
        """Preserve the provider reference even if settlement is uncertain."""
        factory = get_session_factory()

        async def _once() -> None:
            async with factory() as session:
                # A late acknowledgement must never recreate a retired
                # guard or overwrite a different payment's evidence.
                await session.execute(
                    update(IdempotencyRecordModel)
                    .where(
                        _acp_guard(wallet_id, intent_id, owner.record_id),
                        col(IdempotencyRecordModel.request_hash) == owner.request_hash,
                        col(IdempotencyRecordModel.response_reference) == permit_id,
                        col(IdempotencyRecordModel.ledger_entry_id).is_(None),
                    )
                    .values(ledger_entry_id=payment_intent_id)
                    .execution_options(synchronize_session=False)
                )
                await session.commit()

        await run_with_write_conflict_retry(_once, on_exhausted=lambda exc: exc)

    async def claim_acp_dispatch(
        self,
        session: AsyncSession,
        *,
        wallet_id: str,
        intent_id: str,
        record_id: str,
        permit_id: str,
    ) -> None:
        """Fence the outbound write in the permit reservation transaction.

        A stale preparer can lose its owner before this update. In that case
        abort the reservation too. Until completion replaces it with a receipt
        id, response_reference links the in-flight payment to its permit.
        """
        result = await session.execute(
            update(IdempotencyRecordModel)
            .where(
                *_idempotency_predicates(wallet_id, ACP_CHECKOUT_ENDPOINT, intent_id),
                col(IdempotencyRecordModel.record_id) == record_id,
                # A handoff can commit after begin and before reservation.
                ~_acp_handoff(wallet_id, intent_id),
                col(IdempotencyRecordModel.operation_kind) == ACP_PREPARING,
                col(IdempotencyRecordModel.response_json).is_(None),
                col(IdempotencyRecordModel.response_reference).is_(None),
                col(IdempotencyRecordModel.ledger_entry_id).is_(None),
            )
            .values(operation_kind=ACP_DISPATCHED, response_reference=permit_id)
            .returning(col(IdempotencyRecordModel.request_hash))
            .execution_options(synchronize_session=False)
        )
        request_hash = result.scalar_one_or_none()
        if request_hash is None:
            raise IdempotencyInProgressError("idempotency_in_progress")
        # The owner and its independent guard commit with the reservation.
        # Uniqueness on (wallet, endpoint, intent) also covers concurrent
        # attempts whose earlier lookup saw no guard. No Stripe call yet.
        session.add(
            IdempotencyRecordModel(
                record_id=f"lost-{record_id}",
                wallet_id=wallet_id,
                endpoint=ACP_LOST_SETTLEMENT_ENDPOINT,
                idempotency_key=intent_id,
                request_hash=request_hash,
                operation_kind=ACP_DISPATCHED,
                response_reference=permit_id,
            )
        )
        try:
            await session.flush()
        except IntegrityError as exc:
            raise IdempotencyInProgressError("idempotency_in_progress") from exc

    async def verify_acp_cancellation(
        self,
        session: AsyncSession,
        *,
        wallet_id: str,
        record_id: str,
        permit_id: str | None,
        request_hash: str,
        response: dict[str, Any],
    ) -> bool:
        """Verify the unique signed denial before release and again on replay."""
        from app.services.receipts import get_receipt_service

        if (
            response.get("status") != "canceled"
            or type(response.get("amount_received")) is not int
            or response["amount_received"] != 0
            or not isinstance(response.get("payment_intent_id"), str)
            or not response["payment_intent_id"].strip()
        ):
            return False
        receipt = await session.scalar(
            select(ReceiptModel).where(
                col(ReceiptModel.idempotency_record_id) == record_id
            )
        )
        if (
            receipt is None
            or receipt.wallet_id != wallet_id
            or receipt.permit_id != permit_id
            or receipt.tool != "acp.checkout"
            or receipt.request_hash != request_hash
            or receipt.response_hash != sha256_hex(response)
            or receipt.outcome != "denied"
            or receipt.reason_code != "acp_payment_canceled"
            or receipt.ledger_entry_id is not None
            or receipt.credits_charged != 0
            or not receipt.audit_event_id
        ):
            return False
        return await get_receipt_service().verify_model(receipt, session=session)

    async def complete_acp_cancellation(
        self,
        session: AsyncSession,
        *,
        wallet_id: str,
        intent_id: str,
        record_id: str,
        permit_id: str,
        request_hash: str,
        response: dict[str, Any],
    ) -> None:
        """Commit a terminal refusal in the permit release transaction.

        Stripe can replay the original create response after cancellation,
        so neither the same SPT nor a replacement can reuse this intent id.
        """
        if not await self.verify_acp_cancellation(
            session,
            wallet_id=wallet_id,
            record_id=record_id,
            permit_id=permit_id,
            request_hash=request_hash,
            response=response,
        ):
            raise IdempotencyInProgressError("idempotency_in_progress")
        result = await session.execute(
            update(IdempotencyRecordModel)
            .where(
                *_idempotency_predicates(wallet_id, ACP_CHECKOUT_ENDPOINT, intent_id),
                col(IdempotencyRecordModel.record_id) == record_id,
                col(IdempotencyRecordModel.operation_kind) == ACP_DISPATCHED,
                col(IdempotencyRecordModel.request_hash) == request_hash,
                col(IdempotencyRecordModel.response_reference) == permit_id,
                col(IdempotencyRecordModel.response_json).is_(None),
                col(IdempotencyRecordModel.ledger_entry_id).is_(None),
            )
            .values(
                operation_kind="acp_canceled",
                response_json=json.dumps(response),
                status_code=400,
            )
            .execution_options(synchronize_session=False)
        )
        if cast(Any, result).rowcount != 1:
            raise IdempotencyInProgressError("idempotency_in_progress")

        await _retire_acp_guard(session, wallet_id, intent_id, record_id)

    async def cancelled_invoke_is_unspent(
        self,
        *,
        wallet_id: str,
        endpoint: str,
        idempotency_key: str,
        expected_record_id: str,
        approval: tuple[str, str] | None = None,
    ) -> bool:
        """Resolve a cancelled local debit or interrupted approval before unwind.

        The charging coroutine has exited. Its transaction may still be
        committing: take the same owner lock as billing before inspecting the
        checkpoint and operation ledger. The no-op write also acquires a
        SQLite writer lock, where FOR UPDATE alone would not wait.
        """
        factory = get_session_factory()
        async with factory() as session, session.begin():
            locked = await session.execute(
                update(IdempotencyRecordModel)
                .where(
                    *_idempotency_predicates(wallet_id, endpoint, idempotency_key),
                    col(IdempotencyRecordModel.record_id) == expected_record_id,
                    col(IdempotencyRecordModel.ledger_entry_id).is_(None),
                    col(IdempotencyRecordModel.response_reference).is_(None),
                    col(IdempotencyRecordModel.response_json).is_(None),
                )
                .values(status_code=IdempotencyRecordModel.status_code)
                .returning(col(IdempotencyRecordModel.operation_kind))
                .execution_options(synchronize_session=False)
            )
            kind = locked.scalar_one_or_none()
            if kind is None or (approval is None and kind != "local"):
                return False
            if (
                await session.scalar(
                    select(col(LedgerEntryModel.entry_id))
                    .where(col(LedgerEntryModel.operation_key) == expected_record_id)
                    .limit(1)
                )
                is not None
            ):
                return False
            if approval is None:
                return True
            # The approval commit can have landed even when its result never
            # reached the caller. Serialize this read with the single-use CAS.
            permit_id, tool = approval
            status = await session.scalar(
                select(col(HumanApprovalModel.status))
                .where(
                    col(HumanApprovalModel.wallet_id) == wallet_id,
                    col(HumanApprovalModel.permit_id) == permit_id,
                    col(HumanApprovalModel.tool) == tool,
                    col(HumanApprovalModel.idempotency_key) == idempotency_key,
                )
                .with_for_update()
            )
            return status != "consumed"

    async def abandon(
        self,
        *,
        wallet_id: str,
        endpoint: str,
        idempotency_key: str,
        expected_record_id: str | None = None,
    ) -> bool:
        """Release an in-progress record so the caller may retry the key.

        Used when a governed invoke stops on a retryable, side-effect-free
        condition (human approval still pending, approval backend
        unreachable): completing the record would replay that transient state
        forever, and leaving it in progress would reject the retry with
        ``idempotency_in_progress``. Only an uncharged, unfinished record is
        deleted — a completed response or a ``ledger_entry_id`` checkpoint
        means money moved, and the record must survive for replay/repair.

        ``expected_record_id`` pins the release to the row the caller was
        actually granted. Without it the coordinates (wallet, endpoint, key)
        name whichever row holds them *now*, which is not necessarily the
        caller's: a request refused with ``idempotency_in_progress`` never
        owned that row, and releasing it there would hand the winner's
        at-most-once protection to whoever asked next. Pass it whenever the
        caller holds a record id; a mismatch is a no-op, not an error, since
        it means the row moved on and nothing is left to release. Returns true
        only when this call committed deletion of the eligible owner.
        """
        if endpoint == ACP_LOST_SETTLEMENT_ENDPOINT:
            return False
        if (
            endpoint in {ACTION_MCP_IDEMPOTENCY_ENDPOINT, ACP_CHECKOUT_ENDPOINT}
            and expected_record_id is None
        ):
            return False
        factory = get_session_factory()
        async with factory() as session:
            if endpoint == ACP_CHECKOUT_ENDPOINT:
                # The conditional DELETE races the dispatch UPDATE. Exactly one
                # can win, even on SQLite. Legacy rows have no proof of non-send.
                deleted = await session.execute(
                    delete(IdempotencyRecordModel)
                    .where(
                        *_idempotency_predicates(wallet_id, endpoint, idempotency_key),
                        col(IdempotencyRecordModel.record_id) == expected_record_id,
                        ~_acp_handoff(wallet_id, idempotency_key),
                        col(IdempotencyRecordModel.operation_kind) == ACP_PREPARING,
                        col(IdempotencyRecordModel.response_reference).is_(None),
                        col(IdempotencyRecordModel.response_json).is_(None),
                        col(IdempotencyRecordModel.ledger_entry_id).is_(None),
                    )
                    .execution_options(synchronize_session=False)
                )
                if cast(Any, deleted).rowcount != 1:
                    return False
                await session.commit()
                return True
            await _lock_action_cleanup(session, endpoint)
            result = await session.execute(
                select(IdempotencyRecordModel)
                .where(*_idempotency_predicates(wallet_id, endpoint, idempotency_key))
                .with_for_update()
            )
            record = result.scalar_one_or_none()
            if not record:
                return False
            if (
                expected_record_id is not None
                and record.record_id != expected_record_id
            ):
                return False
            if record.response_json is not None or record.ledger_entry_id:
                return False
            if (
                endpoint == ACTION_MCP_IDEMPOTENCY_ENDPOINT
                and not await may_abandon_action_owner(record, session)
            ):
                return False
            await session.delete(record)
            await session.commit()
            return True

    async def mark_charged(
        self,
        *,
        wallet_id: str,
        endpoint: str,
        idempotency_key: str,
        ledger_entry_id: str,
        expected_record_id: str | None = None,
    ) -> None:
        """Checkpoint the charge, restarting on a transient write conflict.

        This runs after the debit has committed, so once the debit itself stops
        losing the WAL snapshot race this is where contention lands -- and a
        loss here costs the record its checkpoint while the money has already
        moved. Restarting is safe because the underlying write is a
        last-writer-wins field set on a single row.
        """

        async def _once() -> None:
            await self._mark_charged_once(
                wallet_id=wallet_id,
                endpoint=endpoint,
                idempotency_key=idempotency_key,
                ledger_entry_id=ledger_entry_id,
                expected_record_id=expected_record_id,
            )

        # On exhaustion, re-raise the driver error unchanged. The debit has
        # already committed and carries this operation key, so the reaper can
        # still link it; inventing a new terminal reason here would claim more
        # about the outcome than is known. The retry is a strict improvement on
        # the previous behaviour, not a change to it.
        await run_with_write_conflict_retry(_once, on_exhausted=lambda exc: exc)

    async def _mark_charged_once(
        self,
        *,
        wallet_id: str,
        endpoint: str,
        idempotency_key: str,
        ledger_entry_id: str,
        expected_record_id: str | None = None,
    ) -> None:
        """Checkpoint that this idempotency record's charge has landed.

        Called right after a governed invoke charges a wallet and before the
        receipt/audit/complete finalization sequence runs, so a later crash
        that leaves the record stuck "in progress" can be told apart from a
        record that was never charged at all -- see reconcile_stuck_records.
        """
        factory = get_session_factory()
        async with factory() as session:
            if expected_record_id is not None:
                if not await _update_owner(
                    session,
                    wallet_id,
                    endpoint,
                    idempotency_key,
                    expected_record_id,
                    ledger_entry_id=ledger_entry_id,
                ):
                    raise IdempotencyInProgressError("idempotency_in_progress")
                return
            result = await session.execute(
                select(IdempotencyRecordModel).where(
                    *_idempotency_predicates(wallet_id, endpoint, idempotency_key)
                )
            )
            record = result.scalar_one_or_none()
            if not record:
                return
            record.ledger_entry_id = ledger_entry_id
            session.add(record)
            await session.commit()

    async def reconcile_stuck_records(
        self, *, idle_seconds: int = 900
    ) -> tuple[int, int]:
        """Repair governed idempotency records orphaned around finalization.

        Effect-free canonical MCP rows that never reached the atomic prepared
        checkpoint are deleted so the same key can safely retry. A governed
        invoke that did debit calls mark_charged() before finalization. For
        each such record idle for at least ``idle_seconds`` (so live in-flight
        requests are never touched):
        if a receipt already exists for its ledger_entry_id (finalization got
        as far as writing the receipt but not completing this record), the
        record is completed from that receipt so a retry replays cleanly
        instead of hanging forever on IdempotencyInProgressError. If no
        receipt exists at all, the charge succeeded but nothing about it can
        be safely reconstructed after the fact (the original tool response
        was never persisted) -- these are left untouched and counted
        separately for manual/operator review.

        Local denials without a debit require the exact signed refusal and
        corroborating audit event. Leave incomplete proof reserved for review.

        Returns (repaired_count, needs_manual_review_count).
        """
        # created_at is a naive-UTC DateTime column (see app.core.time.utc_now);
        # build the idle cutoff naive too so the SQL comparison isn't skewed by
        # a tz-aware parameter being cast against the session timezone on
        # Postgres.
        cutoff = utc_now() - timedelta(seconds=idle_seconds)
        factory = get_session_factory()
        repaired = 0
        needs_review = 0
        async with factory() as session:
            async with session.begin():
                # The upstream pipeline creates its idempotency row before the
                # atomic permit-reservation/prepared-attempt transaction. A
                # crash in that narrow, effect-free gap leaves no budget,
                # debit, attempt, or receipt to recover. Expire only this
                # upstream MCP identity so a retry can safely start again.
                # Local tools share the canonical replay scope but have
                # different side-effect ordering and are excluded by the
                # internal operation kind.
                await _lock_action_cleanup(session, ACTION_MCP_IDEMPOTENCY_ENDPOINT)
                unstarted = (
                    (
                        await session.execute(
                            select(IdempotencyRecordModel)
                            .where(
                                cast(
                                    ColumnElement[bool],
                                    col(IdempotencyRecordModel.endpoint).in_(
                                        [
                                            GOVERNED_MCP_IDEMPOTENCY_ENDPOINT,
                                            ACTION_MCP_IDEMPOTENCY_ENDPOINT,
                                        ]
                                    ),
                                ),
                                cast(
                                    ColumnElement[bool],
                                    IdempotencyRecordModel.operation_kind
                                    == "upstream_mcp",
                                ),
                                cast(
                                    ColumnElement[bool],
                                    cast(Any, IdempotencyRecordModel.response_json).is_(
                                        None
                                    ),
                                ),
                                cast(
                                    ColumnElement[bool],
                                    cast(
                                        Any, IdempotencyRecordModel.ledger_entry_id
                                    ).is_(None),
                                ),
                                cast(
                                    ColumnElement[bool],
                                    IdempotencyRecordModel.created_at < cutoff,
                                ),
                            )
                            .with_for_update()
                        )
                    )
                    .scalars()
                    .all()
                )
                for record in unstarted:
                    if record.endpoint == ACTION_MCP_IDEMPOTENCY_ENDPOINT:
                        if await may_abandon_action_owner(record, session):
                            await session.delete(record)
                            repaired += 1
                        continue
                    attempt_id = await session.scalar(
                        select(cast(Any, McpDispatchAttemptModel.attempt_id)).where(
                            cast(
                                ColumnElement[bool],
                                McpDispatchAttemptModel.idempotency_record_id
                                == record.record_id,
                            )
                        )
                    )
                    receipt_id = await session.scalar(
                        select(cast(Any, ReceiptModel.receipt_id)).where(
                            cast(
                                ColumnElement[bool],
                                ReceiptModel.idempotency_record_id == record.record_id,
                            )
                        )
                    )
                    if attempt_id is None and receipt_id is None:
                        await session.delete(record)
                        repaired += 1

                # Local governed calls fall through both passes above: the
                # unstarted pass is scoped to operation_kind="upstream_mcp",
                # and the stuck pass below requires a linked ledger_entry_id.
                # A crash between the committed debit and the write that
                # attaches that debit to the record therefore left an
                # unresolvable row -- response_json IS NULL and
                # ledger_entry_id IS NULL -- that no branch selected, so it
                # never repaired and never counted toward needs_review. The
                # charge carries operation_key=record_id (see the governed
                # money.charge call in app/routers/mcp.py), so the orphaned
                # debit is recoverable by that key: link it here and the stuck
                # pass below resolves it exactly like any other crashed
                # finalization. Engine-independent -- no row-lock behaviour
                # involved. AWI HTTP uses the same operation-key ownership:
                # interrupted admission must preserve and recover its debit too.
                orphaned_local = (
                    (
                        await session.execute(
                            select(IdempotencyRecordModel)
                            .where(
                                or_(
                                    and_(
                                        col(IdempotencyRecordModel.endpoint)
                                        == GOVERNED_MCP_IDEMPOTENCY_ENDPOINT,
                                        col(IdempotencyRecordModel.operation_kind)
                                        == "local",
                                    ),
                                    col(IdempotencyRecordModel.operation_kind)
                                    == "awi_http",
                                ),
                                cast(
                                    ColumnElement[bool],
                                    cast(Any, IdempotencyRecordModel.response_json).is_(
                                        None
                                    ),
                                ),
                                cast(
                                    ColumnElement[bool],
                                    cast(
                                        Any, IdempotencyRecordModel.ledger_entry_id
                                    ).is_(None),
                                ),
                                cast(
                                    ColumnElement[bool],
                                    IdempotencyRecordModel.created_at < cutoff,
                                ),
                            )
                            .with_for_update()
                        )
                    )
                    .scalars()
                    .all()
                )
                for record in orphaned_local:
                    debit = (
                        await session.execute(
                            select(LedgerEntryModel).where(
                                cast(
                                    ColumnElement[bool],
                                    LedgerEntryModel.wallet_id == record.wallet_id,
                                ),
                                cast(
                                    ColumnElement[bool],
                                    LedgerEntryModel.operation_key == record.record_id,
                                ),
                                # Compensation proof means money left the
                                # wallet. The wallet/operation-key uniqueness
                                # constraint already makes a same-key credit
                                # impossible alongside the debit, but stating
                                # the direction here means this pass can never
                                # adopt a credit as evidence of a charge.
                                cast(
                                    ColumnElement[bool],
                                    LedgerEntryModel.amount < 0,
                                ),
                            )
                        )
                    ).scalar_one_or_none()
                    if debit is None:
                        # A local action can have effects without a debit.
                        # Never release it. A unique signed denial can restore
                        # its response without authorizing another invocation.
                        if record.operation_kind == "local":
                            receipts = (
                                await session.scalars(
                                    select(ReceiptModel)
                                    .where(
                                        col(ReceiptModel.idempotency_record_id)
                                        == record.record_id,
                                        col(ReceiptModel.ledger_entry_id).is_(None),
                                    )
                                    .limit(2)
                                )
                            ).all()
                            if receipts:
                                if len(receipts) == 1 and await _recover_local_denial(
                                    record, receipts[0], session
                                ):
                                    repaired += 1
                                else:
                                    needs_review += 1
                        continue
                    # A committed debit is compensation proof: money moved under
                    # this identity. Link it, and the stuck pass below resolves
                    # it from the receipt or counts it for manual review.
                    record.ledger_entry_id = debit.entry_id
                    session.add(record)
                # The session does not autoflush, so the links just written are
                # still pending; flush them so the stuck pass below selects the
                # rows this pass just repaired into scope.
                await session.flush()

                stuck = (
                    (
                        await session.execute(
                            select(IdempotencyRecordModel)
                            .where(
                                cast(
                                    ColumnElement[bool],
                                    cast(Any, IdempotencyRecordModel.response_json).is_(
                                        None
                                    ),
                                ),
                                cast(
                                    ColumnElement[bool],
                                    or_(
                                        cast(
                                            Any, IdempotencyRecordModel.ledger_entry_id
                                        ).is_not(None),
                                        col(IdempotencyRecordModel.operation_kind)
                                        == "awi_http",
                                        col(IdempotencyRecordModel.endpoint).in_(
                                            [
                                                ACP_CHECKOUT_ENDPOINT,
                                                ACP_LOST_SETTLEMENT_ENDPOINT,
                                            ]
                                        ),
                                    ),
                                ),
                                cast(
                                    ColumnElement[bool],
                                    IdempotencyRecordModel.created_at < cutoff,
                                ),
                            )
                            .with_for_update()
                        )
                    )
                    .scalars()
                    .all()
                )
                paired_guards = {
                    f"lost-{row.record_id}"
                    for row in stuck
                    if row.endpoint == ACP_CHECKOUT_ENDPOINT
                }
                for record in stuck:
                    if (
                        record.endpoint == ACP_LOST_SETTLEMENT_ENDPOINT
                        and record.record_id in paired_guards
                    ):
                        # One unresolved payment, even with both rows intact.
                        continue
                    # Only ACP can verify a checkout receipt and reconstruct
                    # the typed response against the caller's original request.
                    # Its ledger_entry_id holds a Stripe id, never a ledger FK.
                    if record.endpoint in (
                        ACP_CHECKOUT_ENDPOINT,
                        ACP_LOST_SETTLEMENT_ENDPOINT,
                    ):
                        needs_review += 1
                        continue
                    # Remote MCP attempts retain a bounded canonical upstream
                    # result and have a state-aware reconciler that can rebuild
                    # the exact replay contract. A generic receipt-only repair
                    # would discard that result and erase delivery uncertainty.
                    dispatch_attempt_id = await session.scalar(
                        select(cast(Any, McpDispatchAttemptModel.attempt_id)).where(
                            cast(
                                ColumnElement[bool],
                                McpDispatchAttemptModel.idempotency_record_id
                                == record.record_id,
                            )
                        )
                    )
                    if dispatch_attempt_id is not None:
                        continue
                    receipt = (
                        await session.execute(
                            select(ReceiptModel).where(
                                cast(
                                    ColumnElement[bool],
                                    ReceiptModel.idempotency_record_id
                                    == record.record_id,
                                )
                            )
                        )
                    ).scalar_one_or_none()
                    if receipt is None and record.ledger_entry_id is not None:
                        # Legacy receipts predate the explicit idempotency FK.
                        receipt = (
                            await session.execute(
                                select(ReceiptModel).where(
                                    cast(
                                        ColumnElement[bool],
                                        ReceiptModel.ledger_entry_id
                                        == record.ledger_entry_id,
                                    )
                                )
                            )
                        ).scalar_one_or_none()
                    if receipt is None or (
                        record.operation_kind == "local"
                        and receipt.outcome in {"denied", "insufficient_funds"}
                        and receipt.ledger_entry_id is None
                    ):
                        # A debit contradicts a pre-charge denial.
                        needs_review += 1
                        continue
                    # The receipt's outcome is the ground truth -- a crash can
                    # leave a failed_refunded/denied/insufficient_funds
                    # receipt just as easily as a success one (e.g. a crash
                    # inside _finalize_governed_denial between the receipt
                    # write and idem.complete()). Reconciling it as a bare 200
                    # success regardless of outcome would tell a replaying
                    # client the call succeeded when it didn't.
                    is_error = receipt.outcome != "success"
                    status_code = {
                        "success": 200,
                        "insufficient_funds": 402,
                        "denied": 403,
                        "delivery_uncertain": 504,
                        "response_rejected": 502,
                    }.get(receipt.outcome, 500)
                    recovered_response = {
                        "reconciled": True,
                        "outcome": receipt.outcome,
                        "isError": is_error,
                        "receipt_id": receipt.receipt_id,
                        "ledger_entry_id": record.ledger_entry_id,
                        "message": (
                            "The original response could not be replayed: "
                            "finalization crashed after the charge and "
                            f"receipt (outcome={receipt.outcome!r}) were "
                            "already written. Inspect "
                            f"/v1/evidence/{receipt.receipt_id} for the "
                            "full record of what happened."
                        ),
                    }
                    if is_error:
                        recovered_response["error"] = receipt.outcome
                    record.response_reference = receipt.receipt_id
                    record.response_json = json.dumps(recovered_response)
                    record.status_code = status_code
                    session.add(record)
                    repaired += 1

        return repaired, needs_review


_service: IdempotencyService | None = None


def get_idempotency_service() -> IdempotencyService:
    global _service
    if _service is None:
        _service = IdempotencyService()
    return _service
