"""ACP commerce bridge: checkouts translated into trust-plane bounds.

ACP (Agentic Commerce Protocol) checkouts are translated into PermitV2
tool-execution bounds and settled via Stripe Shared Payment Tokens. The
adapter never mints credits and never writes real ledger entries: the durable
money artifacts it produces are a budget reservation on a purpose-minted
permit, a signed receipt, and a hash-chained audit event. Order ids
(``acp-{intent_id}``) are bound to the tamper-evident audit chain by being
signed into the event's metadata and indexed via ``request_id``.

Settlement-rails conformance (docs/settlement-rails.md):

* item 3 — the charged amount is derived server-side from the line items,
  never from client metadata;
* item 4 — the client-asserted ``client_total`` must equal the derived total
  exactly or the checkout is refused (``acp_total_mismatch``);
* item 5 — currency is validated against a fail-closed allowlist at the
  schema boundary and revalidated by the Stripe helper;
* item 7 — a repeated ``intent_id`` replays the original checkout result via
  the durable idempotency service and provably never charges twice (a
  wallet-scoped key derived from the intent id also rides to Stripe as the
  PaymentIntent idempotency key — see ``stripe_idempotency_key``).

The ``spt_token`` is never logged and never persisted: it is excluded from
the idempotency request payload, the receipt payloads, and the audit
metadata.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import timedelta
from decimal import Decimal
from typing import Any, cast

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.resilience import run_with_write_conflict_retry
from app.core.time import utc_now
from app.db.database import get_session_factory
from app.schemas.acp import ACPCheckoutRequest, ACPCheckoutResponse, ACPLineItem
from app.schemas.trust import PermitCreateRequest, ReceiptResponse
from app.services.audit_log import AuditEvent, record_audit_event
from app.services.idempotency import (
    ACP_CHECKOUT_ENDPOINT,
    ACP_PREPARING,
    ACPSettlementPendingError,
    IdempotencyConflictError,
    IdempotencyInProgressError,
    get_idempotency_service,
)
from app.services.ownership import CallerIdentity
from app.services.permits import PermitError, get_permit_service
from app.services.receipts import ReceiptWriteContendedError, get_receipt_service
from app.services.signing_keys import sha256_hex
from app.services.stripe_integration import StripeIntegration, get_stripe_integration

logger = logging.getLogger(__name__)

ACP_CHECKOUT_TOOL = "acp.checkout"
# Short expiry: the permit exists only to bound this one checkout, so it must
# not remain reservable long after the settlement window has passed.
ACP_PERMIT_TTL = timedelta(minutes=15)
_SETTLED_STRIPE_STATUSES = frozenset({"succeeded"})
# AMW only attempts cancellation before capture. Processing or capturable
# payments require review, even when the provider might allow cancellation.
_CANCELABLE_STRIPE_STATUSES = frozenset(
    {"requires_action", "requires_confirmation", "requires_payment_method"}
)
_KNOWN_STRIPE_STATUSES = (
    _SETTLED_STRIPE_STATUSES
    | _CANCELABLE_STRIPE_STATUSES
    | {"canceled", "processing", "requires_capture"}
)

# Age permits a receipt lookup or takeover of a proven pre-dispatch owner.
# It can never prove that a Stripe request failed or stopped running.
_INTENT_STALE_SECONDS = 300


class ACPBridgeError(RuntimeError):
    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(
            "Stripe confirmed cancellation without payment. "
            "Use a new intent_id only for a newly authorized purchase."
            if reason == "acp_spt_charge_failed"
            else reason
        )


def derive_total_minor(line_items: list[ACPLineItem]) -> int:
    """Server-side total in minor units: sum(quantity * unit_amount)."""
    return sum(item.quantity * item.unit_amount for item in line_items)


def total_minor_to_credits(total_minor: int) -> Decimal:
    """Convert a minor-unit USD amount into internal credits.

    Same formula as the Stripe top-up path: credits = cents * EXCHANGE_RATE
    / 100, with the rate read from settings at call time (never re-declared
    as a module constant).
    """
    return Decimal(total_minor) * get_settings().EXCHANGE_RATE / Decimal("100")


def line_items_digest(line_items: list[ACPLineItem]) -> str:
    """Stable digest of the line items for receipts/idempotency payloads."""
    return sha256_hex(
        {"line_items": [item.model_dump(mode="json") for item in line_items]}
    )


def stripe_idempotency_key(order_id: str, agent_wallet_id: str) -> str:
    """Wallet-scoped Stripe PaymentIntent idempotency key for one checkout.

    The stable key is defense in depth. Stripe can expire its cached result,
    so the durable local claim controls whether a create may be sent.

    Scoped by the agent wallet because our intent idempotency records are per
    wallet: a bare order id would be one GLOBAL Stripe key, so a second wallet
    reusing the same client-chosen intent id would either silently replay the
    first wallet's PaymentIntent (identical parameters) or draw a Stripe
    idempotency_error (different parameters). The order id itself stays the
    caller-visible order handle and is unchanged by this scoping.

    Length is provably within Stripe's 255-char idempotency-key cap with no
    digest fallback needed: the order id is at most 132 chars ("acp-" plus
    the schema's 128-char intent_id cap) and wallet ids are capped at 50
    chars by the wallets table, so the joined key never exceeds 183 chars.
    """
    return f"{order_id}:{agent_wallet_id}"


def audit_request_id(order_id: str) -> str:
    """Collision-safe audit ``request_id`` for an ``acp-{intent_id}`` order id.

    The audit table's indexed request_id column is capped at 100 chars;
    order ids derived from a maximum-length intent_id (128 chars) exceed it.
    Fall back to a deterministic digest rather than a truncation that could
    collide. The full order id is always in the signed metadata regardless.
    Public so the router's governance events can index under the SAME key as
    the bridge's settlement events — one checkout, one request_id.
    """
    if len(order_id) <= 100:
        return order_id
    return f"acp-{sha256_hex(order_id)}"


def translate_to_permit_bounds(
    request: ACPCheckoutRequest,
    *,
    sponsor_wallet_id: str,
    agent_wallet_id: str,
    key_id: str | None,
) -> PermitCreateRequest:
    """Translate an ACP checkout into PermitV2 creation bounds.

    Pure (no wallet/DB access) so the translation is unit-testable on its
    own: the derived credit budget doubles as both ``max_credits`` and the
    ``aggregate_value_cap``, the tool is single-use via ``max_calls_per_tool``,
    and the merchant hostname becomes the ``recipient_domain`` constraint.
    """
    total_minor = derive_total_minor(request.line_items)
    credits = total_minor_to_credits(total_minor)
    # The permit schema refuses a budget no permit can carry. Raise that as
    # the permit refusal it is, so the caller abandons the intent instead of
    # leaving it in progress behind a ValidationError. A $0 checkout keeps
    # the reason create_permit gave it.
    if credits <= 0:
        raise PermitError("max_credits_must_be_positive")
    try:
        bounds = PermitCreateRequest(
            issuer_wallet_id=sponsor_wallet_id,
            subject_wallet_id=agent_wallet_id,
            subject_key_id=key_id,
            allowed_tools=[ACP_CHECKOUT_TOOL],
            max_credits=credits,
            expires_at=utc_now() + ACP_PERMIT_TTL,
            max_calls_per_tool={ACP_CHECKOUT_TOOL: 1},
            aggregate_value_cap=credits,
            forbidden_fields=[],
            recipient_domain=request.merchant_domain,
        )
    except ValidationError as exc:
        # Beyond the Numeric(20, 8) budget column: more whole digits than any
        # wallet balance holds, or an exchange rate finer than 8 decimals.
        raise PermitError("acp_permit_bounds_invalid") from exc
    # Reject a known provider refusal before minting or claiming dispatch.
    # This check only applies to new payments, after stored intent replay.
    if not StripeIntegration.valid_acp_amount(total_minor):
        raise PermitError("invalid_acp_charge_amount")
    return bounds


class _ReceiptCommitUncertain(RuntimeError):
    """A settlement may already exist. Never compensate this reservation."""


async def _commit_checkout_receipt(
    record_id: str,
    issue: Callable[[AsyncSession], Awaitable[ReceiptResponse]],
) -> ReceiptResponse:
    """Share one transaction across receipt checks, signing and insertion.

    Only the receipt restarts on contention. The charge, charge checkpoint and
    signed audit event have all completed before this transaction starts.
    """
    factory = get_session_factory()
    commit_attempted = False

    async def write_once() -> ReceiptResponse:
        nonlocal commit_attempted
        async with factory() as session:
            receipt = await issue(session)
            # Sticky across retries. A later error before commit cannot prove
            # that an earlier ambiguous commit rolled back.
            commit_attempted = True
            await session.commit()
            return receipt

    try:
        return cast(
            ReceiptResponse,
            await run_with_write_conflict_retry(
                write_once,
                on_exhausted=lambda exc: ReceiptWriteContendedError(
                    "receipt_write_contended"
                ),
            ),
        )
    except Exception as write_error:
        if not commit_attempted:
            raise
        # Recheck the durable link in a new transaction. A failed lookup,
        # a temporarily missing row or an unverifiable receipt cannot prove
        # that releasing the reservation is safe.
        try:
            existing = await get_receipt_service().get_receipt_by_idempotency_record_id(
                record_id
            )
            if existing is None:
                raise _ReceiptCommitUncertain from write_error
            async with factory() as session:
                adopted = await issue(session)
                if adopted.receipt_id != existing.receipt_id:
                    raise _ReceiptCommitUncertain from write_error
                return adopted
        except _ReceiptCommitUncertain:
            raise
        except Exception as recovery_error:
            raise _ReceiptCommitUncertain from recovery_error


class ACPCommerceAdapter:
    """Executes ACP checkouts through the governed trust-plane loop."""

    @staticmethod
    def _idempotency_payload(
        request: ACPCheckoutRequest,
        *,
        sponsor_wallet_id: str,
        agent_wallet_id: str,
        key_id: str | None,
    ) -> dict[str, Any]:
        # Deliberately excludes spt_token: the credential must never be
        # persisted (not even hashed into a stored request identity), and a
        # merchant re-issuing a token for the same intent must still replay
        # the original settled checkout.
        return {
            "intent_id": request.intent_id,
            "sponsor_wallet_id": sponsor_wallet_id,
            "agent_wallet_id": agent_wallet_id,
            "key_id": key_id,
            "merchant_domain": request.merchant_domain,
            "client_total": request.client_total,
            "line_items_digest": line_items_digest(request.line_items),
        }

    @staticmethod
    async def _abandon_intent(
        *, agent_wallet_id: str, intent_id: str, record_id: str
    ) -> None:
        # Only an owner that never crossed the dispatch boundary is releasable.
        await get_idempotency_service().abandon(
            wallet_id=agent_wallet_id,
            endpoint=ACP_CHECKOUT_ENDPOINT,
            idempotency_key=intent_id,
            expected_record_id=record_id,
        )

    @staticmethod
    async def _cancel_unsettled_charge(
        charge: dict[str, Any],
        *,
        order_id: str,
        stripe_idem_key: str,
    ) -> dict[str, Any]:
        """Best-effort cancel of a confirmed-but-not-settled PaymentIntent.

        Only a matching canceled PaymentIntent proves the reservation can
        be released. Keep all other results for review with the intent held.
        """
        payment_intent_id = charge.get("payment_intent_id")
        payment_status = charge.get("status")
        evidence: dict[str, Any] = {
            "stripe_payment_intent_id": payment_intent_id,
            "stripe_payment_status": payment_status,
        }
        if not payment_intent_id or (
            payment_status != "canceled"
            and payment_status not in _CANCELABLE_STRIPE_STATUSES
        ):
            evidence["payment_intent_cancel"] = "not_cancelable"
            return evidence
        received = charge.get("amount_received")
        verified_zero = type(received) is int and received == 0
        if payment_status == "canceled":
            evidence["payment_intent_cancel"] = (
                "canceled" if verified_zero else "cancel_unverified"
            )
            return evidence
        # A missing create field need not leave a cancelable intent open.
        # Only the matching cancellation response can then establish zero.
        # Never discard contrary evidence of a partial or malformed payment.
        if received is not None and not verified_zero:
            evidence["payment_intent_cancel"] = "cancel_unverified"
            return evidence
        try:
            canceled = await get_stripe_integration().cancel_payment_intent(
                payment_intent_id,
                # Deterministic per (wallet, intent), like the charge key, so
                # a crash-retried cancel replays instead of erroring.
                idempotency_key=f"{stripe_idem_key}:cancel",
            )
            evidence["payment_intent_cancel"] = (
                "canceled"
                if canceled.get("payment_intent_id") == payment_intent_id
                and canceled.get("status") == "canceled"
                and type(canceled.get("amount")) is int
                and canceled["amount"] == charge["amount"]
                and canceled.get("currency") == charge["currency"]
                and type(canceled.get("amount_received")) is int
                and canceled["amount_received"] == 0
                else "cancel_unverified"
            )
        except Exception:
            logger.error(
                "Failed to cancel unsettled PaymentIntent %s for order %s",
                payment_intent_id,
                order_id,
            )
            evidence["payment_intent_cancel"] = "cancel_failed"
        return evidence

    async def execute_checkout(
        self,
        request: ACPCheckoutRequest,
        *,
        sponsor_wallet_id: str,
        agent_wallet_id: str,
        key_id: str | None,
    ) -> ACPCheckoutResponse:
        """Reserve one checkout, dispatch once and record its settlement.

        The subject (agent) wallet must hold balance >= the derived credit
        budget: ``create_permit`` refuses otherwise
        (``permit_budget_exceeds_wallet_balance``), so callers must use a
        funded wallet. The wallet itself is never debited here — the permit
        reservation is the economic bound.

        Commit the dispatch claim with the reservation. Only a confirmed
        cancellation releases it after dispatch. Hold ambiguous attempts for
        review and recover verified receipts without another provider write.
        """
        # 1. Server-side total; the client-asserted number is checked for
        # exact equality and never trusted (checklist items 3 and 4).
        total_minor = derive_total_minor(request.line_items)
        if request.client_total != total_minor:
            raise ACPBridgeError("acp_total_mismatch")
        credits = total_minor_to_credits(total_minor)
        # Quantize to exactly two decimals so 50 cents renders as "0.50",
        # never "0.5": receipts and replays compare this string byte-for-byte.
        derived_total = str(
            (Decimal(total_minor) / Decimal("100")).quantize(Decimal("0.01"))
        )
        currency = request.line_items[0].currency
        order_id = f"acp-{request.intent_id}"
        stripe_idem_key = stripe_idempotency_key(order_id, agent_wallet_id)

        # 2. Idempotency on intent_id (checklist item 7): a repeated intent
        # replays the original result and must not reach the charge path.
        idem = get_idempotency_service()
        idem_payload = self._idempotency_payload(
            request,
            sponsor_wallet_id=sponsor_wallet_id,
            agent_wallet_id=agent_wallet_id,
            key_id=key_id,
        )
        receipt_request = {
            "intent_id": request.intent_id,
            "merchant_domain": request.merchant_domain,
            "line_items_digest": idem_payload["line_items_digest"],
            "client_total": request.client_total,
        }
        try:
            begun = await idem.begin_with_record(
                wallet_id=agent_wallet_id,
                endpoint=ACP_CHECKOUT_ENDPOINT,
                idempotency_key=request.intent_id,
                request_payload=idem_payload,
                operation_kind=ACP_PREPARING,
            )
        except IdempotencyConflictError as exc:
            raise ACPBridgeError("acp_intent_conflict") from exc
        except ACPSettlementPendingError as exc:
            raise ACPBridgeError("acp_intent_in_progress") from exc
        except IdempotencyInProgressError as exc:
            # A stale attempt may still be running. A signed receipt can
            # recover its exact result. Without one, only an owner that can
            # atomically prove it never acquired dispatch authority may retry.
            record = await idem.get_record(
                wallet_id=agent_wallet_id,
                endpoint=ACP_CHECKOUT_ENDPOINT,
                idempotency_key=request.intent_id,
            )
            if record is not None and record.request_hash != sha256_hex(idem_payload):
                raise ACPBridgeError("acp_intent_conflict") from exc
            stale = (
                record is not None
                and record.response_json is None
                and record.created_at
                < utc_now() - timedelta(seconds=_INTENT_STALE_SECONDS)
            )
            if not stale:
                raise ACPBridgeError("acp_intent_in_progress") from exc
            assert record is not None
            service = get_receipt_service()
            try:
                receipt = await service.get_receipt_by_idempotency_record_id(
                    record.record_id
                )
                if receipt is not None:
                    valid, _, verified = await service.verify_receipt(
                        receipt.receipt_id
                    )
            except Exception as lookup_error:
                # An unavailable receipt store cannot prove it is safe to retry.
                raise ACPBridgeError("acp_intent_in_progress") from lookup_error
            if receipt is not None:
                # Never turn a failed commit recheck into an unverified success
                # when the record becomes stale. Use the verified row itself.
                if (
                    not valid
                    or verified is None
                    or verified.receipt_id != receipt.receipt_id
                    or verified.idempotency_record_id != record.record_id
                    or (
                        record.response_reference is not None
                        and verified.permit_id != record.response_reference
                    )
                    or verified.wallet_id != agent_wallet_id
                    or verified.key_id != key_id
                    or verified.tool != ACP_CHECKOUT_TOOL
                    or verified.outcome != "success"
                    or not verified.audit_event_id
                    or verified.request_hash != sha256_hex(receipt_request)
                ):
                    raise ACPBridgeError("acp_intent_in_progress") from exc
                recovered = ACPCheckoutResponse(
                    order_id=order_id,
                    intent_id=request.intent_id,
                    permit_id=verified.permit_id,
                    receipt_id=verified.receipt_id,
                    audit_event_id=verified.audit_event_id,
                    derived_total=derived_total,
                    status="settled",
                )
                await idem.complete(
                    wallet_id=agent_wallet_id,
                    endpoint=ACP_CHECKOUT_ENDPOINT,
                    idempotency_key=request.intent_id,
                    expected_record_id=record.record_id,
                    response_reference=verified.receipt_id,
                    response_json=recovered.model_dump(mode="json"),
                    status_code=200,
                )
                return recovered
            # Never create from a charged, dispatched or unclassified legacy
            # owner. A stale-read race against a live worker is resolved in
            # the DELETE, which competes with the dispatch UPDATE.
            if record.operation_kind != ACP_PREPARING or not await idem.abandon(
                wallet_id=agent_wallet_id,
                endpoint=ACP_CHECKOUT_ENDPOINT,
                idempotency_key=request.intent_id,
                expected_record_id=record.record_id,
            ):
                raise ACPBridgeError("acp_intent_in_progress") from exc
            # Preserve the history of a safe takeover. Another worker may win
            # the next begin, so only attest to the release that committed.
            try:
                await record_audit_event(
                    event="acp_intent_recovered",
                    wallet_id=agent_wallet_id,
                    tool=ACP_CHECKOUT_TOOL,
                    endpoint=ACP_CHECKOUT_ENDPOINT,
                    key_id=key_id,
                    request_id=audit_request_id(order_id),
                    ok=True,
                    metadata={
                        "order_id": order_id,
                        "intent_id": request.intent_id,
                        "abandoned_record_id": record.record_id,
                        "operation_kind": record.operation_kind,
                    },
                )
            except Exception:
                logger.exception("Failed to record ACP takeover for order %s", order_id)
            try:
                begun = await idem.begin_with_record(
                    wallet_id=agent_wallet_id,
                    endpoint=ACP_CHECKOUT_ENDPOINT,
                    idempotency_key=request.intent_id,
                    request_payload=idem_payload,
                    operation_kind=ACP_PREPARING,
                )
            except IdempotencyConflictError as retry_exc:
                raise ACPBridgeError("acp_intent_conflict") from retry_exc
            except IdempotencyInProgressError as retry_exc:
                raise ACPBridgeError("acp_intent_in_progress") from retry_exc
        if begun.replay is not None:
            payload = begun.replay.response_json
            if not isinstance(payload, dict):
                raise ACPBridgeError("acp_intent_conflict")
            if begun.replay.status_code == 400 and payload.get("status") == "canceled":
                # Legacy or damaged cancellation rows cannot authorize a new
                # purchase. Never advise changing intent without signed proof.
                try:
                    async with get_session_factory()() as session:
                        proven = await idem.verify_acp_cancellation(
                            session,
                            wallet_id=agent_wallet_id,
                            record_id=begun.record_id,
                            permit_id=begun.replay.response_reference,
                            request_hash=begun.request_hash,
                            response=payload,
                        )
                except Exception as lookup_error:
                    raise ACPBridgeError("acp_intent_in_progress") from lookup_error
                if not proven:
                    raise ACPBridgeError("acp_intent_in_progress")
                raise ACPBridgeError("acp_spt_charge_failed")
            try:
                return ACPCheckoutResponse.model_validate(payload)
            except ValueError as exc:
                raise ACPBridgeError("acp_intent_conflict") from exc

        # A stored replay needs no credentials. A new checkout must have
        # a configured provider before it mints or reserves a permit.
        if not get_stripe_integration().checkout_configured():
            await self._abandon_intent(
                agent_wallet_id=agent_wallet_id,
                intent_id=request.intent_id,
                record_id=begun.record_id,
            )
            raise ACPBridgeError("payments_not_configured")

        # 3. Translate to PermitV2 bounds and mint the single-use permit.
        try:
            permit = await get_permit_service().create_permit(
                translate_to_permit_bounds(
                    request,
                    sponsor_wallet_id=sponsor_wallet_id,
                    agent_wallet_id=agent_wallet_id,
                    key_id=key_id,
                ),
                refresh_after_commit=False,
            )
        except PermitError as exc:
            await self._abandon_intent(
                agent_wallet_id=agent_wallet_id,
                intent_id=request.intent_id,
                record_id=begun.record_id,
            )
            raise ACPBridgeError(exc.reason) from exc

        # 4. The reservation and the transition out of pre-dispatch commit
        # together. If another preparer took over, roll back the reservation.
        async def claim_dispatch(session: AsyncSession) -> None:
            await idem.claim_acp_dispatch(
                session,
                wallet_id=agent_wallet_id,
                intent_id=request.intent_id,
                record_id=begun.record_id,
                permit_id=permit.permit_id,
            )

        try:
            validation = await get_permit_service().authorize_and_reserve(
                permit_id=permit.permit_id,
                wallet_id=agent_wallet_id,
                tool_name=ACP_CHECKOUT_TOOL,
                estimated_credits=credits,
                on_reserved=claim_dispatch,
                key_id=key_id,
                arguments={
                    "merchant_domain": request.merchant_domain,
                    "intent_id": request.intent_id,
                },
            )
        except IdempotencyInProgressError as exc:
            raise ACPBridgeError("acp_intent_in_progress") from exc
        except PermitError as exc:
            await self._abandon_intent(
                agent_wallet_id=agent_wallet_id,
                intent_id=request.intent_id,
                record_id=begun.record_id,
            )
            raise ACPBridgeError(exc.reason) from exc
        if not validation.allowed:
            await self._abandon_intent(
                agent_wallet_id=agent_wallet_id,
                intent_id=request.intent_id,
                record_id=begun.record_id,
            )
            raise ACPBridgeError(validation.reason or "acp_authorization_denied")

        # 5. Only verified cancellation proves no payment remains possible.
        async def _release_canceled(
            payment_intent_id: str, evidence: AuditEvent
        ) -> None:
            response = {
                "status": "canceled",
                "payment_intent_id": payment_intent_id,
                "amount_received": 0,
                "amount": total_minor,
                "currency": currency,
            }

            async def finish(session: AsyncSession) -> None:
                # Zero received means no debit or refund. Sign the refusal in
                # the release transaction so a rollback cannot leave a receipt.
                await get_receipt_service().create_receipt(
                    session=session,
                    prepared_signing_key_id=evidence.signature_key_id,
                    permit_id=permit.permit_id,
                    wallet_id=agent_wallet_id,
                    key_id=key_id,
                    tool=ACP_CHECKOUT_TOOL,
                    request_payload=idem_payload,
                    response_payload=response,
                    ledger_entry_id=None,
                    credits_authorized=credits,
                    credits_charged=Decimal("0"),
                    outcome="denied",
                    reason_code="acp_payment_canceled",
                    audit_event_id=evidence.event_id,
                    idempotency_record_id=begun.record_id,
                )
                await idem.complete_acp_cancellation(
                    session,
                    wallet_id=agent_wallet_id,
                    intent_id=request.intent_id,
                    record_id=begun.record_id,
                    permit_id=permit.permit_id,
                    request_hash=begun.request_hash,
                    response=response,
                )

            # The single-use permit was dispatched, so its call slot stays
            # consumed. Release only the budget and never delete the owner.
            await get_permit_service().release_budget(
                permit.permit_id,
                credits,
                caller=CallerIdentity.for_wallet(agent_wallet_id),
                on_released=finish,
            )

        async def _record_failure_evidence(
            event: str,
            failure: BaseException,
            extra_metadata: dict[str, Any] | None = None,
        ) -> AuditEvent | None:
            # A failure after the charge attempt may be hiding real money
            # movement: a transport failure (timeout/connection reset) can
            # land AFTER Stripe captured, and a definitively non-settled
            # status can still resolve later on Stripe's side. A confirmed
            # cancellation needs this signed link before the release. Other
            # failures keep the owner even when audit signing fails.
            try:
                return await record_audit_event(
                    event=event,
                    wallet_id=agent_wallet_id,
                    tool=ACP_CHECKOUT_TOOL,
                    endpoint=ACP_CHECKOUT_ENDPOINT,
                    key_id=key_id,
                    request_id=audit_request_id(order_id),
                    ok=False,
                    metadata={
                        "order_id": order_id,
                        "intent_id": request.intent_id,
                        "merchant_domain": request.merchant_domain,
                        "derived_total_minor": total_minor,
                        "currency": currency,
                        "stripe_idempotency_key": stripe_idem_key,
                        "idempotency_record_id": begun.record_id,
                        "permit_id": permit.permit_id,
                        "failure": type(failure).__name__,
                        **(extra_metadata or {}),
                    },
                )
            except Exception:
                # A chained provider exception may contain payment secrets.
                logger.error(
                    "Failed to record %s audit evidence for order %s",
                    event,
                    order_id,
                )
                return None

        async def _preserve_reference(payment_intent_id: str) -> None:
            # The guard stores a provider reference for reconciliation, never
            # proof of settlement. The audit path is independent of this write.
            try:
                await idem.preserve_acp_settlement(
                    wallet_id=agent_wallet_id,
                    intent_id=request.intent_id,
                    owner=begun,
                    permit_id=permit.permit_id,
                    payment_intent_id=payment_intent_id,
                )
            except Exception:
                logger.error("Failed to preserve ACP reference for %s", begun.record_id)

        # 6. Only the worker with the committed reservation can reach Stripe.
        charge_evidence: dict[str, Any] = {}
        try:
            charge = await get_stripe_integration().charge_shared_payment_token(
                spt_token=request.spt_token.get_secret_value(),
                amount_minor=total_minor,
                currency=currency,
                idempotency_key=stripe_idem_key,
            )
            reference = StripeIntegration.payment_intent_reference(
                charge.get("payment_intent_id")
            )
            status = charge.get("status")
            if not isinstance(status, str) or status not in _KNOWN_STRIPE_STATUSES:
                status = None
            if (
                reference is None
                or status is None
                or type(charge.get("amount")) is not int
                or charge["amount"] != total_minor
                or charge.get("currency") != currency
                or (
                    status in _SETTLED_STRIPE_STATUSES
                    and (
                        type(charge.get("amount_received")) is not int
                        or charge["amount_received"] != total_minor
                    )
                )
            ):
                if reference is not None:
                    await _preserve_reference(reference)
                charge_evidence = {
                    "stripe_payment_intent_id": reference,
                    "stripe_payment_status": status,
                }
                raise RuntimeError("acp_spt_settlement_mismatch")
            if status not in _SETTLED_STRIPE_STATUSES:
                await _preserve_reference(reference)
                charge_evidence = await self._cancel_unsettled_charge(
                    charge,
                    order_id=order_id,
                    stripe_idem_key=stripe_idem_key,
                )
                raise RuntimeError("acp_spt_not_settled")
        except Exception as exc:
            # A failed confirmation can carry an intent even without a
            # charge response. Its id never authorizes a release or retry.
            attached = StripeIntegration.payment_intent_reference(exc)
            if attached is not None:
                await _preserve_reference(attached)
                charge_evidence["stripe_payment_intent_id"] = attached
            failure_event = await _record_failure_evidence(
                "acp_checkout_charge_failed", exc, charge_evidence
            )
            if charge_evidence.get("payment_intent_cancel") == "canceled":
                if (
                    not failure_event
                    or not failure_event.signature
                    or not failure_event.signature_key_id
                ):
                    raise ACPBridgeError("acp_intent_in_progress") from exc
                try:
                    await _release_canceled(
                        charge_evidence["stripe_payment_intent_id"], failure_event
                    )
                except Exception as release_error:
                    # An uncertain database commit may already have persisted
                    # cancellation. Replay reads the owner without re-sending.
                    await _record_failure_evidence(
                        "acp_cancel_checkpoint_failed", release_error, charge_evidence
                    )
                    raise ACPBridgeError("acp_intent_in_progress") from release_error
                raise ACPBridgeError("acp_spt_charge_failed") from exc
            raise ACPBridgeError("acp_intent_in_progress") from exc

        # 6b. Mark the charge landed IMMEDIATELY after successful settlement.
        # The dispatch claim already prevents re-entry if this write fails.
        try:
            await idem.mark_charged(
                wallet_id=agent_wallet_id,
                endpoint=ACP_CHECKOUT_ENDPOINT,
                idempotency_key=request.intent_id,
                expected_record_id=begun.record_id,
                ledger_entry_id=charge["payment_intent_id"],
            )
        except Exception as exc:
            # Settlement already happened. Never roll back or finalize a
            # replacement owner's intent when our checkpoint lost its row.
            await _preserve_reference(charge["payment_intent_id"])
            await _record_failure_evidence(
                "acp_charge_owner_lost"
                if isinstance(exc, IdempotencyInProgressError)
                else "acp_charge_checkpoint_failed",
                exc,
                {
                    "stripe_payment_intent_id": charge.get("payment_intent_id"),
                    "stripe_payment_status": charge.get("status"),
                },
            )
            raise ACPBridgeError("acp_intent_in_progress") from exc

        try:
            # 7. Bind the order to the tamper-evident chain: the order id is
            # signed into the metadata (payload_hash → signature → chain
            # hash) and indexed via request_id for lookup.
            event = await record_audit_event(
                event="acp_checkout_settled",
                wallet_id=agent_wallet_id,
                tool=ACP_CHECKOUT_TOOL,
                endpoint=ACP_CHECKOUT_ENDPOINT,
                key_id=key_id,
                request_id=audit_request_id(order_id),
                ok=True,
                metadata={
                    "order_id": order_id,
                    "intent_id": request.intent_id,
                    "merchant_domain": request.merchant_domain,
                    "derived_total_minor": total_minor,
                    "derived_total": derived_total,
                    "currency": currency,
                    "credits": str(credits),
                    "permit_id": permit.permit_id,
                    "stripe_payment_intent_id": charge.get("payment_intent_id"),
                    "stripe_idempotency_key": stripe_idem_key,
                },
            )

            # 8. Signed receipt; ledger_entry_id is None because no real
            # ledger entry exists (the adapter never mints or debits
            # credits). The idempotency record link makes the receipt itself
            # replay-safe.
            async def issue_receipt(session: AsyncSession) -> ReceiptResponse:
                return await get_receipt_service().create_receipt(
                    session=session,
                    prepared_signing_key_id=event.signature_key_id,
                    permit_id=permit.permit_id,
                    wallet_id=agent_wallet_id,
                    key_id=key_id,
                    tool=ACP_CHECKOUT_TOOL,
                    request_payload=receipt_request,
                    response_payload={
                        "order_id": order_id,
                        "stripe_payment_intent_id": charge.get("payment_intent_id"),
                        "payment_status": charge.get("status"),
                        "derived_total": derived_total,
                        "currency": currency,
                    },
                    ledger_entry_id=None,
                    credits_authorized=credits,
                    credits_charged=credits,
                    outcome="success",
                    audit_event_id=event.event_id,
                    idempotency_record_id=begun.record_id,
                )

            receipt = await _commit_checkout_receipt(begun.record_id, issue_receipt)

        except _ReceiptCommitUncertain as exc:
            # Keep both the charged intent and its reservation. The existing
            # stale-intent recovery path can later verify and complete it.
            await _record_failure_evidence("acp_receipt_commit_uncertain", exc)
            raise ACPBridgeError("acp_intent_in_progress") from exc
        except Exception as exc:
            # The payment landed. A terminal refusal here would invite a
            # second purchase under another intent.
            await _record_failure_evidence("acp_settlement_record_failed", exc)
            raise ACPBridgeError("acp_intent_in_progress") from exc

        response = ACPCheckoutResponse(
            order_id=order_id,
            intent_id=request.intent_id,
            permit_id=permit.permit_id,
            receipt_id=receipt.receipt_id,
            audit_event_id=event.event_id,
            derived_total=derived_total,
            status="settled",
        )
        # 9. Complete the intent's idempotency record so a replayed intent_id
        # returns this exact result without charging again. A failed
        # completion can be recovered directly from the signed receipt.
        await idem.complete(
            wallet_id=agent_wallet_id,
            endpoint=ACP_CHECKOUT_ENDPOINT,
            idempotency_key=request.intent_id,
            expected_record_id=begun.record_id,
            response_reference=receipt.receipt_id,
            response_json=response.model_dump(mode="json"),
            status_code=200,
        )
        return response


_adapter: ACPCommerceAdapter | None = None


def get_acp_commerce_adapter() -> ACPCommerceAdapter:
    global _adapter
    if _adapter is None:
        _adapter = ACPCommerceAdapter()
    return _adapter
