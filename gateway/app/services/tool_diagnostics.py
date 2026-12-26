"""Read-only, caller-scoped snapshots for governed tool responses.

The snapshot is current and unsigned. Only the linked receipt records the
immutable decision. In particular, dispatch means AMW claimed the send,
not that the provider performed the effect.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from fastapi import Request

from app.core.auth import AuthContext
from app.core.config import (
    DuplicateGuardMode,
    effective_duplicate_guard_mode,
    get_settings,
)
from app.core.reason_codes import REFUSAL_REASON_CODES
from app.core.time import to_naive_utc, utc_now
from app.db.database import get_session_factory
from app.db.models import McpDispatchAttemptModel, PermitModel, WalletModel
from app.services.mcp_dispatch_attempts import governed_tool_is_read_only
from app.services.permits import get_permit_service
from app.services.service_registry import get_service_registry

logger = logging.getLogger(__name__)

# Only sanitized gateway messages are mapped. Unknown strings, including any
# caller or tool text, cannot become new machine-readable error codes.
_MESSAGES = {
    "Tool not found": "tool_not_found",
    "Tool not executable": "tool_not_executable",
    "Permission denied": "permission_denied",
    "Invalid params": "invalid_params",
    "Invalid request": "invalid_request",
    "Missing tool name": "tool_name_required",
    "Missing wallet_id in mcpContext": "wallet_id_required",
    "Missing wallet_id": "wallet_id_required",
}
# These reasons alone cannot establish that the tool had no effect. A
# compensated AMW debit says nothing about the provider's operation.
_RECONCILE_REASONS = frozenset(
    {
        "delivery_uncertain",
        "tool_execution_failed",
        "upstream_returned_error",
        "response_rejected",
        "failed_refunded",
        "refund_failed",
    }
)
_TRANSPORT_REASONS = frozenset(
    {
        "internal_error",
        "invalid_idempotency_key",
        "idempotency_in_progress",
        "permit_required",
        "human_approval_pending",
        "human_approval_unavailable",
        "jev_risk_review_required",
        "quote_already_consumed",
        "quote_expired",
        "quote_invalid",
        "quote_not_found",
        "quote_tool_mismatch",
        "quote_wallet_mismatch",
        "invalid_permit_reference",
        "permit_reference_conflict",
        "upstream_error",
        "ledger_write_contended",
        "audit_chain_head_contention",
        "receipt_write_contended",
        "permit_write_contended",
        "signing_key_unavailable",
        "receipt_write_contended_after_effects",
        "audit_chain_contended_after_effects",
        "tool_call_refused",
    }
)


def diagnostics_requested(request: Request | None) -> bool:
    return request is not None and request.headers.get("x-amw-diagnostics") == "1"


def reason_code(message: str | None) -> str | None:
    if message is None:
        return None
    if not isinstance(message, str):
        return "tool_call_refused"
    bare = message.partition(":")[0].strip()
    if bare in REFUSAL_REASON_CODES or bare in _TRANSPORT_REASONS:
        return bare
    if bare in _MESSAGES.values():
        return bare
    return _MESSAGES.get(bare, "tool_call_refused")


def guard_snapshot(
    permit: PermitModel | None,
    *,
    remote: bool,
    tool_name: str,
    honors_idempotency_key: bool | None = None,
) -> dict[str, Any]:
    settings = get_settings()
    configured = DuplicateGuardMode(settings.MCP_UPSTREAM_DUPLICATE_GUARD).value
    enabled = remote and not (permit and permit.allow_identical_repeats)
    effective = DuplicateGuardMode.OFF
    if enabled:
        effective = effective_duplicate_guard_mode(
            configured,
            honors_idempotency_key,
            read_only=governed_tool_is_read_only(tool_name),
            overrides_raw=settings.MCP_UPSTREAM_DUPLICATE_GUARD_OVERRIDES,
            tool_name=tool_name,
        )
    window = permit.repeat_window_seconds if permit else None
    return {
        "configured": configured,
        "effective": effective.value,
        "window_seconds": (
            settings.MCP_UPSTREAM_DUPLICATE_WINDOW_SECONDS if window is None else window
        )
        if enabled
        else None,
    }


def permit_snapshot(permit: PermitModel | None) -> dict[str, Any] | None:
    if permit is None:
        return None
    status = permit.status
    if status == "active" and to_naive_utc(permit.expires_at) <= utc_now():
        status = "expired"
    return {
        "permit_id": permit.permit_id,
        "status": status,
        "remaining_credits": str(permit.max_credits - permit.spent_credits),
        "expires_at": to_naive_utc(permit.expires_at).isoformat() + "Z",
    }


def wallet_snapshot(wallet: WalletModel | None) -> dict[str, Any] | None:
    if wallet is None:
        return None
    frozen = wallet.status == "frozen"
    return {
        "balance": str(wallet.balance),
        "status": wallet.status,
        "frozen": frozen,
        "freeze_reason": (wallet.freeze_reason or "wallet_frozen") if frozen else None,
    }


def _describe_execution(
    result: dict[str, Any],
    receipt: dict[str, Any],
    attempt: McpDispatchAttemptModel | None,
) -> None:
    if attempt:
        http_code = re.fullmatch(
            r"upstream_http_([45][0-9]{2})", attempt.error_code or ""
        )
        if http_code:
            result["upstream_http_status"] = int(http_code.group(1))
        result["dispatch_count"] = int(attempt.dispatched_at is not None)
        if attempt.dispatched_at is not None:
            result["acknowledgement"] = {
                "kind": "dispatch_claim",
                "attempt_id": attempt.attempt_id,
                "claimed_at": to_naive_utc(attempt.dispatched_at).isoformat() + "Z",
                "state": attempt.state,
            }
    elif receipt.get("dispatch_attempt_id"):
        # An unverified or missing link must never be presented as zero.
        result["dispatch_count"] = None
    elif (
        receipt.get("outcome") == "success"
        or receipt.get("reason_code") == "tool_execution_failed"
    ):
        result["dispatch_count"] = 1
        result["acknowledgement"] = {
            "kind": "local_execution",
            "receipt_id": receipt["receipt_id"],
        }
    elif receipt.get("outcome") in {"denied", "insufficient_funds"}:
        result["dispatch_count"] = 0


async def invocation_diagnostics(
    auth: AuthContext,
    *,
    tool: str,
    permit_id: str | None,
    data: dict[str, Any],
    message: str | None = None,
) -> dict[str, Any]:
    """A bounded diagnostic read must never replace a completed response."""
    raw_receipt = data.get("receipt")
    receipt = raw_receipt if isinstance(raw_receipt, dict) else {}
    code = reason_code(receipt.get("reason_code") or data.get("reason_code") or message)
    result: dict[str, Any] = {
        "reason_code": code,
        "snapshot": "current",
        "wallet": None,
        "permit": None,
        "duplicate_guard": None,
        "dispatch_count": None,
        "acknowledgement": None,
        "upstream_http_status": None,
    }
    # Emit the same advice on replay and when the optional database snapshot
    # is unavailable. Never convert a missing dispatch link into a retry grant.
    if code in _RECONCILE_REASONS:
        result["remediation"] = {
            "type": "reconcile_before_retry",
            "detail": (
                "Do not resend automatically. An AMW credit refund cannot undo "
                "a tool action. Reconcile the original operation with the tool. "
                "Before authorizing a replacement, verify that the original "
                "had no effect and cannot still complete."
            ),
        }
    elif (
        code
        in {
            "permit_required",
            "tool_not_found",
            "tool_not_executable",
            "wallet_id_required",
            "invalid_params",
            "tool_name_required",
            "invalid_permit_reference",
            "permit_reference_conflict",
            "human_approval_pending",
            "human_approval_unavailable",
        }
        or code in REFUSAL_REASON_CODES
    ):
        result["dispatch_count"] = 0
    wallet_id = auth.wallet_id
    if not wallet_id:
        return result
    try:
        async with asyncio.timeout(2), get_session_factory()() as session:
            result["wallet"] = wallet_snapshot(
                await session.get(WalletModel, wallet_id)
            )
            permit = None
            target = receipt.get("permit_id") or permit_id
            # A rejected origin/key must not trigger permit evaluation, even
            # via a diagnostic read after the primary admission gate.
            if (
                isinstance(target, str)
                and target
                and (receipt or tool not in get_settings().MCP_INTENT_POLICIES)
                and code
                not in {
                    "agent_origin_unverified",
                    "key_tool_not_allowed",
                    "wallet_access_denied",
                    "demo_tool_not_allowed",
                }
                and not (code or "").startswith(("intent_", "iga_"))
            ):
                check = await get_permit_service().validate_replay_access(
                    permit_id=target,
                    wallet_id=wallet_id,
                    key_id=auth.key_id,
                    tool_name=tool,
                    session=session,
                )
                if check.allowed:
                    permit = check.permit
            result["permit"] = permit_snapshot(permit)
            attempt = None
            if (
                receipt
                and receipt.get("wallet_id") == wallet_id
                and receipt.get("key_id") == auth.key_id
            ):
                if receipt.get("dispatch_attempt_id"):
                    linked = await session.get(
                        McpDispatchAttemptModel, receipt["dispatch_attempt_id"]
                    )
                    if (
                        linked is not None
                        and linked.wallet_id == wallet_id
                        and linked.key_id == auth.key_id
                        and linked.permit_id == target
                        and linked.public_tool_id == tool
                        and linked.request_hash == receipt.get("request_hash")
                    ):
                        attempt = linked
                _describe_execution(result, receipt, attempt)
            registry = get_service_registry()
            service = registry.get_local(tool) if permit else None
            contract = registry.get_tool_contract(tool) if tool else None
            # Linked attempt snapshot wins even when unknown (None). Live
            # contract is only for diagnostics without a prepare-time row.
            honors = None
            if attempt is not None:
                honors = attempt.honors_idempotency_key
            elif contract is not None:
                honors = contract.honors_idempotency_key
            result["duplicate_guard"] = guard_snapshot(
                permit,
                tool_name=tool,
                remote=attempt is not None
                or bool(service and service.get("execution_backend") == "upstream_mcp"),
                honors_idempotency_key=honors,
            )
            if not permit:
                result["duplicate_guard"].update(effective=None, window_seconds=None)
    except Exception:
        logger.warning("mcp_diagnostic_snapshot_unavailable")
        result["snapshot"] = "unavailable"
    return result
