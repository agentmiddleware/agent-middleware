"""Observe dispatched effects without mutating original receipts, money or replay.

Provider signatures certify a statement. Only the scoped trust policy plus the
contract's assertion checks can turn that statement into an outcome. The worker
uses the dispatch's dedicated probe/lease columns, never its execution state.
"""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import logging
from time import monotonic
from typing import Any
import uuid

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from sqlalchemy import case, func, or_, select, tuple_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement
from sqlmodel import col

from app.core.config import get_settings
from app.core.resilience import run_with_write_conflict_retry
from app.core.time import to_naive_utc, utc_now
from app.db.database import get_session_factory
from app.db.models import McpDispatchAttemptModel as Attempt, PermitModel, ReceiptModel
from app.db.outcome_models import ReceiptOutcomeModel as Record
from app.schemas.outcomes import (
    EvidenceSubmission,
    ObservationFields,
    Outcome,
    OutcomeResponse,
    Trust,
)
from app.services import outcome_adapters as adapters
from app.services.mcp_dispatch_attempts import DISPATCH_TERMINAL_STATES
from app.services.permits import get_permit_service
from app.services.receipts import get_receipt_service, permit_digest_for_permit_id
from app.services.signing_keys import (
    canonical_json,
    get_signing_key_service,
    sha256_hex,
)
from app.services.transparency import append_leaf

logger = logging.getLogger(__name__)

OBSERVATION_WINDOW = timedelta(hours=24)
_PROBE_WORKERS = 4
_READ_TIMEOUT_SECONDS = 12
_SWEEP_SECONDS = 30
_CONFIRMED = {"confirmed_success", "confirmed_effect_mismatch"}
_QUEUED = ("observing", "rechecking")
_SOURCES = {
    adapters.CALENDAR_CONTRACT: adapters.CALENDAR_SOURCE,
    adapters.STRIPE_CONTRACT: adapters.STRIPE_SOURCE,
}
# Labels an external submitter may claim, per contract. Wider than _SOURCES
# where the contract's observation procedure has more than one honest label;
# the gateway's own read-back still emits and is matched on the canonical
# _SOURCES label. Membership here never confers trust on its own: the scoped
# signer allowlist and signature check below still decide.
_SUBMITTER_SOURCES = {
    adapters.CALENDAR_CONTRACT: adapters.CALENDAR_SUBMITTER_SOURCES,
    adapters.STRIPE_CONTRACT: adapters.STRIPE_SUBMITTER_SOURCES,
}


class OutcomeError(RuntimeError):
    def __init__(self, reason: str, status: int = 409) -> None:
        self.reason = reason
        self.status = status
        super().__init__(reason)


@dataclass(frozen=True)
class _Binding:
    receipt: ReceiptModel
    attempt: Attempt
    effect: dict[str, Any]
    contract: str
    operation: str
    receipt_digest: str

    @property
    def deadline(self) -> datetime:
        return self.receipt.created_at + OBSERVATION_WINDOW

    def identity(self) -> dict[str, str]:
        return {
            "invocation_id": self.attempt.idempotency_record_id,
            "receipt_digest": self.receipt_digest,
            "business_operation_id": self.operation,
            "intended_effect_digest": sha256_hex(self.effect),
            "effect_contract_ref": self.contract,
        }

    def verify_identity(self, fields: ObservationFields) -> None:
        if any(getattr(fields, key) != value for key, value in self.identity().items()):
            raise OutcomeError("evidence_binding_mismatch")


async def _binding(
    session: AsyncSession, receipt_id: str, *, writing: bool = False
) -> _Binding:
    receipt = await session.get(ReceiptModel, receipt_id)
    if receipt is None:
        raise OutcomeError("receipt_not_found", 404)
    if not receipt.dispatch_attempt_id or not receipt.idempotency_record_id:
        raise OutcomeError("outcome_dispatch_required")
    attempt = await session.get(
        Attempt, receipt.dispatch_attempt_id, with_for_update=writing
    )
    permit = await session.get(PermitModel, receipt.permit_id)
    if (
        attempt is None
        or not attempt.dispatched_at
        or attempt.state not in DISPATCH_TERMINAL_STATES
        or not attempt.intended_effect_json
        or permit is None
        or not permit.business_operation_id
        or not permit.outcome_contract
        or permit.outcome_contract not in _SOURCES
    ):
        raise OutcomeError("outcome_not_bound")
    if (
        writing
        and get_settings().OUTCOME_TOOLS.get(receipt.tool) != permit.outcome_contract
    ):
        raise OutcomeError("outcome_contract_disabled")
    original = await get_receipt_service().signing_input_for_model(
        receipt, session=session
    )
    if not original or not await get_permit_service().verify_signature(
        permit, session=session
    ):
        raise OutcomeError("outcome_authority_invalid")
    try:
        effect = json.loads(attempt.intended_effect_json)
        constraints = json.loads(original).get("constraints_evaluated")
        if (
            not isinstance(effect, dict)
            or not isinstance(constraints, dict)
            or canonical_json(effect) != attempt.intended_effect_json
        ):
            raise ValueError
        digest = sha256_hex(effect)
    except (ValueError, RecursionError):
        raise OutcomeError("outcome_binding_invalid") from None
    if (
        receipt.wallet_id != permit.subject_wallet_id
        or receipt.wallet_id != attempt.wallet_id
        or receipt.permit_id != attempt.permit_id
        or receipt.tool != attempt.public_tool_id
        or receipt.request_hash != attempt.request_hash
        or receipt.idempotency_record_id != attempt.idempotency_record_id
        or receipt.key_id != attempt.key_id
        or not receipt.permit_digest
        or receipt.permit_digest
        != await permit_digest_for_permit_id(permit.permit_id, session=session)
        or permit.business_operation_id != attempt.business_operation_id
        or permit.outcome_contract != attempt.outcome_contract
        or constraints.get("business_operation_id") != permit.business_operation_id
        or constraints.get("outcome_contract") != permit.outcome_contract
        or constraints.get("intended_effect_digest") != digest
        or constraints.get("intent_ref") != attempt.intent_ref
        or constraints.get("execution_ref") != attempt.execution_ref
    ):
        raise OutcomeError("outcome_binding_invalid")
    return _Binding(
        receipt,
        attempt,
        effect,
        permit.outcome_contract,
        permit.business_operation_id,
        sha256_hex(original),
    )


def _url64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _signature(value: str) -> bytes:
    raw = base64.b64decode(value + "==", altchars=b"-_", validate=True)
    if len(raw) != 64 or _url64(raw) != value:
        raise ValueError("non_canonical_signature")
    return raw


def _submitter_trust(binding: _Binding, evidence: EvidenceSubmission) -> Trust:
    if evidence.observation_source == "agent_self_report":
        return "agent_self_report"
    if evidence.observation_source not in _SUBMITTER_SOURCES[binding.contract]:
        raise OutcomeError("evidence_source_untrusted", 403)
    scope = {
        "wallet_id": binding.receipt.wallet_id,
        "tool": binding.receipt.tool,
        "effect_contract_ref": binding.contract,
        "signer": evidence.signer,
        "kid": evidence.kid,
    }
    keys = [
        entry.get("public_key_b64")
        for entry in get_settings().OUTCOME_TRUSTED_SIGNERS
        if all(entry.get(k) == value for k, value in scope.items())
    ]
    if len(keys) != 1 or not keys[0] or not evidence.signature:
        raise OutcomeError("evidence_signer_untrusted", 403)
    try:
        public_key = Ed25519PublicKey.from_public_bytes(
            base64.b64decode(keys[0], validate=True)
        )
        signed = canonical_json(evidence.model_dump(exclude={"signature"}))
        public_key.verify(_signature(evidence.signature), signed.encode())
    except (InvalidSignature, ValueError):
        raise OutcomeError("evidence_signature_invalid", 422) from None
    return "provider_signed"


def _decide(
    binding: _Binding, fields: ObservationFields, trust: Trust, now: datetime
) -> Outcome:
    binding.verify_identity(fields)
    observed = to_naive_utc(datetime.fromisoformat(fields.observed_at))
    dispatched = binding.attempt.dispatched_at
    if (
        not dispatched
        or observed < dispatched.replace(microsecond=0)
        or observed > now + timedelta(minutes=5)
    ):
        raise OutcomeError("evidence_observed_at_invalid", 422)
    assertions = [a.model_dump() for a in fields.assertion_results]
    verified = adapters.verify_assertions(
        binding.contract,
        fields.verdict,
        assertions,
        fields.intended_effect_digest,
        fields.observed_effect_digest,
    )
    if fields.verdict == "NO_EVIDENCE":
        if (
            fields.observed_effect_digest is not None
            or fields.evidence_ref is not None
            or any(a.result != "unestablished" for a in fields.assertion_results)
        ):
            raise OutcomeError("evidence_assertions_invalid", 422)
    elif fields.verdict == "PASS" and (not verified or not fields.evidence_ref):
        raise OutcomeError("evidence_assertions_invalid", 422)
    elif (
        trust in {"provider_signed", "provider_readback"}
        and verified
        and fields.evidence_ref
    ):
        if (
            fields.verdict == "PASS"
            and fields.observed_effect_digest == fields.intended_effect_digest
        ):
            return "confirmed_success"
        if (
            fields.verdict == "FAIL"
            and fields.observed_effect_digest
            and any(a.result == "contradicted" for a in fields.assertion_results)
        ):
            return "confirmed_effect_mismatch"
    # A missing record cannot exclude a delayed send. Expiry ends automatic
    # polling, not a later trusted observation or the original charge.
    return "operator_review" if now >= binding.deadline else "delivery_uncertain"


async def _checked(
    session: AsyncSession, binding: _Binding, row: Record
) -> OutcomeResponse:
    try:
        signed = json.loads(row.signing_input)
        if not isinstance(signed, dict) or canonical_json(signed) != row.signing_input:
            raise ValueError
        response = OutcomeResponse(
            **signed, signing_input=row.signing_input, signature=row.signature
        )
        binding.verify_identity(response)
        if (
            row.receipt_id != response.receipt_id
            or response.receipt_id != binding.receipt.receipt_id
            or row.outcome_id != response.outcome_id
            or row.sequence != response.sequence
            or row.evidence_digest != response.evidence_digest
            or response.wallet_id != binding.receipt.wallet_id
            or response.tool != binding.receipt.tool
            or response.intent_ref != binding.attempt.intent_ref
            or response.execution_ref != binding.attempt.execution_ref
            or response.payload_hash
            != sha256_hex({k: v for k, v in signed.items() if k != "payload_hash"})
        ):
            raise ValueError
        checked = await get_signing_key_service().matching_canonical_json(
            signed,
            signature=base64.b64encode(_signature(row.signature)).decode(),
            key_id=response.kid,
            session=session,
        )
        if not checked or checked != row.signing_input:
            raise ValueError
    except (ValueError, TypeError, RecursionError):
        raise OutcomeError("outcome_integrity_invalid") from None
    return response


async def _find(
    session: AsyncSession,
    binding: _Binding,
    *,
    digest: str | None = None,
    sequence: int | None = None,
) -> OutcomeResponse | None:
    query = select(Record).where(col(Record.receipt_id) == binding.receipt.receipt_id)
    if digest is not None:
        query = query.where(col(Record.evidence_digest) == digest)
    if sequence is not None:
        query = query.where(col(Record.sequence) == sequence)
    row = await session.scalar(query.order_by(col(Record.sequence).desc()).limit(1))
    return await _checked(session, binding, row) if row else None


async def get_outcome(
    receipt_id: str, *, sequence: int | None = None
) -> OutcomeResponse:
    async with get_session_factory()() as session:
        binding = await _binding(session, receipt_id)
        outcome = await _find(session, binding, sequence=sequence)
        if not outcome:
            raise OutcomeError("outcome_not_found", 404)
        return outcome


async def _append(
    session: AsyncSession,
    binding: _Binding,
    fields: ObservationFields,
    trust: Trust,
    outcome: Outcome,
    digest: str,
    latest: OutcomeResponse | None,
    now: datetime,
    key_id: str,
) -> OutcomeResponse:
    receipt = binding.receipt
    external = fields if isinstance(fields, EvidenceSubmission) else None
    payload = {
        **fields.model_dump(include=set(ObservationFields.model_fields)),
        "version": "outcome-v1",
        "outcome_id": f"out_{uuid.uuid4().hex}",
        "receipt_id": receipt.receipt_id,
        "wallet_id": receipt.wallet_id,
        "tool": receipt.tool,
        "intent_ref": binding.attempt.intent_ref,
        "execution_ref": binding.attempt.execution_ref,
        # The provider's independently read object ID can corroborate the
        # upstream reference. The latter is never evidence on its own.
        "execution_ref_matches": (
            binding.attempt.execution_ref == fields.evidence_ref
            if trust == "provider_readback"
            and binding.attempt.execution_ref
            and fields.evidence_ref
            else None
        ),
        "sequence": latest.sequence + 1 if latest else 1,
        "previous_outcome_digest": sha256_hex(latest.signing_input) if latest else None,
        "evidence_digest": digest,
        "evidence_signer": external.signer if external else None,
        "evidence_kid": external.kid if external else None,
        "evidence_signature": external.signature if external else None,
        "artifact_integrity": {
            "provider_signed": "verified",
            "none": "unavailable",
        }.get(trust, "unsigned"),
        "observation_trust": trust,
        "outcome": outcome,
        "observation_deadline": binding.deadline,
        "created_at": now,
        "alg": "Ed25519",
        "kid": key_id,
    }
    signer = get_signing_key_service()
    await signer.validate_prepared_signing_key(key_id, session=session)
    signature, _, payload_hash = signer.sign_payload_with_key_id(payload, key_id)
    signing_input = canonical_json({**payload, "payload_hash": payload_hash})
    row = Record(
        outcome_id=payload["outcome_id"],
        receipt_id=receipt.receipt_id,
        sequence=payload["sequence"],
        evidence_digest=digest,
        signing_input=signing_input,
        signature=_url64(base64.b64decode(signature, validate=True)),
    )
    session.add(row)
    await session.flush()
    await append_leaf(
        session,
        wallet_id=receipt.wallet_id,
        kind="outcome",
        record_id=row.outcome_id,
        digest=sha256_hex(signing_input),
        action_hash=receipt.request_hash,
    )
    return await _checked(session, binding, row)


def _status(binding: _Binding, outcome: OutcomeResponse, now: datetime) -> str:
    attempt = binding.attempt
    if (
        outcome.outcome == "confirmed_success"
        and outcome.observation_trust == "provider_readback"
        and get_settings().OUTCOME_RECHECK_SUCCESSES
        and now < binding.deadline
    ):
        # Distinguish a known effect from an unresolved attempt. An operator
        # can stop follow-up reads without stopping first observations.
        return "rechecking"
    # A configured API can independently check a signed provider observation.
    # Failure to obtain a stronger observation never undoes a proven effect.
    waiting_for_api = (
        outcome.observation_trust == "provider_signed"
        and now < binding.deadline
        and adapters.get_read_back_contract(attempt.wallet_id, attempt.public_tool_id)
        == binding.contract
    )
    if (
        outcome.outcome in _CONFIRMED
        and not waiting_for_api
        or outcome.outcome == "operator_review"
    ):
        return outcome.outcome
    return "observing"


def _keep_verified_observation(
    latest: OutcomeResponse,
    fields: ObservationFields,
    trust: Trust,
    decision: Outcome,
    binding: _Binding,
) -> bool:
    """A later direct contradiction can qualify a prior direct success once."""
    if latest.observation_trust != "provider_readback":
        # Preserve the existing stronger-source rule for signed statements.
        return decision not in _CONFIRMED
    return not (
        binding.attempt.reconcile_status == "rechecking"
        and get_settings().OUTCOME_RECHECK_SUCCESSES
        and latest.outcome == "confirmed_success"
        and decision == "confirmed_effect_mismatch"
        and trust == "provider_readback"
        and to_naive_utc(datetime.fromisoformat(latest.observed_at))
        < to_naive_utc(datetime.fromisoformat(fields.observed_at))
        < binding.deadline
    )


async def _schedule(
    session: AsyncSession,
    attempt_id: str,
    *,
    lease: str | None,
    probe_count: int,
    status: str,
    now: datetime,
    deadline: datetime,
) -> None:
    # SQLite ignores FOR UPDATE. Fence the release itself, including the
    # schedule-only path, so a stale worker cannot erase a successor's lease.
    statement = update(Attempt).where(col(Attempt.attempt_id) == attempt_id)
    values: dict[str, Any] = {"reconcile_status": status}
    if lease is not None:
        statement = statement.where(col(Attempt.reconcile_lease_owner) == lease)
        values["reconcile_probe_count"] = probe_count + 1
        if status in _QUEUED:
            backoff = min(60, 2 ** min(6, probe_count))
            values["reconcile_next_probe_at"] = min(
                deadline, now + timedelta(minutes=backoff)
            )
    if status not in _QUEUED:
        values.update(reconciled_at=now, reconcile_next_probe_at=None)
    if lease is not None or status not in _QUEUED:
        values.update(reconcile_lease_owner=None, reconcile_lease_expires_at=None)
    released = await session.scalar(
        statement.values(**values).returning(col(Attempt.attempt_id))
    )
    if released is None:
        raise OutcomeError("outcome_lease_lost")


def _readback_trust(binding: _Binding, fields: ObservationFields) -> Trust:
    if fields.observation_source == _SOURCES[binding.contract]:
        return "provider_readback"
    return "none"


async def _record(
    receipt_id: str,
    fields: ObservationFields,
    *,
    lease: str | None = None,
) -> OutcomeResponse:
    if not get_settings().OUTCOMES_ENABLED:
        raise OutcomeError("outcomes_disabled", 404)
    key = await get_signing_key_service().ensure_active_key()
    digest = sha256_hex(fields.model_dump(exclude_unset=True))

    async def write_once() -> OutcomeResponse:
        async with get_session_factory()() as session, session.begin():
            binding = await _binding(session, receipt_id, writing=True)
            now = utc_now()
            if lease is None:
                if not isinstance(fields, EvidenceSubmission):
                    raise OutcomeError("evidence_signature_required", 422)
                trust = _submitter_trust(binding, fields)
            else:
                if binding.attempt.reconcile_lease_owner != lease:
                    raise OutcomeError("outcome_lease_lost")
                trust = _readback_trust(binding, fields)
            decision = _decide(binding, fields, trust, now)
            # SQLite can see a concurrent commit between two SELECTs even
            # inside session.begin(). Read the head before checking historical
            # duplicates so a racing identical winner cannot look like a conflict.
            latest = await _find(session, binding)
            if lease is None and latest:
                if latest.evidence_digest == digest:
                    return latest
                duplicate = await _find(session, binding, digest=digest)
                if duplicate:
                    return duplicate
            if latest and latest.outcome in _CONFIRMED and lease is None:
                raise OutcomeError("outcome_evidence_conflict")
            if (
                lease
                and latest
                and (
                    (
                        latest.outcome in _CONFIRMED
                        and _keep_verified_observation(
                            latest, fields, trust, decision, binding
                        )
                    )
                    or (
                        latest.outcome == decision == "delivery_uncertain"
                        and (trust == "none" or latest.observation_trust == trust)
                    )
                )
            ):
                # A probe that learns nothing new advances the schedule only.
                result = latest
            else:
                result = await _append(
                    session,
                    binding,
                    fields,
                    trust,
                    decision,
                    digest,
                    latest,
                    now,
                    key.key_id,
                )
            await _schedule(
                session,
                binding.attempt.attempt_id,
                lease=lease,
                probe_count=binding.attempt.reconcile_probe_count,
                status=_status(binding, result, now),
                now=now,
                deadline=binding.deadline,
            )
            return result

    return await run_with_write_conflict_retry(
        write_once,
        on_exhausted=lambda exc: OutcomeError("outcome_write_contended", 503),
        restart_on=lambda exc: (
            isinstance(exc, IntegrityError)
            and any(
                name in str(exc.orig)
                for name in ("uq_outcome_", "receipt_outcomes.receipt_id")
            )
        ),
    )


async def submit_evidence(
    receipt_id: str, evidence: EvidenceSubmission
) -> OutcomeResponse:
    """Manual input is never eligible for provider-readback trust."""
    return await _record(receipt_id, evidence)


def _interrupted_recheck() -> ColumnElement[bool]:
    # Only meaningful for a due row: the lease expiry check is in _due.
    return (col(Attempt.reconcile_status) == "rechecking") & col(
        Attempt.reconcile_lease_owner
    ).is_not(None)


def _due(now: datetime) -> tuple[Any, ...]:
    return (
        col(Attempt.dispatched_at).is_not(None),
        or_(
            tuple_(col(Attempt.public_tool_id), col(Attempt.outcome_contract)).in_(
                list(get_settings().OUTCOME_TOOLS.items())
            ),
            # Retiring a mapping must not hide an abandoned follow-up.
            # The claim routes it to review without another provider read.
            _interrupted_recheck(),
        ),
        or_(
            col(Attempt.reconcile_status).is_(None),
            col(Attempt.reconcile_status).in_(_QUEUED),
        ),
        or_(
            col(Attempt.reconcile_next_probe_at).is_(None),
            col(Attempt.reconcile_next_probe_at) <= now,
        ),
        or_(
            col(Attempt.reconcile_lease_expires_at).is_(None),
            col(Attempt.reconcile_lease_expires_at) <= now,
        ),
    )


async def _failed_recheck_status(
    session: AsyncSession,
    receipt_id: str,
    attempt_id: str,
    lease: str,
    fields: ObservationFields | None,
    now: datetime,
) -> str:
    """Recover from a failed probe using the same evidence rules as _record."""
    try:
        binding = await _binding(session, receipt_id, writing=True)
        attempt = binding.attempt
        if attempt.attempt_id != attempt_id or attempt.reconcile_lease_owner != lease:
            raise OutcomeError("outcome_lease_lost")
        latest = await _find(session, binding)
        if (
            attempt.reconcile_status != "rechecking"
            or latest is None
            or latest.observation_trust != "provider_readback"
            or latest.outcome != "confirmed_success"
        ):
            return "operator_review"
        if fields is not None and fields.verdict == "FAIL":
            trust = _readback_trust(binding, fields)
            decision = _decide(binding, fields, trust, now)
            # A qualifying contradiction was lost when the write rolled back.
            # Stale or inconclusive reads would only have advanced the schedule.
            if not _keep_verified_observation(latest, fields, trust, decision, binding):
                return "operator_review"
        return _status(binding, latest, now)
    except OutcomeError as exc:
        if exc.reason == "outcome_lease_lost":
            raise
        return "operator_review"


async def _probe(receipt_id: str, attempt_id: str, created_at: datetime) -> bool:
    now = utc_now()
    lease = uuid.uuid4().hex
    # A released recheck always clears its owner. An expired, still-owned
    # recheck may have seen a contradiction that never committed. Inspect the
    # old owner in the claim itself so two successors cannot lose that signal.
    async with get_session_factory()() as session, session.begin():
        claimed = (
            await session.execute(
                update(Attempt)
                .where(col(Attempt.attempt_id) == attempt_id, *_due(now))
                .values(
                    reconcile_status=case(
                        (_interrupted_recheck(), "operator_review"),
                        else_=col(Attempt.reconcile_status),
                    ),
                    reconcile_lease_owner=lease,
                    reconcile_lease_expires_at=now + timedelta(minutes=1),
                )
                .returning(
                    col(Attempt.reconcile_probe_count), col(Attempt.reconcile_status)
                )
            )
        ).one_or_none()
        if claimed is None:
            return False
        probe_count, claimed_status = claimed
        if claimed_status == "operator_review":
            await _schedule(
                session,
                attempt_id,
                lease=lease,
                probe_count=probe_count,
                status=claimed_status,
                now=now,
                deadline=created_at + OBSERVATION_WINDOW,
            )
            return True
    fields = None
    try:
        fields = await _observe(receipt_id, attempt_id, lease)
        await _record(receipt_id, fields, lease=lease)
    except Exception as exc:
        if isinstance(exc, OutcomeError) and exc.reason == "outcome_lease_lost":
            raise
        # Invalid authority cannot support a signed outcome. Flag the attempt
        # for review without minting a revision. Back off transient failures
        # under the same lease and time bounds as inconclusive observations.
        invalid = isinstance(exc, OutcomeError) and exc.reason in {
            "outcome_authority_invalid",
            "outcome_binding_invalid",
            "outcome_integrity_invalid",
            "outcome_not_bound",
        }
        now = utc_now()
        deadline = created_at + OBSERVATION_WINDOW
        rechecking = claimed_status == "rechecking"
        async with get_session_factory()() as session, session.begin():
            if invalid:
                status = "operator_review"
            elif rechecking and (
                now >= deadline or (fields is not None and fields.verdict == "FAIL")
            ):
                status = await _failed_recheck_status(
                    session, receipt_id, attempt_id, lease, fields, now
                )
            elif now < deadline:
                status = "rechecking" if rechecking else "observing"
            else:
                status = "operator_review"
            await _schedule(
                session,
                attempt_id,
                lease=lease,
                probe_count=probe_count,
                status=status,
                now=now,
                deadline=deadline,
            )
        if status != "confirmed_success":
            raise
        logger.warning(
            "outcome_recheck_expired receipt_id=%s error=%s",
            receipt_id,
            type(exc).__name__,
        )
    return True


async def _observe(receipt_id: str, attempt_id: str, lease: str) -> ObservationFields:
    async with get_session_factory()() as session:
        binding = await _binding(session, receipt_id)
    if (
        binding.attempt.attempt_id != attempt_id
        or binding.attempt.reconcile_lease_owner != lease
        or get_settings().OUTCOME_TOOLS.get(binding.receipt.tool) != binding.contract
    ):
        raise OutcomeError("outcome_lease_lost")
    # No database transaction spans network I/O. Revalidate every binding and
    # compare the lease again when committing the independently fetched result.
    result = None
    # The claim and binding lookup may have consumed the remaining window.
    remaining = (binding.deadline - utc_now()).total_seconds()
    if remaining > 0 and (
        binding.attempt.reconcile_status != "rechecking"
        or get_settings().OUTCOME_RECHECK_SUCCESSES
    ):
        try:
            result = await asyncio.wait_for(
                adapters.read_back(
                    wallet_id=binding.receipt.wallet_id,
                    tool=binding.receipt.tool,
                    business_operation_id=binding.operation,
                    invocation_id=binding.attempt.idempotency_record_id,
                    intended_effect=binding.effect,
                    effect_contract_ref=binding.contract,
                ),
                timeout=min(_READ_TIMEOUT_SECONDS, remaining),
            )
        except (TimeoutError, ValueError):
            pass
    if not result or result.observation_source != _SOURCES[binding.contract]:
        result = adapters.Observation("NO_EVIDENCE", "unavailable", None, None, [])
    return ObservationFields.model_validate(
        {
            **binding.identity(),
            "observed_at": utc_now().replace(tzinfo=timezone.utc).isoformat(),
            "observation_source": result.observation_source,
            "evidence_ref": result.evidence_ref,
            "verdict": result.verdict,
            "assertion_results": result.assertion_results,
            "observed_effect_digest": result.observed_effect_digest,
        }
    )


async def reconcile_outcomes(*, limit: int = 100) -> int:
    """Bounded, restart-safe read-only provider probes for every opted-in dispatch."""
    if not get_settings().OUTCOMES_ENABLED or limit < 1:
        return 0
    now = utc_now()
    created = col(ReceiptModel.created_at)
    async with get_session_factory()() as session:
        rows = (
            await session.execute(
                select(col(ReceiptModel.receipt_id), col(Attempt.attempt_id), created)
                .join(
                    Attempt,
                    col(ReceiptModel.dispatch_attempt_id) == col(Attempt.attempt_id),
                )
                .where(*_due(now))
                # Close elapsed observation windows first. A new receipt's
                # first probe is due at creation, in the same queue as retries.
                .order_by(
                    case((created <= now - OBSERVATION_WINDOW, 0), else_=1),
                    func.coalesce(col(Attempt.reconcile_next_probe_at), created),
                    col(ReceiptModel.receipt_id),
                )
                .limit(limit)
            )
        ).all()
    # Reserve the last read timeout so a slow provider cannot hold the
    # whole batch for limit * timeout. Never cancel a write or acquire a
    # lease for a check that will simply wait in the queue.
    last_start = monotonic() + _SWEEP_SECONDS - _READ_TIMEOUT_SECONDS
    pending = iter(rows)

    async def worker() -> int:
        processed = 0
        # Each worker takes the next row synchronously before awaiting I/O.
        # _probe uses its own sessions and claims only the current attempt.
        while monotonic() < last_start:
            row = next(pending, None)
            if row is None:
                break
            receipt_id, attempt_id, created_at = row
            try:
                processed += int(await _probe(receipt_id, attempt_id, created_at))
            except Exception as exc:
                # The finite lease allows another sweep to resume after a crash.
                # Never log evidence contents, provider URLs or exception messages.
                logger.warning(
                    "outcome_probe_failed receipt_id=%s error=%s",
                    receipt_id,
                    type(exc).__name__,
                )
        return processed

    async with asyncio.TaskGroup() as group:
        workers = [
            group.create_task(worker()) for _ in range(min(_PROBE_WORKERS, len(rows)))
        ]
    return sum(task.result() for task in workers)
