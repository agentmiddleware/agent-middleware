"""Durable state machine for governed upstream MCP dispatch attempts."""

from __future__ import annotations

import hashlib
import json
import asyncio
import logging
import math
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, cast
from urllib.parse import urlsplit

from anyio import CancelScope
from sqlalchemy import and_, exists, func, not_, or_, select, update as sa_update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement
from sqlmodel import col

from app.core.config import (
    DuplicateGuardMode,
    effective_duplicate_guard_mode,
    get_settings,
)
from app.core.resilience import (
    run_with_write_conflict_retry,
    WRITE_CONFLICT_MAX_ATTEMPTS,
)
from app.core.time import to_naive_utc, utc_now
from app.db.database import get_session_factory, is_database_configured
from app.db.models import (
    HumanApprovalModel,
    IdempotencyRecordModel,
    LedgerEntryModel,
    McpDispatchAttemptModel,
    PermitModel,
    ReceiptModel,
    ReceiptResolutionModel,
)
from app.services.forwarded_idempotency_key import validate_persisted_forwarded_key
from app.services.intents import (
    IntentError,
    VerifiedIntent,
    binding_matches,
    check_binding,
    execution_reference,
    reserve_intent,
    transition_intent,
)
from app.services.outcome_metrics import dispatch_state_counts, outcome_counts
from app.services.permits import (
    PermitService,
    PermitValidation,
    PermitWriteContendedError,
    get_permit_service,
)
from app.services.service_registry import get_service_registry
from app.services.signing_keys import canonical_json, sha256_hex
from app.services.idempotency import (
    IdempotencyInProgressError,
    InvalidIntentIdError,
)
from app.services.refund_ownership import UNSIGNED_RECEIPT_KEY

logger = logging.getLogger(__name__)

INTENT_ID_REUSED_REASON_CODE = "intent_id_reused"


def assert_stored_intent_id_matches(
    attempt: McpDispatchAttemptModel | None,
    *,
    intent_id: str | None,
) -> None:
    """Refuse when a same-key request's intent_id differs from the stored binding.

    A completed key that never bound an intent_id must not later claim one
    (and vice versa). Otherwise a new key with the claimed intent_id can
    dispatch a second time under the opt-in binding.

    No dispatch attempt is not a conflict: cross-key adopt-without-attempt and
    stored effect-free denials complete the idempotency key without creating
    an attempt. Governed MCP request fingerprints include intent_id for those
    replays. Action owners hash without intent_id, but effect-free action
    denials abandon the owner instead of storing a no-attempt terminal
    response, and a successful action always leaves an attempt for this check.
    """
    if attempt is None:
        return
    if attempt.intent_id == intent_id:
        return
    raise InvalidIntentIdError(
        "intent_id_conflict",
        "invalid_intent_id: same request key already bound to a different "
        "intent_id (or none); reuse the original intent_id or a new key",
        source="intent_id",
    )


def _is_intent_id_unique_conflict(exc: IntegrityError) -> bool:
    """True when the DB rejected a duplicate (wallet, permit, intent_id)."""
    message = str(getattr(exc, "orig", exc)).lower()
    if "uq_dispatch_wallet_permit_intent_id" in message:
        return True
    # SQLite: UNIQUE constraint failed: ...wallet_id, ...permit_id, ...intent_id
    return (
        "intent_id" in message
        and "permit_id" in message
        and "wallet_id" in message
        and ("unique" in message or "duplicate" in message)
    )


class IntentIdCrossKeyReplay(Exception):
    """Same intent_id + same request hash already finished under another key.

    The safer money path returns the prior terminal receipt instead of a
    second debit or dispatch. The router completes the new key with this
    payload so retries of the new key also replay.
    """

    def __init__(
        self,
        *,
        prior_attempt_id: str,
        prior_state: str,
        request_hash: str,
        response_json: dict[str, Any],
        status_code: int,
        response_reference: str | None,
    ) -> None:
        super().__init__("intent_id_cross_key_replay")
        self.prior_attempt_id = prior_attempt_id
        self.prior_state = prior_state
        self.request_hash = request_hash
        self.response_json = response_json
        self.status_code = status_code
        self.response_reference = response_reference


async def find_intent_binding(
    session: AsyncSession,
    *,
    wallet_id: str,
    permit_id: str,
    intent_id: str,
) -> McpDispatchAttemptModel | None:
    """Return the durable attempt already bound to this caller intent_id."""
    from sqlmodel import col

    stmt = (
        select(McpDispatchAttemptModel)
        .where(
            col(McpDispatchAttemptModel.wallet_id) == wallet_id,
            col(McpDispatchAttemptModel.permit_id) == permit_id,
            col(McpDispatchAttemptModel.intent_id) == intent_id,
        )
        .limit(1)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def classify_intent_binding(
    session: AsyncSession,
    *,
    prior: McpDispatchAttemptModel,
    request_hash: str,
    permit: PermitModel,
) -> tuple[PermitValidation, McpDispatchAttemptModel | None] | None:
    """Apply intent_id conflict / in-progress / replay rules.

    Returns a denial tuple, raises ``IntentIdCrossKeyReplay`` or
    ``IdempotencyInProgressError``, or returns ``None`` when the prior row
    is invariant-equivalent to adopting the current prepare (should not
    normally happen for a different idempotency record).
    """
    if prior.request_hash != request_hash:
        return (
            PermitValidation(
                False,
                INTENT_ID_REUSED_REASON_CODE,
                permit,
                {
                    "prior_attempt_id": prior.attempt_id,
                    "prior_state": prior.state,
                    "prior_request_hash": prior.request_hash,
                    "request_hash": request_hash,
                },
            ),
            None,
        )

    prior_record = await session.get(
        IdempotencyRecordModel, prior.idempotency_record_id
    )
    if (
        prior_record is not None
        and prior_record.response_json
        and prior.state in DISPATCH_TERMINAL_STATES
    ):
        try:
            decoded = json.loads(prior_record.response_json)
        except (TypeError, ValueError, json.JSONDecodeError):
            raise IdempotencyInProgressError("idempotency_in_progress") from None
        if not isinstance(decoded, dict):
            raise IdempotencyInProgressError("idempotency_in_progress")
        raise IntentIdCrossKeyReplay(
            prior_attempt_id=prior.attempt_id,
            prior_state=prior.state,
            request_hash=request_hash,
            response_json=decoded,
            status_code=prior_record.status_code,
            response_reference=prior_record.response_reference,
        )

    # Same intent still running, or terminal without a storable response yet.
    raise IdempotencyInProgressError("idempotency_in_progress")


# In-memory duplicate guard metrics for observability. Both counters are
# process-local: they reset on restart and, under several workers, describe
# only the answering process. The durable count published next to them comes
# from the denial receipts every enforce-mode refusal writes.
_duplicate_guard_metrics = {
    "log_mode_blocks": 0,  # Times log mode would have blocked
    "enforce_mode_blocks": 0,  # Times enforce mode actually blocked
}

DUPLICATE_DENIAL_REASON_CODE = "duplicate_request_new_key"

DUPLICATE_GUARD_METRIC_SCOPES: dict[str, dict[str, Any]] = {
    "log_mode_blocks": {
        "scope": "process_local",
        "durable": False,
        "reset_on": "process_restart",
        "description": (
            "Log-mode detections counted by this API process only; an allowed "
            "call leaves no durable denial record."
        ),
    },
    "enforce_mode_blocks": {
        "scope": "process_local",
        "durable": False,
        "reset_on": "process_restart",
        "description": "Refusals in both enforcement modes counted by this API process only.",
    },
    "enforce_mode_denials_durable": {
        "scope": "durable",
        "durable": True,
        "source": "receipts",
        "description": (
            "Denied receipts with reason_code duplicate_request_new_key across "
            "the service lifetime. Null when no database is configured or the "
            "count failed or timed out; enforce_mode_denials_durable_unavailable "
            "then names why."
        ),
    },
}


# Bound the durable count the way the dependency health checks bound theirs,
# so a slow or hung database cannot hang the admin observability endpoint.
DUPLICATE_DENIAL_COUNT_TIMEOUT_SECONDS = 2.0


async def _query_duplicate_denial_receipts() -> int:
    """Count denied receipts whose reason is the duplicate guard.

    Every duplicate refusal is finalized as a receipt with outcome ``denied``.
    Filtering on that indexed column first keeps the lifetime count off a
    sequential scan: ``reason_code`` alone has no index.
    """
    from app.db.models import ReceiptModel

    factory = get_session_factory()
    async with factory() as session:
        result = await session.execute(
            select(func.count())
            .select_from(ReceiptModel)
            .where(
                cast(ColumnElement[bool], ReceiptModel.outcome == "denied"),
                cast(
                    ColumnElement[bool],
                    ReceiptModel.reason_code == DUPLICATE_DENIAL_REASON_CODE,
                ),
            )
        )
        return int(result.scalar_one() or 0)


async def count_duplicate_denial_receipts() -> tuple[int | None, str | None]:
    """Count enforce-mode duplicate refusals from their durable denial receipts.

    Returns ``(count, None)`` normally, or ``(None, reason)`` when no database
    is configured or the count failed or timed out, so the process-local
    counters are still served. The reason is a stable token or an exception
    type name only; it never carries a message that could echo configuration.
    """
    if not is_database_configured():
        return None, "database_not_configured"
    try:
        count = await asyncio.wait_for(
            _query_duplicate_denial_receipts(),
            timeout=DUPLICATE_DENIAL_COUNT_TIMEOUT_SECONDS,
        )
    except (TimeoutError, RuntimeError, SQLAlchemyError) as exc:
        logger.warning("duplicate_denial_count_unavailable: %s", type(exc).__name__)
        return None, type(exc).__name__
    return count, None


def governed_tool_is_read_only(public_tool_id: str) -> bool:
    """Whether the operator registry declares this tool free of side effects.

    This is the same ``read_only`` flag the unkeyed retry key consults. It is
    an operator declaration, never the upstream ``readOnlyHint`` (a remote
    server could set that hint to dodge duplicate enforcement). A tool with
    no registry record, or with the flag missing or not True, is treated as
    non-read-only so an unknown or unannotated tool fails safe into enforce
    when the guard mode is ``auto``.
    """
    record = get_service_registry().get_local(public_tool_id)
    if not record:
        return False
    return record.get("read_only") is True


async def get_duplicate_guard_metrics() -> dict[str, Any]:
    """Return the effective duplicate guard mode and its metrics.

    The process-local counters answer "since this worker started". The durable
    count answers "ever", from the receipts the guard writes when it refuses a
    call. Each metric's scope is published alongside so a monitor never has to
    infer durability from the values.
    """
    settings = get_settings()
    mode = settings.MCP_UPSTREAM_DUPLICATE_GUARD
    mode_value = mode.value if isinstance(mode, DuplicateGuardMode) else str(mode)
    durable_count, unavailable = await count_duplicate_denial_receipts()
    payload: dict[str, Any] = {
        "mode": mode_value,
        "log_mode_blocks": _duplicate_guard_metrics["log_mode_blocks"],
        "enforce_mode_blocks": _duplicate_guard_metrics["enforce_mode_blocks"],
        "enforce_mode_denials_durable": durable_count,
        "window_seconds": settings.MCP_UPSTREAM_DUPLICATE_WINDOW_SECONDS,
        "metric_scopes": DUPLICATE_GUARD_METRIC_SCOPES,
    }
    if unavailable is not None:
        payload["enforce_mode_denials_durable_unavailable"] = unavailable
    return payload


DISPATCH_PREPARED = "prepared"
DISPATCH_LEGACY_DISPATCHED = "dispatched"
DISPATCH_CLAIMED = "dispatch_claimed"
DISPATCH_TERMINAL_STATES = frozenset(
    {
        "succeeded",
        "returned_error",
        "delivery_uncertain",
        "response_rejected",
    }
)
DISPATCH_SENT_STATES = frozenset({DISPATCH_LEGACY_DISPATCHED, DISPATCH_CLAIMED})
DISPATCH_ACTIVE_STATES = frozenset({DISPATCH_PREPARED, *DISPATCH_SENT_STATES})
# Terminal work cannot dispatch again and only needs a short repair grace.
DISPATCH_TERMINAL_IDLE_SECONDS = 300
_MIN_DISPATCH_IDLE_SECONDS = 300
_DISPATCH_CLEANUP_MARGIN_SECONDS = 30
# These maxima are a rolling-deployment safety contract. Reconciliation uses
# their derived lifetime even when one worker has smaller local settings, so a
# newly deployed worker cannot reap a still-live claim created by an older one.
MAX_UPSTREAM_CONNECT_TIMEOUT_SECONDS = 600
MAX_UPSTREAM_CALL_TIMEOUT_SECONDS = 3600
_DISPATCH_RECONCILIATION_IDLE_SECONDS = max(
    _MIN_DISPATCH_IDLE_SECONDS,
    MAX_UPSTREAM_CONNECT_TIMEOUT_SECONDS
    + (3 * MAX_UPSTREAM_CALL_TIMEOUT_SECONDS)
    + _DISPATCH_CLEANUP_MARGIN_SECONDS,
)


def snapshot_tool_contract(public_tool_id: str) -> tuple[bool | None, str | None]:
    """Return the operator-declared contract for ``public_tool_id`` at prepare.

    Unknown tools and undeclared fields yield ``(None, None)``. Never invents
    ``True`` for ``honors_idempotency_key``.
    """
    # Late import: service_registry imports action_permits which can import
    # dispatch helpers during package init.
    from app.services.service_registry import get_service_registry

    contract = get_service_registry().get_tool_contract(public_tool_id)
    if contract is None:
        return None, None
    return contract.honors_idempotency_key, contract.status_endpoint


async def find_blocking_duplicate(
    session: AsyncSession,
    permit: PermitModel,
    public_tool_id: str,
    request_hash: str,
    *,
    pending_only: bool = False,
) -> McpDispatchAttemptModel | None:
    """Read the same candidate set for advisory preflight and atomic admission.

    A prepared attempt can still run. An error returned before dispatch cannot
    block an older effectful attempt in the same window. When ``pending_only``
    is set, a ``delivery_uncertain`` attempt that already has a final signed
    resolution is not pending: protect_pending must allow a fresh intentional
    call after confirmed_success (or confirmed_not_delivered).
    """

    window = permit.repeat_window_seconds
    if window is None:
        window = get_settings().MCP_UPSTREAM_DUPLICATE_WINDOW_SECONDS
    attempt = McpDispatchAttemptModel
    # Filter before selecting the latest row. A later success cannot hide
    # an older unresolved send after a policy change or rolling upgrade.
    states = (
        DISPATCH_ACTIVE_STATES | {"delivery_uncertain", "response_rejected"}
        if pending_only
        else DISPATCH_ACTIVE_STATES | DISPATCH_TERMINAL_STATES
    )
    stmt = (
        select(attempt)
        .where(
            col(attempt.permit_id) == permit.permit_id,
            col(attempt.public_tool_id) == public_tool_id,
            col(attempt.request_hash) == request_hash,
            col(attempt.created_at) >= utc_now() - timedelta(seconds=window),
            col(attempt.state).in_(states),
            or_(
                col(attempt.state) != "returned_error",
                col(attempt.dispatched_at).is_not(None),
            ),
        )
        .order_by(col(attempt.created_at).desc())
        .limit(1)
    )
    if pending_only:
        # Keep unresolved delivery_uncertain protected; drop rows whose
        # receipt already carries a final resolution.
        stmt = (
            stmt.outerjoin(
                ReceiptModel,
                cast(
                    ColumnElement[bool],
                    ReceiptModel.dispatch_attempt_id == attempt.attempt_id,
                ),
            )
            .outerjoin(
                ReceiptResolutionModel,
                cast(
                    ColumnElement[bool],
                    ReceiptResolutionModel.receipt_id == ReceiptModel.receipt_id,
                ),
            )
            .where(
                or_(
                    col(attempt.state) != "delivery_uncertain",
                    cast(Any, ReceiptResolutionModel.resolution_id).is_(None),
                )
            )
        )
    return (await session.execute(stmt)).scalar_one_or_none()


class DispatchAttemptError(RuntimeError):
    """Base error for invalid or conflicting dispatch persistence."""


class DispatchAttemptConflictError(DispatchAttemptError):
    """One durable dispatch identity was reused with different invariants."""


class DispatchPrepareRolledBackError(DispatchAttemptError):
    """Remote preparation failed and recovery proved that nothing committed."""


class DispatchPrepareCommitUncertainError(DispatchAttemptConflictError):
    """Remote preparation may have committed and must not be compensated here."""


class DispatchClaimUnavailableError(DispatchAttemptConflictError):
    """The one-shot authority to send this invocation is already owned."""


class DispatchIntentRejectedError(DispatchAttemptError):
    """The intent check rolled back this claim. Fence the attempt before refunding."""


class DispatchResultRejectedError(DispatchAttemptError):
    """A confirmed upstream result cannot be represented in durable storage."""


class DispatchResultTooLargeError(DispatchResultRejectedError):
    """The serialized upstream result exceeds its configured storage bound."""


def dispatch_reconciliation_idle_seconds(
    *,
    connect_timeout_seconds: float,
    call_timeout_seconds: float,
) -> int:
    """Return the fixed maximum lifetime for any supported live call."""
    if (
        not math.isfinite(connect_timeout_seconds)
        or not math.isfinite(call_timeout_seconds)
        or connect_timeout_seconds <= 0
        or call_timeout_seconds <= 0
    ):
        raise ValueError("dispatch_timeout_invalid")
    if (
        connect_timeout_seconds > MAX_UPSTREAM_CONNECT_TIMEOUT_SECONDS
        or call_timeout_seconds > MAX_UPSTREAM_CALL_TIMEOUT_SECONDS
    ):
        raise ValueError("dispatch_timeout_exceeds_supported_maximum")
    return _DISPATCH_RECONCILIATION_IDLE_SECONDS


@dataclass(frozen=True)
class DispatchAttemptContext:
    """Attempt plus the request identity needed for idempotent completion."""

    attempt: McpDispatchAttemptModel
    endpoint: str
    idempotency_key: str


@dataclass(frozen=True)
class DispatchAttemptMetrics:
    """Payload-free operator metrics for the remote dispatch state machine."""

    state_counts: dict[str, int]
    unresolved_delivery_count: int
    stale_active: int
    unfinalized_terminal: int
    terminal_idempotency_incomplete: int
    releasable_budget: int
    # Only completed replays with a receipt are missing from the other counts.
    budget_only: int
    active_idle_seconds: int
    terminal_idle_seconds: int
    incomplete_settlement_count: int = 0

    @property
    def reconciliation_backlog(self) -> int:
        return (
            self.stale_active
            + self.unfinalized_terminal
            + self.terminal_idempotency_incomplete
            + self.budget_only
            + self.incomplete_settlement_count
        )


async def _claim_debit_is_valid(
    session: AsyncSession,
    attempt: McpDispatchAttemptModel,
) -> bool:
    """Verify the debit linked to an attempt before granting send authority."""
    if attempt.ledger_entry_id is None or attempt.credits_charged <= 0:
        return False
    ledger = await session.get(LedgerEntryModel, attempt.ledger_entry_id)
    return bool(
        ledger is not None
        and ledger.wallet_id == attempt.wallet_id
        and ledger.action == "debit"
        and ledger.operation_key == attempt.idempotency_record_id
        and ledger.amount == -attempt.credits_charged
    )


def _unsupported_upstream_constraints(
    permit: PermitModel, tool_name: str | None = None
) -> list[str]:
    """Return constraints the atomic upstream reservation cannot yet enforce.

    The aggregate value cap requires folding in-flight reservations, which the
    atomic reservation does not yet support. Per-tool call caps are now enforced
    atomically for each tool, so they're only unsupported when checking a permit
    without a specific tool context (e.g., during reconciliation of old rows).
    """
    unsupported = []
    if permit.aggregate_value_cap is not None:
        unsupported.append("aggregate_value_cap")
    # Legacy: if tool_name is None (reconciliation of old prepared rows), treat
    # any max_calls_per_tool as unsupported to preserve existing behavior.
    if tool_name is None and permit.max_calls_per_tool_json is not None:
        unsupported.append("max_calls_per_tool")
    return unsupported


def _reserved_single_use_tool(
    permit: PermitModel,
    attempt: McpDispatchAttemptModel,
) -> str | None:
    """Identify a proven atomic call slot after losing a prepare commit ACK."""
    tool = attempt.public_tool_id
    if not attempt.call_slot_reserved:
        return None
    count = _loads_dict(permit.tool_call_counts_json or "{}").get(tool)
    if type(count) is not int or count != 1:
        return None
    if permit.action_contract_version == 1:
        return tool
    if (
        permit.business_operation_id is not None
        and permit.business_operation_id == attempt.business_operation_id
        and permit.outcome_contract == attempt.outcome_contract
        and _loads_dict(permit.max_calls_per_tool_json or "{}") == {tool: 1}
    ):
        return tool
    return None


def _assert_sha256(value: str) -> str:
    if len(value) != 64:
        raise DispatchAttemptError("dispatch_request_hash_invalid")
    try:
        int(value, 16)
    except ValueError as exc:
        raise DispatchAttemptError("dispatch_request_hash_invalid") from exc
    return value.lower()


def _assert_origin(value: str) -> str:
    parsed = urlsplit(value)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path
        or parsed.query
        or parsed.fragment
    ):
        raise DispatchAttemptError("dispatch_upstream_origin_invalid")
    return value


def _loads_dict(json_str: str | None) -> dict[str, Any]:
    """Parse JSON dict, returning empty dict on None or invalid JSON."""
    if not json_str:
        return {}
    try:
        result = json.loads(json_str)
        return result if isinstance(result, dict) else {}
    except (json.JSONDecodeError, TypeError):
        return {}


def _bounded_result(
    payload: dict[str, Any] | None,
    *,
    max_result_bytes: int,
) -> tuple[str | None, int | None, str | None]:
    if max_result_bytes <= 0:
        raise DispatchAttemptError("dispatch_result_limit_invalid")
    if payload is None:
        return None, None, None
    try:
        serialized = canonical_json(
            payload,
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise DispatchResultRejectedError("dispatch_result_invalid") from exc
    size = len(serialized.encode("utf-8"))
    if size > max_result_bytes:
        raise DispatchResultTooLargeError("dispatch_result_too_large")
    return serialized, size, sha256_hex(serialized)


def _validated_terminal_result(
    *,
    state: str,
    result_payload: dict[str, Any] | None,
    error_code: str | None,
    max_result_bytes: int,
) -> tuple[str | None, int | None, str | None]:
    if state not in DISPATCH_TERMINAL_STATES:
        raise DispatchAttemptError("dispatch_terminal_state_invalid")
    if state == "succeeded" and result_payload is None:
        raise DispatchAttemptError("dispatch_success_result_required")
    if error_code is not None and (
        not error_code or len(error_code) > 64 or error_code != error_code.strip()
    ):
        raise DispatchAttemptError("dispatch_error_code_invalid")
    return _bounded_result(
        result_payload,
        max_result_bytes=max_result_bytes,
    )


def _matching_operation_debit(*, linked_by_entry_id: bool) -> ColumnElement[bool]:
    """SQL for the debit ``_find_operation_debit`` treats as still outstanding.

    A linked attempt is loaded by ``ledger_entry_id``. An unlinked attempt is
    loaded by wallet and operation key. Either way the row counts only when
    it is a negative debit for this attempt. A non-debit or non-negative row
    fails closed in the caller instead of being skipped, so it stays selectable.
    """
    predicates: list[ColumnElement[bool]] = [
        cast(
            ColumnElement[bool],
            LedgerEntryModel.wallet_id == McpDispatchAttemptModel.wallet_id,
        ),
        cast(ColumnElement[bool], LedgerEntryModel.action == "debit"),
        cast(
            ColumnElement[bool],
            LedgerEntryModel.operation_key
            == McpDispatchAttemptModel.idempotency_record_id,
        ),
        cast(ColumnElement[bool], LedgerEntryModel.amount < 0),
    ]
    if linked_by_entry_id:
        predicates.append(
            cast(
                ColumnElement[bool],
                LedgerEntryModel.entry_id == McpDispatchAttemptModel.ledger_entry_id,
            )
        )
    return cast(
        ColumnElement[bool],
        exists(select(cast(Any, LedgerEntryModel.entry_id)).where(*predicates)),
    )


def _dispatch_owns_checkpoint() -> ColumnElement[bool]:
    """Exclude unsigned pending refunds before applying either sweep's limit.

    Each alternative stands alone so that a NULL response keeps the attempt
    listed. A signed refund can still need the budget-only sweep (#434).
    """
    return or_(
        cast(Any, IdempotencyRecordModel.response_json).is_(None),
        cast(Any, IdempotencyRecordModel.response_reference).is_not(None),
        cast(Any, IdempotencyRecordModel.ledger_entry_id).is_(None),
        not_(
            cast(Any, IdempotencyRecordModel.response_json).contains(
                f'"{UNSIGNED_RECEIPT_KEY}"', autoescape=True
            )
        ),
    )


def _releasable_budget_reservation() -> ColumnElement[bool]:
    """Reservations the budget sweep can give back without cutting a live debit.

    Matches the caller's skip: release when ``debit_refunded_at`` is set, or
    when no valid operation debit exists. An unrefunded debit stays out of the
    limited batch so it cannot starve a newer releasable reservation.
    """
    holds_unrefunded_debit = or_(
        and_(
            cast(Any, McpDispatchAttemptModel.ledger_entry_id).is_not(None),
            _matching_operation_debit(linked_by_entry_id=True),
        ),
        and_(
            cast(Any, McpDispatchAttemptModel.ledger_entry_id).is_(None),
            _matching_operation_debit(linked_by_entry_id=False),
        ),
    )
    return cast(
        ColumnElement[bool],
        or_(
            cast(Any, McpDispatchAttemptModel.debit_refunded_at).is_not(None),
            not_(holds_unrefunded_debit),
        ),
    )


def _pending_budget_release(cutoff: datetime) -> ColumnElement[bool]:
    """Use the same eligibility rules for the worker and backlog counters."""
    return and_(
        col(McpDispatchAttemptModel.state) == "returned_error",
        col(McpDispatchAttemptModel.budget_released_at).is_(None),
        col(McpDispatchAttemptModel.updated_at) < cutoff,
        _dispatch_owns_checkpoint(),
        _releasable_budget_reservation(),
    )


class McpDispatchAttemptService:
    """Persist one monotonic upstream dispatch state per idempotency record."""

    @staticmethod
    async def _get_by_idempotency_record(
        session: AsyncSession,
        idempotency_record_id: str,
    ) -> McpDispatchAttemptModel | None:
        return (
            await session.execute(
                select(McpDispatchAttemptModel).where(
                    cast(
                        ColumnElement[bool],
                        McpDispatchAttemptModel.idempotency_record_id
                        == idempotency_record_id,
                    )
                )
            )
        ).scalar_one_or_none()

    @staticmethod
    async def _assert_approval_binding(
        session: AsyncSession,
        *,
        record: IdempotencyRecordModel,
        permit: PermitModel,
        approval_id: str | None,
        wallet_id: str,
        public_tool_id: str,
    ) -> None:
        """Bind an approval-required dispatch to its consumed decision.

        The human decision is consumed before permit budget moves. Persisting
        that exact identity on ``prepared`` makes the authorization evidence
        recoverable even if the request worker crashes before it signs a
        receipt.
        """
        if not permit.requires_human_approval:
            if approval_id is not None:
                raise DispatchAttemptConflictError("dispatch_approval_linkage_invalid")
            return
        if approval_id is None:
            raise DispatchAttemptConflictError("dispatch_approval_required")
        approval = await session.get(HumanApprovalModel, approval_id)
        if (
            approval is None
            or approval.wallet_id != wallet_id
            or approval.permit_id != permit.permit_id
            or approval.tool != public_tool_id
            or approval.idempotency_key != record.idempotency_key
            or approval.status != "consumed"
        ):
            raise DispatchAttemptConflictError("dispatch_approval_linkage_invalid")

    @staticmethod
    def _assert_prepared_match(
        attempt: McpDispatchAttemptModel,
        *,
        idempotency_record_id: str,
        wallet_id: str,
        permit_id: str,
        approval_id: str | None,
        key_id: str | None,
        public_tool_id: str,
        upstream_tool_name: str,
        upstream_origin: str,
        request_hash: str,
        credits_authorized: Decimal,
        intent_id: str | None = None,
    ) -> None:
        expected = {
            "idempotency_record_id": idempotency_record_id,
            "wallet_id": wallet_id,
            "permit_id": permit_id,
            "approval_id": approval_id,
            "key_id": key_id,
            "public_tool_id": public_tool_id,
            "upstream_tool_name": upstream_tool_name,
            "upstream_origin": upstream_origin,
            "request_hash": request_hash,
            "credits_authorized": credits_authorized,
            "intent_id": intent_id,
        }
        if any(getattr(attempt, name) != value for name, value in expected.items()):
            raise DispatchAttemptConflictError("dispatch_idempotency_conflict")

    async def prepare(
        self,
        *,
        idempotency_record_id: str,
        wallet_id: str,
        permit_id: str,
        approval_id: str | None = None,
        key_id: str | None,
        public_tool_id: str,
        upstream_tool_name: str,
        upstream_origin: str,
        request_hash: str,
        credits_authorized: Decimal,
    ) -> McpDispatchAttemptModel:
        # This low-level legacy path cannot authorize an intent-bound tool.
        if public_tool_id in get_settings().MCP_INTENT_POLICIES:
            raise DispatchAttemptError("intent_required")
        request_hash = _assert_sha256(request_hash)
        upstream_origin = _assert_origin(upstream_origin)
        if (
            not idempotency_record_id
            or not wallet_id
            or not permit_id
            or not public_tool_id
            or not upstream_tool_name
            or credits_authorized < 0
        ):
            raise DispatchAttemptError("dispatch_prepare_invalid")

        factory = get_session_factory()
        async with factory() as session:
            async with session.begin():
                record = (
                    await session.execute(
                        select(IdempotencyRecordModel)
                        .where(
                            cast(
                                ColumnElement[bool],
                                IdempotencyRecordModel.record_id
                                == idempotency_record_id,
                            ),
                            cast(
                                ColumnElement[bool],
                                IdempotencyRecordModel.wallet_id == wallet_id,
                            ),
                        )
                        .with_for_update()
                    )
                ).scalar_one_or_none()
                if record is None or record.request_hash != request_hash:
                    raise DispatchAttemptConflictError(
                        "dispatch_idempotency_record_invalid"
                    )
                permit = await session.get(PermitModel, permit_id)
                if permit is None:
                    raise DispatchAttemptConflictError("dispatch_permit_not_found")
                await self._assert_approval_binding(
                    session,
                    record=record,
                    permit=permit,
                    approval_id=approval_id,
                    wallet_id=wallet_id,
                    public_tool_id=public_tool_id,
                )

                existing = await self._get_by_idempotency_record(
                    session,
                    idempotency_record_id,
                )
                if existing is not None:
                    self._assert_prepared_match(
                        existing,
                        idempotency_record_id=idempotency_record_id,
                        wallet_id=wallet_id,
                        permit_id=permit_id,
                        approval_id=approval_id,
                        key_id=key_id,
                        public_tool_id=public_tool_id,
                        upstream_tool_name=upstream_tool_name,
                        upstream_origin=upstream_origin,
                        request_hash=request_hash,
                        credits_authorized=credits_authorized,
                    )
                    return existing

                honors_key, status_endpoint = snapshot_tool_contract(public_tool_id)
                attempt = McpDispatchAttemptModel(
                    attempt_id=f"dsp-{uuid.uuid4().hex[:16]}",
                    idempotency_record_id=idempotency_record_id,
                    wallet_id=wallet_id,
                    permit_id=permit_id,
                    approval_id=approval_id,
                    key_id=key_id,
                    public_tool_id=public_tool_id,
                    upstream_tool_name=upstream_tool_name,
                    upstream_origin=upstream_origin,
                    request_hash=request_hash,
                    credits_authorized=credits_authorized,
                    state=DISPATCH_PREPARED,
                    honors_idempotency_key=honors_key,
                    status_endpoint=status_endpoint,
                )
                session.add(attempt)
                try:
                    await session.flush()
                except IntegrityError:
                    # The locked idempotency row normally serializes this path;
                    # retain a uniqueness-race recovery for non-service writers.
                    await session.rollback()
                    async with factory() as recovery_session:
                        existing = await self._get_by_idempotency_record(
                            recovery_session,
                            idempotency_record_id,
                        )
                    if existing is None:
                        raise
                    self._assert_prepared_match(
                        existing,
                        idempotency_record_id=idempotency_record_id,
                        wallet_id=wallet_id,
                        permit_id=permit_id,
                        approval_id=approval_id,
                        key_id=key_id,
                        public_tool_id=public_tool_id,
                        upstream_tool_name=upstream_tool_name,
                        upstream_origin=upstream_origin,
                        request_hash=request_hash,
                        credits_authorized=credits_authorized,
                    )
                    return existing
                return attempt

    async def _validate_action_owner(
        self,
        *,
        session: AsyncSession,
        record: IdempotencyRecordModel,
        permit: PermitModel,
        wallet_id: str,
        key_id: str | None,
        public_tool_id: str,
        upstream_tool_name: str,
        upstream_origin: str,
        arguments: dict[str, Any] | None,
    ) -> PermitValidation | None:
        """Apply identical authority/digest/owner checks on prepare and recovery."""
        from app.services.action_permits import (
            action_execution_identity,
            validate_action_request,
        )
        from app.services.idempotency import ACTION_MCP_IDEMPOTENCY_ENDPOINT
        from app.services.service_registry import get_service_registry

        if record.endpoint == ACTION_MCP_IDEMPOTENCY_ENDPOINT or any(
            getattr(permit, field) is not None
            for field in (
                "action_contract_version",
                "action_payload_hash",
                "action_schema_id",
                "action_schema_version",
                "action_public_tool_id",
                "action_upstream_binding_hash",
            )
        ):
            registry = get_service_registry()
            service = await registry.get(public_tool_id)
            binding = registry.get_action_binding(service) if service else None
            if binding is None or service is None:
                return PermitValidation(False, "action_tool_binding_required", permit)
            if (
                service["upstream_tool_name"] != upstream_tool_name
                or service["upstream_origin"] != upstream_origin
            ):
                return PermitValidation(False, "action_binding_mismatch", permit)
            action_validation = await validate_action_request(
                permit,
                binding,
                wallet_id,
                key_id,
                arguments or {},
                "replay",
                session=session,
            )
            if not action_validation.allowed:
                return action_validation
            identity = action_execution_identity(permit, binding)
            if (
                record.endpoint != identity.endpoint
                or record.idempotency_key != identity.idempotency_key
                or record.request_hash != sha256_hex(identity.request_payload)
            ):
                raise DispatchAttemptConflictError("dispatch_action_owner_invalid")
        return None

    async def authorize_reserve_and_prepare(
        self,
        *,
        idempotency_record_id: str,
        wallet_id: str,
        permit_id: str,
        approval_id: str | None = None,
        key_id: str | None,
        public_tool_id: str,
        upstream_tool_name: str,
        upstream_origin: str,
        request_hash: str,
        credits_authorized: Decimal,
        arguments: dict[str, Any] | None = None,
        permit_service: PermitService | None = None,
        verified_intent: VerifiedIntent | None = None,
        intent_id: str | None = None,
    ) -> tuple[PermitValidation, McpDispatchAttemptModel | None]:
        """Atomically reserve permit budget and establish ``prepared``.

        The idempotency record, permit row, reservation, and attempt identity
        are locked in one transaction. Therefore every durable reservation has
        a row the reconciler can compensate, and a failed transaction leaves
        neither. A post-commit acknowledgement loss is recovered by adopting
        only an invariant-equivalent prepared row.
        """
        request_hash = _assert_sha256(request_hash)
        upstream_origin = _assert_origin(upstream_origin)
        if (
            not idempotency_record_id
            or not wallet_id
            or not permit_id
            or not public_tool_id
            or not upstream_tool_name
            or credits_authorized < 0
        ):
            raise DispatchAttemptError("dispatch_prepare_invalid")

        permits = permit_service or get_permit_service()
        factory = get_session_factory()
        try:
            async with factory() as session:
                async with session.begin():
                    record = (
                        await session.execute(
                            select(IdempotencyRecordModel)
                            .where(
                                cast(
                                    ColumnElement[bool],
                                    IdempotencyRecordModel.record_id
                                    == idempotency_record_id,
                                ),
                                cast(
                                    ColumnElement[bool],
                                    IdempotencyRecordModel.wallet_id == wallet_id,
                                ),
                            )
                            .with_for_update()
                        )
                    ).scalar_one_or_none()
                    if record is None or record.request_hash != request_hash:
                        raise DispatchAttemptConflictError(
                            "dispatch_idempotency_record_invalid"
                        )
                    permit = await session.get(
                        PermitModel,
                        permit_id,
                        with_for_update=True,
                    )
                    if permit is None:
                        return PermitValidation(False, "permit_not_found", None), None
                    action_denial = await self._validate_action_owner(
                        session=session,
                        record=record,
                        permit=permit,
                        wallet_id=wallet_id,
                        key_id=key_id,
                        public_tool_id=public_tool_id,
                        upstream_tool_name=upstream_tool_name,
                        upstream_origin=upstream_origin,
                        arguments=arguments,
                    )
                    if action_denial is not None:
                        return action_denial, None
                    await self._assert_approval_binding(
                        session,
                        record=record,
                        permit=permit,
                        approval_id=approval_id,
                        wallet_id=wallet_id,
                        public_tool_id=public_tool_id,
                    )
                    unsupported_constraints = _unsupported_upstream_constraints(
                        permit, tool_name=public_tool_id
                    )

                    existing = await self._get_by_idempotency_record(
                        session,
                        idempotency_record_id,
                    )
                    if existing is not None:
                        self._assert_prepared_match(
                            existing,
                            idempotency_record_id=idempotency_record_id,
                            wallet_id=wallet_id,
                            permit_id=permit_id,
                            approval_id=approval_id,
                            key_id=key_id,
                            public_tool_id=public_tool_id,
                            upstream_tool_name=upstream_tool_name,
                            upstream_origin=upstream_origin,
                            request_hash=request_hash,
                            credits_authorized=credits_authorized,
                            intent_id=intent_id,
                        )
                        if not await binding_matches(
                            session, existing, verified_intent
                        ):
                            raise DispatchPrepareCommitUncertainError(
                                "dispatch_prepare_intent_invalid"
                            )
                        if unsupported_constraints:
                            # A row created by an older worker may already hold a
                            # reservation. Do not turn that uncertain rollout
                            # state into a new denial receipt or a remote send;
                            # the reconciler owns its terminal classification.
                            raise DispatchPrepareCommitUncertainError(
                                "dispatch_prepare_constraint_unsupported"
                            )
                        if existing.state != DISPATCH_PREPARED:
                            raise DispatchPrepareCommitUncertainError(
                                "dispatch_prepare_already_advanced"
                            )
                        replay_access = await permits.validate_replay_access(
                            permit_id=permit_id,
                            wallet_id=wallet_id,
                            tool_name=public_tool_id,
                            key_id=key_id,
                            session=session,
                        )
                        return replay_access, existing

                    # Opt-in caller intent_id: resolve before new-execution
                    # budget or call-cap checks so a settled same-hash replay
                    # still returns the prior receipt after the first call
                    # exhausted the permit.
                    if intent_id is not None:
                        prior_intent = await find_intent_binding(
                            session,
                            wallet_id=wallet_id,
                            permit_id=permit_id,
                            intent_id=intent_id,
                        )
                        if prior_intent is not None:
                            if (
                                prior_intent.idempotency_record_id
                                == idempotency_record_id
                            ):
                                # Same key already owns this binding; fall
                                # through to the prepared-row adopt path above
                                # on the next prepare of this record.
                                pass
                            else:
                                classified = await classify_intent_binding(
                                    session,
                                    prior=prior_intent,
                                    request_hash=request_hash,
                                    permit=permit,
                                )
                                if classified is not None:
                                    return classified

                    validation = await permits._validate_model_for_action(
                        session=session,
                        model=permit,
                        wallet_id=wallet_id,
                        tool_name=public_tool_id,
                        estimated_credits=credits_authorized,
                        key_id=key_id,
                        arguments=arguments,
                    )
                    if not validation.allowed:
                        return validation, None

                    # Cross-key duplicate detection: check for prior attempts with the
                    # same (permit_id, public_tool_id, request_hash) under the permit
                    # lock. Same-key replay already returned above. The effective
                    # mode selects unresolved attempts or all relevant attempts.
                    honors_key, status_endpoint = snapshot_tool_contract(public_tool_id)
                    settings = get_settings()
                    duplicate_mode = effective_duplicate_guard_mode(
                        settings.MCP_UPSTREAM_DUPLICATE_GUARD,
                        honors_key,
                        read_only=governed_tool_is_read_only(public_tool_id),
                        overrides_raw=settings.MCP_UPSTREAM_DUPLICATE_GUARD_OVERRIDES,
                        tool_name=public_tool_id,
                    )
                    if (
                        duplicate_mode != DuplicateGuardMode.OFF
                        and not permit.allow_identical_repeats
                    ):
                        blocking_prior = await find_blocking_duplicate(
                            session,
                            permit,
                            public_tool_id,
                            request_hash,
                            pending_only=duplicate_mode
                            == DuplicateGuardMode.PROTECT_PENDING,
                        )
                        if blocking_prior is not None:
                            msg = (
                                f"Duplicate request detected: new idempotency key with "
                                f"identical request hash (permit={permit_id}, "
                                f"tool={public_tool_id}, request_hash={request_hash[:16]}..., "
                                f"prior_attempt={blocking_prior.attempt_id}, "
                                f"prior_state={blocking_prior.state}, "
                                f"effective_mode={duplicate_mode.value})"
                            )
                            if duplicate_mode == DuplicateGuardMode.LOG:
                                logger.warning(f"{msg} - allowing in observe mode")
                                _duplicate_guard_metrics["log_mode_blocks"] += 1
                            else:  # Both enforcement modes use the same zero-debit denial.
                                logger.info(msg)
                                _duplicate_guard_metrics["enforce_mode_blocks"] += 1
                                return (
                                    PermitValidation(
                                        False,
                                        "duplicate_request_new_key",
                                        permit,
                                        {
                                            "prior_attempt_id": blocking_prior.attempt_id,
                                            "prior_state": blocking_prior.state,
                                            "request_hash": request_hash,
                                        },
                                    ),
                                    None,
                                )

                    if unsupported_constraints:
                        # aggregate_value_cap requires folding in-flight reservations,
                        # which the atomic reservation does not yet support. Refuse
                        # constrained permits before creating any attempt or moving budget.
                        return (
                            PermitValidation(
                                False,
                                "permit_constraint_unsupported_for_upstream",
                                permit,
                                {
                                    "execution_backend": "upstream_mcp",
                                    "unsupported_constraints": unsupported_constraints,
                                },
                            ),
                            None,
                        )

                    # Compute the updated call counter for max_calls_per_tool enforcement.
                    # This mirrors the logic in PermitService.authorize_and_reserve for
                    # local tools. The counter is atomically incremented via optimistic
                    # concurrency control (CAS on the JSON column).
                    max_calls_config = _loads_dict(
                        permit.max_calls_per_tool_json or "{}"
                    )
                    call_limit = max_calls_config.get(public_tool_id)
                    original_counts_json = permit.tool_call_counts_json
                    updated_counts_json = None
                    call_slot_reserved = False
                    if call_limit is not None and type(call_limit) is int:
                        current_counts = _loads_dict(original_counts_json or "{}")
                        current_tool_count = current_counts.get(public_tool_id, 0)
                        if not isinstance(current_tool_count, int):
                            current_tool_count = 0
                        new_tool_count = current_tool_count + 1
                        if new_tool_count > call_limit:
                            # This attempt would exceed the limit. Deny without
                            # mutating anything.
                            return (
                                PermitValidation(
                                    False,
                                    "permit_max_calls_exceeded",
                                    permit,
                                    {
                                        "tool": public_tool_id,
                                        "limit": call_limit,
                                        "calls_made": current_tool_count,
                                    },
                                ),
                                None,
                            )
                        updated_counts = dict(current_counts)
                        updated_counts[public_tool_id] = new_tool_count
                        updated_counts_json = json.dumps(updated_counts)
                        call_slot_reserved = True

                    attempt = McpDispatchAttemptModel(
                        attempt_id=f"dsp-{uuid.uuid4().hex[:16]}",
                        idempotency_record_id=idempotency_record_id,
                        wallet_id=wallet_id,
                        permit_id=permit_id,
                        approval_id=approval_id,
                        key_id=key_id,
                        public_tool_id=public_tool_id,
                        upstream_tool_name=upstream_tool_name,
                        upstream_origin=upstream_origin,
                        request_hash=request_hash,
                        credits_authorized=credits_authorized,
                        state=DISPATCH_PREPARED,
                        call_slot_reserved=call_slot_reserved,
                        intent_id=intent_id,
                        honors_idempotency_key=honors_key,
                        status_endpoint=status_endpoint,
                    )
                    try:
                        check_binding(
                            verified_intent,
                            attempt,
                            arguments,
                            permit.business_operation_id,
                        )
                    except IntentError as exc:
                        return PermitValidation(False, exc.reason, permit), None
                    if permit.business_operation_id is not None:
                        from app.services.operation_binding import (
                            OperationBindingError,
                            bind_attempt,
                        )

                        try:
                            bind_attempt(attempt, permit, arguments)
                        except OperationBindingError as exc:
                            return PermitValidation(False, exc.reason, permit), None

                    # Reserve with the same guarded UPDATE that
                    # PermitService.authorize_and_reserve() uses. The cap
                    # predicate is evaluated by the database as part of the
                    # statement that performs the increment, so two concurrent
                    # reservations cannot both pass even on SQLite, where the
                    # FOR UPDATE above is a silent no-op. A read-modify-write
                    # here would lose an increment on that engine and overspend
                    # the permit -- the bug fixed for the local path in 25897fd,
                    # which this upstream path did not inherit. The
                    # read-validated numbers are advisory; this write is the
                    # authority.
                    #
                    # Expiry is in the predicate for the same reason the cap is.
                    # An expired permit keeps status="active" in storage, so
                    # without this term a permit could pass the read-time expiry
                    # check, cross expires_at, and still be reserved against.
                    # One `now` is used for both the predicate and the denial
                    # classification below, so the two cannot disagree.
                    now = utc_now()

                    # Build the UPDATE values and WHERE predicates.
                    update_values: dict[str, Any] = {
                        "spent_credits": PermitModel.spent_credits + credits_authorized,
                        "updated_at": now,
                    }
                    where_conditions: list[ColumnElement[bool]] = [
                        cast(ColumnElement[bool], PermitModel.permit_id == permit_id),
                        cast(ColumnElement[bool], PermitModel.status == "active"),
                        cast(ColumnElement[bool], PermitModel.expires_at > now),
                        cast(
                            ColumnElement[bool],
                            PermitModel.spent_credits + credits_authorized
                            <= PermitModel.max_credits,
                        ),
                    ]

                    # If max_calls_per_tool is set for this tool, add the optimistic
                    # lock on tool_call_counts_json to the WHERE predicate and the
                    # updated counter to the values.
                    if updated_counts_json is not None:
                        update_values["tool_call_counts_json"] = updated_counts_json
                        if original_counts_json is None:
                            where_conditions.append(
                                cast(
                                    ColumnElement[bool],
                                    cast(Any, PermitModel.tool_call_counts_json).is_(
                                        None
                                    ),
                                )
                            )
                        else:
                            where_conditions.append(
                                cast(
                                    ColumnElement[bool],
                                    PermitModel.tool_call_counts_json
                                    == original_counts_json,
                                )
                            )

                    reserved = await session.execute(
                        sa_update(PermitModel)
                        .where(*where_conditions)
                        .values(**update_values)
                        .execution_options(synchronize_session=False)
                    )
                    if (cast(Any, reserved).rowcount or 0) != 1:
                        # A concurrent reservation consumed the remaining budget,
                        # flipped the status, or (when max_calls_per_tool is set)
                        # incremented the call counter, breaking the optimistic
                        # lock. Re-read for an accurate reason and deny.
                        await session.refresh(permit)
                        if permit.status != "active":
                            return (
                                PermitValidation(
                                    False,
                                    f"permit_{permit.status}",
                                    permit,
                                    {"status": permit.status},
                                ),
                                None,
                            )
                        # Reachable now that expiry is in the predicate above.
                        # Classified before budget so a permit that expired
                        # mid-flight is not misreported as out of money.
                        if to_naive_utc(permit.expires_at) <= now:
                            return (
                                PermitValidation(
                                    False,
                                    "permit_expired",
                                    permit,
                                    {
                                        "expired_at": to_naive_utc(
                                            permit.expires_at
                                        ).isoformat(),
                                        "checked_at": now.isoformat(),
                                    },
                                ),
                                None,
                            )
                        # Re-check max_calls_per_tool; a concurrent call may have
                        # incremented the counter between our pre-check and the
                        # failed optimistic UPDATE.
                        if call_limit is not None and type(call_limit) is int:
                            refreshed_counts = _loads_dict(
                                permit.tool_call_counts_json or "{}"
                            )
                            refreshed_count = refreshed_counts.get(public_tool_id, 0)
                            if not isinstance(refreshed_count, int):
                                refreshed_count = 0
                            if refreshed_count >= call_limit:
                                return (
                                    PermitValidation(
                                        False,
                                        "permit_max_calls_exceeded",
                                        permit,
                                        {
                                            "tool": public_tool_id,
                                            "limit": call_limit,
                                            "calls_made": refreshed_count,
                                        },
                                    ),
                                    None,
                                )
                        budget_denial = (
                            PermitValidation(
                                False,
                                "permit_budget_exceeded",
                                permit,
                                {
                                    "required_credits": format(credits_authorized, "f"),
                                    "remaining_credits": format(
                                        permit.max_credits - permit.spent_credits,
                                        "f",
                                    ),
                                    "spent_credits": format(permit.spent_credits, "f"),
                                    "max_credits": format(permit.max_credits, "f"),
                                },
                            ),
                            None,
                        )
                        # Budget is classified on the refreshed row before the
                        # contention fallback. When a cap is configured the
                        # predicate carries both the counter and the budget, so
                        # a permit that ran out of credits under a concurrent
                        # spend must be told so, not handed a retryable counter
                        # race it would retry into forever.
                        if (
                            permit.spent_credits + credits_authorized
                            > permit.max_credits
                        ):
                            return budget_denial
                        # A cap is configured, the row is active, in date, under
                        # its counter and within budget: the only predicate left
                        # that could have failed is the counter CAS, so the
                        # counter moved between the read and the UPDATE. That is
                        # contention, not a verdict on the call, and it must not
                        # be recorded against the idempotency key: a denial
                        # completed here would replay forever for a call that is
                        # in budget and under its cap. Raise the contended type
                        # instead; the transaction rolls back with nothing
                        # durable, and the governed router releases the key and
                        # answers the retryable envelope so the caller retries
                        # the same key.
                        if updated_counts_json is not None:
                            raise PermitWriteContendedError()
                        return budget_denial
                    # Reflect the committed reservation on the returned model.
                    await session.refresh(permit)
                    session.add(attempt)
                    await session.flush()
                    if verified_intent is not None:
                        await reserve_intent(
                            session, attempt.attempt_id, verified_intent
                        )
                return validation, attempt
        except IntentIdCrossKeyReplay:
            raise
        except IdempotencyInProgressError:
            raise
        except IntentError as exc:
            # A competing grant won or this grant expired. The entire transaction
            # rolled back, including budget and slot. Reload the persisted permit.
            async with factory() as denial_session:
                current_permit = await denial_session.get(PermitModel, permit_id)
                return PermitValidation(False, exc.reason, current_permit), None
        except DispatchAttemptError:
            raise
        except PermitWriteContendedError:
            # Raised inside the transaction by the lost counter CAS above, so
            # the rollback is certain and nothing durable exists to recover or
            # adopt: not a commit-uncertain case. The router classifies it as
            # retryable and releases the in-progress idempotency record.
            raise
        except IntegrityError as exc:
            # Lost a race on the partial unique intent_id index. The insert
            # (and reservation) rolled back; classify against the winner.
            # Unrelated constraint failures must surface as persistence errors.
            if intent_id is None or not _is_intent_id_unique_conflict(exc):
                raise
            async with factory() as race_session:
                prior_intent = await find_intent_binding(
                    race_session,
                    wallet_id=wallet_id,
                    permit_id=permit_id,
                    intent_id=intent_id,
                )
                permit = await race_session.get(PermitModel, permit_id)
                if prior_intent is None or permit is None:
                    raise IdempotencyInProgressError(
                        "idempotency_in_progress"
                    ) from None
                if prior_intent.idempotency_record_id == idempotency_record_id:
                    raise IdempotencyInProgressError(
                        "idempotency_in_progress"
                    ) from None
                classified = await classify_intent_binding(
                    race_session,
                    prior=prior_intent,
                    request_hash=request_hash,
                    permit=permit,
                )
                if classified is not None:
                    return classified
                raise IdempotencyInProgressError("idempotency_in_progress") from None
        except Exception as exc:
            # A database driver can report a failed COMMIT after the server
            # durably applied it. Adopt only the exact prepared identity; a
            # normal rollback leaves no row. If the recovery read itself fails,
            # the outcome is unknown and callers must not compensate it.
            try:
                async with factory() as recovery_session:
                    existing = await self._get_by_idempotency_record(
                        recovery_session,
                        idempotency_record_id,
                    )
                    if existing is not None:
                        record = await recovery_session.get(
                            IdempotencyRecordModel,
                            idempotency_record_id,
                            with_for_update=True,
                        )
                        permit = await recovery_session.get(
                            PermitModel, permit_id, with_for_update=True
                        )
                        if (
                            record is None
                            or record.wallet_id != wallet_id
                            or record.request_hash != request_hash
                            or permit is None
                        ):
                            raise DispatchPrepareCommitUncertainError(
                                "dispatch_prepare_commit_uncertain"
                            )
                        if not await binding_matches(
                            recovery_session, existing, verified_intent
                        ):
                            raise DispatchPrepareCommitUncertainError(
                                "dispatch_prepare_intent_invalid"
                            )
                        action_denial = await self._validate_action_owner(
                            session=recovery_session,
                            record=record,
                            permit=permit,
                            wallet_id=wallet_id,
                            key_id=key_id,
                            public_tool_id=public_tool_id,
                            upstream_tool_name=upstream_tool_name,
                            upstream_origin=upstream_origin,
                            arguments=arguments,
                        )
                        if action_denial is not None:
                            raise DispatchPrepareCommitUncertainError(
                                "dispatch_prepare_action_authority_invalid"
                            )
                        await self._assert_approval_binding(
                            recovery_session,
                            record=record,
                            permit=permit,
                            approval_id=approval_id,
                            wallet_id=wallet_id,
                            public_tool_id=public_tool_id,
                        )
                        if _unsupported_upstream_constraints(
                            permit,
                            tool_name=_reserved_single_use_tool(permit, existing),
                        ):
                            # A row created by an older worker may already hold a
                            # reservation the atomic path cannot re-validate.
                            # Keep it commit-uncertain so the reconciler owns
                            # its terminal classification instead of adopting it
                            # here as a clean success or a new denial.
                            raise DispatchPrepareCommitUncertainError(
                                "dispatch_prepare_constraint_unsupported"
                            )
            except DispatchPrepareCommitUncertainError:
                raise
            except Exception as recovery_exc:
                raise DispatchPrepareCommitUncertainError(
                    "dispatch_prepare_commit_uncertain"
                ) from recovery_exc
            if existing is None:
                raise DispatchPrepareRolledBackError(
                    "dispatch_prepare_rolled_back"
                ) from exc
            try:
                self._assert_prepared_match(
                    existing,
                    idempotency_record_id=idempotency_record_id,
                    wallet_id=wallet_id,
                    permit_id=permit_id,
                    approval_id=approval_id,
                    key_id=key_id,
                    public_tool_id=public_tool_id,
                    upstream_tool_name=upstream_tool_name,
                    upstream_origin=upstream_origin,
                    request_hash=request_hash,
                    credits_authorized=credits_authorized,
                    intent_id=intent_id,
                )
            except DispatchAttemptError as invariant_exc:
                raise DispatchPrepareCommitUncertainError(
                    "dispatch_prepare_commit_uncertain"
                ) from invariant_exc
            if existing.state != DISPATCH_PREPARED:
                raise DispatchPrepareCommitUncertainError(
                    "dispatch_prepare_commit_uncertain"
                )
            try:
                replay_access = await permits.validate_replay_access(
                    permit_id=permit_id,
                    wallet_id=wallet_id,
                    tool_name=public_tool_id,
                    key_id=key_id,
                )
            except Exception as replay_exc:
                raise DispatchPrepareCommitUncertainError(
                    "dispatch_prepare_commit_uncertain"
                ) from replay_exc
            if not replay_access.allowed:
                raise DispatchPrepareCommitUncertainError(
                    "dispatch_prepare_commit_uncertain"
                )
            return replay_access, existing

    async def attach_charge(
        self,
        *,
        attempt_id: str,
        ledger_entry_id: str,
        credits_charged: Decimal,
    ) -> McpDispatchAttemptModel:
        """Link the committed debit to its attempt, restarting on contention.

        Runs after the debit commits, so this is where write conflicts land
        once the debit itself stops losing them. Restarting is safe: the write
        short-circuits when the attempt already carries this ledger entry. On
        exhaustion the driver error is re-raised unchanged rather than
        converted, because the money has moved and only the link is missing.
        """

        async def _once() -> McpDispatchAttemptModel:
            return await self._attach_charge_once(
                attempt_id=attempt_id,
                ledger_entry_id=ledger_entry_id,
                credits_charged=credits_charged,
            )

        return cast(
            McpDispatchAttemptModel,
            await run_with_write_conflict_retry(_once, on_exhausted=lambda exc: exc),
        )

    async def _attach_charge_once(
        self,
        *,
        attempt_id: str,
        ledger_entry_id: str,
        credits_charged: Decimal,
    ) -> McpDispatchAttemptModel:
        if credits_charged < 0:
            raise DispatchAttemptError("dispatch_charge_invalid")
        factory = get_session_factory()
        async with factory() as session:
            async with session.begin():
                attempt = await session.get(
                    McpDispatchAttemptModel,
                    attempt_id,
                    with_for_update=True,
                )
                if attempt is None:
                    raise DispatchAttemptError("dispatch_attempt_not_found")
                if attempt.ledger_entry_id is not None:
                    if (
                        attempt.ledger_entry_id != ledger_entry_id
                        or attempt.credits_charged != credits_charged
                    ):
                        raise DispatchAttemptConflictError("dispatch_charge_conflict")
                    return attempt
                if attempt.state != DISPATCH_PREPARED:
                    raise DispatchAttemptConflictError(
                        "dispatch_charge_transition_invalid"
                    )

                ledger = await session.get(LedgerEntryModel, ledger_entry_id)
                if (
                    ledger is None
                    or ledger.wallet_id != attempt.wallet_id
                    or ledger.action != "debit"
                    or ledger.operation_key != attempt.idempotency_record_id
                    or ledger.amount != -credits_charged
                ):
                    raise DispatchAttemptConflictError(
                        "dispatch_ledger_linkage_invalid"
                    )
                attempt.ledger_entry_id = ledger_entry_id
                attempt.credits_charged = credits_charged
                attempt.updated_at = utc_now()
                session.add(attempt)
                return attempt

    async def abandon_effect_free_prepared_attempt(
        self,
        *,
        attempt_id: str,
        expected_updated_at: datetime,
    ) -> None:
        """Atomically remove an unclaimed, uncharged attempt and its reservation.

        This is the narrow escape hatch for a pre-dispatch condition whose
        public contract predates durable dispatch attempts (currently a lost
        quote-consumption race). Deleting the attempt is safe only while no
        charge or send authority exists. The permit decrement and deletion
        share one transaction, so reconciliation can never observe a prepared
        row whose reservation was already released.

        The slot release uses the same CAS pattern as release_dispatch_budget_once,
        so concurrent slot modifications are detected and retried.
        """

        if not attempt_id:
            raise DispatchAttemptError("dispatch_attempt_invalid")
        factory = get_session_factory()

        async def _once() -> None:
            async with factory() as session:
                async with session.begin():
                    # Acquire a SQLite writer transaction before inspecting the
                    # row. PostgreSQL additionally protects it with FOR UPDATE.
                    await session.execute(
                        sa_update(McpDispatchAttemptModel)
                        .where(
                            cast(
                                ColumnElement[bool],
                                McpDispatchAttemptModel.attempt_id == attempt_id,
                            )
                        )
                        .values(state=McpDispatchAttemptModel.state)
                        .execution_options(synchronize_session=False)
                    )
                    attempt = await session.get(
                        McpDispatchAttemptModel,
                        attempt_id,
                        with_for_update=True,
                    )
                    if attempt is None:
                        raise DispatchAttemptConflictError("dispatch_attempt_not_found")
                    if (
                        attempt.state != DISPATCH_PREPARED
                        or attempt.updated_at != expected_updated_at
                        or attempt.dispatch_claim_hash is not None
                        or attempt.dispatched_at is not None
                        or attempt.ledger_entry_id is not None
                        or attempt.credits_charged != Decimal("0")
                        or attempt.completed_at is not None
                        or attempt.debit_refunded_at is not None
                        or attempt.budget_released_at is not None
                    ):
                        raise DispatchClaimUnavailableError("dispatch_attempt_advanced")

                    record = await session.get(
                        IdempotencyRecordModel,
                        attempt.idempotency_record_id,
                        with_for_update=True,
                    )
                    # Accepted action preparation is permanent even when a
                    # later effect-free failure releases its budget/call slot.
                    if record is not None and record.endpoint == "/mcp/action/v1":
                        raise DispatchClaimUnavailableError(
                            "dispatch_action_owner_retained"
                        )
                    if record is None or record.ledger_entry_id is not None:
                        raise DispatchClaimUnavailableError("dispatch_attempt_advanced")
                    operation_debit = (
                        await session.execute(
                            select(LedgerEntryModel).where(
                                cast(
                                    ColumnElement[bool],
                                    LedgerEntryModel.wallet_id == attempt.wallet_id,
                                ),
                                cast(
                                    ColumnElement[bool],
                                    LedgerEntryModel.operation_key
                                    == attempt.idempotency_record_id,
                                ),
                                cast(
                                    ColumnElement[bool],
                                    LedgerEntryModel.action == "debit",
                                ),
                            )
                        )
                    ).scalar_one_or_none()
                    if operation_debit is not None:
                        raise DispatchClaimUnavailableError("dispatch_attempt_advanced")
                    linked_receipt = (
                        await session.execute(
                            select(ReceiptModel).where(
                                cast(
                                    ColumnElement[bool],
                                    ReceiptModel.dispatch_attempt_id == attempt_id,
                                )
                            )
                        )
                    ).scalar_one_or_none()
                    if linked_receipt is not None:
                        raise DispatchClaimUnavailableError("dispatch_attempt_advanced")

                    # If this attempt reserved a call slot, release it atomically
                    # with the budget refund using the same CAS pattern as
                    # release_dispatch_budget_once. The attempt has never dispatched
                    # (dispatched_at is None is checked above), so the slot can be
                    # safely returned.
                    permit_update_values: dict[str, Any] = {
                        "spent_credits": PermitModel.spent_credits
                        - attempt.credits_authorized,
                        "updated_at": utc_now(),
                    }
                    where_conditions = [
                        cast(
                            ColumnElement[bool],
                            PermitModel.permit_id == attempt.permit_id,
                        ),
                        cast(
                            ColumnElement[bool],
                            PermitModel.spent_credits >= attempt.credits_authorized,
                        ),
                    ]

                    original_counts_json = None
                    if attempt.call_slot_reserved:
                        # Fetch the permit to get current tool_call_counts_json
                        permit = await session.get(
                            PermitModel, attempt.permit_id, with_for_update=True
                        )
                        if permit is not None:
                            original_counts_json = permit.tool_call_counts_json
                            current_counts = _loads_dict(original_counts_json or "{}")
                            tool_name = attempt.public_tool_id
                            if tool_name in current_counts:
                                current_count = current_counts[tool_name]
                                if isinstance(current_count, int) and current_count > 0:
                                    updated_counts = dict(current_counts)
                                    updated_counts[tool_name] = current_count - 1
                                    permit_update_values["tool_call_counts_json"] = (
                                        json.dumps(updated_counts)
                                    )

                        # Add CAS condition on tool_call_counts_json
                        if "tool_call_counts_json" in permit_update_values:
                            if original_counts_json is None:
                                where_conditions.append(
                                    cast(
                                        ColumnElement[bool],
                                        cast(
                                            Any, PermitModel.tool_call_counts_json
                                        ).is_(None),
                                    )
                                )
                            else:
                                where_conditions.append(
                                    cast(
                                        ColumnElement[bool],
                                        PermitModel.tool_call_counts_json
                                        == original_counts_json,
                                    )
                                )

                    released = await session.execute(
                        sa_update(PermitModel)
                        .where(*where_conditions)
                        .values(**permit_update_values)
                        .execution_options(synchronize_session=False)
                    )
                    if (cast(Any, released).rowcount or 0) != 1:
                        # If CAS failed on tool_call_counts_json, the slot might have
                        # changed concurrently. Raise a retryable error.
                        if (
                            attempt.call_slot_reserved
                            and "tool_call_counts_json" in permit_update_values
                        ):
                            raise PermitWriteContendedError()
                        raise DispatchAttemptConflictError(
                            "dispatch_budget_release_invalid"
                        )
                    if attempt.intent_ref is not None:
                        if attempt.approval_id is not None:
                            raise DispatchClaimUnavailableError(
                                "dispatch_intent_approval_retained"
                            )
                        await transition_intent(session, attempt, consume=False)
                    await session.delete(attempt)
                    await session.flush()

        # Wrap in retry logic to handle CAS failures on slot release
        try:
            await run_with_write_conflict_retry(
                _once,
                max_attempts=WRITE_CONFLICT_MAX_ATTEMPTS,
                on_exhausted=lambda exc: DispatchAttemptConflictError(
                    "dispatch_budget_release_contended"
                ),
                restart_on=lambda exc: isinstance(exc, PermitWriteContendedError),
            )
        except DispatchAttemptError:
            raise
        except Exception as exc:
            # A failed COMMIT acknowledgement is safe to adopt only when the
            # exact attempt is gone. If it remains or the recovery read fails,
            # leave the idempotency record in progress and let reconciliation
            # classify the durable row; never emit the legacy denial response.
            try:
                async with factory() as recovery_session:
                    recovered = await recovery_session.get(
                        McpDispatchAttemptModel,
                        attempt_id,
                    )
            except Exception as recovery_exc:
                raise DispatchClaimUnavailableError(
                    "dispatch_abandon_commit_uncertain"
                ) from recovery_exc
            if recovered is None:
                return
            raise DispatchClaimUnavailableError(
                "dispatch_abandon_commit_uncertain"
            ) from exc

    async def claim_dispatch(
        self,
        attempt_id: str,
        *,
        forwarded_idempotency_key: str | None = None,
    ) -> McpDispatchAttemptModel:
        """Acquire the durable, non-reacquirable right to send exactly once.

        Every activation generates a fresh process-local secret and persists
        only its hash. A later activation can never adopt an existing claim.
        If the database commits but its acknowledgement is lost, this still-
        live call may recover only the row carrying its own generated hash.

        ``forwarded_idempotency_key`` is the exact ``fwd1-`` or ``act1-``
        digest this claim intends to place in upstream ``_meta``. It is
        written in this same update, before the send, so status lookup can
        reuse it after a crash. Storing it here is claim provenance, not
        proof the worker reached ``session.call_tool``; crash recovery must
        not sign ``forwarded_idempotency_key_hash`` from this field alone.
        Omit it only for callers that are not about to forward a key; a raw
        caller key is rejected.
        """
        if forwarded_idempotency_key is not None:
            try:
                forwarded_idempotency_key = validate_persisted_forwarded_key(
                    forwarded_idempotency_key
                )
            except ValueError as exc:
                raise DispatchAttemptError("forwarded_idempotency_key_invalid") from exc
        claim_hash = hashlib.sha256(secrets.token_bytes(32)).hexdigest()
        factory = get_session_factory()
        claim_written = False
        try:
            async with factory() as session:
                async with session.begin():
                    observed = await session.get(
                        McpDispatchAttemptModel,
                        attempt_id,
                        with_for_update=True,
                    )
                    if observed is None:
                        raise DispatchAttemptError("dispatch_attempt_not_found")
                    if (
                        observed.state == DISPATCH_PREPARED
                        and observed.dispatch_claim_hash is None
                        and observed.dispatched_at is None
                        and not await _claim_debit_is_valid(session, observed)
                    ):
                        raise DispatchAttemptConflictError(
                            "dispatch_claim_evidence_invalid"
                        )
                    now = utc_now()
                    claimed = await session.execute(
                        sa_update(McpDispatchAttemptModel)
                        .where(
                            cast(
                                ColumnElement[bool],
                                McpDispatchAttemptModel.attempt_id == attempt_id,
                            ),
                            cast(
                                ColumnElement[bool],
                                McpDispatchAttemptModel.state == DISPATCH_PREPARED,
                            ),
                            cast(
                                ColumnElement[bool],
                                cast(
                                    Any,
                                    McpDispatchAttemptModel.dispatch_claim_hash,
                                ).is_(None),
                            ),
                            cast(
                                ColumnElement[bool],
                                cast(
                                    Any,
                                    McpDispatchAttemptModel.ledger_entry_id,
                                ).is_not(None),
                            ),
                            cast(
                                ColumnElement[bool],
                                cast(
                                    Any,
                                    McpDispatchAttemptModel.dispatched_at,
                                ).is_(None),
                            ),
                        )
                        .values(
                            state=DISPATCH_CLAIMED,
                            dispatch_claim_hash=claim_hash,
                            forwarded_idempotency_key=forwarded_idempotency_key,
                            dispatched_at=now,
                            updated_at=now,
                        )
                        .execution_options(synchronize_session=False)
                    )
                    if cast(Any, claimed).rowcount == 1:
                        try:
                            await transition_intent(session, observed, consume=True)
                        except IntentError as exc:
                            # Roll back the claim. No sender may proceed if the
                            # reservation is missing, expired or no longer trusted.
                            raise DispatchIntentRejectedError(exc.reason) from exc
                        claim_written = True
                    await session.refresh(observed)
                    attempt = observed
                    if claim_written:
                        return attempt
                    if attempt.state in DISPATCH_TERMINAL_STATES:
                        raise DispatchClaimUnavailableError(
                            "dispatch_transition_terminal"
                        )
                    if (
                        attempt.state in DISPATCH_SENT_STATES
                        or attempt.dispatch_claim_hash is not None
                        or attempt.dispatched_at is not None
                    ):
                        raise DispatchClaimUnavailableError(
                            "dispatch_claim_unavailable"
                        )
                    raise DispatchAttemptConflictError("dispatch_transition_invalid")
        except Exception:
            if not claim_written:
                raise
            # A driver can report a failed COMMIT after the database durably
            # applied it. Only this still-live activation knows the generated
            # hash, so only it may adopt that uncertain acknowledgement.
            async with factory() as recovery_session:
                recovered = await recovery_session.get(
                    McpDispatchAttemptModel,
                    attempt_id,
                )
                recovered_debit_valid = bool(
                    recovered is not None
                    and await _claim_debit_is_valid(recovery_session, recovered)
                )
            if (
                recovered is not None
                and recovered.state == DISPATCH_CLAIMED
                and recovered.dispatch_claim_hash == claim_hash
                and recovered_debit_valid
            ):
                return recovered
            raise

    async def mark_upstream_send_started(
        self,
        attempt_id: str,
    ) -> McpDispatchAttemptModel:
        """Record that this claim is about to enter ``session.call_tool``.

        Must run after a successful ``claim_dispatch`` and before the upstream
        send. Crash recovery treats a stored forwarded key without this marker
        as claim-only (omit receipt hash). Once set, manufactured
        ``delivery_uncertain`` recoveries may sign the hash because the worker
        crossed the send boundary with that key.

        Like ``claim_dispatch``, a driver can report a failed COMMIT after the
        database durably applied it. Re-read the row on that uncertain
        acknowledgement and proceed when the marker is present so the live
        path still reaches ``call_tool`` instead of aborting with a signed
        false-positive hash and a held charge.
        """
        factory = get_session_factory()
        marker_written = False
        try:
            async with factory() as session:
                async with session.begin():
                    attempt = await session.get(
                        McpDispatchAttemptModel,
                        attempt_id,
                        with_for_update=True,
                    )
                    if attempt is None:
                        raise DispatchAttemptError("dispatch_attempt_not_found")
                    if attempt.state != DISPATCH_CLAIMED:
                        raise DispatchAttemptConflictError(
                            "dispatch_send_started_state_invalid"
                        )
                    if attempt.dispatched_at is None:
                        raise DispatchAttemptConflictError(
                            "dispatch_send_started_unclaimed"
                        )
                    if attempt.upstream_send_started_at is None:
                        now = utc_now()
                        attempt.upstream_send_started_at = now
                        attempt.updated_at = now
                        session.add(attempt)
                        marker_written = True
                    return attempt
        except Exception:
            if not marker_written:
                raise
            async with factory() as recovery_session:
                recovered = await recovery_session.get(
                    McpDispatchAttemptModel,
                    attempt_id,
                )
            if (
                recovered is not None
                and recovered.state == DISPATCH_CLAIMED
                and recovered.upstream_send_started_at is not None
            ):
                return recovered
            raise

    async def complete_pre_dispatch_failure(
        self,
        *,
        attempt_id: str,
        expected_updated_at: datetime,
        ledger_entry_id: str | None = None,
        credits_charged: Decimal | None = None,
        result_payload: dict[str, Any] | None,
        error_code: str | None,
        max_result_bytes: int,
    ) -> McpDispatchAttemptModel:
        """Terminalize only while the one-shot send authority is unclaimed."""
        result_json, result_size_bytes, response_hash = _validated_terminal_result(
            state="returned_error",
            result_payload=result_payload,
            error_code=error_code,
            max_result_bytes=max_result_bytes,
        )
        if (ledger_entry_id is None) != (credits_charged is None):
            raise DispatchAttemptError("dispatch_charge_linkage_incomplete")
        if credits_charged is not None and credits_charged < 0:
            raise DispatchAttemptError("dispatch_charge_invalid")
        factory = get_session_factory()
        async with factory() as session:
            async with session.begin():
                # Acquire the same write fence used before a fresh debit. The
                # no-op UPDATE starts a SQLite writer transaction before reads.
                await session.execute(
                    sa_update(McpDispatchAttemptModel)
                    .where(
                        cast(
                            ColumnElement[bool],
                            McpDispatchAttemptModel.attempt_id == attempt_id,
                        )
                    )
                    .values(state=McpDispatchAttemptModel.state)
                    .execution_options(synchronize_session=False)
                )
                observed = await session.get(McpDispatchAttemptModel, attempt_id)
                if observed is None:
                    raise DispatchAttemptError("dispatch_attempt_not_found")

                operation_debit = (
                    await session.execute(
                        select(LedgerEntryModel).where(
                            cast(
                                ColumnElement[bool],
                                LedgerEntryModel.wallet_id == observed.wallet_id,
                            ),
                            cast(
                                ColumnElement[bool],
                                LedgerEntryModel.operation_key
                                == observed.idempotency_record_id,
                            ),
                            cast(
                                ColumnElement[bool],
                                LedgerEntryModel.action == "debit",
                            ),
                        )
                    )
                ).scalar_one_or_none()
                if operation_debit is not None:
                    if (
                        operation_debit.amount >= 0
                        or ledger_entry_id not in {None, operation_debit.entry_id}
                        or credits_charged not in {None, -operation_debit.amount}
                    ):
                        raise DispatchAttemptConflictError(
                            "dispatch_ledger_linkage_invalid"
                        )
                    ledger_entry_id = operation_debit.entry_id
                    credits_charged = -operation_debit.amount
                if ledger_entry_id is not None and credits_charged is not None:
                    if observed.ledger_entry_id not in {None, ledger_entry_id}:
                        raise DispatchAttemptConflictError("dispatch_charge_conflict")
                    ledger = await session.get(LedgerEntryModel, ledger_entry_id)
                    if (
                        ledger is None
                        or ledger.wallet_id != observed.wallet_id
                        or ledger.action != "debit"
                        or ledger.operation_key != observed.idempotency_record_id
                        or ledger.amount != -credits_charged
                    ):
                        raise DispatchAttemptConflictError(
                            "dispatch_ledger_linkage_invalid"
                        )

                now = utc_now()
                values: dict[str, Any] = {
                    "state": "returned_error",
                    "result_json": result_json,
                    "result_size_bytes": result_size_bytes,
                    "response_hash": response_hash,
                    "error_code": error_code,
                    "updated_at": now,
                    "completed_at": now,
                }
                if ledger_entry_id is not None and credits_charged is not None:
                    values["ledger_entry_id"] = ledger_entry_id
                    values["credits_charged"] = credits_charged
                completed = await session.execute(
                    sa_update(McpDispatchAttemptModel)
                    .where(
                        cast(
                            ColumnElement[bool],
                            McpDispatchAttemptModel.attempt_id == attempt_id,
                        ),
                        cast(
                            ColumnElement[bool],
                            McpDispatchAttemptModel.state == DISPATCH_PREPARED,
                        ),
                        cast(
                            ColumnElement[bool],
                            McpDispatchAttemptModel.updated_at == expected_updated_at,
                        ),
                        cast(
                            ColumnElement[bool],
                            cast(
                                Any,
                                McpDispatchAttemptModel.dispatch_claim_hash,
                            ).is_(None),
                        ),
                        cast(
                            ColumnElement[bool],
                            cast(
                                Any,
                                McpDispatchAttemptModel.dispatched_at,
                            ).is_(None),
                        ),
                    )
                    .values(**values)
                )
                transitioned = cast(Any, completed).rowcount == 1
                await session.refresh(observed)
                attempt = observed
                if transitioned:
                    if (
                        attempt.intent_ref is not None
                        and attempt.approval_id is None
                        and attempt.ledger_entry_id is None
                        and attempt.credits_charged == 0
                        and operation_debit is None
                    ):
                        owner = await session.get(
                            IdempotencyRecordModel,
                            attempt.idempotency_record_id,
                            with_for_update=True,
                        )
                        if (
                            owner is not None
                            and owner.ledger_entry_id is None
                            and owner.endpoint != "/mcp/action/v1"
                        ):
                            await transition_intent(session, attempt, consume=False)
                    return attempt
                if (
                    attempt.state in DISPATCH_SENT_STATES
                    or attempt.dispatch_claim_hash is not None
                    or attempt.dispatched_at is not None
                ):
                    raise DispatchClaimUnavailableError("dispatch_claim_unavailable")
                if attempt.state in DISPATCH_TERMINAL_STATES:
                    if (
                        attempt.state != "returned_error"
                        or attempt.result_json != result_json
                        or attempt.result_size_bytes != result_size_bytes
                        or attempt.response_hash != response_hash
                        or attempt.error_code != error_code
                    ):
                        raise DispatchAttemptConflictError("dispatch_terminal_conflict")
                    return attempt
                if (
                    attempt.state == DISPATCH_PREPARED
                    and attempt.dispatch_claim_hash is None
                    and attempt.updated_at != expected_updated_at
                ):
                    raise DispatchClaimUnavailableError("dispatch_attempt_advanced")
                raise DispatchAttemptConflictError(
                    "dispatch_terminal_transition_invalid"
                )

    async def mark_debit_refunded(
        self,
        *,
        attempt_id: str,
        ledger_entry_id: str,
    ) -> McpDispatchAttemptModel:
        """Checkpoint an idempotent refund after its ledger row is durable."""
        factory = get_session_factory()
        async with factory() as session:
            async with session.begin():
                attempt = await session.get(
                    McpDispatchAttemptModel,
                    attempt_id,
                    with_for_update=True,
                )
                if attempt is None:
                    raise DispatchAttemptError("dispatch_attempt_not_found")
                if attempt.ledger_entry_id != ledger_entry_id:
                    raise DispatchAttemptConflictError(
                        "dispatch_refund_ledger_conflict"
                    )
                # returned_error: live/reconciler compensation.
                # delivery_uncertain: only after a signed
                # confirmed_not_delivered resolution (settlement).
                if attempt.state == "returned_error":
                    pass
                elif attempt.state == "delivery_uncertain":
                    receipt = (
                        await session.execute(
                            select(ReceiptModel).where(
                                cast(
                                    ColumnElement[bool],
                                    ReceiptModel.dispatch_attempt_id
                                    == attempt.attempt_id,
                                )
                            )
                        )
                    ).scalar_one_or_none()
                    resolution = None
                    if receipt is not None:
                        resolution = (
                            await session.execute(
                                select(ReceiptResolutionModel).where(
                                    cast(
                                        ColumnElement[bool],
                                        ReceiptResolutionModel.receipt_id
                                        == receipt.receipt_id,
                                    )
                                )
                            )
                        ).scalar_one_or_none()
                    if (
                        resolution is None
                        or resolution.outcome != "confirmed_not_delivered"
                    ):
                        raise DispatchAttemptConflictError(
                            "dispatch_refund_state_invalid"
                        )
                else:
                    raise DispatchAttemptConflictError("dispatch_refund_state_invalid")
                refund = (
                    await session.execute(
                        select(LedgerEntryModel).where(
                            cast(
                                ColumnElement[bool],
                                LedgerEntryModel.wallet_id == attempt.wallet_id,
                            ),
                            cast(
                                ColumnElement[bool],
                                LedgerEntryModel.action == "refund",
                            ),
                            cast(
                                ColumnElement[bool],
                                LedgerEntryModel.correlation_id == ledger_entry_id,
                            ),
                        )
                    )
                ).scalar_one_or_none()
                if refund is None:
                    raise DispatchAttemptConflictError("dispatch_refund_not_durable")
                if attempt.debit_refunded_at is None:
                    now = utc_now()
                    attempt.debit_refunded_at = now
                    attempt.updated_at = now
                    session.add(attempt)
                return attempt

    async def complete(
        self,
        *,
        attempt_id: str,
        state: str,
        result_payload: dict[str, Any] | None,
        error_code: str | None,
        max_result_bytes: int,
        clear_wire_send_stamp: bool = True,
    ) -> McpDispatchAttemptModel:
        result_json, result_size_bytes, response_hash = _validated_terminal_result(
            state=state,
            result_payload=result_payload,
            error_code=error_code,
            max_result_bytes=max_result_bytes,
        )

        factory = get_session_factory()
        async with factory() as session:
            async with session.begin():
                # Acquire the SQLite writer transaction before the terminal
                # read-modify-write. FOR UPDATE alone is a silent no-op on
                # SQLite, so a live success finalizer and the stale-claim
                # reconciler could otherwise both observe dispatch_claimed and
                # persist conflicting terminal states. PostgreSQL additionally
                # protects the row with FOR UPDATE below.
                await session.execute(
                    sa_update(McpDispatchAttemptModel)
                    .where(
                        cast(
                            ColumnElement[bool],
                            McpDispatchAttemptModel.attempt_id == attempt_id,
                        )
                    )
                    .values(state=McpDispatchAttemptModel.state)
                    .execution_options(synchronize_session=False)
                )
                attempt = await session.get(
                    McpDispatchAttemptModel,
                    attempt_id,
                    with_for_update=True,
                )
                if attempt is None:
                    raise DispatchAttemptError("dispatch_attempt_not_found")
                if attempt.state in DISPATCH_TERMINAL_STATES:
                    if (
                        attempt.state != state
                        or attempt.result_json != result_json
                        or attempt.result_size_bytes != result_size_bytes
                        or attempt.response_hash != response_hash
                        or attempt.error_code != error_code
                    ):
                        raise DispatchAttemptConflictError("dispatch_terminal_conflict")
                    # Exact replay (reconciler parked first; worker finishes with
                    # the same uncertain payload) must still clear an open send
                    # fence when the caller asks, or confirmed_not_delivered stays
                    # blocked with no conflict path to run.
                    if (
                        clear_wire_send_stamp
                        and attempt.wire_send_started_at is not None
                    ):
                        attempt.wire_send_started_at = None
                        attempt.updated_at = utc_now()
                        session.add(attempt)
                    return attempt

                if attempt.state == DISPATCH_CLAIMED:
                    claim_hash = attempt.dispatch_claim_hash
                    if (
                        claim_hash is None
                        or len(claim_hash) != 64
                        or any(char not in "0123456789abcdef" for char in claim_hash)
                        or attempt.dispatched_at is None
                        or attempt.ledger_entry_id is None
                        or attempt.credits_charged <= 0
                    ):
                        raise DispatchAttemptConflictError(
                            "dispatch_claim_evidence_invalid"
                        )
                    if not await _claim_debit_is_valid(session, attempt):
                        raise DispatchAttemptConflictError(
                            "dispatch_claim_evidence_invalid"
                        )

                valid_transition = attempt.state == DISPATCH_CLAIMED or (
                    attempt.state == DISPATCH_LEGACY_DISPATCHED
                    and state == "delivery_uncertain"
                )
                if not valid_transition:
                    raise DispatchAttemptConflictError(
                        "dispatch_terminal_transition_invalid"
                    )
                now = utc_now()
                attempt.state = state
                attempt.result_json = result_json
                if (
                    attempt.intent_ref is not None
                    or attempt.business_operation_id is not None
                ):
                    attempt.execution_ref = execution_reference(result_payload)
                attempt.result_size_bytes = result_size_bytes
                attempt.response_hash = response_hash
                attempt.error_code = error_code
                # Worker finalizers clear the send fence. Reconciler parking to
                # delivery_uncertain keeps it so confirmed_not_delivered cannot
                # refund while a resumed call_tool may still run.
                if clear_wire_send_stamp:
                    attempt.wire_send_started_at = None
                attempt.updated_at = now
                attempt.completed_at = now
                session.add(attempt)
                return attempt

    async def clear_wire_send_stamp(self, attempt_id: str) -> bool:
        """Clear ``wire_send_started_at`` after the wire attempt has finished.

        Used when terminal ``complete`` raced (reconciler already parked) so
        settlement is not blocked by a stamp the worker can no longer clear
        through ``complete``.
        """
        if not attempt_id:
            raise DispatchAttemptError("dispatch_attempt_invalid")
        factory = get_session_factory()
        async with factory() as session:
            async with session.begin():
                result = await session.execute(
                    sa_update(McpDispatchAttemptModel)
                    .where(
                        cast(
                            ColumnElement[bool],
                            McpDispatchAttemptModel.attempt_id == attempt_id,
                        ),
                        cast(
                            ColumnElement[bool],
                            cast(
                                Any, McpDispatchAttemptModel.wire_send_started_at
                            ).isnot(None),
                        ),
                    )
                    .values(wire_send_started_at=None)
                    .execution_options(synchronize_session=False)
                )
                return cast(Any, result).rowcount == 1

    async def get_context(self, attempt_id: str) -> DispatchAttemptContext | None:
        factory = get_session_factory()
        async with factory() as session:
            row = (
                await session.execute(
                    select(McpDispatchAttemptModel, IdempotencyRecordModel)
                    .join(
                        IdempotencyRecordModel,
                        cast(
                            ColumnElement[bool],
                            IdempotencyRecordModel.record_id
                            == McpDispatchAttemptModel.idempotency_record_id,
                        ),
                    )
                    .where(
                        cast(
                            ColumnElement[bool],
                            McpDispatchAttemptModel.attempt_id == attempt_id,
                        )
                    )
                )
            ).one_or_none()
            if row is None:
                return None
            attempt, record = row
            permit = await session.get(PermitModel, attempt.permit_id)
            if permit is None:
                raise DispatchAttemptConflictError("dispatch_permit_not_found")
            # Re-check durable approval evidence before a crash reconciler can
            # use the attempt as authority for a newly signed audit or receipt.
            # The prepare-time check prevents bad service writes; this read-time
            # check fails closed on later corruption or out-of-band updates.
            await self._assert_approval_binding(
                session,
                record=record,
                permit=permit,
                approval_id=attempt.approval_id,
                wallet_id=attempt.wallet_id,
                public_tool_id=attempt.public_tool_id,
            )
            return DispatchAttemptContext(
                attempt=attempt,
                endpoint=record.endpoint,
                idempotency_key=record.idempotency_key,
            )

    async def list_stale_contexts(
        self,
        *,
        idle_seconds: int = 300,
        limit: int = 100,
    ) -> list[DispatchAttemptContext]:
        if idle_seconds < 0 or not 1 <= limit <= 500:
            raise DispatchAttemptError("dispatch_reconciliation_query_invalid")
        cutoff = utc_now() - timedelta(seconds=idle_seconds)
        factory = get_session_factory()
        async with factory() as session:
            rows = (
                await session.execute(
                    select(McpDispatchAttemptModel, IdempotencyRecordModel)
                    .join(
                        IdempotencyRecordModel,
                        cast(
                            ColumnElement[bool],
                            IdempotencyRecordModel.record_id
                            == McpDispatchAttemptModel.idempotency_record_id,
                        ),
                    )
                    .where(
                        cast(
                            ColumnElement[bool],
                            cast(Any, McpDispatchAttemptModel.state).in_(
                                DISPATCH_ACTIVE_STATES
                            ),
                        ),
                        cast(
                            ColumnElement[bool],
                            McpDispatchAttemptModel.updated_at < cutoff,
                        ),
                    )
                    .order_by(
                        cast(ColumnElement[Any], McpDispatchAttemptModel.updated_at)
                    )
                    .limit(limit)
                )
            ).all()
        return [
            DispatchAttemptContext(
                attempt=attempt,
                endpoint=record.endpoint,
                idempotency_key=record.idempotency_key,
            )
            for attempt, record in rows
        ]

    async def list_unfinalized_terminal_contexts(
        self,
        *,
        idle_seconds: int = 300,
        limit: int = 100,
    ) -> list[DispatchAttemptContext]:
        """Return terminal attempts whose signed receipt was never persisted."""
        if idle_seconds < 0 or not 1 <= limit <= 500:
            raise DispatchAttemptError("dispatch_reconciliation_query_invalid")
        cutoff = utc_now() - timedelta(seconds=idle_seconds)
        factory = get_session_factory()
        async with factory() as session:
            rows = (
                await session.execute(
                    select(McpDispatchAttemptModel, IdempotencyRecordModel)
                    .join(
                        IdempotencyRecordModel,
                        cast(
                            ColumnElement[bool],
                            IdempotencyRecordModel.record_id
                            == McpDispatchAttemptModel.idempotency_record_id,
                        ),
                    )
                    .outerjoin(
                        ReceiptModel,
                        cast(
                            ColumnElement[bool],
                            ReceiptModel.dispatch_attempt_id
                            == McpDispatchAttemptModel.attempt_id,
                        ),
                    )
                    .where(
                        cast(
                            ColumnElement[bool],
                            cast(Any, McpDispatchAttemptModel.state).in_(
                                DISPATCH_TERMINAL_STATES
                            ),
                        ),
                        cast(
                            ColumnElement[bool],
                            McpDispatchAttemptModel.updated_at < cutoff,
                        ),
                        cast(
                            ColumnElement[bool],
                            cast(Any, ReceiptModel.receipt_id).is_(None),
                        ),
                        _dispatch_owns_checkpoint(),
                    )
                    .order_by(
                        cast(ColumnElement[Any], McpDispatchAttemptModel.updated_at)
                    )
                    .limit(limit)
                )
            ).all()
        return [
            DispatchAttemptContext(
                attempt=attempt,
                endpoint=record.endpoint,
                idempotency_key=record.idempotency_key,
            )
            for attempt, record in rows
        ]

    async def list_idempotency_incomplete_terminal_contexts(
        self,
        *,
        idle_seconds: int = 300,
        limit: int = 100,
    ) -> list[DispatchAttemptContext]:
        """Return receipted terminal attempts missing replay completion."""
        if idle_seconds < 0 or not 1 <= limit <= 500:
            raise DispatchAttemptError("dispatch_reconciliation_query_invalid")
        cutoff = utc_now() - timedelta(seconds=idle_seconds)
        factory = get_session_factory()
        async with factory() as session:
            rows = (
                await session.execute(
                    select(McpDispatchAttemptModel, IdempotencyRecordModel)
                    .join(
                        IdempotencyRecordModel,
                        cast(
                            ColumnElement[bool],
                            IdempotencyRecordModel.record_id
                            == McpDispatchAttemptModel.idempotency_record_id,
                        ),
                    )
                    .join(
                        ReceiptModel,
                        cast(
                            ColumnElement[bool],
                            ReceiptModel.dispatch_attempt_id
                            == McpDispatchAttemptModel.attempt_id,
                        ),
                    )
                    .where(
                        cast(
                            ColumnElement[bool],
                            cast(Any, McpDispatchAttemptModel.state).in_(
                                DISPATCH_TERMINAL_STATES
                            ),
                        ),
                        cast(
                            ColumnElement[bool],
                            McpDispatchAttemptModel.updated_at < cutoff,
                        ),
                        cast(
                            ColumnElement[bool],
                            cast(Any, IdempotencyRecordModel.response_json).is_(None),
                        ),
                    )
                    .order_by(
                        cast(ColumnElement[Any], McpDispatchAttemptModel.updated_at)
                    )
                    .limit(limit)
                )
            ).all()
        return [
            DispatchAttemptContext(
                attempt=attempt,
                endpoint=record.endpoint,
                idempotency_key=record.idempotency_key,
            )
            for attempt, record in rows
        ]

    async def list_unresolved_uncertain_contexts(
        self,
        *,
        idle_seconds: int = 300,
        limit: int = 100,
        upstream_origins: frozenset[str] | None = None,
    ) -> list[DispatchAttemptContext]:
        """Return delivery_uncertain attempts with a receipt and no resolution.

        Used by the reconciler to re-probe registered status lookups and, when
        the upstream proves delivery, append a signed confirmed_success
        resolution without moving money. Attempts that already have a
        resolution are excluded.

        When ``upstream_origins`` is provided, only those origins are selected
        and the filter runs before ``limit`` so rows without a registered
        lookup cannot consume the batch. An empty frozenset returns no rows.

        Rows are lowest ``resolution_probe_count`` first, then oldest
        ``updated_at``. An inconclusive probe must call
        ``touch_uncertain_after_probe`` so the row moves to the back of the
        queue; otherwise a bounded ``limit`` of stuck older rows would starve
        newer receipts whose lookup could prove delivery. Probes bump only
        ``resolution_probe_count``, not ``updated_at`` or
        ``reconcile_probe_count``, so terminal recovery and outcomes pilot
        backoff stay independent of resolution-queue rotation.
        """
        if idle_seconds < 0 or not 1 <= limit <= 500:
            raise DispatchAttemptError("dispatch_reconciliation_query_invalid")
        if upstream_origins is not None and not upstream_origins:
            return []
        cutoff = utc_now() - timedelta(seconds=idle_seconds)
        factory = get_session_factory()
        async with factory() as session:
            filters: list[ColumnElement[bool]] = [
                cast(
                    ColumnElement[bool],
                    McpDispatchAttemptModel.state == "delivery_uncertain",
                ),
                cast(
                    ColumnElement[bool],
                    ReceiptModel.outcome == "delivery_uncertain",
                ),
                cast(
                    ColumnElement[bool],
                    McpDispatchAttemptModel.updated_at < cutoff,
                ),
                cast(
                    ColumnElement[bool],
                    cast(Any, ReceiptResolutionModel.resolution_id).is_(None),
                ),
            ]
            if upstream_origins is not None:
                filters.append(
                    cast(
                        ColumnElement[bool],
                        cast(Any, McpDispatchAttemptModel.upstream_origin).in_(
                            list(upstream_origins)
                        ),
                    )
                )
            rows = (
                await session.execute(
                    select(McpDispatchAttemptModel, IdempotencyRecordModel)
                    .join(
                        IdempotencyRecordModel,
                        cast(
                            ColumnElement[bool],
                            IdempotencyRecordModel.record_id
                            == McpDispatchAttemptModel.idempotency_record_id,
                        ),
                    )
                    .join(
                        ReceiptModel,
                        cast(
                            ColumnElement[bool],
                            ReceiptModel.dispatch_attempt_id
                            == McpDispatchAttemptModel.attempt_id,
                        ),
                    )
                    .outerjoin(
                        ReceiptResolutionModel,
                        cast(
                            ColumnElement[bool],
                            ReceiptResolutionModel.receipt_id
                            == ReceiptModel.receipt_id,
                        ),
                    )
                    .where(*filters)
                    .order_by(
                        cast(
                            ColumnElement[Any],
                            McpDispatchAttemptModel.resolution_probe_count,
                        ),
                        cast(ColumnElement[Any], McpDispatchAttemptModel.updated_at),
                    )
                    .limit(limit)
                )
            ).all()
        return [
            DispatchAttemptContext(
                attempt=attempt,
                endpoint=record.endpoint,
                idempotency_key=record.idempotency_key,
            )
            for attempt, record in rows
        ]

    async def touch_uncertain_after_probe(
        self,
        *,
        attempt_id: str,
        expected_resolution_probe_count: int,
    ) -> bool:
        """Bump ``resolution_probe_count`` after an inconclusive uncertain probe.

        Leaves ``updated_at`` and ``reconcile_probe_count`` unchanged so
        terminal-recovery idle clocks and outcomes pilot backoff stay on their
        own schedules. Returns True when this call moved the row. Uses a
        conditional UPDATE matching state and expected count so concurrent
        sweepers cannot both accept the same count or overwrite newer progress.
        """
        if not attempt_id:
            raise DispatchAttemptError("dispatch_attempt_invalid")
        if expected_resolution_probe_count < 0:
            raise DispatchAttemptError("dispatch_attempt_invalid")
        factory = get_session_factory()
        async with factory() as session:
            async with session.begin():
                result = await session.execute(
                    sa_update(McpDispatchAttemptModel)
                    .where(
                        cast(
                            ColumnElement[bool],
                            McpDispatchAttemptModel.attempt_id == attempt_id,
                        ),
                        cast(
                            ColumnElement[bool],
                            McpDispatchAttemptModel.state == "delivery_uncertain",
                        ),
                        cast(
                            ColumnElement[bool],
                            McpDispatchAttemptModel.resolution_probe_count
                            == expected_resolution_probe_count,
                        ),
                    )
                    .values(
                        resolution_probe_count=expected_resolution_probe_count + 1,
                    )
                    .execution_options(synchronize_session=False)
                )
                return cast(Any, result).rowcount == 1

    async def list_incomplete_not_delivered_settlements(
        self,
        *,
        idle_seconds: int = 300,
        limit: int = 100,
    ) -> list[tuple[McpDispatchAttemptModel, str]]:
        """Return confirmed_not_delivered attempts missing refund or release.

        A crash after ``append_resolution`` can leave a durable
        ``confirmed_not_delivered`` row while the debit or reservation is still
        held. Uncertain probes skip resolved receipts, and the unreleased-budget
        sweep only selects ``returned_error``, so this backlog is invisible
        without an explicit recovery query. Each row is ``(attempt, receipt_id)``.
        """
        if idle_seconds < 0 or not 1 <= limit <= 500:
            raise DispatchAttemptError("dispatch_reconciliation_query_invalid")
        cutoff = utc_now() - timedelta(seconds=idle_seconds)
        factory = get_session_factory()
        async with factory() as session:
            rows = (
                await session.execute(
                    select(
                        McpDispatchAttemptModel,
                        col(ReceiptModel.receipt_id),
                    )
                    .join(
                        ReceiptModel,
                        cast(
                            ColumnElement[bool],
                            ReceiptModel.dispatch_attempt_id
                            == McpDispatchAttemptModel.attempt_id,
                        ),
                    )
                    .join(
                        ReceiptResolutionModel,
                        cast(
                            ColumnElement[bool],
                            ReceiptResolutionModel.receipt_id
                            == ReceiptModel.receipt_id,
                        ),
                    )
                    .where(
                        cast(
                            ColumnElement[bool],
                            McpDispatchAttemptModel.state == "delivery_uncertain",
                        ),
                        cast(
                            ColumnElement[bool],
                            ReceiptModel.outcome == "delivery_uncertain",
                        ),
                        cast(
                            ColumnElement[bool],
                            ReceiptResolutionModel.outcome == "confirmed_not_delivered",
                        ),
                        cast(
                            ColumnElement[bool],
                            McpDispatchAttemptModel.updated_at < cutoff,
                        ),
                        or_(
                            cast(
                                ColumnElement[bool],
                                cast(
                                    Any, McpDispatchAttemptModel.debit_refunded_at
                                ).is_(None),
                            ),
                            cast(
                                ColumnElement[bool],
                                cast(
                                    Any, McpDispatchAttemptModel.budget_released_at
                                ).is_(None),
                            ),
                        ),
                    )
                    .order_by(
                        cast(ColumnElement[Any], McpDispatchAttemptModel.updated_at)
                    )
                    .limit(limit)
                )
            ).all()
        return [(attempt, str(receipt_id)) for attempt, receipt_id in rows]

    async def assert_dispatch_send_authorized(self, attempt_id: str) -> None:
        """Refuse send when the attempt left the claim window or was settled.

        Called immediately before ``session.call_tool`` so a worker that claimed
        dispatch, paused, and then resumed cannot deliver after reconciliation
        parked the attempt as ``delivery_uncertain`` or after an operator
        refund. Checks the durable resolution and refund checkpoint under a
        row lock, refuses when the attempt is no longer in a sent state, then
        stamps ``wire_send_started_at`` in the same transaction so settlement
        cannot refund in the gap before the wire call. Raises
        ``DispatchClaimUnavailableError`` when send authority is gone. Terminal
        ``complete`` clears the stamp.
        """
        if not attempt_id:
            raise DispatchAttemptError("dispatch_attempt_invalid")
        factory = get_session_factory()
        abort_reason: str | None = None
        async with factory() as session:
            async with session.begin():
                attempt = await session.get(
                    McpDispatchAttemptModel,
                    attempt_id,
                    with_for_update=True,
                )
                if attempt is None:
                    raise DispatchAttemptError("dispatch_attempt_not_found")
                now = utc_now()
                if attempt.debit_refunded_at is not None:
                    abort_reason = "dispatch_send_revoked_by_settlement"
                else:
                    receipt = (
                        await session.execute(
                            select(ReceiptModel).where(
                                cast(
                                    ColumnElement[bool],
                                    ReceiptModel.dispatch_attempt_id == attempt_id,
                                )
                            )
                        )
                    ).scalar_one_or_none()
                    if receipt is not None:
                        resolution = (
                            await session.execute(
                                select(ReceiptResolutionModel).where(
                                    cast(
                                        ColumnElement[bool],
                                        ReceiptResolutionModel.receipt_id
                                        == receipt.receipt_id,
                                    )
                                )
                            )
                        ).scalar_one_or_none()
                        if (
                            resolution is not None
                            and resolution.outcome == "confirmed_not_delivered"
                        ):
                            abort_reason = "dispatch_send_revoked_by_settlement"
                    # Finding 2: a worker paused after claim can resume after
                    # reconciliation parks the attempt as delivery_uncertain.
                    # Send is only open while still claimed (or legacy
                    # dispatched). A second fence call after park clears the
                    # stamp and aborts.
                    if (
                        abort_reason is None
                        and attempt.state not in DISPATCH_SENT_STATES
                    ):
                        abort_reason = "dispatch_attempt_advanced"
                if abort_reason is not None:
                    # Commit the stamp clear before raising so settlement is
                    # not blocked after this worker gives up without sending.
                    if attempt.wire_send_started_at is not None:
                        attempt.wire_send_started_at = None
                        attempt.updated_at = now
                        session.add(attempt)
                else:
                    # Stamp before releasing the lock so confirmed_not_delivered
                    # settlement sees an in-flight send and refuses the refund.
                    attempt.wire_send_started_at = now
                    attempt.updated_at = now
                    session.add(attempt)
        if abort_reason is not None:
            raise DispatchClaimUnavailableError(abort_reason)

    async def authorize_wire_send(self, attempt_id: str) -> None:
        """Dual send fence that clears a stranded stamp on generic failure.

        The first ``assert_dispatch_send_authorized`` stamps
        ``wire_send_started_at``. The second call, still before the wire send,
        aborts and clears when reconciliation parked or settlement refunded in
        between. A generic failure or cancellation after the first stamp also
        clears so ``confirmed_not_delivered`` is not refused for a send that
        never started; cancellation clears under a shielded await.
        ``DispatchClaimUnavailableError`` already clears under lock.
        """
        stamped = False
        try:
            await self.assert_dispatch_send_authorized(attempt_id)
            stamped = True
            await self.assert_dispatch_send_authorized(attempt_id)
        except DispatchClaimUnavailableError:
            raise
        except Exception:
            if stamped:
                await self.clear_wire_send_stamp(attempt_id)
            raise
        except BaseException:
            # Cancellation must still clear the stamp: an await under an
            # active cancel scope is cancelled again unless shielded.
            if stamped:
                with CancelScope(shield=True):
                    try:
                        await self.clear_wire_send_stamp(attempt_id)
                    except Exception:
                        pass
            raise

    async def touch_incomplete_settlement_after_failure(
        self,
        *,
        attempt_id: str,
        expected_updated_at: datetime,
    ) -> bool:
        """Bump ``updated_at`` so a sticky incomplete settlement rotates.

        Incomplete ``confirmed_not_delivered`` recovery orders by
        ``updated_at``. When ``resolve_and_settle`` fails before writing, the
        row would otherwise stay at the front of every batch. Returns True
        when the expected ``updated_at`` still matched.
        """
        if not attempt_id:
            raise DispatchAttemptError("dispatch_attempt_invalid")
        factory = get_session_factory()
        async with factory() as session:
            async with session.begin():
                result = await session.execute(
                    sa_update(McpDispatchAttemptModel)
                    .where(
                        cast(
                            ColumnElement[bool],
                            McpDispatchAttemptModel.attempt_id == attempt_id,
                        ),
                        cast(
                            ColumnElement[bool],
                            McpDispatchAttemptModel.updated_at == expected_updated_at,
                        ),
                    )
                    .values(updated_at=utc_now())
                    .execution_options(synchronize_session=False)
                )
                return cast(Any, result).rowcount == 1

    async def list_unreleased_budget_attempts(
        self,
        *,
        idle_seconds: int = 300,
        limit: int = 100,
        after: tuple[datetime, str] | None = None,
    ) -> list[McpDispatchAttemptModel]:
        """Return releasable terminal attempts whose reservation is still held.

        The live path absorbs a contended ``release_dispatch_budget_once``
        rather than propagating it, because propagating would skip the audit
        event and the receipt for a call that really was dispatched. That
        leaves a ``returned_error`` attempt whose ``budget_released_at`` is
        still NULL, and neither of the other reconciliation queries can see
        it: it is not stale-active, and its idempotency record was completed
        by the live path, so it is neither unfinalized nor
        idempotency-incomplete. Without this query the reservation stayed held
        until the permit expired.

        Only ``returned_error`` is selected here. Operator settlement of
        ``delivery_uncertain`` releases budget through
        ``resolve_and_settle`` after a signed ``confirmed_not_delivered``
        resolution, not through this sweep. A succeeded dispatch spent its
        budget.

        Releasable means the debit was already refunded, or no operation debit
        exists because the call was refused before it was charged. Attempts
        that still hold an unrefunded debit are excluded here, before
        ``limit``. Taking the oldest ``limit`` rows first let a backlog of
        those stuck attempts fill the batch, so a newer reservation that could
        be released was never reached.

        This is still not a license to release blindly. The caller rechecks
        the debit: one can land after this snapshot, and a linked ledger row
        that fails validation must fail closed rather than count as proof the
        money never left. Releasing an unrefunded debit would decrement
        ``spent_credits`` while the ledger debit still stands.
        """
        if idle_seconds < 0 or not 1 <= limit <= 500:
            raise DispatchAttemptError("dispatch_reconciliation_query_invalid")
        cutoff = utc_now() - timedelta(seconds=idle_seconds)
        updated = col(McpDispatchAttemptModel.updated_at)
        attempt_id = col(McpDispatchAttemptModel.attempt_id)
        query = (
            select(McpDispatchAttemptModel)
            .join(
                IdempotencyRecordModel,
                col(IdempotencyRecordModel.record_id)
                == col(McpDispatchAttemptModel.idempotency_record_id),
            )
            .where(_pending_budget_release(cutoff))
        )
        if after is not None:
            timestamp, key = after
            query = query.where(
                updated >= timestamp,
                or_(updated > timestamp, and_(updated == timestamp, attempt_id > key)),
            )
        async with get_session_factory()() as session:
            rows = await session.execute(
                query.order_by(updated, attempt_id).limit(limit)
            )
            return list(rows.scalars())

    async def summarize(
        self,
        *,
        idle_seconds: int = 300,
        terminal_idle_seconds: int | None = None,
    ) -> DispatchAttemptMetrics:
        """Return state counts and reconciliation backlog without payloads."""
        terminal_idle = (
            idle_seconds if terminal_idle_seconds is None else terminal_idle_seconds
        )
        if idle_seconds < 0 or terminal_idle < 0:
            raise DispatchAttemptError("dispatch_reconciliation_query_invalid")
        now = utc_now()
        active_cutoff = now - timedelta(seconds=idle_seconds)
        terminal_cutoff = now - timedelta(seconds=terminal_idle)
        factory = get_session_factory()
        async with factory() as session:
            state_rows = (await outcome_counts(session, dispatch_state_counts)).all()
            stale_active = await session.scalar(
                select(func.count())
                .select_from(McpDispatchAttemptModel)
                .where(
                    cast(
                        ColumnElement[bool],
                        cast(Any, McpDispatchAttemptModel.state).in_(
                            DISPATCH_ACTIVE_STATES
                        ),
                    ),
                    cast(
                        ColumnElement[bool],
                        McpDispatchAttemptModel.updated_at < active_cutoff,
                    ),
                )
            )
            # PostgreSQL READ COMMITTED takes a new snapshot per statement.
            # A receipt and replay can complete while the budget stays held.
            # Read all terminal categories together so that transition cannot
            # count one attempt both as unfinalized and as budget-only.
            has_receipt = col(ReceiptModel.receipt_id).is_not(None)
            has_record = col(IdempotencyRecordModel.record_id).is_not(None)
            has_response = col(IdempotencyRecordModel.response_json).is_not(None)
            pending = and_(has_record, _pending_budget_release(terminal_cutoff))
            (
                unfinalized_terminal,
                terminal_idempotency_incomplete,
                releasable,
                budget_only,
            ) = (
                await session.execute(
                    select(
                        func.count().filter(not_(has_receipt)),
                        func.count().filter(
                            has_receipt, has_record, not_(has_response)
                        ),
                        func.count().filter(pending),
                        func.count().filter(has_receipt, has_response, pending),
                    )
                    .select_from(McpDispatchAttemptModel)
                    .outerjoin(
                        IdempotencyRecordModel,
                        col(IdempotencyRecordModel.record_id)
                        == col(McpDispatchAttemptModel.idempotency_record_id),
                    )
                    .outerjoin(
                        ReceiptModel,
                        col(ReceiptModel.dispatch_attempt_id)
                        == col(McpDispatchAttemptModel.attempt_id),
                    )
                    .where(
                        col(McpDispatchAttemptModel.state).in_(
                            DISPATCH_TERMINAL_STATES
                        ),
                        col(McpDispatchAttemptModel.updated_at) < terminal_cutoff,
                    )
                )
            ).one()
            incomplete_settlement = await session.scalar(
                select(func.count())
                .select_from(McpDispatchAttemptModel)
                .join(
                    ReceiptModel,
                    cast(
                        ColumnElement[bool],
                        ReceiptModel.dispatch_attempt_id
                        == McpDispatchAttemptModel.attempt_id,
                    ),
                )
                .join(
                    ReceiptResolutionModel,
                    cast(
                        ColumnElement[bool],
                        ReceiptResolutionModel.receipt_id == ReceiptModel.receipt_id,
                    ),
                )
                .where(
                    cast(
                        ColumnElement[bool],
                        McpDispatchAttemptModel.state == "delivery_uncertain",
                    ),
                    cast(
                        ColumnElement[bool],
                        ReceiptModel.outcome == "delivery_uncertain",
                    ),
                    cast(
                        ColumnElement[bool],
                        ReceiptResolutionModel.outcome == "confirmed_not_delivered",
                    ),
                    or_(
                        cast(
                            ColumnElement[bool],
                            cast(Any, McpDispatchAttemptModel.debit_refunded_at).is_(
                                None
                            ),
                        ),
                        cast(
                            ColumnElement[bool],
                            cast(Any, McpDispatchAttemptModel.budget_released_at).is_(
                                None
                            ),
                        ),
                    ),
                )
            )
        return DispatchAttemptMetrics(
            state_counts={str(state): int(count) for state, count, _ in state_rows},
            unresolved_delivery_count=sum(
                unresolved for _, _, unresolved in state_rows
            ),
            active_idle_seconds=idle_seconds,
            terminal_idle_seconds=terminal_idle,
            stale_active=int(stale_active or 0),
            releasable_budget=int(releasable),
            budget_only=int(budget_only),
            unfinalized_terminal=int(unfinalized_terminal or 0),
            terminal_idempotency_incomplete=int(terminal_idempotency_incomplete or 0),
            incomplete_settlement_count=int(incomplete_settlement or 0),
        )


_service: McpDispatchAttemptService | None = None


def get_mcp_dispatch_attempt_service() -> McpDispatchAttemptService:
    global _service
    if _service is None:
        _service = McpDispatchAttemptService()
    return _service
