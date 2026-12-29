"""
MCP Router
==========

Governed MCP proxy for the agent trust plane (permits, metering, receipts).

Provides:
- /mcp/tools.json - MCP manifest discovery
- /mcp/messages - JSON-RPC message handling

This enables agents to:
1. Discover ops-registered tools via tools.json
2. Invoke tools under permit + wallet metering + signed receipts

There is no SSE transport. The governed surface is the HTTP/JSON-RPC tools
subset only.
"""

import asyncio
import inspect
import json
import logging
import math
import re
import unicodedata
import uuid
from collections.abc import Callable, Coroutine
from contextlib import nullcontext
from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import Any, NoReturn
from weakref import WeakValueDictionary

from anyio import CancelScope
from fastapi import APIRouter, Depends, HTTPException, Request, Query, Response
from fastapi.responses import JSONResponse
from pydantic import AliasChoices, BaseModel, Field, model_validator
from sqlalchemy.exc import IntegrityError

from ..audit.idempotency_digest import idempotency_key_audit_digest
from ..audit.lightweight import record_audit
from ..policy.decisions import audit_chain_wallet_for_event
from ..middleware.refusal_audit import invocation_audit, note_refusal
from ..core.config import DuplicateGuardMode, get_settings
from ..core.time import to_naive_utc, utc_now
from ..core.reason_codes import REFUSAL_REASON_CODES, is_refusal_reason_code
from ..policy.jev_guard import evaluate_jev_guard
from ..services.jev_guard_metadata import (
    jev_audit_id,
    load_jev_guard_metadata,
    load_legacy_jev_escalation,
)
from ..core.auth import (
    AuthContext,
    get_auth_context,
    reject_anonymous_production_catalog,
)
from ..core.oidc_iga import (
    EnterprisePrincipal,
    IGAUseReservation,
    IGAError,
    enforce_tool_call,
    is_iga_issuer_token,
    parse_enterprise_token,
    release_tool_use,
)
from ..trust import (
    AuditChainContendedError,
    AuditEventConflictError,
    GovernedRequest,
    RefundReconciliationContendedError,
)
from ..services.billing_engine import (
    LedgerOperationConflictError,
    LedgerWriteContendedError,
)
from ..services.ownership import CallerIdentity
from ..services.intents import verify_intent, IntentError, VerifiedIntent
from ..services.operation_binding import (
    OperationBindingError,
    operation_projection,
    upstream_arguments,
)
from ..services.service_registry import get_service_registry
from ..services.action_permits import (
    action_execution_identity,
    canonical_action_payload,
    validate_action_request,
)
from ..db.database import get_session_factory
from ..db.models import McpDispatchAttemptModel, PermitModel
from ..services.mcp_replay import (
    receipt_response_payload as _receipt_response_payload,
    stable_receipt_reason as _stable_receipt_reason,
    governed_error_payload as _governed_error_payload,
)
from ..services.mcp_generator import get_mcp_generator
from ..services.tool_diagnostics import diagnostics_requested, invocation_diagnostics
from ..services.demo_tenant import DEMO_TENANT_LABEL, DEMO_TOOL
from ..services.dogfood_tool import sync_dogfood_tool_registration
from ..services.mcp_phase9_tools import sync_proof_surface_mcp_registration
from ..services.partner_echo_tool import sync_partner_echo_tool_registration
from ..services.tool_arguments import argument_violations
from ..services.mcp_dispatch_attempts import (
    INTENT_ID_REUSED_REASON_CODE,
    DispatchAttemptConflictError,
    DispatchClaimUnavailableError,
    DispatchIntentRejectedError,
    DispatchPrepareCommitUncertainError,
    DispatchPrepareRolledBackError,
    DispatchResultRejectedError,
    DispatchResultTooLargeError,
    IntentIdCrossKeyReplay,
    McpDispatchAttemptService,
    assert_stored_intent_id_matches,
    classify_intent_binding,
    find_intent_binding,
    get_mcp_dispatch_attempt_service,
)
from ..services.mcp_dispatch_reconciliation import (
    get_mcp_dispatch_reconciliation_service,
)
from ..services.forwarded_idempotency_key import (
    derive_forwarded_idempotency_key,
    forwarded_idempotency_key_hash,
)
from ..services.upstream_mcp import (
    UpstreamMcpDeliveryUncertainError,
    UpstreamMcpDispatchClaimUnavailableError,
    UpstreamMcpPreDispatchError,
    UpstreamMcpResponseRejectedError,
    UpstreamMcpReturnedError,
    is_demo_echo_registered,
)
from ..schemas.billing import InsufficientFundsResponse, LedgerEntry, ServiceCategory

# Spine primitives are consumed through the trust-plane facade so the governed
# invocation path depends on the product core by its public boundary.
from ..trust import (
    APPROVAL_STATUS_APPROVED,
    APPROVAL_STATUS_PENDING,
    QUOTE_REASON_CONSUMED,
    GOVERNED_MCP_IDEMPOTENCY_ENDPOINT,
    AgentMoney,
    ApprovalCheck,
    IdempotencyService,
    GovernedRequestInvalid,
    ToolArgumentsInvalid,
    HumanApprovalError,
    HumanApprovalUnavailableError,
    IdempotencyBegin,
    IdempotencyConflictError,
    IdempotencyInProgressError,
    IdempotencyReplay,
    InvalidIdempotencyKeyError,
    InvalidIntentIdError,
    decode_idempotency_key_header,
    McpGovernedAdapter,
    PermitValidation,
    PermitWriteContendedError,
    PermitError,
    PermitReservationRolledBackError,
    PolicyDecision,
    ReceiptWriteContendedError,
    SigningKeyUnavailableError,
    evaluate_tool_invocation,
    evaluate_wallet_policy,
    get_agent_money,
    get_human_approval_service,
    get_idempotency_service,
    charge_units_for,
    extract_recipient_identity,
    get_permit_service,
    get_quote_service,
    get_receipt_service,
    get_signing_key_service,
    permit_constraints_snapshot,
    recipient_binding_matches,
    record_audit_event,
    get_refund_reconciliation_service,
    resolve_client_idempotency_key,
    sha256_hex,
    tool_price,
    validate_tools_call_params,
    wallet_human_approval_required,
)

logger = logging.getLogger(__name__)
settings = get_settings()

router = APIRouter(prefix="/mcp", tags=["MCP"])

# The MCP transport drives the governed pipeline through the protocol-neutral
# adapter seam. The adapter delegates to _execute_registered_tool below, so
# there is exactly one governance implementation.
_mcp_adapter = McpGovernedAdapter()


async def _is_demo_wallet(wallet_id: str) -> bool:
    from app.db.models import WalletModel

    async with get_session_factory()() as session:
        wallet = await session.get(WalletModel, wallet_id)
    return getattr(wallet, "tenant", None) == DEMO_TENANT_LABEL


def _ensure_local_mcp_tools_registered() -> None:
    """Align local MCP tools with proof-surface + dogfood flags (lazy + flag flips)."""
    sync_proof_surface_mcp_registration()
    sync_dogfood_tool_registration()
    sync_partner_echo_tool_registration()


async def build_mcp_tools_manifest(
    category: ServiceCategory | None = None,
) -> dict[str, Any]:
    """Build the canonical MCP tools manifest for all public discovery routes."""
    _ensure_local_mcp_tools_registered()
    generator = get_mcp_generator()
    return await generator.generate_tools_json_async(category=category)


class ToolExecutionError(RuntimeError):
    """Raised after a dispatched tool fails and compensation is complete."""


class GovernedToolError(RuntimeError):
    """Terminal governed-call error that can carry a signed receipt."""

    def __init__(
        self,
        reason: str,
        *,
        receipt: dict[str, Any] | None = None,
        extra_data: dict[str, Any] | None = None,
        status_code: int = 500,
        jsonrpc_code: int = -32603,
        tool_originated: bool = False,
    ) -> None:
        super().__init__(reason)
        self.receipt = receipt
        self.extra_data = extra_data or {}
        self.status_code = status_code
        self.jsonrpc_code = jsonrpc_code
        # True when ``reason`` is a tool's own exception text rather than a
        # gateway-chosen reason code; public surfaces must not echo it.
        self.tool_originated = tool_originated


class ToolPermissionDenied(PermissionError):
    """Permission denial that may carry a signed receipt for governed calls.

    ``details`` carries the evaluated constraint behind the denial — the
    budget that was short, the limit that was hit — so the caller can act on
    the refusal instead of only retrying it.
    """

    def __init__(
        self,
        reason: str,
        receipt: dict[str, Any] | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(reason)
        self.receipt = receipt
        self.details = details or {}
        self.status_code = 403
        self.jsonrpc_code = -32003


class OriginDenied(ToolPermissionDenied):
    """Stop before the action-denial receipt path can inspect a permit."""


def _intent_header(request: Request | None) -> str | None:
    values = request.headers.getlist("X-AMW-Intent") if request else []
    if not values:
        return None
    # Invalid encoding is rejected by verify_intent. Never choose between
    # multiple credentials or put a raw signed grant into the request hash.
    return values[0] if len(values) == 1 else "!"


class HumanApprovalPendingSignal(RuntimeError):
    """Governed invoke paused on a retryable human-approval condition.

    Not a terminal outcome: no receipt exists, nothing was charged, and the
    caller's idempotency key was released — the same invoke (same body, same
    key) should be retried once the approval is decided (or, for
    ``human_approval_unavailable``, once Sentinel is reachable again).
    """

    jsonrpc_code = -32005

    def __init__(
        self,
        reason: str,
        *,
        data: dict[str, Any] | None = None,
        status_code: int = 202,
    ) -> None:
        super().__init__(reason)
        self.data = data or {}
        self.status_code = status_code


AUDIT_CHAIN_CONTENDED_AFTER_EFFECTS = "audit_chain_contended_after_effects"
RECEIPT_WRITE_CONTENDED_AFTER_EFFECTS = "receipt_write_contended_after_effects"


class TerminalRecordContendedError(RuntimeError):
    """A terminal record was lost to contention after the call had effects.

    The audit event or the receipt could not be written for a call that had
    already run or already moved the wallet. Both losses are deliberately
    non-retryable, and this type is what carries that: it is not a subclass of
    ``AuditChainContendedError`` or ``ReceiptWriteContendedError``, so neither
    the routers' ``-32005`` handlers nor the idempotency unwind in
    ``_execute_registered_tool`` can catch it and hand a charged caller a
    "retry".

    It exists because ``-32603``/``internal_error`` was the wrong answer, not
    because the outcome is knowable. ``-32603`` is this pipeline's *unclassified*
    channel -- `docs/failure-semantics.md` defines it as "a failure the pipeline
    did not classify" -- and these two sites are the opposite of unclassified:
    each caught a typed contention error, asked whether effects were committed,
    and chose non-retryability on purpose. Reporting a deliberated state through
    the unclassified channel left operators unable to separate it from a genuine
    bug without grepping correlation ids, and left a client free to read
    "internal error" as "try again", which with a *fresh* idempotency key runs
    and charges the call a second time.

    What the name claims is only the situation, never the outcome: effects are
    committed, no receipt exists, the record is counted for manual review, and
    the caller must not retry. Whether the tool's effect landed downstream stays
    exactly as unknowable as it was. This is therefore not wedge #2 -- that wedge
    turns an ambiguous outcome into a distinct *receipted* state, and the
    defining feature here is that no receipt could be written at all. It is the
    honest name for falling out of the receipted state machine.
    """

    jsonrpc_code = -32007
    status_code = 500

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _terminal_record_contended_data(reason: str) -> dict[str, Any]:
    """The machine-actionable body for a ``-32007``, shared by every surface.

    Shaped like the other remediation-carrying errors on this path so a client
    reads one convention: what went wrong, the specific reason code, and the
    one action that is correct.
    """
    return {
        "error": "manual_review_required",
        "reason_code": reason,
        "remediation": {
            "type": "reconcile_out_of_band",
            "detail": (
                "The call's effects are committed and no receipt was written. "
                "Do not retry with a new idempotency key: that would run and "
                "charge the call a second time. A governed record, where one "
                "was opened, stays held by the invocation that ran and answers "
                "idempotency_in_progress until an operator resolves it. This "
                "record is counted for manual review; reconcile from the "
                "ledger entry and the audit chain."
            ),
        },
    }


def _header_idempotency_key_sources(request: Request) -> list[tuple[str, object]]:
    """Every ``Idempotency-Key`` header the caller sent, in wire order.

    Each line is read as the UTF-8 the client wrote, and refused when it is
    not UTF-8, so a non-ASCII key equals the same key sent in the body and no
    two wire values alias to one key. A repeated header is two explicit
    sources: identical copies collapse to one key, differing copies are
    refused as a conflict rather than letting the first one silently win.
    """
    return [
        ("Idempotency-Key header", decode_idempotency_key_header(value))
        for value in request.headers.getlist("idempotency-key")
    ]


def _context_idempotency_key_sources(
    mcp_context: dict[str, Any],
) -> list[tuple[str, object]]:
    """The ``mcpContext.idempotency_key`` source when the body carries one.

    JSON ``null`` reads as absent, matching the ``str | None`` shape the
    typed ``McpContext`` schema has always declared for this member.
    """
    value = mcp_context.get("idempotency_key")
    if value is None:
        return []
    return [("mcpContext.idempotency_key", value)]


# Far above any legitimate MCP message, far below where Python 3.11's JSON
# parser starts raising RecursionError instead of returning a parse result.
# Shared with the standard endpoint so both transports refuse the same depth.
_MAX_JSON_NESTING_DEPTH = 100


# Matches a backslash and the byte after it. Inside a JSON string that pair is
# one escape; outside a string a backslash is not valid JSON at all.
_JSON_ESCAPE = re.compile(rb"\\.", re.DOTALL)
# Deletion table for bytes.translate: every byte except the four brackets.
_NOT_BRACKET = bytes(range(256)).translate(None, b"[]{}")


def _json_nesting_depth_exceeds(body: bytes, limit: int) -> bool:
    """True when raw JSON bytes nest deeper than ``limit`` outside strings.

    Every step before the final loop runs in C and in linear time: escapes are
    dropped with one ``re.sub`` (a fixed two-byte pattern, so no backtracking),
    the body is split on double quotes so the odd pieces, which are string
    contents, can be skipped, and ``bytes.translate`` keeps only bracket bytes.
    Only those reach the Python loop, and a body with ``limit`` or fewer
    openers returns at once. An unterminated string swallows the rest of the
    body. A backslash outside a string is not valid JSON; such a body is
    refused by the parser that runs next.
    """
    pieces = _JSON_ESCAPE.sub(b"", body).split(b'"')
    structural = b"".join(pieces[0::2]).translate(None, _NOT_BRACKET)
    if structural.count(b"[") + structural.count(b"{") <= limit:
        return False
    depth = 0
    for byte in structural:
        if byte in (0x7B, 0x5B):  # { or [
            depth += 1
            if depth > limit:
                return True
        else:  # } or ]
            depth = max(0, depth - 1)
    return False


def _mcp_body_limit() -> int:
    """Largest MCP request body, in bytes, both transports accept."""
    return int(get_settings().MCP_MAX_REQUEST_BODY_BYTES)


def _reject_non_finite_constant(token: str) -> Any:
    """``json.loads`` hook for the NaN and Infinity literals: refuse them."""
    raise ValueError(f"non-finite JSON number: {token}")


def _finite_float(token: str) -> float:
    """``json.loads`` hook for floats: refuse a literal that overflows to infinity."""
    value = float(token)
    if not math.isfinite(value):
        raise ValueError(f"non-finite JSON number: {token}")
    return value


def _loads_strict_json(raw: bytes) -> Any:
    """Parse a request body as RFC 8259 JSON, refusing what a reply could not carry.

    Python's parser accepts the NaN and Infinity literals and overflows 1e400
    to an infinite float; a JSON "\\ud800" escape decodes to a lone surrogate.
    Every JSON-RPC response echoes the request id and a result may echo
    arguments, and the response serializer refuses non-finite floats and
    cannot utf-8 encode a lone surrogate — after the tool has run and the
    wallet has been charged. Refusing them at parse time keeps that failure
    ahead of every side effect. Raises ValueError, which also covers a JSON
    syntax error and the decode error of a non-UTF-8 body.
    """
    body = json.loads(
        raw, parse_constant=_reject_non_finite_constant, parse_float=_finite_float
    )
    # Rehearse the encode the response will perform (ensure_ascii=False, then
    # utf-8) so an unpaired surrogate anywhere — id, arguments, keys — is a
    # refusal here rather than a 500 after the charge.
    try:
        json.dumps(body, ensure_ascii=False).encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("request JSON contains an unpaired surrogate") from exc
    return body


def _safe_jsonrpc_id(value: Any) -> str | int | float | None:
    """Echo a JSON-RPC ``id`` only when it is a shape the spec allows.

    Strings, numbers, and ``null`` come back as sent; anything else (an
    object, an array, a boolean) is replaced with ``null`` so a malformed id
    is neither echoed into the response nor stringified into audit records.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, (str, int, float)):
        return value
    return None


INTERNAL_ERROR_MESSAGE = "internal_error"

# A tool that ran and failed, with its debit refunded, is a classified outcome
# and shares the upstream failure code (docs/failure-semantics.md). -32603 is
# reserved for failures the pipeline did not classify.
TOOL_FAILURE_JSONRPC_CODE = -32006

# Public JSON-RPC messages are canned constants. Exception text is logged
# under a request id and never copied into the client payload.
_MCP_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_JSONRPC_PUBLIC_MESSAGES: dict[int, str] = {
    -32600: "Invalid Request",
    -32601: "Method not found",
    -32602: "Invalid params",
    -32603: INTERNAL_ERROR_MESSAGE,
    -32001: "Tool not found",
    -32002: "Tool not executable",
    -32003: "Permission denied",
    -32004: "insufficient_funds",
    -32005: "idempotency_in_progress",
    -32006: "upstream_error",
}
_PUBLIC_REASON_MESSAGES: dict[str, str] = {
    code: code
    for code in (
        *REFUSAL_REASON_CODES,
        "Missing tool name",
        "Missing wallet_id in mcpContext",
        "idempotency_key_required",
        "idempotency_in_progress",
        "invalid_idempotency_key",
        "jev_risk_review_required",
        "permit_required",
        "quote_already_consumed",
        "quote_expired",
        "quote_invalid",
        "quote_not_found",
        "quote_tool_mismatch",
        "quote_wallet_mismatch",
        "refund_reconciliation_resolution_invalid",
        "human_approval_pending",
        "human_approval_unavailable",
        "ledger_write_contended",
        "audit_chain_head_contention",
        "receipt_write_contended",
        "permit_write_contended",
        "signing_key_unavailable",
        "tool_execution_failed",
    )
}
_PUBLIC_MESSAGE_BY_EXC_TYPE: dict[type[BaseException], str] = {
    InvalidIdempotencyKeyError: "invalid_idempotency_key",
    GovernedRequestInvalid: "Invalid params",
    HumanApprovalPendingSignal: "human_approval_pending",
    IdempotencyInProgressError: "idempotency_in_progress",
    LedgerWriteContendedError: "ledger_write_contended",
    AuditChainContendedError: "audit_chain_head_contention",
    ReceiptWriteContendedError: "receipt_write_contended",
    PermitWriteContendedError: "permit_write_contended",
    SigningKeyUnavailableError: SigningKeyUnavailableError.reason,
    ToolPermissionDenied: "Permission denied",
    PermissionError: "Permission denied",
    ToolExecutionError: "tool_execution_failed",
}

# Refusal codes whose ``code: detail`` suffix is recognized on the denial
# path (a ToolPermissionDenied/PermissionError). ``permit_forbidden_field``
# is the one documented producer-controlled detail: the suffix names the entry
# of the permit's own forbidden-fields list that the caller's arguments hit
# (docs/denial-details.md), and the field name already travels in the denial's
# details payload and the server log. The wire always gets the bare reason
# code; the suffix never reaches the client. In particular a wrapped tool
# failure must never smuggle arbitrary tool output onto the wire by mimicking
# a ``code: detail`` prefix.
_REFUSAL_DETAIL_ALLOWLIST: frozenset[str] = frozenset({"permit_forbidden_field"})


def _mcp_request_id(request: Request) -> str:
    """Return a short correlation id from X-Request-ID, or a fresh uuid4 hex.

    The header is accepted only when it is short and charset-limited so a
    client cannot inject log or JSON delimiters through it.
    """
    raw = request.headers.get("x-request-id")
    if raw is not None and _MCP_REQUEST_ID_RE.fullmatch(raw):
        return raw
    return uuid.uuid4().hex


def _public_jsonrpc_message(exc: BaseException, *, code: int) -> str:
    """Client message for ``exc``: stable reason codes pass through, rest is canned.

    Governed denial reason codes (``delivery_uncertain``,
    ``permit_forbidden_field``, ...) are contract, not exception text:
    clients match them and receipts sign them. Every refusal code is
    answered bare (text before the first colon); a ``code: detail`` suffix
    never reaches the wire, even for a code in
    ``_REFUSAL_DETAIL_ALLOWLIST`` carried by a denial exception, so a
    wrapped tool failure can neither select the denial contract nor smuggle
    arbitrary tool output through it. Anything else that is not one of the
    fixed public strings below is replaced by a canned message and the
    original text stays server-side in the log.
    """
    if isinstance(exc, ToolExecutionError) or (
        isinstance(exc, GovernedToolError) and exc.tool_originated
    ):
        # A wrapped tool failure, classified by type before any text matching:
        # the tool's own text may mimic a refusal code or a denial prefix, and
        # must never select the message.
        return "tool_execution_failed"
    text = str(exc)
    canned = _PUBLIC_REASON_MESSAGES.get(text)
    if canned is not None:
        return canned
    if text.startswith("Invalid params"):
        return "Invalid params"
    if text.startswith("invalid_idempotency_key"):
        return "invalid_idempotency_key"
    if text.startswith("Tool not found"):
        return "Tool not found"
    if text.startswith("Tool not executable"):
        return "Tool not executable"
    if text.startswith("refund_failed"):
        return "refund_failed"
    if is_refusal_reason_code(text):
        bare_code = text.split(":", 1)[0].strip()
        if bare_code in _REFUSAL_DETAIL_ALLOWLIST and isinstance(exc, PermissionError):
            # Allowlisted detail stays server-side; the wire gets the fixed code.
            return bare_code
        return bare_code
    for exc_type, message in _PUBLIC_MESSAGE_BY_EXC_TYPE.items():
        if isinstance(exc, exc_type):
            return message
    return _JSONRPC_PUBLIC_MESSAGES.get(code, INTERNAL_ERROR_MESSAGE)


def _jsonrpc_error_response(
    request_id: str | int | float | None,
    code: int,
    message: str,
    data: dict[str, Any] | None = None,
) -> JSONResponse:
    """Build a JSON-RPC error. ``message`` must be a canned public string."""
    if code != -32603:
        note_refusal()
    error_payload: dict[str, Any] = {"code": code, "message": message}
    if data:
        error_payload["data"] = dict(data)
    return JSONResponse({"jsonrpc": "2.0", "id": request_id, "error": error_payload})


def _sanitize_log_message(value: object, limit: int = 500) -> str:
    """Make exception text safe for a single log line, capped at ``limit`` chars.

    Every ``Cc`` control character (which includes CR and LF) plus U+2028 and
    U+2029 is replaced with an escaped form or a space so a crafted message
    cannot inject log lines or break line-oriented collectors. Over-long
    messages are truncated with a ``...[truncated]`` suffix.
    """
    text = str(value)
    parts: list[str] = []
    for char in text:
        if char == "\n":
            parts.append("\\n")
        elif char == "\r":
            parts.append("\\r")
        elif char == "\t":
            parts.append("\\t")
        elif char in ("\u2028", "\u2029"):
            parts.append(" ")
        elif unicodedata.category(char) == "Cc":
            code_point = ord(char)
            if code_point < 0x100:
                parts.append(f"\\x{code_point:02x}")
            elif code_point < 0x10000:
                parts.append(f"\\u{code_point:04x}")
            else:
                parts.append(f"\\U{code_point:08x}")
        else:
            parts.append(char)
    sanitized = "".join(parts)
    if len(sanitized) > limit:
        return sanitized[:limit] + "...[truncated]"
    return sanitized


async def _public_jsonrpc_error(
    exc: BaseException,
    auth: AuthContext,
    params: dict[str, Any],
    *,
    request: Request,
    rpc_id: str | int | float | None,
    code: int,
    data: dict[str, Any] | None = None,
) -> JSONResponse:
    """Log ``str(exc)`` with a request id and return a public JSON-RPC error."""
    request_id = _mcp_request_id(request)
    logger.error(
        "mcp_jsonrpc_error surface=/mcp/messages request_id=%s code=%s class=%s error=%r",
        request_id,
        code,
        type(exc).__name__,
        _sanitize_log_message(exc),
    )
    payload_data = dict(data or {})
    payload_data["request_id"] = request_id
    message = _public_jsonrpc_message(exc, code=code)
    if diagnostics_requested(request):
        payload_data["diagnostics"] = await _message_diagnostics(
            auth, params, payload_data, message
        )
    return _jsonrpc_error_response(rpc_id, code, message, payload_data)


async def _message_diagnostics(
    auth: AuthContext,
    params: dict[str, Any],
    data: dict[str, Any],
    message: str | None = None,
) -> dict[str, Any]:
    context = params.get("mcpContext")
    name = params.get("name")
    return await invocation_diagnostics(
        auth,
        tool=name if isinstance(name, str) else "",
        permit_id=context.get("permit_id") if isinstance(context, dict) else None,
        data=data,
        message=message,
    )


class McpContext(BaseModel):
    """MCP execution context passed in tool calls."""

    wallet_id: str | None = Field(None, description="Wallet to charge for this call")
    request_path: str | None = Field(
        None, description="Optional request path for tracking"
    )
    permit_id: str | None = Field(None, description="Signed permit for governed calls")
    quote_id: str | None = Field(
        None, description="Signed price quote to charge against (locks the price)"
    )
    idempotency_key: str | None = Field(
        None, description="Replay key for governed calls"
    )
    intent_id: str | None = Field(
        None,
        description=(
            "Optional caller binding for cross-key at-most-once. When set, a "
            "second dispatch for the same intent under a different request key "
            "is caught."
        ),
    )


class ToolCallRequest(BaseModel):
    """MCP tool call request (tools/call method)."""

    name: str = Field(..., description="Tool name (service_id)")
    arguments: dict[str, Any] = Field(
        default_factory=dict, description="Tool arguments"
    )
    mcp_context: McpContext | None = Field(
        None,
        validation_alias=AliasChoices("mcp_context", "mcpContext"),
        description="Billing context",
    )

    @model_validator(mode="before")
    @classmethod
    def reject_duplicate_context(cls, data: Any) -> Any:
        if isinstance(data, dict) and "mcp_context" in data and "mcpContext" in data:
            raise ValueError("mcp_context and mcpContext cannot both be supplied")
        return data


class ToolCallResponse(BaseModel):
    """MCP tool call response."""

    content: list[dict[str, Any]]
    # MCP tool-result field names are camelCase on the wire.
    isError: bool = False  # noqa: N815
    structuredContent: dict[str, Any] | None = None  # noqa: N815
    receipt: dict[str, Any] | None = None
    permit_id: str | None = Field(default=None, exclude_if=lambda value: value is None)
    trace_id: str | None = Field(default=None, exclude_if=lambda value: value is None)
    diagnostics: dict[str, Any] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


@router.get(
    "/tools.json",
    name="MCP Tools Manifest",
    responses={401: {"description": "Missing credentials on production-like boots"}},
)
async def get_tools_json(
    request: Request,
    category: ServiceCategory | None = None,
) -> JSONResponse:
    """
    Return the MCP tools.json manifest.

    This is an HTTP mirror of tool metadata exposed by this project's
    governed tool surfaces. New integrations should invoke tools through
    the standard Streamable HTTP endpoint at POST /mcp and can obtain the
    same list via its ``tools/list`` method. Clients can also obtain the
    list by sending ``tools/list`` to the legacy ``/mcp/messages``
    endpoint; that endpoint does not implement the complete MCP
    initialization lifecycle.

    On production-like boots the catalog requires the same credentials as
    invoke. Local-compatible environments keep it anonymous for quickstart.

    Query Parameters:
        category: Optional service category filter

    Returns:
        MCP tools.json manifest with tool definitions
    """
    await reject_anonymous_production_catalog(request)
    manifest = await build_mcp_tools_manifest(category=category)
    return JSONResponse(content=manifest)


@router.post(
    "/messages",
    name="MCP JSON-RPC Messages",
    summary="Deprecated: legacy MCP JSON-RPC messages (use POST /mcp)",
    deprecated=True,
    description=(
        "Deprecated in favor of the standard MCP Streamable HTTP endpoint at "
        "POST /mcp. Legacy project JSON-RPC endpoint, kept for existing "
        "clients and the local proof scripts. It does not implement the "
        "standard MCP initialization lifecycle. Check `/.well-known/agent.json` before "
        "assuming the standard MCP Streamable HTTP endpoint at POST /mcp is "
        "available; both transports run the same governed permit→meter→receipt "
        "path when enabled."
    ),
)
async def handle_messages(
    request: Request,
    auth: AuthContext = Depends(get_auth_context),
    money: AgentMoney = Depends(get_agent_money),
) -> JSONResponse:
    """
    Handle MCP JSON-RPC messages.

    Supports:
    - tools/list: List available tools
    - tools/call: Execute a tool

    The request body is a JSON-RPC 2.0 request.
    """
    raw_body = await request.body()
    if len(raw_body) > _mcp_body_limit():
        raise HTTPException(status_code=413, detail="Request body too large")
    if _json_nesting_depth_exceeds(raw_body, _MAX_JSON_NESTING_DEPTH):
        # Python 3.11's parser raises RecursionError, not JSONDecodeError, on
        # deep nesting; the standard endpoint already pre-screens raw bytes.
        raise HTTPException(
            status_code=400,
            detail="Invalid JSON: nesting depth exceeds the supported limit",
        )
    try:
        body = _loads_strict_json(raw_body)
    except ValueError:
        # Malformed JSON, a non-UTF-8 body, a non-finite number, or an
        # unpaired surrogate: all are ValueErrors, and none may reach the
        # pipeline — the last two would fail the reply after the charge.
        raise HTTPException(status_code=400, detail="Invalid JSON")

    # The envelope is validated before any member is read. A body that parsed
    # but is not an object (``[]``, ``null``, a string, a number) used to reach
    # ``.get`` and surface as HTTP 500; it is a client error, answered with the
    # JSON-RPC invalid-request shape and a null id because no id can be
    # trusted from a non-object body.
    if not isinstance(body, dict):
        return _jsonrpc_error_response(
            None, -32600, "Invalid Request: JSON-RPC envelope must be an object"
        )
    request_id = _safe_jsonrpc_id(body.get("id"))
    # A version member that is present must be exactly "2.0": a "1.0" envelope
    # used to reach dispatch and execute a governed action. The member is not
    # required here — this route has always accepted version-less envelopes
    # and the standard endpoint is the strict transport — so only a stated,
    # wrong version is refused.
    if "jsonrpc" in body and body["jsonrpc"] != "2.0":
        return _jsonrpc_error_response(
            request_id, -32600, 'Invalid Request: jsonrpc must be "2.0"'
        )
    method = body.get("method")
    if not isinstance(method, str) or not method:
        return _jsonrpc_error_response(
            request_id, -32600, "Invalid Request: method must be a non-empty string"
        )
    params = body.get("params")
    if params is None:
        params = {}
    elif not isinstance(params, dict):
        # JSON-RPC allows positional params in general; this server's methods
        # take named params only, and ``[]`` must not turn into ``{}``.
        return _jsonrpc_error_response(
            request_id, -32602, "Invalid params: params must be an object"
        )

    if method == "tools/list":
        result = await _handle_tools_list(params)
        return JSONResponse(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": result,
            }
        )

    elif method == "tools/call":
        # Shape and replay-key validation run before the governed pipeline is
        # entered, so a refused request has minted, reserved, charged, and
        # dispatched nothing. The header and the body may both carry a key;
        # they must then agree, and a present-but-unusable value in either is
        # refused instead of the other source (or a generated key) winning.
        try:
            call_params = validate_tools_call_params(params)
            client_idempotency_key = resolve_client_idempotency_key(
                [
                    *_header_idempotency_key_sources(request),
                    *_context_idempotency_key_sources(call_params["mcpContext"]),
                ]
            )
        except InvalidIdempotencyKeyError as e:
            return await _public_jsonrpc_error(
                e,
                auth,
                params,
                request=request,
                rpc_id=request_id,
                code=-32602,
                data=e.as_error_data(),
            )
        except InvalidIntentIdError as e:
            return await _public_jsonrpc_error(
                e,
                auth,
                params,
                request=request,
                rpc_id=request_id,
                code=-32602,
                data=e.as_error_data(),
            )
        except GovernedRequestInvalid as e:
            return await _public_jsonrpc_error(
                e, auth, params, request=request, rpc_id=request_id, code=-32602
            )
        try:
            result = await _handle_tools_call(
                call_params,
                auth=auth,
                money=money,
                transport="jsonrpc",
                endpoint="/mcp/messages",
                request_id=str(request_id) if request_id is not None else None,
                idempotency_key=client_idempotency_key,
                request_payload=body,
                intent_header=_intent_header(request),
            )
            if diagnostics_requested(request):
                result["diagnostics"] = await _message_diagnostics(
                    auth, call_params, result
                )
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "result": result,
                }
            )
        except HumanApprovalPendingSignal as e:
            return await _public_jsonrpc_error(
                e,
                auth,
                params,
                request=request,
                rpc_id=request_id,
                code=e.jsonrpc_code,
                data=dict(e.data) if e.data else None,
            )
        except (
            IdempotencyInProgressError,
            LedgerWriteContendedError,
            AuditChainContendedError,
            ReceiptWriteContendedError,
            PermitWriteContendedError,
            SigningKeyUnavailableError,
        ) as e:
            # SigningKeyUnavailableError joins this family because it is only
            # raised before anything is begun or charged: retrying the same key
            # on a replica whose signing key can sign is safe.
            #
            # All five mean the same thing to a caller: nothing terminal was
            # recorded, retry the same idempotency key. -32005 is this
            # surface's retryable code. The public message is a canned string
            # per exception class so a client can distinguish "a winner is
            # mid-flight" from "the write lost its snapshot", "the audit chain
            # stayed busy", "the receipt insert did" or "the permit write did"
            # without any of them landing as internal_error, and without
            # exception text reaching the wire.
            #
            # Only a refusal that ran nothing reaches here as
            # AuditChainContendedError, ReceiptWriteContendedError or
            # PermitWriteContendedError: the sites that audit, receipt or
            # release budget AFTER the tool ran and was charged deliberately
            # re-raise their loss as a non-retryable type so a charged call is
            # never told to try again.
            #
            # PermitWriteContendedError is matched, not its PermitError base:
            # the base also carries permit_not_found,
            # dispatch_attempt_not_found and the budget denials, none of which
            # are retryable contention.
            return await _public_jsonrpc_error(
                e, auth, params, request=request, rpc_id=request_id, code=-32005
            )
        except TerminalRecordContendedError as e:
            # The same contention, on the other side of the charge. Its own
            # code so a client cannot read it as either neighbour: -32005 would
            # invite the retry that runs a paid call again, and -32603 would
            # bury a deliberated state in the unclassified channel. The reason
            # is a stable code and stays on the wire; the request id joins it
            # so the operator can find this log line from the client payload.
            terminal_request_id = _mcp_request_id(request)
            logger.error(
                "mcp_jsonrpc_error surface=/mcp/messages request_id=%s code=%s class=%s error=%r",
                terminal_request_id,
                e.jsonrpc_code,
                type(e).__name__,
                _sanitize_log_message(e),
            )
            terminal_data = _terminal_record_contended_data(e.reason)
            terminal_data["request_id"] = terminal_request_id
            if diagnostics_requested(request):
                terminal_data["diagnostics"] = await _message_diagnostics(
                    auth, call_params, terminal_data, e.reason
                )
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "error": {
                        "code": e.jsonrpc_code,
                        "message": e.reason,
                        "data": terminal_data,
                    },
                }
            )
        except ToolPermissionDenied as e:
            data: dict[str, Any] = {}
            if e.receipt:
                data["receipt"] = e.receipt
            if e.details:
                data["details"] = e.details
            return await _public_jsonrpc_error(
                e,
                auth,
                params,
                request=request,
                rpc_id=request_id,
                code=-32003,
                data=data or None,
            )
        except GovernedToolError as e:
            error_data = dict(e.extra_data)
            if e.receipt:
                error_data["receipt"] = e.receipt
            return await _public_jsonrpc_error(
                e,
                auth,
                params,
                request=request,
                rpc_id=request_id,
                code=e.jsonrpc_code,
                data=error_data or None,
            )
        except PermissionError as e:
            return await _public_jsonrpc_error(
                e, auth, params, request=request, rpc_id=request_id, code=-32003
            )
        except ToolExecutionError as e:
            # Legacy (unpermitted) tool failure: compensation is complete.
            # The tool's own error stays in the server log; the client gets
            # a canned message and a request id.
            return await _public_jsonrpc_error(
                e,
                auth,
                params,
                request=request,
                rpc_id=request_id,
                code=TOOL_FAILURE_JSONRPC_CODE,
            )
        except ToolArgumentsInvalid as e:
            return await _public_jsonrpc_error(
                e,
                auth,
                params,
                request=request,
                rpc_id=request_id,
                code=-32602,
                data=e.as_error_data(),
            )
        except InvalidIntentIdError as e:
            # Raised mid-execution for backend-unsupported intent_id (local
            # tools) as well as any other InvalidIntentIdError that escaped
            # normalize. Keep reason_code on the wire like the admission path.
            return await _public_jsonrpc_error(
                e,
                auth,
                params,
                request=request,
                rpc_id=request_id,
                code=-32602,
                data=e.as_error_data(),
            )
        except ValueError as e:
            code = _value_error_jsonrpc_code(str(e))
            if code is None:
                return JSONResponse(
                    {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "error": _internal_error(
                            e, surface="/mcp/messages", request_id=request_id
                        ),
                    }
                )
            return await _public_jsonrpc_error(
                e, auth, params, request=request, rpc_id=request_id, code=code
            )
        except Exception as e:
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "error": _internal_error(
                        e, surface="/mcp/messages", request_id=request_id
                    ),
                }
            )

    else:
        note_refusal()
        return JSONResponse(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {
                    "code": -32601,
                    "message": f"Method not found: {method}",
                },
            }
        )


async def _handle_tools_list(params: dict) -> dict:
    """Handle MCP tools/list request."""
    category = params.get("category")
    if isinstance(category, str) and category:
        try:
            category = ServiceCategory(category)
        except ValueError:
            category = None
    else:
        # A non-string filter is not a category; list everything rather than
        # let an unexpected shape reach the enum constructor.
        category = None

    manifest = await build_mcp_tools_manifest(category=category)
    return {"tools": manifest["tools"]}


def _legacy_mcp_idempotency_endpoints(
    *,
    endpoint: str,
    tool_name: str,
) -> tuple[str, ...]:
    """Return the pre-canonical MCP replay scopes, current transport first."""
    candidates = (
        endpoint,
        "/mcp/messages",
        f"/mcp/tools/{tool_name}/invoke",
    )
    return tuple(
        candidate
        for candidate in dict.fromkeys(candidates)
        if candidate != GOVERNED_MCP_IDEMPOTENCY_ENDPOINT
    )


async def _begin_governed_mcp_idempotency(
    *,
    idem: Any,
    wallet_id: str,
    idempotency_key: str,
    tool_name: str,
    endpoint: str,
    logical_request_payload: dict[str, Any],
    legacy_request_payload: dict[str, Any] | None,
    operation_kind: str,
    key_id: str | None = None,
    wait_timeout_seconds: float = 0.0,
) -> IdempotencyBegin:
    """Adopt a completed pre-canonical replay without creating a new identity.

    Before migration 026, governed MCP calls were keyed by their physical REST
    or JSON-RPC endpoint and hashed the raw transport payload. A canonical row
    must not be created while either legacy scope already owns the wallet/key:
    doing so could debit and dispatch the same historical action again.

    Only the current transport payload can be compared exactly. An existing row
    under the other transport is therefore a fail-closed conflict (or remains in
    progress) rather than an unsafe cross-transport guess. Migration 027 adds a
    database identity shared by old and current workers; the second lookup below
    adopts whichever row won a rolling-deployment insertion race.
    """
    historical_payload = legacy_request_payload or logical_request_payload

    async def resolve_existing() -> IdempotencyBegin | None:
        canonical = await idem.get_record(
            wallet_id=wallet_id,
            endpoint=GOVERNED_MCP_IDEMPOTENCY_ENDPOINT,
            idempotency_key=idempotency_key,
        )
        if canonical is not None:
            # A replacement permit changes the request hash. Check a signed
            # historical denial before applying the normal conflict rule.
            if get_settings().MCP_RELEASE_EFFECT_FREE_DENIALS:
                await idem.release_stored_denial(record=canonical, key_id=key_id)
            else:
                # Even with the general release policy off, a stored
                # permit_expired denial goes stale when the permit is
                # renewed: recheck that one reason against the permit
                # presented on this retry before replaying or conflicting.
                await idem.release_stale_permit_expired_denial(
                    record=canonical,
                    key_id=key_id,
                    presented_permit_id=logical_request_payload.get("permit_id"),
                )
            return await idem.begin_with_record(
                wallet_id=wallet_id,
                endpoint=GOVERNED_MCP_IDEMPOTENCY_ENDPOINT,
                idempotency_key=idempotency_key,
                request_payload=logical_request_payload,
                operation_kind=operation_kind,
                wait_timeout_seconds=wait_timeout_seconds,
            )

        for candidate_endpoint in _legacy_mcp_idempotency_endpoints(
            endpoint=endpoint,
            tool_name=tool_name,
        ):
            existing = await idem.get_record(
                wallet_id=wallet_id,
                endpoint=candidate_endpoint,
                idempotency_key=idempotency_key,
            )
            if existing is None:
                continue
            if candidate_endpoint != endpoint:
                if existing.response_json:
                    raise IdempotencyConflictError("idempotency_key_reused")
                raise IdempotencyInProgressError("idempotency_in_progress")
            return await idem.begin_with_record(
                wallet_id=wallet_id,
                endpoint=candidate_endpoint,
                idempotency_key=idempotency_key,
                request_payload=historical_payload,
                operation_kind=operation_kind,
                wait_timeout_seconds=wait_timeout_seconds,
            )
        return None

    existing = await resolve_existing()
    if existing is not None:
        return existing

    try:
        return await idem.begin_with_record(
            wallet_id=wallet_id,
            endpoint=GOVERNED_MCP_IDEMPOTENCY_ENDPOINT,
            idempotency_key=idempotency_key,
            request_payload=logical_request_payload,
            operation_kind=operation_kind,
            wait_timeout_seconds=wait_timeout_seconds,
        )
    except IntegrityError:
        # The normalized unique index can reject this insert because a legacy
        # worker committed its physical-endpoint row after our initial probes.
        # Re-resolve that winner; unrelated integrity failures still propagate.
        raced = await resolve_existing()
        if raced is not None:
            return raced
        winner = await idem.get_governed_mcp_record(
            wallet_id=wallet_id,
            idempotency_key=idempotency_key,
        )
        if winner is not None:
            # A legacy REST worker for a different tool may own the normalized
            # wallet/key. Its transport hash cannot represent this request, so
            # surface a stable conflict instead of leaking a raw integrity error.
            if winner.response_json:
                raise IdempotencyConflictError("idempotency_key_reused")
            raise IdempotencyInProgressError("idempotency_in_progress")
        raise


def _verified_enterprise_principal(
    enterprise_bearer_token: str | None,
) -> EnterprisePrincipal | None:
    """Return the verified enterprise (human) principal behind this call, if any.

    ``enterprise_bearer_token`` is the Authorization bearer that
    ``get_auth_context`` carried alongside the caller's X-API-Key — set only
    when the token's unverified issuer names a pinned IGA issuer. Absent
    bearers, internal JWTs, and a disabled IGA layer all yield None here and
    the caller's behavior is unchanged. A bearer FROM a pinned enterprise
    issuer is fully verified by ``parse_enterprise_token`` (pinned key,
    algorithm allowlist, audience, issuer, expiry); verification failures
    raise :class:`IGAError` and the governed pipeline denies with that reason
    — a bad enterprise token never falls through to ungoverned execution.
    """
    if not enterprise_bearer_token:
        return None
    if not is_iga_issuer_token(enterprise_bearer_token):
        return None
    return parse_enterprise_token(enterprise_bearer_token)


async def _assert_replay_iga_access(*, auth: AuthContext, tool_name: str) -> None:
    """Run the enterprise IGA gate before serving any stored result.

    A replay must not hand one human principal another's result (or a result
    it is no longer entitled to). The check spends no use (``consume=False``):
    the original call already did.
    """
    try:
        principal = _verified_enterprise_principal(auth.enterprise_bearer_token)
        if principal is None:
            return
        decision = await enforce_tool_call(principal, tool_name, consume=False)
    except IGAError as exc:
        raise ToolPermissionDenied(exc.reason) from exc
    if not decision.allowed:
        raise ToolPermissionDenied(
            decision.reason,
            details={"reason_code": decision.reason, **decision.details},
        )


# IGA counters are process-local. A retry can acquire the deleted owner
# before the previous invocation returns its use. Serialize that short
# transition with the next IGA check for the same wallet/key only. A lock
# lives only while held or awaited, and is never held through dispatch.
_iga_transitions: WeakValueDictionary[tuple[str, str], asyncio.Lock] = (
    WeakValueDictionary()
)


def _iga_transition(
    wallet_id: str, idempotency_key: str | None
) -> asyncio.Lock | nullcontext[None]:
    if not idempotency_key:
        return nullcontext()
    return _iga_transitions.setdefault((wallet_id, idempotency_key), asyncio.Lock())


async def _abandon_unaccepted_owner(
    *,
    idem: Any,
    wallet_id: str,
    endpoint: str,
    idempotency_key: str,
    expected_record_id: str | None,
    unaccepted_iga_use: tuple[EnterprisePrincipal, str, str, IGAUseReservation | None]
    | None,
    tool_name: str,
    reason: str,
) -> bool:
    # Never delete by key alone. The original owner may already have been
    # replaced by a retry, even when the enterprise grant is unchanged.
    if not expected_record_id:
        return False
    async with _iga_transition(
        wallet_id, idempotency_key if unaccepted_iga_use else None
    ):
        released = await idem.abandon(
            wallet_id=wallet_id,
            endpoint=endpoint,
            idempotency_key=idempotency_key,
            expected_record_id=expected_record_id,
        )
        if released and unaccepted_iga_use is not None:
            await _release_iga_use(unaccepted_iga_use, tool_name, reason=reason)
        return bool(released)


async def _finish_precharge_cleanup(
    cleanup: Coroutine[Any, Any, None], cause: BaseException
) -> None:
    """Finish a single compensation before propagating request cancellation.

    A disconnected caller can cancel again while we give back a call slot or
    remove its owner. Shield only that work, never a charge or a dispatch.
    The AnyIO scope protects against level cancellation. Reusing one task
    handles repeated asyncio cancellations without repeating a decrement.
    """
    cancelled = cause if isinstance(cause, asyncio.CancelledError) else None
    with CancelScope(shield=True):
        task = asyncio.create_task(cleanup)
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError as interruption:
                cancelled = cancelled or interruption
            except Exception:
                break
        try:
            task.result()
        except Exception as failure:
            if cancelled is None:
                raise
            # A remote claim or uncertain cleanup keeps its owner. Do not
            # turn cancellation into a different response to the caller.
            logger.warning(
                "mcp_cancelled_cleanup_failed",
                extra={"error_type": type(failure).__name__},
            )
    if cancelled is not None:
        raise cancelled


class _InvocationValueError(ValueError):
    """A deliberate validation outcome with its own idempotency handling."""


class _InvocationPermissionError(PermissionError):
    """A deliberate permission outcome with its own idempotency handling."""


# A library can raise the same builtin type and even the same text as our
# deliberate outcomes. Only pipeline-owned types bypass pre-charge cleanup.
_RECORD_KEEPING_ERRORS: tuple[type[BaseException], ...] = (
    GovernedToolError,
    _InvocationValueError,
    _InvocationPermissionError,
    IdempotencyInProgressError,
    IdempotencyConflictError,
    InvalidIntentIdError,
    HumanApprovalPendingSignal,
    ToolExecutionError,
    TerminalRecordContendedError,
)


async def _execute_registered_tool(
    *,
    tool_name: str,
    arguments: dict[str, Any],
    wallet_id: str | None,
    auth: AuthContext,
    money: AgentMoney,
    transport: str,
    endpoint: str,
    request_id: str | None,
    permit_id: str | None = None,
    quote_id: str | None = None,
    idempotency_key: str | None = None,
    intent_id: str | None = None,
    intent_header: str | None = None,
    request_payload: dict[str, Any] | None = None,
) -> dict:
    """Run the governed tool call, freeing the key when the answer is "retry".

    Only the unwind lives here; ``_execute_registered_tool_inner`` orchestrates.
    An ``AuditChainContendedError``, ``ReceiptWriteContendedError`` or
    ``PermitWriteContendedError`` that escapes it is provably pre-effect --
    every audit and receipt site past the charge declares
    ``effects_committed=True`` and converts its own loss to a non-retryable
    type, and both budget releases that run past the charge absorb their own
    contention rather than raising it -- so the in-progress idempotency
    record, if one was begun, holds nothing terminal.

    The permit type has to be here, not only in the routers' ladders. The
    governed record is begun before the reserve is attempted, so a contended
    reserve is exactly the case that leaves a record this invocation owns and
    no longer needs; classifying it retryable at the edge while leaving the
    record held would name a retry that meets ``idempotency_in_progress``
    forever.

    A ``PermitReservationRolledBackError`` is the same case reached by a fault
    instead of contention: the local reservation failed before its COMMIT was
    issued, so nothing is reserved and the record is released the same way.
    The caller is answered ``internal_error``, not -32005, and the key is free
    for the retry. A fault raised by the COMMIT itself is not that type and
    keeps the record, because the reservation may have been applied.

    Releasing it is what makes the retryable answer true rather than merely
    polite. Reconciliation deliberately does not delete uncharged local
    records, so a record left in progress would meet every retry of that key
    with ``idempotency_in_progress`` forever: the -32005 would name a retry the
    caller could never actually make.

    Only a record this invocation was granted is released, identified by the id
    the begin returned. A call refused with ``idempotency_in_progress`` never
    held one and audits that refusal like any other, so releasing by (wallet,
    endpoint, key) alone would delete the winner's live, uncharged row while
    the winner ran on -- freeing the key to execute and debit a second time.
    Those coordinates name whichever row holds them now; only the granted id
    names ours.
    """
    # Refuse before anything is begun, reserved or charged when this replica's
    # configured signing key cannot sign. Every governed outcome past the
    # charge needs a signed audit event and receipt; finding out there leaves
    # a debited wallet with no evidence. Here it costs the caller one retry,
    # on a replica whose key can sign, with nothing recorded.
    await get_signing_key_service().assert_ready_to_sign()
    owned_record: dict[str, Any] = {}
    try:
        return await _execute_registered_tool_inner(
            tool_name=tool_name,
            arguments=arguments,
            wallet_id=wallet_id,
            auth=auth,
            money=money,
            transport=transport,
            endpoint=endpoint,
            request_id=request_id,
            permit_id=permit_id,
            quote_id=quote_id,
            idempotency_key=idempotency_key,
            intent_id=intent_id,
            request_payload=request_payload,
            owned_record=owned_record,
            intent_header=intent_header,
        )
    except OriginDenied:
        raise
    except ToolPermissionDenied as exc:
        if exc.receipt is None and permit_id and wallet_id:
            exc.receipt = await _action_request_denial_receipt(
                permit_id=permit_id,
                wallet_id=wallet_id,
                auth=auth,
                tool_name=tool_name,
                arguments=arguments,
                reason=str(exc),
                endpoint=endpoint,
                transport=transport,
                request_id=request_id,
                transport_key=idempotency_key,
            )
        raise
    except (Exception, asyncio.CancelledError) as exc:
        # The three contention types are provably pre-effect wherever they
        # escape, and so is a local reservation that failed before its COMMIT
        # was issued: its transaction rolled back, so it holds nothing. Any
        # other fault is only proven pre-charge while it is still in the span
        # before the reserve: nothing there takes a reservation, a prepared
        # attempt, a quote or a charge, so the owned record is all that is
        # left holding. Past it, the inner branches own their cleanup.
        # Deliberate typed outcomes keep their record on purpose and are never
        # swept up here.
        contended = isinstance(
            exc,
            (
                AuditChainContendedError,
                ReceiptWriteContendedError,
                PermitWriteContendedError,
                PermitReservationRolledBackError,
            ),
        )
        if not contended and (
            owned_record.get("past_precharge_span")
            or isinstance(exc, _RECORD_KEEPING_ERRORS)
        ):
            raise
        # A denied or rolled-back reserve has no hold. Other post-reserve
        # branches handle their own use unless this is an unaccepted action.
        precharge = not owned_record.get("past_precharge_span") or isinstance(
            exc, (PermitWriteContendedError, PermitReservationRolledBackError)
        )
        record_id = owned_record.get("record_id")
        record_key = owned_record.get("key", idempotency_key)
        approval = owned_record.get("approval")
        if record_id and wallet_id and record_key:
            idem = get_idempotency_service()

            async def abandon_owner() -> None:
                # The two endpoints a governed record can live under: the canonical
                # one, and the request's own when a pre-canonical legacy row was
                # adopted. The record id is what makes trying both safe -- it pins
                # the release to the row this invocation was granted, so a lookup
                # that lands on another row is a no-op rather than a delete.
                for record_endpoint in (
                    {owned_record["endpoint"]}
                    if "endpoint" in owned_record
                    else {GOVERNED_MCP_IDEMPOTENCY_ENDPOINT, endpoint}
                ):
                    try:
                        # A retryable contention or a rolled-back reservation
                        # here proves no effect. The approval stays consumed,
                        # but retrying the released key can then obtain a
                        # signed human_approval_consumed denial. An interrupted
                        # approval has no such rollback proof.
                        if (
                            not contended
                            and approval is not None
                            and not await idem.cancelled_invoke_is_unspent(
                                wallet_id=wallet_id,
                                endpoint=record_endpoint,
                                idempotency_key=record_key,
                                expected_record_id=record_id,
                                approval=approval,
                            )
                        ):
                            continue
                        if await _abandon_unaccepted_owner(
                            idem=idem,
                            wallet_id=wallet_id,
                            endpoint=record_endpoint,
                            idempotency_key=record_key,
                            expected_record_id=record_id,
                            unaccepted_iga_use=(
                                owned_record.get("iga_granted_use")
                                if precharge or record_endpoint == "/mcp/action/v1"
                                else None
                            ),
                            tool_name=tool_name,
                            reason="precharge_fault"
                            if precharge
                            else "preacceptance_write_contended",
                        ):
                            break
                    except Exception:
                        logger.exception(
                            "mcp_audit_contended_idempotency_abandon_failed",
                            extra={"wallet_id": wallet_id},
                        )

            await _finish_precharge_cleanup(abandon_owner(), exc)
        raise


async def _action_request_denial_receipt(
    *,
    permit_id: str,
    wallet_id: str,
    auth: AuthContext,
    tool_name: str,
    arguments: dict[str, Any],
    reason: str,
    endpoint: str,
    transport: str,
    request_id: str | None,
    transport_key: str | None,
) -> dict[str, Any] | None:
    """Receipt a verified subject's refused request, never its execution owner.

    Expiry/revocation removes execution authority, not eligibility for denial
    evidence. Foreign or unsigned authority does not establish that eligibility.
    """
    if not auth.is_bootstrap_admin and auth.wallet_id != wallet_id:
        return None
    async with get_session_factory()() as session:
        model = await session.get(PermitModel, permit_id)
    if (
        model is None
        or model.action_contract_version != 1
        or model.subject_wallet_id != wallet_id
        or (model.subject_key_id and model.subject_key_id != auth.key_id)
    ):
        return None
    try:
        if not await get_permit_service().verify_signature(model):
            return None
    except (TypeError, ValueError):
        return None
    # This hashes the refused request. It is intentionally not the authorized
    # action digest and carries no idempotency/dispatch/ledger owner linkage.
    denied_request = {
        "kind": "action_request_denial",
        "permit_id": permit_id,
        "wallet_id": wallet_id,
        "tool_name": tool_name,
        "arguments": arguments,
    }
    decision = evaluate_tool_invocation(
        auth=auth,
        wallet_id=wallet_id,
        tool_name=tool_name,
        estimated_cost=None,
        request_id=request_id,
    )
    audit = await _audit_mcp_invocation(
        decision=decision,
        endpoint=endpoint,
        transport=transport,
        ok=False,
        error=reason,
        effects_committed=False,
        extra_metadata={
            "evidence_scope": "request_denial",
            "permit_id": permit_id,
            "transport_idempotency_key": transport_key,
            "request_hash": sha256_hex(denied_request),
        },
    )
    receipt = await get_receipt_service().create_receipt(
        permit_id=permit_id,
        wallet_id=wallet_id,
        key_id=auth.key_id,
        tool=tool_name,
        request_payload=denied_request,
        response_payload={"error": reason},
        ledger_entry_id=None,
        credits_authorized=Decimal("0"),
        credits_charged=Decimal("0"),
        outcome="denied",
        reason_code=_stable_receipt_reason(reason),
        audit_event_id=audit.event_id,
        constraints_evaluated={"evidence_scope": "request_denial"},
    )
    return _receipt_response_payload(receipt)


async def _assert_action_current_access(
    *,
    permit_id: str,
    wallet_id: str,
    auth: AuthContext,
    tool_name: str,
    arguments: dict[str, Any],
    money: AgentMoney,
    estimated_cost: Decimal,
    phase: str,
) -> None:
    registry = get_service_registry()
    service = await registry.get(tool_name)
    binding = registry.get_action_binding(service) if service else None
    if binding is None or service is None:
        raise ToolPermissionDenied("action_tool_binding_required")
    async with get_session_factory()() as session:
        model = await session.get(PermitModel, permit_id)
    if model is None:
        raise ToolPermissionDenied("permit_not_found")
    validation = await validate_action_request(
        model,
        binding,
        wallet_id,
        auth.key_id,
        arguments,
        "replay" if phase == "replay" else "admission",
    )
    if not validation.allowed:
        raise ToolPermissionDenied(validation.reason or "action_permit_denied")
    try:
        principal = _verified_enterprise_principal(auth.enterprise_bearer_token)
        if principal is not None:
            iga = await enforce_tool_call(principal, tool_name, consume=False)
            if not iga.allowed:
                raise ToolPermissionDenied(iga.reason)
    except IGAError as exc:
        raise ToolPermissionDenied(exc.reason) from exc
    from ..core.runtime_mode import SERVICE_NAMES, is_simulation

    category = service.get("category", ServiceCategory.PLATFORM_FEE.value)
    policy = await evaluate_wallet_policy(
        wallet_id=wallet_id,
        tool_name=tool_name,
        service_category=category,
        estimated_cost=estimated_cost,
        daily_spend_used=await money.get_daily_spend(wallet_id),
        simulation=is_simulation(category) if category in SERVICE_NAMES else False,
        approval_gate_active=False,
    )
    if not policy.allowed:
        raise ToolPermissionDenied(policy.reason or "policy_denied")


async def _deny_tool_outside_permit(
    *,
    idem: Any,
    idem_started: bool,
    permit_id: str,
    wallet_id: str,
    auth: AuthContext,
    tool_name: str,
    arguments: dict[str, Any],
    endpoint: str,
    idempotency_endpoint: str,
    idempotency_key: str | None,
    transport: str,
    request_id: str | None,
    effective_request_payload: dict[str, Any],
    effective_request_hash: str,
    idem_record_id: str | None = None,
) -> None:
    """Refuse a permit denial before registration can influence its evidence.

    Returns without effect when the permit allows the tool. No credits are
    authorized, reserved, charged, or dispatched for a refusal.
    """
    # Validate the permit (wallet, key, signature, expiry) BEFORE its allowlist
    # influences the outcome. Reading allowed_tools first let a caller probe a
    # permit_id belonging to another wallet: "not found" vs. a denial revealed
    # whether that permit names the tool. A permit that fails validation keeps
    # its narrower reason and details without exposing the allowlist.
    validation = await get_permit_service().validate_for_action(
        permit_id=permit_id,
        wallet_id=wallet_id or "",
        tool_name=tool_name,
        estimated_credits=Decimal("0"),
        key_id=auth.key_id,
        arguments=arguments,
    )
    if validation.allowed:
        # Continue to registration and price checks.
        return
    reason = validation.reason or "permit_tool_not_allowed"
    details = validation.details
    decision = evaluate_tool_invocation(
        auth=auth,
        wallet_id=wallet_id,
        tool_name=tool_name,
        estimated_cost=None,
        request_id=request_id,
    )
    audit_event = await _audit_mcp_invocation(
        effects_committed=False,
        decision=decision,
        endpoint=endpoint,
        transport=transport,
        ok=False,
        error=reason,
        extra_metadata={
            "permit_id": permit_id,
            "idempotency_key": idempotency_key,
            "request_hash": effective_request_hash,
        },
    )
    receipt_payload = None
    # A signed receipt is minted only for an idempotent call: without a key
    # there is no record to bind it to and retries would mint one per call.
    if validation.permit is not None and wallet_id and idempotency_key:
        receipt_payload = await _finalize_governed_denial(
            unaccepted_action_owner_id=idem_record_id,
            idem=idem,
            effects_committed=False,
            approval_consumed=False,
            permit_model=validation.permit,
            wallet_id=wallet_id,
            key_id=auth.key_id,
            endpoint=idempotency_endpoint,
            idempotency_key=idempotency_key,
            tool_name=tool_name,
            request_payload=effective_request_payload,
            arguments=arguments,
            registered_cost=Decimal("0"),
            audit_event_id=audit_event.event_id,
            reason=reason,
            reason_code=reason,
            outcome="denied",
            status_code=403,
            response_extra_data={"details": details},
        )
    elif validation.permit is None and idem_record_id is not None and idempotency_key:
        # permit_not_found is the only validation outcome with no permit
        # row: validate_for_action returns permit=None only when the row
        # does not exist. The refusal is a validation error about the
        # request, not a decision bound to a permit, so it must not be
        # stored as the key's final answer. The fingerprint covers
        # permit_id, so completing the record here would burn the key: a
        # corrected retry (same key, existing permit) changes the
        # fingerprint and is refused idempotency_key_reused even though
        # nothing executed and nothing was charged. Release the
        # just-claimed record instead, pinned to the granted row;
        # abandon() itself refuses rows with a stored response or a
        # ledger checkpoint. Same rule as
        # _release_unresolved_tool_idempotency.
        await idem.abandon(
            wallet_id=wallet_id,
            endpoint=idempotency_endpoint,
            idempotency_key=idempotency_key,
            expected_record_id=idem_record_id,
        )
    else:
        await _complete_governed_denial_idempotency(
            idem=idem,
            idem_started=idem_started,
            wallet_id=wallet_id,
            endpoint=idempotency_endpoint,
            idempotency_key=idempotency_key,
            reason=reason,
        )
    raise ToolPermissionDenied(reason, receipt=receipt_payload, details=details)


async def _check_invocation_admission(
    *,
    auth: AuthContext,
    wallet_id: str,
    tool_name: str,
    arguments: dict[str, Any],
    permit_id: str | None,
    intent_header: str | None,
    request_id: str | None,
    endpoint: str,
    transport: str,
) -> tuple[PolicyDecision, VerifiedIntent | None]:
    """Verify the caller and supplied intent before accessing a replay."""
    # Authorize wallet ownership BEFORE the idempotency store is touched. The
    # idempotency lookup key is (wallet_id, endpoint, key) with wallet_id taken
    # from the request body, so running idem.begin() first let an unauthorized
    # caller (a) be served another wallet's stored signed receipt via the replay
    # short-circuit and (b) plant an orphaned in-progress record in the victim's
    # namespace on denial, permanently poisoning that (wallet, key). Gate here so
    # a caller who does not own wallet_id never reaches the store. The priced
    # decision below re-runs this check with the real cost for the audit record.
    tenant_decision = evaluate_tool_invocation(
        auth=auth,
        wallet_id=wallet_id,
        tool_name=tool_name,
        estimated_cost=None,
        request_id=request_id,
    )
    if not tenant_decision.allowed:
        await _audit_mcp_invocation(
            effects_committed=False,
            decision=tenant_decision,
            endpoint=endpoint,
            transport=transport,
            ok=False,
            error=tenant_decision.reason,
        )
        raise OriginDenied(tenant_decision.reason)

    # Refuse bounded credentials before permit lookup, idempotency, or dispatch.
    if auth.allowed_tools is not None and tool_name not in auth.allowed_tools:
        raise OriginDenied("key_tool_not_allowed")

    try:
        verified_intent = verify_intent(
            header=intent_header,
            tool_name=tool_name,
            arguments=arguments,
            wallet_id=wallet_id,
            permit_id=permit_id,
            key_id=auth.key_id,
        )
    except IntentError as exc:
        await _audit_mcp_invocation(
            effects_committed=False,
            decision=tenant_decision,
            endpoint=endpoint,
            transport=transport,
            ok=False,
            error=exc.reason,
            extra_metadata={
                "request_hash": sha256_hex(
                    {
                        "tool_name": tool_name,
                        "arguments": arguments,
                        "wallet_id": wallet_id,
                        "permit_id": permit_id,
                    }
                )
            },
        )
        raise OriginDenied(exc.reason) from exc
    return tenant_decision, verified_intent


async def _execute_registered_tool_inner(
    *,
    tool_name: str,
    arguments: dict[str, Any],
    wallet_id: str | None,
    auth: AuthContext,
    money: AgentMoney,
    transport: str,
    endpoint: str,
    request_id: str | None,
    permit_id: str | None = None,
    quote_id: str | None = None,
    idempotency_key: str | None = None,
    intent_id: str | None = None,
    intent_header: str | None = None,
    request_payload: dict[str, Any] | None = None,
    owned_record: dict[str, Any] | None = None,
) -> dict:
    if not tool_name:
        raise _InvocationValueError("Missing tool name")
    if not wallet_id:
        raise _InvocationValueError("Missing wallet_id in mcpContext")

    effective_request_payload: dict[str, Any] = {
        "tool_name": tool_name,
        "arguments": arguments,
        "wallet_id": wallet_id,
        "permit_id": permit_id,
    }
    audit_context = invocation_audit.get()
    if audit_context:
        audit_context.request_hash = sha256_hex(effective_request_payload)

    tenant_decision, verified_intent = await _check_invocation_admission(
        auth=auth,
        wallet_id=wallet_id,
        tool_name=tool_name,
        arguments=arguments,
        permit_id=permit_id,
        intent_header=intent_header,
        request_id=request_id,
        endpoint=endpoint,
        transport=transport,
    )

    governed_call = bool(permit_id) or (
        settings.TRUST_MODE_ENABLED and not settings.ALLOW_LEGACY_UNPERMITTED_MCP
    )
    idem = get_idempotency_service()
    idempotency_wait_seconds = max(
        1.0,
        settings.MCP_UPSTREAM_CONNECT_TIMEOUT_SECONDS
        + settings.MCP_UPSTREAM_CALL_TIMEOUT_SECONDS
        + 5.0,
    )
    # Idempotency describes the logical invocation, not transport framing.
    # In particular, JSON-RPC correlation IDs and REST-vs-JSON-RPC routing
    # must not create a second gateway dispatch for the same caller key.
    # Caller intent_id is part of that fingerprint: a same-key retry that
    # changes or newly supplies intent_id must conflict, not silently replay
    # a prior success that never bound the new intent (which would let a
    # later key dispatch that intent a second time).
    if verified_intent:
        effective_request_payload["intent_ref"] = verified_intent.intent_hash
    if intent_id is not None:
        effective_request_payload["intent_id"] = intent_id
    idempotency_endpoint = (
        GOVERNED_MCP_IDEMPOTENCY_ENDPOINT if governed_call else endpoint
    )
    effective_request_hash = sha256_hex(effective_request_payload)
    if audit_context:
        audit_context.request_hash = effective_request_hash
    replay = None
    idem_started = False
    idem_begin: IdempotencyBegin | None = None

    # A completed call under an earlier demo scope remains evidence. Read only
    # an exact terminal owner: never begin, reconcile or release a fresh key.
    demo_replay = None
    demo_settings = get_settings()
    demo_tools = demo_settings.demo_allowed_tools_list
    # Fail closed: with the demo tenant on, an empty allow-list must deny
    # demo wallets every tool rather than skip this gate.
    if (
        demo_tools
        or demo_settings.MCP_DEMO_ECHO_ENABLED
        or demo_settings.ENABLE_DEMO_TENANT
    ):
        demo_wallet = await _is_demo_wallet(wallet_id)
        dedicated_demo = demo_settings.MCP_DEMO_ECHO_ENABLED and (
            demo_wallet or auth.tenant == DEMO_TENANT_LABEL
        )
        if dedicated_demo and tool_name != DEMO_TOOL:
            if not permit_id or not idempotency_key:
                raise OriginDenied("demo_tool_not_allowed")
            stored = await idem.get_record(
                wallet_id=wallet_id,
                endpoint=GOVERNED_MCP_IDEMPOTENCY_ENDPOINT,
                idempotency_key=idempotency_key,
            )
            if (
                stored is None
                or stored.request_hash != effective_request_hash
                or not stored.response_json
            ):
                raise OriginDenied("demo_tool_not_allowed")
            try:
                payload = json.loads(stored.response_json)
            except ValueError:
                raise OriginDenied("demo_tool_not_allowed") from None
            if not isinstance(payload, dict) or not payload:
                raise OriginDenied("demo_tool_not_allowed")
            demo_replay = IdempotencyBegin(
                record_id=stored.record_id,
                request_hash=stored.request_hash,
                replay=IdempotencyReplay(
                    response_reference=stored.response_reference,
                    response_json=payload,
                    status_code=stored.status_code,
                ),
            )
        elif demo_wallet and tool_name not in demo_tools:
            raise OriginDenied("demo_tool_not_allowed")

    _ensure_local_mcp_tools_registered()
    registry = get_service_registry()
    service = registry.get_local(tool_name)
    if not service:
        service = await registry.get_persistent(tool_name)
    if (
        tool_name == DEMO_TOOL
        and get_settings().MCP_DEMO_ECHO_ENABLED
        and not is_demo_echo_registered(registry)
        and (auth.tenant == DEMO_TENANT_LABEL or await _is_demo_wallet(wallet_id))
    ):
        # A different service may own the same public ID. Treat it as absent
        # so an authorized retry can still retrieve a stored result.
        service = None
    if service and service.get("require_permit"):
        governed_call = True
        idempotency_endpoint = GOVERNED_MCP_IDEMPOTENCY_ENDPOINT
    if verified_intent is not None and not verified_intent.matches_route(service):
        raise OriginDenied("intent_binding_mismatch")
    action_identity = None
    action_binding = registry.get_action_binding(service) if service else None
    action_model = None
    if permit_id:
        async with get_session_factory()() as session:
            action_model = await session.get(PermitModel, permit_id)
    # A different signed operation must never replay a previous authorization.
    # Defer ownership failures to the normal uniform permit denial path.
    if (
        verified_intent is not None
        and action_model is not None
        and action_model.subject_wallet_id == wallet_id
        and action_model.subject_key_id in (None, auth.key_id)
        and action_model.business_operation_id != verified_intent.business_operation_id
    ):
        raise OriginDenied("intent_binding_mismatch")
    action_fields = (
        [getattr(action_model, field) for field in _ACTION_PERMIT_FIELDS]
        if action_model is not None
        else []
    )
    is_action = any(value is not None for value in action_fields)
    # An action permit that does not name this tool is a permit-scope denial,
    # decided before any registry-dependent action branch (binding lookup,
    # validate_action_request). It takes the same governed path as a tool
    # permit below: idempotency-key and quote gates, idempotency begin, then
    # _deny_tool_outside_permit, which validates the permit (signature first)
    # and, with an idempotency key, mints one signed denial receipt that a
    # same-key retry replays. Registered and unregistered tools are
    # indistinguishable.
    #
    # Authenticate the row (signature, status, expiry, wallet, key) BEFORE
    # allowlist membership chooses the branch. Reading allowed_tools first let
    # a foreign or tampered complete action permit return
    # action_tool_binding_required when the tool was listed and
    # permit_wallet_mismatch / permit_signature_invalid when it was not.
    # Do not call validate_for_action here: that also enforces max_calls /
    # budget and would refuse an exhausted but still-replayable action permit
    # before the action idempotency short-circuit.
    #
    # An unauthenticated row stays on the action branch (never out_of_scope)
    # so the pre-binding identity denial below raises the same reason for any
    # tool_name, with action denial-receipt rules. Only authenticated rows may
    # consult the unsigned allowlist for routing.
    action_out_of_scope = False
    if (
        is_action
        # A partially populated action row (some action_* fields set, others
        # NULL) is malformed storage and stays on the action branch below.
        and all(value is not None for value in action_fields)
        and permit_id is not None
        and action_model is not None
    ):
        authenticated = await _action_permit_authenticated_for_caller(
            model=action_model,
            wallet_id=wallet_id or "",
            key_id=auth.key_id,
        )
        if authenticated:
            action_out_of_scope = tool_name not in _permit_allowed_tools(action_model)
    if (action_binding is not None or is_action) and not action_out_of_scope:
        if (
            is_action
            and permit_id
            and not all(value is not None for value in action_fields)
        ):
            # A partial action row is validated (signature first) before any
            # binding decision, whatever the registry holds; a complete
            # in-scope one is validated by validate_action_request below. No
            # idempotency record has been begun here and none is passed, so
            # _deny_tool_outside_permit itself mints nothing and completes
            # nothing. The ToolPermissionDenied it raises reaches the caller
            # through _execute_registered_tool, which attaches an unbound
            # receipt (idempotency_record_id = None, one per call, never
            # replayed) via _action_request_denial_receipt when the row still
            # verifies; a row that fails signature verification (e.g.
            # permit_signature_invalid) gets no receipt at all.
            await _deny_tool_outside_permit(
                idem=idem,
                idem_started=False,
                permit_id=permit_id,
                wallet_id=wallet_id,
                auth=auth,
                tool_name=tool_name,
                arguments=arguments,
                endpoint=endpoint,
                idempotency_endpoint=idempotency_endpoint,
                idempotency_key=None,
                transport=transport,
                request_id=request_id,
                effective_request_payload=effective_request_payload,
                effective_request_hash=effective_request_hash,
            )
        if (
            is_action
            and action_model is not None
            and all(value is not None for value in action_fields)
        ):
            # Complete action rows: reject unauthenticated callers before the
            # binding check. Otherwise an allowlisted unknown tool raised
            # action_tool_binding_required while the same foreign/tampered
            # permit for a non-allowlisted tool took the governed path and
            # returned permit_wallet_mismatch / permit_signature_invalid.
            identity_reason = await _action_permit_identity_denial_reason(
                model=action_model,
                wallet_id=wallet_id or "",
                key_id=auth.key_id,
            )
            if identity_reason is not None:
                raise ToolPermissionDenied(identity_reason)
        if action_binding is None:
            # An in-scope action permit for a tool with no action binding
            # (registered without one, or unregistered). Nothing has been
            # begun or recorded; _execute_registered_tool attaches an unbound
            # denial receipt when the permit row verifies.
            raise ToolPermissionDenied("action_tool_binding_required")
        if not is_action or action_model is None:
            raise ToolPermissionDenied("action_permit_required")
        if quote_id:
            raise ToolPermissionDenied("action_quote_unsupported")
        validation = await validate_action_request(
            action_model, action_binding, wallet_id, auth.key_id, arguments, "replay"
        )
        if not validation.allowed:
            raise ToolPermissionDenied(validation.reason or "action_permit_denied")
        action_identity = action_execution_identity(action_model, action_binding)
        # Forward the same materialized defaults that were signed by the issuer.
        materialized = json.loads(
            canonical_action_payload(action_binding, wallet_id, arguments)
        )["arguments"]
        if verified_intent is not None:
            from app.services.jcs import dumps

            # An implicit schema default cannot enlarge a signed grant.
            if dumps(materialized) != dumps(arguments):
                raise OriginDenied("intent_binding_mismatch")
        arguments = materialized
        governed_call = True
        idempotency_endpoint = action_identity.endpoint
        idempotency_key = action_identity.idempotency_key
        effective_request_payload = dict(action_identity.request_payload)
        if intent_id is not None:
            effective_request_payload["intent_id"] = intent_id
        effective_request_hash = sha256_hex(effective_request_payload)
        if audit_context:
            audit_context.request_hash = effective_request_hash

    if action_identity is None:
        if governed_call and permit_id and not idempotency_key:
            await _audit_mcp_invocation(
                effects_committed=False,
                decision=tenant_decision,
                endpoint=endpoint,
                transport=transport,
                ok=False,
                error="idempotency_key_required",
                extra_metadata={
                    "permit_id": permit_id,
                    "request_hash": effective_request_hash,
                },
            )
            raise _InvocationValueError("idempotency_key_required")

    # Quote validation and idempotency replay do not depend on registration.
    # A refused request must cross the same gates for either registry state.
    quoted = None
    if quote_id and action_identity is None:
        quoted = await get_quote_service().validate_for_action(
            quote_id=quote_id,
            wallet_id=wallet_id,
            tool_name=tool_name,
        )
        if not quoted.allowed or quoted.quote is None:
            reason = quoted.reason or "quote_invalid"
            await _audit_mcp_invocation(
                effects_committed=False,
                decision=tenant_decision,
                endpoint=endpoint,
                transport=transport,
                ok=False,
                error=reason,
                extra_metadata={
                    "quote_id": quote_id,
                    "permit_id": permit_id,
                    "idempotency_key": idempotency_key,
                    "request_hash": effective_request_hash,
                },
            )
            raise _InvocationPermissionError(reason)

    if (
        governed_call
        and action_identity is None
        and idempotency_key
        and (permit_id or not service)
    ):
        execution_kind = (
            str(service.get("execution_backend") or "metadata_only")
            if service
            else "unresolved"
        )
        try:
            idem_begin = demo_replay or await _begin_governed_mcp_idempotency(
                idem=idem,
                wallet_id=wallet_id,
                idempotency_key=idempotency_key,
                tool_name=tool_name,
                endpoint=endpoint,
                logical_request_payload=effective_request_payload,
                legacy_request_payload=None if verified_intent else request_payload,
                operation_kind=execution_kind,
                key_id=auth.key_id,
                wait_timeout_seconds=(
                    idempotency_wait_seconds
                    if execution_kind == "upstream_mcp"
                    else 0.0
                ),
            )
            replay = idem_begin.replay
            idem_started = True
            if owned_record is not None:
                owned_record["record_id"] = idem_begin.record_id
        except (IdempotencyConflictError, IdempotencyInProgressError) as exc:
            await _audit_mcp_invocation(
                effects_committed=False,
                decision=tenant_decision,
                endpoint=endpoint,
                transport=transport,
                ok=False,
                error=str(exc),
                extra_metadata={
                    "permit_id": permit_id,
                    "idempotency_key": idempotency_key,
                    "request_hash": effective_request_hash,
                },
            )
            if isinstance(exc, IdempotencyInProgressError):
                raise
            raise _InvocationValueError(str(exc)) from exc
        if replay and replay.response_json:
            async with get_session_factory()() as intent_session:
                prior_attempt = (
                    await McpDispatchAttemptService._get_by_idempotency_record(
                        intent_session,
                        idem_begin.record_id,
                    )
                )
            assert_stored_intent_id_matches(prior_attempt, intent_id=intent_id)
            if permit_id:
                await _assert_governed_replay_access(
                    permit_id=permit_id,
                    wallet_id=wallet_id,
                    tool_name=tool_name,
                    key_id=auth.key_id,
                    replay=replay,
                )
            # Same IGA gate as the registered-tool replay path: a revoked
            # principal must not read stored results via a removed tool.
            await _assert_replay_iga_access(auth=auth, tool_name=tool_name)
            await _raise_replayed_error(replay)
            return replay.response_json

    if demo_replay is not None:
        # A stored demo owner can only exit through the authorized replay above.
        raise OriginDenied("demo_tool_not_allowed")

    if governed_call and permit_id and action_identity is None:
        # Decide permit refusals without a registered price. Denials authorize
        # no credits and cannot reveal whether this tool is executable.
        await _deny_tool_outside_permit(
            idem=idem,
            idem_started=idem_started,
            permit_id=permit_id,
            wallet_id=wallet_id,
            auth=auth,
            tool_name=tool_name,
            arguments=arguments,
            endpoint=endpoint,
            idempotency_endpoint=idempotency_endpoint,
            idempotency_key=idempotency_key,
            transport=transport,
            request_id=request_id,
            effective_request_payload=effective_request_payload,
            effective_request_hash=effective_request_hash,
            idem_record_id=(
                idem_begin.record_id if idem_started and idem_begin else None
            ),
        )

    if not service:
        reason = f"Tool not found: {tool_name}"
        if permit_id:
            # A permitted call: registry state is not the key's final answer.
            await _release_unresolved_tool_idempotency(
                idem=idem,
                idem_begin=idem_begin if idem_started else None,
                wallet_id=wallet_id,
                endpoint=idempotency_endpoint,
                idempotency_key=idempotency_key,
            )
        else:
            await _complete_governed_denial_idempotency(
                unaccepted_action_owner_id=idem_begin.record_id if idem_begin else None,
                idem=idem,
                idem_started=idem_started,
                wallet_id=wallet_id,
                endpoint=idempotency_endpoint,
                idempotency_key=idempotency_key,
                reason=reason,
                status_code=400,
            )
        raise _InvocationValueError(reason)

    execution_backend = str(service.get("execution_backend") or "metadata_only")
    func = registry.get_local_func(tool_name)
    upstream_executor = registry.get_executor(tool_name)
    if execution_backend == "local" and func is None:
        reason = f"Tool not executable: {tool_name}"
        await _release_unresolved_tool_idempotency(
            idem=idem,
            idem_begin=idem_begin if idem_started else None,
            wallet_id=wallet_id,
            endpoint=idempotency_endpoint,
            idempotency_key=idempotency_key,
        )
        raise _InvocationValueError(reason)
    if execution_backend == "upstream_mcp" and upstream_executor is None:
        reason = f"Tool not executable: {tool_name}"
        await _release_unresolved_tool_idempotency(
            idem=idem,
            idem_begin=idem_begin if idem_started else None,
            wallet_id=wallet_id,
            endpoint=idempotency_endpoint,
            idempotency_key=idempotency_key,
        )
        raise _InvocationValueError(reason)
    if execution_backend not in {"local", "upstream_mcp"}:
        reason = f"Tool not executable: {tool_name}"
        await _release_unresolved_tool_idempotency(
            idem=idem,
            idem_begin=idem_begin if idem_started else None,
            wallet_id=wallet_id,
            endpoint=idempotency_endpoint,
            idempotency_key=idempotency_key,
        )
        raise _InvocationValueError(reason)
    if intent_id is not None and execution_backend != "upstream_mcp":
        # Binding lives on durable upstream dispatch attempts. Accepting the
        # field on a local tool would silently skip at-most-once enforcement.
        await _release_unresolved_tool_idempotency(
            idem=idem,
            idem_begin=idem_begin if idem_started else None,
            wallet_id=wallet_id,
            endpoint=idempotency_endpoint,
            idempotency_key=idempotency_key,
        )
        raise InvalidIntentIdError(
            "intent_id_unsupported_for_backend",
            "invalid_intent_id: intent_id is only supported for upstream MCP tools",
            source="intent_id",
        )

    category = ServiceCategory(
        service.get("category", ServiceCategory.PLATFORM_FEE.value)
    )
    registered_cost = _registered_tool_cost(service, category)

    # A quote is a signed commitment to a price. Resolve it before anything
    # downstream reads the cost, so the policy decision, the permit budget
    # check, and the charge all see the number the caller was promised — not
    # the live price it may have drifted from. Nothing is spent here; the
    # single-use consume happens immediately before the charge.
    if quoted is not None and quoted.quote is not None:
        registered_cost = quoted.quote.quoted_credits

    charge_units = _charge_units_for_registered_cost(registered_cost, category)
    estimated_cost = float(registered_cost)

    decision = evaluate_tool_invocation(
        auth=auth,
        wallet_id=wallet_id,
        tool_name=tool_name,
        estimated_cost=estimated_cost,
        request_id=request_id,
    )
    if not decision.allowed:
        await _audit_mcp_invocation(
            effects_committed=False,
            decision=decision,
            endpoint=endpoint,
            transport=transport,
            ok=False,
            error=decision.reason,
        )
        raise _InvocationPermissionError(decision.reason)

    if governed_call and not permit_id:
        await _audit_mcp_invocation(
            effects_committed=False,
            decision=decision,
            endpoint=endpoint,
            transport=transport,
            ok=False,
            error="permit_required",
            extra_metadata={
                **(
                    {
                        "idempotency_key_hmac": idempotency_key_audit_digest(
                            idempotency_key
                        )
                    }
                    if idempotency_key
                    else {}
                ),
                "request_hash": effective_request_hash,
            },
        )
        raise _InvocationPermissionError("permit_required")

    # Arguments are checked against the advertised inputSchema here: after the
    # missing-permit gate, the permit scope checks (_deny_tool_outside_permit)
    # and the tool invocation decision, so a caller without authority for the
    # tool still gets its denial. The wallet policy bundle (allowed tools,
    # cost and daily limits) is evaluated later, so a call that fails both
    # reads invalid_arguments; the advertised schema is public, so this
    # reveals nothing. It is before the permit budget check at the real cost,
    # the IGA gate, the wallet policy bundle, human approval, the risk guard,
    # the reservation, the quote consume and the debit. An action
    # call is skipped because its arguments were already validated against the
    # action binding above. An upstream tool is skipped because its schema is
    # third-party text.
    advertised_schema = service.get("input_schema")
    if (
        action_identity is None
        and execution_backend == "local"
        and isinstance(advertised_schema, dict)
    ):
        violations = argument_violations(advertised_schema, arguments)
        if violations:
            # Like "Tool not executable": the refusal depends on the current
            # registry, so it must not become the key's stored answer.
            await _release_unresolved_tool_idempotency(
                idem=idem,
                idem_begin=idem_begin if idem_started else None,
                wallet_id=wallet_id,
                endpoint=idempotency_endpoint,
                idempotency_key=idempotency_key,
            )
            raise ToolArgumentsInvalid(violations)

    if action_identity is not None:
        existing = await idem.get_action_record(
            wallet_id=wallet_id, internal_key=action_identity.idempotency_key
        )
        await _assert_action_current_access(
            permit_id=permit_id or "",
            wallet_id=wallet_id,
            auth=auth,
            tool_name=tool_name,
            arguments=arguments,
            money=money,
            estimated_cost=Decimal("0") if existing else registered_cost,
            phase="replay" if existing else "admission",
        )
        if existing is None:
            admission = await get_permit_service().validate_for_action(
                permit_id=permit_id or "",
                wallet_id=wallet_id,
                tool_name=tool_name,
                estimated_credits=registered_cost,
                key_id=auth.key_id,
                arguments=arguments,
            )
            if not admission.allowed:
                # Another valid caller can finish between lookup and admission.
                # Its used budget/call slot must not prevent adoption of its owner.
                raced_owner = await idem.get_action_record(
                    wallet_id=wallet_id, internal_key=action_identity.idempotency_key
                )
                if raced_owner is None or admission.reason not in {
                    "permit_budget_exceeded",
                    "permit_max_calls_exceeded",
                    "permit_aggregate_value_cap_exceeded",
                }:
                    raise ToolPermissionDenied(
                        admission.reason or "action_permit_denied"
                    )

    if governed_call and idempotency_key and action_identity is not None:
        try:
            idem_begin = await idem.begin_action_with_record(
                wallet_id=wallet_id,
                identity=action_identity,
                wait_timeout_seconds=idempotency_wait_seconds,
            )
            replay = idem_begin.replay
            idem_started = True
            if owned_record is not None:
                owned_record["record_id"] = idem_begin.record_id
                owned_record["endpoint"] = action_identity.endpoint
                owned_record["key"] = action_identity.idempotency_key
        except (IdempotencyConflictError, IdempotencyInProgressError) as exc:
            await _audit_mcp_invocation(
                effects_committed=False,
                decision=decision,
                endpoint=endpoint,
                transport=transport,
                ok=False,
                error=str(exc),
                extra_metadata={
                    "permit_id": permit_id,
                    "idempotency_key": idempotency_key,
                    "request_hash": effective_request_hash,
                },
            )
            if isinstance(exc, IdempotencyInProgressError):
                raise
            raise _InvocationValueError(str(exc))
        if replay and replay.response_json:
            async with get_session_factory()() as intent_session:
                prior_attempt = (
                    await McpDispatchAttemptService._get_by_idempotency_record(
                        intent_session,
                        idem_begin.record_id,
                    )
                )
            assert_stored_intent_id_matches(prior_attempt, intent_id=intent_id)
            # A waiter may observe completion after authority was revoked.
            # This denial must never finalize or overwrite the accepted owner.
            await _assert_action_current_access(
                permit_id=permit_id or "",
                wallet_id=wallet_id,
                auth=auth,
                tool_name=tool_name,
                arguments=arguments,
                money=money,
                estimated_cost=Decimal("0"),
                phase="replay",
            )
            await _assert_governed_replay_access(
                permit_id=permit_id,
                wallet_id=wallet_id,
                tool_name=tool_name,
                key_id=auth.key_id,
                replay=replay,
            )
            await _assert_replay_iga_access(auth=auth, tool_name=tool_name)
            await _raise_replayed_error(replay)
            return replay.response_json

    # Opt-in intent_id on upstream tools: resolve an existing binding before
    # new-execution permit checks so a settled same-hash call still replays
    # after the first attempt exhausted budget or call slots.
    if (
        governed_call
        and intent_id is not None
        and permit_id
        and idem_begin is not None
        and execution_backend == "upstream_mcp"
    ):
        async with get_session_factory()() as intent_session:
            prior_intent = await find_intent_binding(
                intent_session,
                wallet_id=wallet_id,
                permit_id=permit_id,
                intent_id=intent_id,
            )
            if (
                prior_intent is not None
                and prior_intent.idempotency_record_id != idem_begin.record_id
            ):
                prior_permit = await intent_session.get(PermitModel, permit_id)
                if prior_permit is not None:
                    try:
                        classified = await classify_intent_binding(
                            intent_session,
                            prior=prior_intent,
                            request_hash=idem_begin.request_hash,
                            permit=prior_permit,
                        )
                    except IntentIdCrossKeyReplay as replay_exc:
                        adopted = IdempotencyReplay(
                            response_reference=replay_exc.response_reference,
                            response_json=replay_exc.response_json,
                            status_code=replay_exc.status_code,
                        )
                        try:
                            await _assert_governed_replay_access(
                                permit_id=permit_id,
                                wallet_id=wallet_id,
                                tool_name=tool_name,
                                key_id=auth.key_id,
                                replay=adopted,
                            )
                            await _assert_replay_iga_access(
                                auth=auth, tool_name=tool_name
                            )
                        except ToolPermissionDenied:
                            abandoned = await idem.abandon(
                                wallet_id=wallet_id,
                                endpoint=idempotency_endpoint,
                                idempotency_key=idempotency_key or "",
                                expected_record_id=idem_begin.record_id,
                            )
                            if owned_record is not None:
                                owned_record.pop("record_id", None)
                            if not abandoned:
                                pass
                            raise
                        await idem.complete(
                            wallet_id=wallet_id,
                            endpoint=idempotency_endpoint,
                            idempotency_key=idempotency_key or "",
                            response_reference=replay_exc.response_reference,
                            response_json=replay_exc.response_json,
                            status_code=replay_exc.status_code,
                            expected_record_id=idem_begin.record_id,
                        )
                        if owned_record is not None:
                            owned_record.pop("record_id", None)
                        await _raise_replayed_error(adopted)
                        return replay_exc.response_json
                    except IdempotencyInProgressError:
                        # Prior intent still flying. Do not leave this new key
                        # claimed; abandon so a later retry can adopt once
                        # the prior finishes.
                        abandoned = await idem.abandon(
                            wallet_id=wallet_id,
                            endpoint=idempotency_endpoint,
                            idempotency_key=idempotency_key or "",
                            expected_record_id=idem_begin.record_id,
                        )
                        if owned_record is not None:
                            owned_record.pop("record_id", None)
                        if not abandoned:
                            pass
                        raise
                    if classified is not None:
                        denial_validation, _ = classified
                        reason = (
                            denial_validation.reason or INTENT_ID_REUSED_REASON_CODE
                        )
                        audit_event = await _audit_mcp_invocation(
                            effects_committed=False,
                            decision=decision,
                            endpoint=endpoint,
                            transport=transport,
                            ok=False,
                            error=reason,
                            extra_metadata={
                                "permit_id": permit_id,
                                "idempotency_key": idempotency_key,
                                "request_hash": effective_request_hash,
                            },
                        )
                        # Local name: do not bind receipt_payload here. The
                        # first assignment in this function would pin mypy to
                        # dict[str, Any] and break later receipt_payload = None
                        # branches that already exist below.
                        intent_denial_receipt = await _finalize_governed_denial(
                            unaccepted_action_owner_id=idem_begin.record_id,
                            idem=idem,
                            effects_committed=False,
                            approval_consumed=False,
                            permit_model=prior_permit,
                            wallet_id=wallet_id,
                            key_id=auth.key_id,
                            endpoint=idempotency_endpoint,
                            idempotency_key=idempotency_key,
                            tool_name=tool_name,
                            request_payload=effective_request_payload,
                            arguments=arguments,
                            registered_cost=registered_cost,
                            audit_event_id=audit_event.event_id,
                            reason=reason,
                            reason_code=reason,
                            outcome="denied",
                            status_code=403,
                            response_extra_data={"details": denial_validation.details},
                        )
                        raise ToolPermissionDenied(
                            reason,
                            receipt=intent_denial_receipt,
                            details=denial_validation.details,
                        )

    permit_model = None
    if governed_call:
        permit_validation = await get_permit_service().validate_for_action(
            permit_id=permit_id or "",
            wallet_id=wallet_id,
            tool_name=tool_name,
            estimated_credits=registered_cost,
            key_id=auth.key_id,
            arguments=arguments,
        )
        permit_model = permit_validation.permit
        if permit_validation.allowed and permit_model is not None:
            if (
                verified_intent is not None
                and verified_intent.business_operation_id
                != permit_model.business_operation_id
            ):
                permit_validation = PermitValidation(
                    False, "intent_binding_mismatch", permit_model
                )
            elif permit_model.business_operation_id is not None:
                try:
                    if execution_backend != "upstream_mcp":
                        raise OperationBindingError()
                    operation_projection(permit_model, tool_name, arguments)
                except OperationBindingError as exc:
                    permit_validation = PermitValidation(
                        False, exc.reason, permit_model
                    )
        if not permit_validation.allowed:
            audit_event = await _audit_mcp_invocation(
                effects_committed=False,
                decision=decision,
                endpoint=endpoint,
                transport=transport,
                ok=False,
                error=permit_validation.reason,
                extra_metadata={
                    "permit_id": permit_id,
                    "idempotency_key": idempotency_key,
                    "request_hash": effective_request_hash,
                },
            )
            receipt_payload = None
            reason = permit_validation.reason or "permit_denied"
            if permit_model:
                receipt_payload = await _finalize_governed_denial(
                    unaccepted_action_owner_id=idem_begin.record_id
                    if idem_begin
                    else None,
                    idem=idem,
                    effects_committed=False,
                    approval_consumed=False,
                    permit_model=permit_model,
                    wallet_id=wallet_id,
                    key_id=auth.key_id,
                    endpoint=idempotency_endpoint,
                    idempotency_key=idempotency_key,
                    tool_name=tool_name,
                    request_payload=effective_request_payload,
                    arguments=arguments,
                    registered_cost=registered_cost,
                    audit_event_id=audit_event.event_id,
                    reason=reason,
                    reason_code=reason,
                    outcome="denied",
                    status_code=403,
                    response_extra_data={"details": permit_validation.details},
                )
            elif permit_validation.reason:
                if action_identity is not None:
                    await _complete_governed_denial_idempotency(
                        unaccepted_action_owner_id=idem_begin.record_id
                        if idem_begin
                        else None,
                        idem=idem,
                        idem_started=idem_started,
                        wallet_id=wallet_id,
                        endpoint=idempotency_endpoint,
                        idempotency_key=idempotency_key,
                        reason=permit_validation.reason,
                    )
                else:
                    # permit_model is None in this branch, and
                    # validate_for_action returns permit=None only for
                    # permit_not_found. Same rule as the
                    # _deny_tool_outside_permit site above: a refusal for a
                    # permit row that does not exist is a validation error
                    # about the request and must not be stored as the key's
                    # final answer, or a corrected retry is refused
                    # idempotency_key_reused though nothing executed.
                    # Release the just-claimed record, pinned to the
                    # granted row. (Normally unreachable: the earlier site
                    # raises first; this keeps the priced check from
                    # becoming a second burn path, e.g. if the permit row
                    # disappears between the two validations.)
                    await _release_unresolved_tool_idempotency(
                        idem=idem,
                        idem_begin=idem_begin if idem_started else None,
                        wallet_id=wallet_id,
                        endpoint=idempotency_endpoint,
                        idempotency_key=idempotency_key,
                    )
            raise ToolPermissionDenied(
                reason,
                receipt=receipt_payload,
                details=permit_validation.details,
            )

    # --- Enterprise IGA gate (app/core/oidc_iga) ---------------------------
    # When the call rode in with an Authorization bearer whose issuer is a
    # pinned enterprise IdP (Okta / Entra ID), the HUMAN principal behind the
    # agent must hold a group/role that IGA_GROUP_POLICY_MAP grants for this
    # tool. This is the single choke point every governed execution funnels
    # through (JSON-RPC /mcp/messages, REST /mcp/tools/{id}/invoke, and the
    # standard /mcp endpoint all reach _execute_registered_tool via the
    # adapter seam), placed with the other pre-dispatch authorization gates:
    # after permit validation so a denial carries the same signed denied
    # receipt permit/policy denials produce, and before anything is charged
    # or dispatched. With IGA unconfigured, no bearer present, or an internal
    # JWT, auth.enterprise_bearer_token is None and this gate is inert.
    iga_denial_reason: str | None = None
    iga_denial_details: dict[str, Any] | None = None
    # The exact grant an ALLOW consumed a use under, kept so a later
    # pre-dispatch refusal that charges nothing can hand the use back.
    iga_granted_use: (
        tuple[EnterprisePrincipal, str, str, IGAUseReservation | None] | None
    ) = None
    try:
        enterprise_principal = _verified_enterprise_principal(
            auth.enterprise_bearer_token
        )
        if enterprise_principal is not None:
            async with _iga_transition(wallet_id, idempotency_key):
                iga_decision = await enforce_tool_call(enterprise_principal, tool_name)
            if not iga_decision.allowed:
                iga_denial_reason = iga_decision.reason
                iga_denial_details = {
                    "reason_code": iga_decision.reason,
                    **iga_decision.details,
                }
            elif iga_decision.group is not None and iga_decision.policy_id is not None:
                iga_granted_use = (
                    enterprise_principal,
                    iga_decision.group,
                    iga_decision.policy_id,
                    iga_decision.reservation,
                )
                if owned_record is not None:
                    owned_record["iga_granted_use"] = iga_granted_use
    except IGAError as exc:
        # Catches verification failures for bearers routed to the IGA layer
        # (bad signature / audience / expiry / kid from a pinned enterprise
        # issuer) and a malformed IGA_GROUP_POLICY_MAP surfaced by
        # enforce_tool_call: fail closed with the reason, never fall through
        # to ungoverned execution. A malformed IGA_TRUSTED_ISSUERS never
        # reaches this handler — is_iga_issuer_token fails closed to the
        # internal-JWT verifier (401 at auth time) and logs the config fault
        # at error level.
        iga_denial_reason = exc.reason
    if iga_denial_reason is not None:
        audit_event = await _audit_mcp_invocation(
            effects_committed=False,
            decision=decision,
            endpoint=endpoint,
            transport=transport,
            ok=False,
            error=iga_denial_reason,
            extra_metadata={
                "permit_id": permit_id,
                "idempotency_key": idempotency_key,
                "request_hash": effective_request_hash,
            },
        )
        receipt_payload = None
        if governed_call and permit_model:
            receipt_payload = await _finalize_governed_denial(
                unaccepted_action_owner_id=idem_begin.record_id if idem_begin else None,
                idem=idem,
                effects_committed=False,
                approval_consumed=False,
                permit_model=permit_model,
                wallet_id=wallet_id,
                key_id=auth.key_id,
                endpoint=idempotency_endpoint,
                idempotency_key=idempotency_key,
                tool_name=tool_name,
                request_payload=effective_request_payload,
                arguments=arguments,
                registered_cost=registered_cost,
                audit_event_id=audit_event.event_id,
                reason=iga_denial_reason,
                reason_code=iga_denial_reason,
                outcome="denied",
                status_code=403,
            )
        else:
            await _complete_governed_denial_idempotency(
                unaccepted_action_owner_id=idem_begin.record_id if idem_begin else None,
                idem=idem,
                idem_started=idem_started,
                wallet_id=wallet_id,
                endpoint=idempotency_endpoint,
                idempotency_key=idempotency_key,
                reason=iga_denial_reason,
            )
        raise ToolPermissionDenied(
            iga_denial_reason,
            receipt=receipt_payload,
            details=iga_denial_details,
        )

    simulation = False
    try:
        from ..core.runtime_mode import SERVICE_NAMES, is_simulation

        # A category outside SERVICE_NAMES has no SIMULATION_MODE_* setting
        # to read, so there is nothing to look up and nothing to warn about.
        # truth_for_category() applies the same rule when it labels such a
        # category "platform" for /mcp/tools.json. These keep the fail-open
        # default set above; a genuine lookup failure for a flagged category
        # still falls through to the warning.
        if category.value in SERVICE_NAMES:
            simulation = is_simulation(category.value)
    except Exception as exc:
        # Default to real-effects (simulation=False) but surface the
        # misconfiguration instead of swallowing it silently.
        logger.warning(
            "runtime_mode_check_failed",
            extra={"category": category.value, "error": str(exc)},
        )
        simulation = False
    policy = await evaluate_wallet_policy(
        wallet_id=wallet_id,
        tool_name=tool_name,
        service_category=category.value,
        estimated_cost=registered_cost,
        daily_spend_used=await money.get_daily_spend(wallet_id),
        simulation=simulation,
        # A permit that routes every invoke through the human-approval gate
        # below satisfies a policy's human_approval_required demand; the
        # policy's other constraints are still enforced.
        approval_gate_active=bool(
            governed_call
            and permit_model is not None
            and permit_model.requires_human_approval
        ),
    )
    policy_metadata = {
        "policy_id": policy.policy_id,
        "evaluated_constraints": policy.evaluated_constraints,
    }
    if not policy.allowed:
        trust_metadata = _trust_metadata(
            permit_id=permit_id,
            idempotency_key=idempotency_key,
            request_payload=effective_request_payload,
            arguments=arguments,
        )
        audit_event = await _audit_mcp_invocation(
            effects_committed=False,
            decision=decision,
            endpoint=endpoint,
            transport=transport,
            ok=False,
            error=policy.reason,
            extra_metadata={**policy_metadata, **trust_metadata},
        )
        if governed_call and permit_model:
            reason = policy.reason or "policy_denied"
            receipt_payload = await _finalize_governed_denial(
                unaccepted_iga_use=iga_granted_use,
                unaccepted_action_owner_id=idem_begin.record_id if idem_begin else None,
                idem=idem,
                effects_committed=False,
                approval_consumed=False,
                permit_model=permit_model,
                wallet_id=wallet_id,
                key_id=auth.key_id,
                endpoint=idempotency_endpoint,
                idempotency_key=idempotency_key,
                tool_name=tool_name,
                request_payload=effective_request_payload,
                arguments=arguments,
                registered_cost=registered_cost,
                audit_event_id=audit_event.event_id,
                reason=reason,
                reason_code=reason,
                outcome="denied",
                status_code=403,
            )
            # A policy denial's actionable constraint is the policy, not the
            # (valid) permit — permit_validation.details is None here. The
            # evaluated constraints describe the caller's own wallet policy,
            # which the wallet holder can already read.
            raise ToolPermissionDenied(
                reason,
                receipt=receipt_payload,
                details=(
                    {
                        "policy_id": policy.policy_id,
                        "reason_code": reason,
                        "evaluated_constraints": policy.evaluated_constraints,
                    }
                    if policy.policy_id
                    else None
                ),
            )
        raise _InvocationPermissionError(policy.reason)

    jev_escalated = False
    jev_metadata = {}
    jev_settings = get_settings()
    if jev_settings.JEV_RISK_GUARD != DuplicateGuardMode.OFF:
        # Governed terminal replays return above, before policy evaluation;
        # they reuse stored evidence and never ask Jev again.
        jev_event_id = (
            jev_audit_id(
                wallet_id,
                idempotency_endpoint,
                idempotency_key or "",
                request_hash=idem_begin.request_hash,
            )
            if governed_call and idem_begin is not None
            else None
        )
        stored_jev = (
            await load_jev_guard_metadata(jev_event_id, wallet_id)
            if jev_event_id is not None
            else None
        )
        checkpoint_missing = stored_jev is None
        if checkpoint_missing and jev_event_id is not None and permit_model:
            stored_jev = await load_legacy_jev_escalation(
                wallet_id=wallet_id,
                endpoint=idempotency_endpoint,
                idempotency_key=idempotency_key or "",
                permit_id=permit_model.permit_id,
                tool=tool_name,
                arguments=arguments,
                estimated_credits=registered_cost,
            )
        if stored_jev is None:
            evaluated = policy.evaluated_constraints.get("evaluated", [])
            tiers = [constraint.get("risk_tier") for constraint in evaluated]
            tier_order = {"low": 0, "medium": 1, "high": 2}
            policy_risk_tier = (
                max(tiers, key=lambda tier: tier_order[tier])
                if tiers and all(tier in tier_order for tier in tiers)
                else None
            )
            scope = (
                {
                    "scopes": json.loads(permit_model.scopes_json),
                    "allowed_tools": json.loads(permit_model.allowed_tools_json),
                    **_permit_constraints_snapshot(permit_model),
                }
                if permit_model
                else None
            )
            jev = await evaluate_jev_guard(
                tool_name=tool_name,
                tool_description=str(service.get("description") or ""),
                service_category=category.value,
                risk_tier=policy_risk_tier,
                permit_scope=scope,
                requires_human_approval=bool(
                    permit_model and permit_model.requires_human_approval
                ),
                arguments=arguments,
            )
            stored_jev = {
                **asdict(jev),
                "mode": jev_settings.JEV_RISK_GUARD.value,
                "advisory": True,
            }
        if checkpoint_missing and jev_event_id is not None:
            # This checkpoint survives pending approval abandoning its
            # idempotency record, and is recoverable after a worker crash.
            try:
                await record_audit_event(
                    event="jev.risk_guard",
                    event_id=jev_event_id,
                    wallet_id=wallet_id,
                    tool=tool_name,
                    endpoint=endpoint,
                    auth_source=decision.auth_source,
                    key_id=auth.key_id,
                    policy_decision_id=decision.decision_id,
                    request_id=request_id,
                    ok=True,
                    error=None,
                    metadata={"jev_risk_guard": stored_jev},
                )
            except (IntegrityError, AuditEventConflictError):
                winner = await load_jev_guard_metadata(jev_event_id, wallet_id)
                if winner is None:
                    raise
                stored_jev = winner
        jev_metadata = {"jev_risk_guard": stored_jev}
        policy_metadata.update(jev_metadata)
        jev_escalated = (
            jev_settings.JEV_RISK_GUARD == DuplicateGuardMode.ENFORCE
            and stored_jev["verdict"] == "escalate"
        )
        if jev_escalated and not (governed_call and permit_model):
            reason = "jev_risk_review_required"
            await _audit_mcp_invocation(
                effects_committed=False,
                decision=decision,
                endpoint=endpoint,
                transport=transport,
                ok=False,
                error=reason,
                extra_metadata=policy_metadata,
            )
            raise _InvocationPermissionError(reason)

    approval_check = None
    if (
        governed_call
        and permit_model
        and (permit_model.requires_human_approval or jev_escalated)
    ):
        # A disconnect can interrupt the single-use commit acknowledgement.
        # Record the exact approval scope before entering the gate so cleanup
        # can distinguish a still-retryable wait from a consumed decision.
        if owned_record is not None:
            owned_record["approval"] = (permit_model.permit_id, tool_name)
        approval_check = await _require_human_approval(
            decision=decision,
            permit_model=permit_model,
            wallet_id=wallet_id,
            key_id=auth.key_id,
            endpoint=endpoint,
            idempotency_endpoint=idempotency_endpoint,
            transport=transport,
            idem=idem,
            idempotency_key=idempotency_key,
            tool_name=tool_name,
            request_payload=effective_request_payload,
            arguments=arguments,
            registered_cost=registered_cost,
            advisory_metadata=jev_metadata,
            idem_record_id=idem_begin.record_id if idem_begin else None,
            unaccepted_iga_use=iga_granted_use,
        )

    # Permit schema v2: recipient_domain constraint for upstream calls
    if (
        governed_call
        and permit_model
        and permit_model.recipient_domain
        and execution_backend == "upstream_mcp"
    ):
        upstream_origin = str(service.get("upstream_origin", ""))
        origin_domain = extract_recipient_identity(upstream_origin)
        if not recipient_binding_matches(
            permit_model.recipient_domain, upstream_origin
        ):
            audit_event = await _audit_mcp_invocation(
                effects_committed=False,
                decision=decision,
                endpoint=endpoint,
                transport=transport,
                ok=False,
                error="permit_recipient_domain_mismatch",
                extra_metadata={
                    **jev_metadata,
                    "permit_id": permit_id,
                    "expected_domain": permit_model.recipient_domain,
                    "actual_domain": origin_domain,
                    "idempotency_key": idempotency_key,
                },
            )
            receipt_payload = await _finalize_governed_denial(
                unaccepted_iga_use=iga_granted_use,
                unaccepted_action_owner_id=idem_begin.record_id if idem_begin else None,
                idem=idem,
                effects_committed=False,
                approval_consumed=approval_check is not None,
                permit_model=permit_model,
                wallet_id=wallet_id,
                key_id=auth.key_id,
                endpoint=idempotency_endpoint,
                idempotency_key=idempotency_key,
                tool_name=tool_name,
                request_payload=effective_request_payload,
                arguments=arguments,
                registered_cost=registered_cost,
                audit_event_id=audit_event.event_id,
                reason="permit_recipient_domain_mismatch",
                reason_code="permit_recipient_domain_mismatch",
                outcome="denied",
                status_code=403,
                approval_id=(approval_check.approval_id if approval_check else None),
                counterparty=extract_recipient_identity(upstream_origin),
            )
            raise ToolPermissionDenied(
                "permit_recipient_domain_mismatch",
                receipt=receipt_payload,
            )

    dispatch_service: McpDispatchAttemptService | None = (
        get_mcp_dispatch_attempt_service()
        if execution_backend == "upstream_mcp"
        else None
    )
    dispatch_attempt = None

    # Past this line a reservation, a prepared attempt, a consumed quote or a
    # charge may exist, so the wrapper may no longer abandon the record for an
    # arbitrary fault: it could not also hand those back without risking a
    # second release. Every fault before it provably held none of them.
    if owned_record is not None:
        owned_record["past_precharge_span"] = True

    # Linearize authorization as late as possible. For a remote call, reserve
    # permit budget and create the recoverable prepared checkpoint in the same
    # transaction; a durable reservation can therefore never exist without an
    # attempt the reconciler knows how to compensate.
    call = _InvocationContext(
        tool_name=tool_name,
        arguments=arguments,
        effective_request_payload=effective_request_payload,
        effective_request_hash=effective_request_hash,
        wallet_id=wallet_id,
        key_id=auth.key_id,
        permit_id=permit_id,
        endpoint=endpoint,
        transport=transport,
        governed_call=governed_call,
        idem=idem,
        idem_begin=idem_begin,
        idempotency_endpoint=idempotency_endpoint,
        idempotency_key=idempotency_key,
        registered_cost=registered_cost,
        decision=decision,
        policy_metadata=policy_metadata,
        approval_check=approval_check,
    )
    if governed_call:
        reservation = await _reserve_governed_invocation(
            call,
            auth=auth,
            intent_id=intent_id,
            dispatch_service=dispatch_service,
            service=service,
            permit_model=permit_model,
            owned_record=owned_record,
            action_bound=action_identity is not None,
            verified_intent=verified_intent,
            effective_request_hash=effective_request_hash,
            iga_granted_use=iga_granted_use,
            jev_metadata=jev_metadata,
            idem_started=idem_started,
        )
        if isinstance(reservation, _ReplayedInvocation):
            return reservation.response
        permit_model, dispatch_attempt = reservation

    description = f"MCP {transport} invoke {tool_name}"
    if quoted is not None and quote_id:

        async def release_quote_reservation(reason: str) -> bool:
            """Undo this call's hold only while it cannot have dispatched."""
            if dispatch_service is not None and dispatch_attempt is not None:
                if action_identity is not None:
                    raise IdempotencyInProgressError("idempotency_in_progress")
                try:
                    await dispatch_service.abandon_effect_free_prepared_attempt(
                        attempt_id=dispatch_attempt.attempt_id,
                        expected_updated_at=dispatch_attempt.updated_at,
                    )
                except DispatchAttemptConflictError:
                    # Cleanup cannot prove the attempt remained effect-free. Any
                    # dispatch conflict (claim unavailable, terminal conflict,
                    # commit-uncertain, ...) means a durable owner may have
                    # advanced it, so do not publish the legacy denial over it;
                    # reconciliation now owns classification.
                    raise IdempotencyInProgressError(
                        "idempotency_in_progress"
                    ) from None
            elif governed_call and permit_model:
                # The quote was lost before anything ran: the reservation taken
                # just above is entirely unspent, so both halves of it go back.
                return await _release_local_permit_reservation(
                    permit_model,
                    registered_cost,
                    tool_name,
                    reason=reason,
                )
            return True

        try:
            consumed = await get_quote_service().consume(
                quote_id, idempotency_key=idempotency_key
            )
        except (Exception, asyncio.CancelledError) as exc:

            async def unwind_quote_fault() -> None:
                # A lost acknowledgement may mean the quote did commit. Never
                # reopen it. No charge was attempted, so return the permit, then
                # let the wrapper abandon only the exact owner and its IGA use.
                if await release_quote_reservation("quote_consume_failed"):
                    if approval_check is not None:
                        return
                    if owned_record is not None and owned_record.get("record_id"):
                        owned_record.pop("past_precharge_span", None)
                    else:
                        await _release_iga_use(
                            iga_granted_use, tool_name, reason="quote_consume_failed"
                        )
                elif owned_record is not None:
                    # Even a typed contention error must not free a key over a
                    # partially compensated reservation.
                    owned_record.pop("record_id", None)

            await _finish_precharge_cleanup(unwind_quote_fault(), exc)
            raise
        if not consumed:
            reason = QUOTE_REASON_CONSUMED
            await release_quote_reservation(reason)
            # Reached only once the refusal is proven to have dispatched
            # nothing -- remotely because the abandon above succeeded, locally
            # because no durable owner exists at all. Releasing the enterprise
            # use any earlier would hand its max_uses and velocity budget back
            # for an invocation another owner may still go on to send, letting
            # that invocation escape the cap entirely. The conflict path above
            # keeps the use on purpose: cleanup could not prove the attempt
            # effect-free, so leaving the budget spent is the safe answer.
            await _release_iga_use(iga_granted_use, tool_name, reason=reason)
            await _audit_mcp_invocation(
                effects_committed=False,
                decision=decision,
                endpoint=endpoint,
                transport=transport,
                ok=False,
                error=reason,
                extra_metadata={
                    **jev_metadata,
                    "quote_id": quote_id,
                    "permit_id": permit_id,
                    "idempotency_key": idempotency_key,
                    "request_hash": effective_request_hash,
                },
            )
            await _complete_governed_denial_idempotency(
                unaccepted_action_owner_id=idem_begin.record_id if idem_begin else None,
                approval_consumed=approval_check is not None,
                idem=idem,
                idem_started=idem_started,
                wallet_id=wallet_id,
                endpoint=idempotency_endpoint,
                idempotency_key=idempotency_key,
                reason=reason,
            )
            raise _InvocationPermissionError(reason)

    async def _repair_pre_dispatch(exc: BaseException) -> Any:
        """Finalize a remote checkpoint that failed before dispatch.

        Only valid when a prepared attempt exists. Reconciliation is the sole
        owner of an attempt-keyed reservation: it drives the attempt terminal
        and gives the budget back through ``release_dispatch_budget_once``.
        Never release that reservation by hand alongside this -- the stale
        sweep would finalize the attempt later and release it a second time.
        """
        assert dispatch_attempt is not None
        assert idempotency_key
        try:
            await get_mcp_dispatch_reconciliation_service().reconcile_attempt(
                dispatch_attempt.attempt_id,
                prepared_error_code="upstream_pre_dispatch_failed",
            )
            replayed = await idem.begin_with_record(
                wallet_id=wallet_id,
                endpoint=idempotency_endpoint,
                idempotency_key=idempotency_key,
                request_payload=effective_request_payload,
                operation_kind="upstream_mcp",
            )
        except Exception:
            logger.exception(
                "mcp_upstream_pre_dispatch_reconciliation_failed",
                extra={"dispatch_attempt_id": dispatch_attempt.attempt_id},
            )
            raise exc
        if replayed.replay is not None and replayed.replay.response_json is not None:
            if (
                quoted is not None
                and quote_id
                and dispatch_service is not None
                and replayed.record_id == dispatch_attempt.idempotency_record_id
            ):
                # A refunded receipt can also follow a committed debit. Only
                # the reconciled attempt can prove there was no debit or send.
                try:
                    context = await dispatch_service.get_context(
                        dispatch_attempt.attempt_id
                    )
                    terminal = context.attempt if context else None
                    if (
                        terminal is not None
                        and terminal.state == "returned_error"
                        and terminal.error_code == "upstream_pre_dispatch_failed"
                        and terminal.dispatched_at is None
                        and terminal.dispatch_claim_hash is None
                        and terminal.ledger_entry_id is None
                        and terminal.credits_charged == 0
                        and terminal.budget_released_at is not None
                    ):
                        await get_quote_service().release(
                            quote_id, idempotency_key=idempotency_key
                        )
                except Exception:
                    logger.exception(
                        "mcp_pre_dispatch_quote_release_failed",
                        extra={"dispatch_attempt_id": dispatch_attempt.attempt_id},
                    )
            await _raise_replayed_error(replayed.replay)
            return replayed.replay.response_json
        raise exc

    try:
        (
            charge_result,
            credits_charged,
            dispatch_attempt,
        ) = await _charge_and_checkpoint(
            money=money,
            idem=idem,
            dispatch_service=dispatch_service,
            dispatch_attempt=dispatch_attempt,
            governed_call=governed_call,
            wallet_id=wallet_id,
            category=category,
            charge_units=charge_units,
            request_path=endpoint,
            description=description,
            idempotency_endpoint=idempotency_endpoint,
            idempotency_key=idempotency_key,
            idempotency_record_id=(
                idem_begin.record_id if governed_call and idem_begin else None
            ),
            registered_cost=registered_cost,
            tool_name=tool_name,
        )
    except asyncio.CancelledError as exc:
        # Only local reservations have no durable dispatch owner. A missing
        # charge return is not evidence of rollback, even before mark_charged.
        if (
            governed_call
            and dispatch_service is None
            and action_identity is None
            and permit_model is not None
            and idem_begin is not None
            and idempotency_key
        ):

            async def unwind_cancelled_charge() -> None:
                if not await idem.cancelled_invoke_is_unspent(
                    wallet_id=wallet_id,
                    endpoint=idempotency_endpoint,
                    idempotency_key=idempotency_key,
                    expected_record_id=idem_begin.record_id,
                ):
                    return
                if not await _release_local_permit_reservation(
                    permit_model, registered_cost, tool_name, reason="charge_cancelled"
                ):
                    return
                # Unlike a cancellation inside consume(), this call received
                # the successful consume result. Return only its own quote.
                if quoted is not None and quote_id:
                    await get_quote_service().release(
                        quote_id, idempotency_key=idempotency_key
                    )
                if owned_record is not None and approval_check is None:
                    owned_record.pop("past_precharge_span", None)

            await _finish_precharge_cleanup(unwind_cancelled_charge(), exc)
        raise
    except LedgerOperationConflictError:
        # A durable owner (a concurrent activation, or the reconciler) advanced
        # this operation while we were working, so this activation may not
        # classify its outcome. That is the same fact DispatchAttemptConflictError
        # carries above, and it earns the same retryable envelope instead of the
        # unclassified catch-all. Restarting the debit transaction can surface
        # this more often -- an attempt may advance during a backoff -- so the
        # mapping belongs with the retry, not after it.
        raise IdempotencyInProgressError("idempotency_in_progress") from None
    except LedgerWriteContendedError:
        if action_identity is not None and dispatch_attempt is not None:
            # Accepted action authority never reopens. Keep preparation and its
            # reservation for action-aware terminal reconciliation.
            raise IdempotencyInProgressError("idempotency_in_progress") from None
        # Every attempt at the debit rolled back whole, so no money moved and
        # nothing was dispatched. What IS committed is the permit reservation
        # and the in-progress idempotency record, and neither heals itself: the
        # reaper deliberately leaves a local record with no debit "exactly as
        # found" (app/services/idempotency.py), and a reservation is reclaimed
        # only when the permit expires or is revoked. Left alone, a caller that
        # follows the documented advice and retries its key would get
        # idempotency_in_progress forever, against a reservation it can never
        # spend. Hand both back, on either backend, so that the retryable answer
        # this raises is one the caller can actually act on.
        if dispatch_service is not None and dispatch_attempt is not None:
            # Remote keeps its reservation on the prepared attempt, and that row
            # also holds a foreign key to the idempotency record, so neither can
            # be unwound by hand from here. This is the primitive that fits:
            # it re-proves the attempt never claimed, never dispatched and never
            # charged -- exactly what this exception guarantees -- then deletes
            # it and returns the reservation in a single transaction, so no
            # later sweep can release the same reservation twice. With the row
            # gone the foreign key is gone, and the key frees like a local one.
            #
            # Reconciling the attempt instead would be safe for the money but
            # wrong for the caller: it publishes a terminal outcome, so a retry
            # of this key could never run, and momentary contention would become
            # a permanent verdict on the remote path while the local path
            # answered the same fault as retryable.
            try:
                await dispatch_service.abandon_effect_free_prepared_attempt(
                    attempt_id=dispatch_attempt.attempt_id,
                    expected_updated_at=dispatch_attempt.updated_at,
                )
            except DispatchAttemptConflictError:
                # Same reasoning as the lost quote above: any dispatch conflict
                # means a durable owner may have advanced the attempt, so
                # cleanup cannot prove it stayed effect-free and reconciliation
                # owns the classification from here.
                raise IdempotencyInProgressError("idempotency_in_progress") from None
            dispatch_attempt = None
        # Local: nothing durable owns this reservation, so unwind it directly.
        # Each compensation is guarded on its own: a failure to unwind must not
        # replace the contention error with a second, less informative one.
        elif governed_call and permit_model is not None:
            # Nothing ran and nothing was charged, and this path's whole answer
            # is "retry this key" -- so a use left consumed here would deny the
            # very retry being advised.
            await _release_local_permit_reservation(
                permit_model,
                registered_cost,
                tool_name,
                reason="ledger_write_contended",
            )
        # Reached only once the refusal is proven to have dispatched nothing:
        # remotely the abandon above re-proved it, locally no durable owner
        # exists. Releasing the enterprise use any earlier would give its
        # max_uses and velocity budget back for an invocation another owner may
        # still send, letting that call escape the cap. The conflict path above
        # keeps the use deliberately -- cleanup could not prove the attempt
        # effect-free, so the budget stays spent.
        await _release_iga_use(
            iga_granted_use, tool_name, reason="ledger_write_contended"
        )
        # The quote was consumed just above the debit and the debit rolled back
        # whole, so the price lock was never spent. Hand it back on the same
        # proof as the use above, or the retry this answer advises meets
        # quote_already_consumed. The generic branch below does not do this: an
        # unclassified fault there cannot prove the debit did not commit.
        if quoted is not None and quote_id:
            try:
                await get_quote_service().release(
                    quote_id, idempotency_key=idempotency_key
                )
            except Exception:
                logger.exception(
                    "mcp_contended_quote_release_failed",
                    extra={"quote_id": quote_id},
                )
        try:
            await _audit_mcp_invocation(
                effects_committed=False,
                decision=decision,
                endpoint=endpoint,
                transport=transport,
                ok=False,
                error="ledger_write_contended",
                dispatch_attempt=dispatch_attempt,
                extra_metadata=policy_metadata,
            )
        except Exception:
            logger.exception("mcp_contended_audit_failed")
        if governed_call and idem_begin is not None and idempotency_key:
            try:
                # abandon() refuses to delete a record carrying a response or a
                # ledger entry, so this can never erase evidence that money
                # moved. Here neither exists, by construction.
                await idem.abandon(
                    wallet_id=wallet_id,
                    endpoint=idempotency_endpoint,
                    idempotency_key=idempotency_key,
                    expected_record_id=idem_begin.record_id,
                )
            except Exception:
                logger.exception(
                    "mcp_contended_idempotency_abandon_failed",
                    extra={"wallet_id": wallet_id},
                )
        raise
    except Exception as exc:
        if dispatch_attempt is None or idem_begin is None or not idempotency_key:
            raise
        return await _repair_pre_dispatch(exc)
    if isinstance(charge_result, InsufficientFundsResponse):
        # The quote was consumed just above but no credits moved. Hand the
        # commitment back so a wallet top-up inside the window can still use
        # the price it was promised.
        if quoted is not None and quote_id:
            await get_quote_service().release(quote_id, idempotency_key=idempotency_key)
        denial_reason = charge_result.error
        denial_status = 402 if denial_reason == "insufficient_funds" else 403
        if dispatch_service is not None and dispatch_attempt is not None:
            try:
                dispatch_attempt = await dispatch_service.complete_pre_dispatch_failure(
                    attempt_id=dispatch_attempt.attempt_id,
                    expected_updated_at=dispatch_attempt.updated_at,
                    result_payload={"error": denial_reason},
                    error_code=denial_reason,
                    max_result_bytes=settings.MCP_UPSTREAM_MAX_RESPONSE_BYTES,
                )
            except DispatchAttemptConflictError:
                # Any dispatch conflict here means the durable row may have been
                # advanced by its owner/reconciler; surface the retryable
                # in-progress envelope instead of a generic internal error.
                raise IdempotencyInProgressError("idempotency_in_progress") from None
            # The attempt is now terminal and was never sent, and that is the
            # whole proof the enterprise release needs -- so it runs here, not
            # after the budget cleanup below. That cleanup is independently
            # fallible (retry exhaustion, a permit or attempt row gone missing)
            # and reconciliation answers for its reservation; nothing answers
            # for the process-local use counters, so a use left spent behind a
            # failed budget release would deny a max_uses=1 principal until
            # restart for a call that provably never ran. Releasing any earlier
            # than this -- before the attempt is driven terminal -- would hand
            # the max_uses and velocity budget back for an invocation a
            # conflicting owner may still send, letting that call escape the
            # cap; the conflict path above keeps the use on purpose. The
            # release is best-effort, so it cannot stop the budget going back.
            await _release_iga_use(iga_granted_use, tool_name, reason=denial_reason)
            await get_permit_service().release_dispatch_budget_once(
                dispatch_attempt.attempt_id,
                caller=CallerIdentity.for_wallet(wallet_id),
            )
        else:
            if governed_call and permit_model:
                # The wallet could not cover the call, so it never ran. This is
                # the denial the caller is expected to act on -- top up and try
                # again -- which makes leaving the per-tool use consumed the
                # most damaging place to do it: on a cap of one, the retry the
                # denial invites is refused for a call that never happened.
                await _release_local_permit_reservation(
                    permit_model,
                    registered_cost,
                    tool_name,
                    reason=denial_reason,
                )
            # Locally no durable owner exists, so the refusal is proven to have
            # dispatched nothing the moment it is raised, and the reservation
            # release above is guarded half by half and never raises.
            await _release_iga_use(iga_granted_use, tool_name, reason=denial_reason)
        audit_event = await _audit_mcp_invocation(
            effects_committed=False,
            decision=decision,
            endpoint=endpoint,
            transport=transport,
            ok=False,
            error=denial_reason,
            dispatch_attempt=dispatch_attempt,
            extra_metadata={
                **policy_metadata,
                **_trust_metadata(
                    permit_id=permit_id,
                    idempotency_key=idempotency_key,
                    request_payload=effective_request_payload,
                    arguments=arguments,
                ),
                **_dispatch_audit_metadata(dispatch_attempt),
                **_approval_metadata(approval_check),
            },
        )
        if governed_call and permit_model:
            receipt_outcome = (
                "failed_refunded"
                if dispatch_attempt is not None
                else (
                    "insufficient_funds"
                    if denial_reason == "insufficient_funds"
                    else "denied"
                )
            )
            receipt_payload = await _finalize_governed_denial(
                idem=idem,
                effects_committed=False,
                approval_consumed=approval_check is not None,
                permit_model=permit_model,
                wallet_id=wallet_id,
                key_id=auth.key_id,
                endpoint=idempotency_endpoint,
                idempotency_key=idempotency_key,
                tool_name=tool_name,
                request_payload=effective_request_payload,
                arguments=arguments,
                registered_cost=registered_cost,
                audit_event_id=audit_event.event_id,
                reason=denial_reason,
                reason_code=denial_reason,
                outcome=receipt_outcome,
                status_code=denial_status,
                idempotency_record_id=(
                    idem_begin.record_id if idem_begin is not None else None
                ),
                dispatch_attempt_id=(
                    dispatch_attempt.attempt_id
                    if dispatch_attempt is not None
                    else None
                ),
                approval_id=(approval_check.approval_id if approval_check else None),
                counterparty=(
                    extract_recipient_identity(dispatch_attempt.upstream_origin)
                    if dispatch_attempt is not None
                    else None
                ),
            )
            raise GovernedToolError(
                denial_reason,
                receipt=receipt_payload,
                status_code=denial_status,
                jsonrpc_code=_status_to_jsonrpc_code(
                    denial_status,
                    denial_reason,
                ),
            )
        raise ValueError(denial_reason)

    # money.charge() is only ever invoked here without dry_run=True, so a real
    # (non-simulated) LedgerEntry is the only non-error outcome; this also
    # narrows the type for the ledger_entry_id/entry_id accesses below.
    assert isinstance(charge_result, LedgerEntry), (
        f"Expected LedgerEntry from non-dry-run charge, got {type(charge_result).__name__}"
    )
    assert credits_charged is not None

    if execution_backend == "upstream_mcp":
        assert upstream_executor is not None
        assert dispatch_service is not None
        assert dispatch_attempt is not None
        assert permit_model is not None
        assert idem_begin is not None
        assert idempotency_key is not None
        return await _execute_upstream_after_charge(
            executor=upstream_executor,
            dispatch_service=dispatch_service,
            dispatch_attempt=dispatch_attempt,
            decision=decision,
            money=money,
            idem=idem,
            permit_model=permit_model,
            wallet_id=wallet_id,
            key_id=auth.key_id,
            endpoint=endpoint,
            idempotency_endpoint=idempotency_endpoint,
            transport=transport,
            idempotency_key=idempotency_key,
            idempotency_record_id=idem_begin.record_id,
            request_hash=idem_begin.request_hash,
            native_idempotency_key=(
                action_identity.native_idempotency_key if action_identity else None
            ),
            tool_name=tool_name,
            request_payload=effective_request_payload,
            arguments=arguments,
            registered_cost=registered_cost,
            credits_charged=credits_charged,
            ledger_entry_id=charge_result.entry_id,
            description=description,
            policy_metadata=policy_metadata,
            approval_check=approval_check,
        )

    assert func is not None
    result = await _dispatch_local_after_charge(
        call,
        func=func,
        money=money,
        permit_model=permit_model,
        charge_result=charge_result,
        credits_charged=credits_charged,
        description=description,
    )

    return await _finalize_local_success(
        call,
        result=result,
        permit_model=permit_model,
        charge_result=charge_result,
        credits_charged=credits_charged,
    )


@dataclass(frozen=True, slots=True, kw_only=True, repr=False)
class _InvocationContext:
    """Inputs shared by budget reservation, execution and receipt persistence.

    The permit returned by reservation and the subsequent charge travel
    separately. An earlier permit snapshot cannot authorize execution.
    """

    tool_name: str
    arguments: dict[str, Any]
    effective_request_payload: dict[str, Any]
    # Hash of the admitted request, computed before execution. Receipts for
    # local calls carry this hash, never a hash of the payload after the
    # handler runs: a handler that mutates a nested argument would otherwise
    # change the stored hash and defeat receipt-based lookups for its own
    # call.
    effective_request_hash: str
    wallet_id: str
    key_id: str | None
    permit_id: str | None
    endpoint: str
    transport: str
    governed_call: bool
    idem: IdempotencyService
    idem_begin: IdempotencyBegin | None
    idempotency_endpoint: str
    idempotency_key: str | None
    registered_cost: Decimal
    decision: PolicyDecision
    policy_metadata: dict[str, Any]
    approval_check: ApprovalCheck | None


@dataclass(frozen=True, slots=True, repr=False)
class _ReplayedInvocation:
    """Prepare discovered a completed intent. No charge or dispatch is due."""

    response: dict[str, Any]


async def _reserve_governed_invocation(
    call: _InvocationContext,
    *,
    auth: AuthContext,
    intent_id: str | None,
    dispatch_service: McpDispatchAttemptService | None,
    service: dict[str, Any],
    permit_model: PermitModel | None,
    owned_record: dict[str, Any] | None,
    action_bound: bool,
    verified_intent: VerifiedIntent | None,
    effective_request_hash: str,
    iga_granted_use: tuple[EnterprisePrincipal, str, str, IGAUseReservation | None]
    | None,
    jev_metadata: dict[str, Any],
    idem_started: bool,
) -> tuple[PermitModel | None, McpDispatchAttemptModel | None] | _ReplayedInvocation:
    """Reserve once, return an authorized replay, or finish a denial."""
    dispatch_attempt = None
    if dispatch_service is not None:
        if call.idem_begin is None or permit_model is None:
            raise RuntimeError("upstream_governance_context_missing")
        try:
            (
                permit_validation,
                dispatch_attempt,
            ) = await dispatch_service.authorize_reserve_and_prepare(
                verified_intent=verified_intent,
                idempotency_record_id=call.idem_begin.record_id,
                wallet_id=call.wallet_id,
                permit_id=permit_model.permit_id,
                approval_id=(
                    call.approval_check.approval_id if call.approval_check else None
                ),
                key_id=call.key_id,
                public_tool_id=call.tool_name,
                upstream_tool_name=str(service["upstream_tool_name"]),
                upstream_origin=str(service["upstream_origin"]),
                request_hash=call.idem_begin.request_hash,
                credits_authorized=call.registered_cost,
                arguments=call.arguments,
                intent_id=intent_id,
            )
        except IntentIdCrossKeyReplay as replay_exc:
            # Same intent under a new key already finished: return the
            # prior receipt without a second debit or dispatch, and bind
            # that outcome to this key so retries of the new key also
            # replay. Receipt retrieval must not keep the IGA use spent
            # for an invocation that did not dispatch.
            await _release_iga_use(
                iga_granted_use,
                call.tool_name,
                reason="intent_id_cross_key_replay",
            )
            adopted = IdempotencyReplay(
                response_reference=replay_exc.response_reference,
                response_json=replay_exc.response_json,
                status_code=replay_exc.status_code,
            )
            try:
                await _assert_governed_replay_access(
                    permit_id=call.permit_id,
                    wallet_id=call.wallet_id,
                    tool_name=call.tool_name,
                    key_id=call.key_id,
                    replay=adopted,
                )
                await _assert_replay_iga_access(auth=auth, tool_name=call.tool_name)
            except ToolPermissionDenied:
                await call.idem.abandon(
                    wallet_id=call.wallet_id,
                    endpoint=call.idempotency_endpoint,
                    idempotency_key=call.idempotency_key or "",
                    expected_record_id=call.idem_begin.record_id,
                )
                if owned_record is not None:
                    owned_record.pop("record_id", None)
                raise
            await call.idem.complete(
                wallet_id=call.wallet_id,
                endpoint=call.idempotency_endpoint,
                idempotency_key=call.idempotency_key or "",
                response_reference=replay_exc.response_reference,
                response_json=replay_exc.response_json,
                status_code=replay_exc.status_code,
                expected_record_id=call.idem_begin.record_id,
            )
            if owned_record is not None:
                owned_record.pop("record_id", None)
            await _raise_replayed_error(adopted)
            return _ReplayedInvocation(replay_exc.response_json)
        except IdempotencyInProgressError:
            # Cross-key intent still flying (or prepare contention that
            # surfaces as in-progress). Do not mint a terminal
            # upstream_prepare_failed against this new key. Hand the IGA
            # use back and abandon the claim so a later retry can adopt
            # the prior outcome once it finishes.
            await _release_iga_use(
                iga_granted_use,
                call.tool_name,
                reason="idempotency_in_progress",
            )
            await call.idem.abandon(
                wallet_id=call.wallet_id,
                endpoint=call.idempotency_endpoint,
                idempotency_key=call.idempotency_key or "",
                expected_record_id=call.idem_begin.record_id,
            )
            if owned_record is not None:
                owned_record.pop("record_id", None)
            # Even if another owner claimed the row, answer retryable
            # in-progress rather than a prepare failure.
            raise
        except DispatchPrepareCommitUncertainError:
            # A durable attempt may already exist or have advanced. Only
            # its owner/reconciler may classify it; this activation must
            # not write a competing receipt or complete idempotency.
            raise IdempotencyInProgressError("idempotency_in_progress") from None
        except PermitWriteContendedError:
            # The reservation's counter predicate lost to a concurrent
            # move and its transaction rolled back: no attempt, no
            # reservation, nothing to compensate. This is not a prepare
            # failure to complete against the key (that would replay a
            # transient loss forever for a call that is in budget and
            # under its cap). It reaches the governed wrapper, which
            # releases the in-progress record and answers -32005 so the
            # caller retries the same key.
            raise
        except Exception as exc:
            if action_bound and not isinstance(exc, DispatchPrepareRolledBackError):
                # Unknown preparation failures cannot prove non-acceptance.
                raise IdempotencyInProgressError("idempotency_in_progress") from exc
            reason = "upstream_prepare_failed"
            audit_event = await _audit_mcp_invocation(
                effects_committed=False,
                decision=call.decision,
                endpoint=call.endpoint,
                transport=call.transport,
                ok=False,
                error=reason,
                extra_metadata={
                    **call.policy_metadata,
                    **_trust_metadata(
                        permit_id=call.permit_id,
                        idempotency_key=call.idempotency_key,
                        request_payload=call.effective_request_payload,
                        arguments=call.arguments,
                    ),
                    **_approval_metadata(call.approval_check),
                },
            )
            prepare_failure_receipt = await _finalize_governed_denial(
                unaccepted_iga_use=iga_granted_use,
                unaccepted_action_owner_id=call.idem_begin.record_id,
                idem=call.idem,
                effects_committed=False,
                approval_consumed=call.approval_check is not None,
                permit_model=permit_model,
                wallet_id=call.wallet_id,
                key_id=call.key_id,
                endpoint=call.idempotency_endpoint,
                idempotency_key=call.idempotency_key,
                tool_name=call.tool_name,
                request_payload=call.effective_request_payload,
                arguments=call.arguments,
                registered_cost=call.registered_cost,
                audit_event_id=audit_event.event_id,
                reason=reason,
                reason_code=reason,
                outcome="failed_refunded",
                status_code=502,
                idempotency_record_id=call.idem_begin.record_id,
                approval_id=(
                    call.approval_check.approval_id if call.approval_check else None
                ),
            )
            raise GovernedToolError(
                reason,
                receipt=prepare_failure_receipt,
                status_code=502,
                jsonrpc_code=-32006,
            ) from exc
    else:
        # Permit counters are not keyed by invocation. Wait for the one
        # reservation's verdict even if the requester disconnects during
        # commit. Never infer ownership from an aggregate permit balance.
        reservation = asyncio.create_task(
            get_permit_service().authorize_and_reserve(
                permit_id=call.permit_id or "",
                wallet_id=call.wallet_id,
                tool_name=call.tool_name,
                estimated_credits=call.registered_cost,
                key_id=call.key_id,
                arguments=call.arguments,
                request_hash=effective_request_hash,
            )
        )
        try:
            # A PermitReservationRolledBackError from here reaches the
            # governed wrapper, which releases the in-progress record so the
            # same key can be retried. A fault raised by the reservation's
            # COMMIT is not that type: the wrapper keeps the record.
            permit_validation = await asyncio.shield(reservation)
        except asyncio.CancelledError as exc:

            async def unwind_reservation() -> None:
                try:
                    verdict = await reservation
                except (PermitWriteContendedError, PermitReservationRolledBackError):
                    # The counter transaction rolled back. Restore the
                    # wrapper's pre-reservation cleanup without decrementing
                    # any other caller's counters or freeing a spent approval.
                    if owned_record is not None and call.approval_check is None:
                        owned_record.pop("past_precharge_span", None)
                    return
                if verdict.allowed:
                    if (
                        verdict.permit is None
                        or not await _release_local_permit_reservation(
                            verdict.permit,
                            call.registered_cost,
                            call.tool_name,
                            reason="reservation_cancelled",
                        )
                    ):
                        return
                if owned_record is not None and call.approval_check is None:
                    owned_record.pop("past_precharge_span", None)

            await _finish_precharge_cleanup(unwind_reservation(), exc)
            raise
    permit_model = permit_validation.permit
    if not permit_validation.allowed:
        # The final authorization refused the reservation. If the denial
        # write fails, the wrapper still owns the unspent enterprise use.
        if owned_record is not None and call.approval_check is None:
            owned_record.pop("past_precharge_span", None)
        audit_event = await _audit_mcp_invocation(
            effects_committed=False,
            decision=call.decision,
            endpoint=call.endpoint,
            transport=call.transport,
            ok=False,
            error=permit_validation.reason,
            extra_metadata={
                "permit_id": call.permit_id,
                "idempotency_key": call.idempotency_key,
                "request_hash": effective_request_hash,
                **(
                    {"denial_details": permit_validation.details}
                    if permit_validation.details
                    else {}
                ),
                **_approval_metadata(call.approval_check),
                **jev_metadata,
            },
        )
        receipt_payload = None
        reason = permit_validation.reason or "permit_denied"
        if permit_model:
            receipt_payload = await _finalize_governed_denial(
                unaccepted_iga_use=iga_granted_use,
                unaccepted_action_owner_id=call.idem_begin.record_id
                if call.idem_begin
                else None,
                idem=call.idem,
                effects_committed=False,
                approval_consumed=call.approval_check is not None,
                permit_model=permit_model,
                wallet_id=call.wallet_id,
                key_id=call.key_id,
                endpoint=call.idempotency_endpoint,
                idempotency_key=call.idempotency_key,
                tool_name=call.tool_name,
                request_payload=call.effective_request_payload,
                arguments=call.arguments,
                registered_cost=call.registered_cost,
                audit_event_id=audit_event.event_id,
                reason=reason,
                reason_code=reason,
                outcome="denied",
                status_code=403,
                approval_id=(
                    call.approval_check.approval_id if call.approval_check else None
                ),
            )
        elif permit_validation.reason:
            await _complete_governed_denial_idempotency(
                approval_consumed=call.approval_check is not None,
                unaccepted_iga_use=iga_granted_use,
                tool_name=call.tool_name,
                unaccepted_action_owner_id=call.idem_begin.record_id
                if call.idem_begin
                else None,
                idem=call.idem,
                idem_started=idem_started,
                wallet_id=call.wallet_id,
                endpoint=call.idempotency_endpoint,
                idempotency_key=call.idempotency_key,
                reason=permit_validation.reason,
            )
        raise ToolPermissionDenied(
            reason,
            receipt=receipt_payload,
            details=permit_validation.details,
        )
    return permit_model, dispatch_attempt


async def _dispatch_local_after_charge(
    call: _InvocationContext,
    *,
    func: Callable[..., Any],
    money: AgentMoney,
    permit_model: PermitModel | None,
    charge_result: LedgerEntry,
    credits_charged: Decimal,
    description: str,
) -> Any:
    """Run a local tool once. Compensate and record any tool failure here."""
    try:
        if inspect.iscoroutinefunction(func):
            result = await func(**call.arguments)
        else:
            result = func(**call.arguments)
    except Exception as exc:
        try:
            await money.refund_charge(
                wallet_id=call.wallet_id,
                charge_entry_id=charge_result.entry_id,
                description=f"Refund {description}",
                caller=CallerIdentity.for_wallet(call.wallet_id),
            )
        except Exception as refund_exc:
            # The diagnostic reason carries the refund store's and, below, the
            # audit store's text to the server log. The other reason names the
            # tool's error but not infrastructure text and is stored for replay
            # on a governed call. Routes answer the bare ``refund_failed`` code
            # and a signed receipt carries that code alone. The audit event
            # stores only the fixed code because the wallet's key can read it
            # and its signed error cannot be redacted. Without a governed call,
            # the diagnostic reason reaches the route's catch-all, which logs
            # it under a correlation id and answers ``internal_error``.
            diagnostic_error = f"refund_failed:{refund_exc}; tool_error:{exc}"
            error = f"refund_failed; tool_error:{exc}"
            logger.error(
                "Failed to refund MCP charge %s after tool error: %s; tool error: %s",
                charge_result.entry_id,
                _sanitize_log_message(refund_exc),
                _sanitize_log_message(exc),
            )
            audit_event = None
            try:
                audit_event = await _audit_mcp_invocation(
                    effects_committed=True,
                    decision=call.decision,
                    endpoint=call.endpoint,
                    transport=call.transport,
                    ok=False,
                    error="refund_failed",
                    extra_metadata={
                        **call.policy_metadata,
                        **_trust_metadata(
                            permit_id=call.permit_id,
                            idempotency_key=call.idempotency_key,
                            request_payload=call.effective_request_payload,
                            arguments=call.arguments,
                            ledger_entry_id=charge_result.entry_id,
                            request_hash=call.effective_request_hash,
                        ),
                        "refund_reconciliation_status": "pending",
                        **_approval_metadata(call.approval_check),
                    },
                )
            except Exception as audit_exc:
                diagnostic_error = f"{diagnostic_error}; audit_failed:{audit_exc}"
                error = f"{error}; audit_failed"
                logger.error(
                    "Failed to audit MCP refund failure for charge %s: %s",
                    charge_result.entry_id,
                    audit_exc,
                )
            if call.governed_call and permit_model and call.idempotency_key:
                receipt_payload, reconciliation = await _finalize_unrefunded_failure(
                    permit_model=permit_model,
                    wallet_id=call.wallet_id,
                    key_id=call.key_id,
                    endpoint=call.idempotency_endpoint,
                    idempotency_key=call.idempotency_key,
                    tool_name=call.tool_name,
                    request_payload=None,
                    request_hash=call.effective_request_hash,
                    arguments=call.arguments,
                    registered_cost=call.registered_cost,
                    credits_charged=credits_charged,
                    audit_event_id=(
                        audit_event.event_id if audit_event is not None else None
                    ),
                    ledger_entry_id=charge_result.entry_id,
                    reason=error,
                    approval_id=(
                        call.approval_check.approval_id if call.approval_check else None
                    ),
                )
                try:
                    await record_audit_event(
                        event="mcp.refund_reconciliation.pending",
                        wallet_id=call.wallet_id,
                        tool=call.tool_name,
                        endpoint=call.endpoint,
                        auth_source=call.decision.auth_source,
                        key_id=call.decision.key_id,
                        policy_decision_id=call.decision.decision_id,
                        request_id=call.decision.request_id,
                        ok=False,
                        error="refund_failed",
                        metadata={
                            "receipt_id": (
                                receipt_payload["receipt_id"]
                                if receipt_payload is not None
                                else None
                            ),
                            # Only an unsigned receipt adds a key, so the
                            # signed case keeps its existing audit shape.
                            **(
                                {"receipt_status": "unsigned"}
                                if receipt_payload is None
                                else {}
                            ),
                            "permit_id": permit_model.permit_id,
                            "ledger_entry_id": charge_result.entry_id,
                            "credits": str(credits_charged),
                            "status": "pending",
                            **_approval_metadata(call.approval_check),
                        },
                    )
                except Exception as audit_exc:
                    logger.error(
                        "Failed to audit pending MCP refund reconciliation for %s: %s",
                        charge_result.entry_id,
                        audit_exc,
                    )
                raise GovernedToolError(
                    error,
                    receipt=receipt_payload,
                    extra_data={"refund_reconciliation": reconciliation},
                    status_code=500,
                    jsonrpc_code=-32603,
                ) from refund_exc
            # Not a ToolExecutionError: that type means compensation is
            # complete, and here the refund itself failed. The diagnostic
            # reason reaches the route's catch-all, which logs it under a
            # correlation id and answers the sanitized internal error.
            raise RuntimeError(diagnostic_error) from refund_exc
        if call.governed_call and permit_model:
            try:
                await get_permit_service().release_budget(
                    permit_model.permit_id,
                    call.registered_cost,
                    caller=CallerIdentity.for_wallet(permit_model.subject_wallet_id),
                )
            except PermitWriteContendedError:
                # Guarded for the same reason _release_local_permit_reservation
                # guards its own half: compensation runs on a path whose real
                # answer to the caller is the tool's failure, and a release
                # that loses its own writes must not replace that answer with
                # a less informative one.
                #
                # Letting it propagate would be worse here than at the receipt
                # and audit sites, which re-type to TerminalRecordContendedError
                # because their own write already failed. Nothing has failed
                # here yet: the receipt is written further down, by
                # _finalize_governed_denial, so propagating would *manufacture*
                # the "effects committed, no receipt" state that type reports
                # -- destroying the governance artifact for a call that ran in
                # order to report a bookkeeping loss.
                #
                # The refund above already succeeded, so the wallet is whole
                # and no money is indeterminate. What stays wrong is the
                # permit's own spent_credits, left inflated by the reservation
                # this release could not hand back.
                #
                # Narrower than the sibling's bare `except Exception` on
                # purpose: only the contended write is a known, reconcilable
                # loss. Anything else from this call is an unclassified fault
                # and keeps its existing route to internal_error.
                logger.exception(
                    "mcp_release_budget_contended_after_effects",
                    extra={
                        "permit_id": permit_model.permit_id,
                        "tool": call.tool_name,
                        # The stranded reservation itself, so the drift this
                        # absorb leaves behind is countable straight from the
                        # logs instead of only inferable from the permit row.
                        "credits": str(call.registered_cost),
                    },
                )
                # Durable, per-permit counterpart to that line: the log records
                # that it happened, the alert records that it is still true.
                # Cannot raise (see record_absorbed_release_drift) -- the
                # receipt this absorb exists to protect is still unwritten
                # below, so an observability write that could fail the request
                # would re-create exactly the loss being prevented.
                await get_permit_service().record_absorbed_release_drift(
                    permit_id=permit_model.permit_id,
                    amount=call.registered_cost,
                    site="release_budget",
                )
        audit_event = await _audit_mcp_invocation(
            effects_committed=True,
            decision=call.decision,
            endpoint=call.endpoint,
            transport=call.transport,
            ok=False,
            error=str(exc),
            extra_metadata={
                **call.policy_metadata,
                **_trust_metadata(
                    permit_id=call.permit_id,
                    idempotency_key=call.idempotency_key,
                    request_payload=call.effective_request_payload,
                    arguments=call.arguments,
                    ledger_entry_id=charge_result.entry_id,
                    request_hash=call.effective_request_hash,
                ),
                **_approval_metadata(call.approval_check),
            },
        )
        if call.governed_call and permit_model:
            receipt_payload = await _finalize_governed_denial(
                idem=call.idem,
                effects_committed=True,
                approval_consumed=call.approval_check is not None,
                permit_model=permit_model,
                wallet_id=call.wallet_id,
                key_id=call.key_id,
                endpoint=call.idempotency_endpoint,
                idempotency_key=call.idempotency_key,
                tool_name=call.tool_name,
                request_payload=None,
                request_hash=call.effective_request_hash,
                arguments=call.arguments,
                registered_cost=call.registered_cost,
                audit_event_id=audit_event.event_id,
                reason=str(exc),
                reason_code="tool_execution_failed",
                outcome="failed_refunded",
                status_code=500,
                ledger_entry_id=charge_result.entry_id,
                approval_id=(
                    call.approval_check.approval_id if call.approval_check else None
                ),
            )
            # -32006, like every other confirmed, refunded tool failure
            # (docs/failure-semantics.md). -32603 is the unclassified channel,
            # and this failure is classified: the tool raised and the refund
            # landed.
            raise GovernedToolError(
                str(exc),
                receipt=receipt_payload,
                status_code=500,
                jsonrpc_code=TOOL_FAILURE_JSONRPC_CODE,
                tool_originated=True,
            ) from exc
        raise ToolExecutionError(str(exc)) from exc
    return result


async def _finalize_local_success(
    call: _InvocationContext,
    *,
    result: Any,
    permit_model: PermitModel | None,
    charge_result: LedgerEntry,
    credits_charged: Decimal,
) -> dict[str, Any]:
    """Retry only durable writes. This stage cannot invoke the tool or charge."""
    response_payload = {
        "content": [{"type": "text", "text": json.dumps(result, default=str)}],
        "isError": False,
    }

    # Finalization (audit write, receipt, idempotency-complete) is retried as
    # a unit on transient failure -- the wallet was already charged above (and
    # checkpointed via mark_charged for governed calls), so a crash here must
    # not silently report success without ever finishing these writes. Each
    # step only runs once it hasn't already succeeded in an earlier attempt,
    # so a retry can't create a duplicate audit event or receipt for the same
    # tool call. If all attempts are exhausted the original exception
    # propagates (never silently swallowed); reconcile_stuck_records is the
    # repair path for a governed record left stuck after that.
    finalize_attempts = 3
    audit_event = None
    receipt = None
    last_exc: Exception | None = None
    for attempt in range(1, finalize_attempts + 1):
        try:
            if audit_event is None:
                audit_event = await _audit_mcp_invocation(
                    effects_committed=True,
                    decision=call.decision,
                    endpoint=call.endpoint,
                    transport=call.transport,
                    ok=True,
                    error=None,
                    extra_metadata={
                        **call.policy_metadata,
                        **_trust_metadata(
                            permit_id=call.permit_id,
                            idempotency_key=call.idempotency_key,
                            request_payload=call.effective_request_payload,
                            arguments=call.arguments,
                            ledger_entry_id=charge_result.entry_id,
                            request_hash=call.effective_request_hash,
                        ),
                        **_approval_metadata(call.approval_check),
                    },
                )
            if call.governed_call and permit_model:
                if receipt is None:
                    try:
                        receipt = await get_receipt_service().create_receipt(
                            permit_id=permit_model.permit_id,
                            wallet_id=call.wallet_id,
                            key_id=call.key_id,
                            tool=call.tool_name,
                            request_payload=None,
                            request_hash=call.effective_request_hash,
                            response_payload=response_payload,
                            ledger_entry_id=charge_result.entry_id,
                            credits_authorized=call.registered_cost,
                            credits_charged=credits_charged,
                            outcome="success",
                            audit_event_id=audit_event.event_id,
                            idempotency_record_id=(
                                call.idem_begin.record_id
                                if call.idem_begin is not None
                                else None
                            ),
                            approval_id=(
                                call.approval_check.approval_id
                                if call.approval_check
                                else None
                            ),
                            constraints_evaluated=_permit_constraints_snapshot(
                                permit_model
                            ),
                        )
                    except ReceiptWriteContendedError as exc:
                        # Post-charge: the tool ran and the wallet moved, so a
                        # lost receipt insert is neither retryable nor safe to
                        # unwind. See _receipt_contention_after_effects.
                        raise _receipt_contention_after_effects() from exc
                    response_payload["receipt"] = _receipt_response_payload(receipt)
                assert receipt is not None
                await call.idem.complete(
                    wallet_id=call.wallet_id,
                    endpoint=call.idempotency_endpoint,
                    idempotency_key=call.idempotency_key or "",
                    response_reference=receipt.receipt_id,
                    response_json=response_payload,
                    status_code=200,
                )
            last_exc = None
            break
        except Exception as exc:
            last_exc = exc
            if attempt == finalize_attempts:
                break
            logger.warning(
                "mcp_finalize_retry attempt=%d/%d ledger_entry_id=%s error=%s",
                attempt,
                finalize_attempts,
                charge_result.entry_id,
                exc,
            )
            await asyncio.sleep(0.05 * attempt)
    if last_exc is not None:
        logger.error(
            "mcp_finalize_failed_after_retries ledger_entry_id=%s wallet_id=%s error=%s",
            charge_result.entry_id,
            call.wallet_id,
            last_exc,
        )
        # No AuditChainContendedError can reach here: this block's only chain
        # append is the effects_committed=True audit above, which converts its
        # own loss. Guarding it a second time would restate the rule in the one
        # place it is already enforced, and leave the sites that actually
        # needed it -- the upstream helpers, the local refund-success path --
        # still uncovered. That was the original defect.
        raise last_exc
    return response_payload


def _dispatch_audit_metadata(attempt: Any | None) -> dict[str, Any]:
    """Return only operator-safe dispatch identity; never payloads or credentials."""
    if attempt is None:
        return {}
    return {
        "dispatch_attempt_id": attempt.attempt_id,
        "dispatch_state": attempt.state,
        "upstream_tool_name": attempt.upstream_tool_name,
        "upstream_origin": attempt.upstream_origin,
        "dispatch_response_hash": attempt.response_hash,
    }


def _dispatch_response_metadata(attempt: Any) -> dict[str, Any]:
    return {
        "attempt_id": attempt.attempt_id,
        "state": attempt.state,
    }


async def _charge_and_checkpoint(
    *,
    money: AgentMoney,
    idem: Any,
    dispatch_service: McpDispatchAttemptService | None,
    dispatch_attempt: Any | None,
    governed_call: bool,
    wallet_id: str,
    category: ServiceCategory,
    charge_units: Decimal,
    request_path: str,
    description: str,
    idempotency_endpoint: str,
    idempotency_key: str | None,
    idempotency_record_id: str | None,
    registered_cost: Decimal,
    tool_name: str,
) -> tuple[LedgerEntry | InsufficientFundsResponse, Decimal | None, Any | None]:
    """Debit and durably link every pre-dispatch checkpoint.

    Any exception is handled by the caller through targeted reconciliation,
    which inspects the operation-keyed debit even when commit acknowledgement
    was lost. This helper never writes an unsigned terminal idempotency result.
    """
    charge_result = await money.charge(
        wallet_id=wallet_id,
        service_category=category,
        units=charge_units,
        request_path=request_path,
        description=description,
        operation_key=idempotency_record_id if governed_call else None,
        caller=CallerIdentity.for_wallet(wallet_id),
    )
    if isinstance(charge_result, InsufficientFundsResponse):
        return charge_result, None, dispatch_attempt
    if not isinstance(charge_result, LedgerEntry):
        raise RuntimeError("governed_charge_result_invalid")

    if governed_call and idempotency_key:
        await idem.mark_charged(
            wallet_id=wallet_id,
            endpoint=idempotency_endpoint,
            idempotency_key=idempotency_key,
            ledger_entry_id=charge_result.entry_id,
        )

    from app.services.governed_metering import aligned_credits_charged

    credits_charged = aligned_credits_charged(
        ledger_amount=charge_result.amount,
        authorized_credits=registered_cost,
        context=f"mcp:{tool_name}",
    )
    if dispatch_service is not None and dispatch_attempt is not None:
        dispatch_attempt = await dispatch_service.attach_charge(
            attempt_id=dispatch_attempt.attempt_id,
            ledger_entry_id=charge_result.entry_id,
            credits_charged=credits_charged,
        )
    return charge_result, credits_charged, dispatch_attempt


async def _execute_upstream_after_charge(
    *,
    executor: Any,
    dispatch_service: McpDispatchAttemptService,
    dispatch_attempt: Any,
    decision: PolicyDecision,
    money: AgentMoney,
    idem: Any,
    permit_model: Any,
    wallet_id: str,
    key_id: str | None,
    endpoint: str,
    idempotency_endpoint: str,
    transport: str,
    idempotency_key: str,
    idempotency_record_id: str,
    request_hash: str,
    tool_name: str,
    request_payload: dict[str, Any],
    arguments: dict[str, Any],
    registered_cost: Decimal,
    credits_charged: Decimal,
    ledger_entry_id: str,
    description: str,
    policy_metadata: dict[str, Any],
    approval_check: Any | None,
    native_idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Dispatch once and durably classify every post-charge remote outcome."""
    # Action permits keep their act1- native key byte for byte. Non-action
    # calls forward a wallet-scoped, payload-bound fwd1- key instead of the
    # caller's raw Idempotency-Key (or derived mcp-retry- key).
    forwarded_key = (
        native_idempotency_key
        if native_idempotency_key is not None
        else derive_forwarded_idempotency_key(
            wallet_id=wallet_id,
            endpoint=idempotency_endpoint,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
        )
    )
    forwarded_key_hash = forwarded_idempotency_key_hash(forwarded_key)

    # The upstream client can wrap checkpoint failures during session teardown.
    # Preserve the local denial code without weakening the terminal write fence.
    intent_rejection: str | None = None
    marker_failed = False

    async def claim_dispatch() -> None:
        nonlocal intent_rejection, marker_failed
        try:
            await dispatch_service.claim_dispatch(
                dispatch_attempt.attempt_id,
                forwarded_idempotency_key=forwarded_key,
            )
            # Durable send-started evidence after claim and before call_tool.
            # Claim-only crash faults fire inside claim_dispatch, so this
            # marker is absent when the worker dies before the upstream send.
            try:
                await dispatch_service.mark_upstream_send_started(
                    dispatch_attempt.attempt_id
                )
            except Exception as exc:
                # This worker owns the claim, so pre-dispatch compensation
                # cannot finish it. Stop before sending and record the claimed
                # attempt as uncertain, retaining the charge.
                marker_failed = True
                raise UpstreamMcpDeliveryUncertainError(
                    "upstream_dispatch_checkpoint_failed"
                ) from exc
        except DispatchIntentRejectedError as exc:
            intent_rejection = str(exc)
            raise UpstreamMcpPreDispatchError(intent_rejection) from exc
        except DispatchClaimUnavailableError as exc:
            raise UpstreamMcpDispatchClaimUnavailableError() from exc
        except DispatchAttemptConflictError as exc:
            raise UpstreamMcpPreDispatchError(
                "upstream_dispatch_checkpoint_failed"
            ) from exc

    async def raise_response_rejected(
        error_code: str,
        *,
        persist_terminal_payload: bool = True,
    ) -> None:
        terminal_payload = {
            "error": "response_rejected",
            "error_code": error_code,
        }
        terminal = await dispatch_service.complete(
            attempt_id=dispatch_attempt.attempt_id,
            state="response_rejected",
            result_payload=(terminal_payload if persist_terminal_payload else None),
            error_code=error_code,
            max_result_bytes=settings.MCP_UPSTREAM_MAX_RESPONSE_BYTES,
        )
        await _raise_charged_upstream_failure(
            reason="response_rejected",
            outcome="response_rejected",
            status_code=502,
            jsonrpc_code=-32006,
            terminal_payload=terminal_payload,
            dispatch_attempt=terminal,
            decision=decision,
            idem=idem,
            permit_model=permit_model,
            wallet_id=wallet_id,
            key_id=key_id,
            endpoint=endpoint,
            idempotency_endpoint=idempotency_endpoint,
            transport=transport,
            idempotency_key=idempotency_key,
            tool_name=tool_name,
            request_payload=request_payload,
            arguments=arguments,
            registered_cost=registered_cost,
            credits_charged=credits_charged,
            ledger_entry_id=ledger_entry_id,
            policy_metadata=policy_metadata,
            approval_check=approval_check,
            forwarded_idempotency_key_hash=(
                None
                if marker_failed and terminal.upstream_send_started_at is None
                else forwarded_key_hash
            ),
        )
        raise AssertionError("unreachable")

    def persistence_rejection_code(exc: DispatchResultRejectedError) -> str:
        if isinstance(exc, DispatchResultTooLargeError):
            return "upstream_response_too_large"
        return "upstream_response_invalid"

    try:
        references = {
            field: value
            for field in ("intent_ref", "business_operation_id")
            if (value := getattr(dispatch_attempt, field, None)) is not None
        }
        upstream_result = await executor.call_tool(
            upstream_arguments(dispatch_attempt, arguments),
            **references,
            invocation_id=idempotency_record_id,
            idempotency_key=forwarded_key,
            before_dispatch=claim_dispatch,
        )
    except UpstreamMcpReturnedError as exc:
        try:
            terminal = await dispatch_service.complete(
                attempt_id=dispatch_attempt.attempt_id,
                state="returned_error",
                result_payload=exc.result.payload,
                error_code="upstream_returned_error",
                max_result_bytes=settings.MCP_UPSTREAM_MAX_RESPONSE_BYTES,
            )
        except DispatchResultRejectedError as persistence_error:
            await raise_response_rejected(
                persistence_rejection_code(persistence_error),
                persist_terminal_payload=False,
            )
            raise AssertionError("unreachable")
        await _raise_refunded_upstream_failure(
            reason="upstream_returned_error",
            terminal_payload=exc.result.payload,
            dispatch_attempt=terminal,
            dispatch_service=dispatch_service,
            decision=decision,
            money=money,
            idem=idem,
            permit_model=permit_model,
            wallet_id=wallet_id,
            key_id=key_id,
            endpoint=endpoint,
            idempotency_endpoint=idempotency_endpoint,
            transport=transport,
            idempotency_key=idempotency_key,
            tool_name=tool_name,
            request_payload=request_payload,
            arguments=arguments,
            registered_cost=registered_cost,
            credits_charged=credits_charged,
            ledger_entry_id=ledger_entry_id,
            description=description,
            policy_metadata=policy_metadata,
            approval_check=approval_check,
            forwarded_idempotency_key_hash=forwarded_key_hash,
        )
        raise AssertionError("unreachable")
    except UpstreamMcpDispatchClaimUnavailableError:
        # Another activation owns this invocation's one-shot send authority.
        # It must finish (or be reconciled) without this loser mutating the
        # shared charge, budget, attempt, receipt, or idempotency record.
        raise IdempotencyInProgressError("idempotency_in_progress") from None
    except UpstreamMcpPreDispatchError as exc:
        terminal_payload = {
            "error": "failed_refunded",
            "error_code": intent_rejection or exc.code,
        }
        try:
            terminal = await dispatch_service.complete_pre_dispatch_failure(
                attempt_id=dispatch_attempt.attempt_id,
                expected_updated_at=dispatch_attempt.updated_at,
                ledger_entry_id=ledger_entry_id,
                credits_charged=credits_charged,
                result_payload=terminal_payload,
                error_code=intent_rejection or exc.http_error_code or exc.code,
                max_result_bytes=settings.MCP_UPSTREAM_MAX_RESPONSE_BYTES,
            )
        except DispatchAttemptConflictError:
            # Any dispatch conflict here means the durable row may have been
            # advanced by its owner/reconciler; surface the retryable
            # in-progress envelope instead of a generic internal error.
            raise IdempotencyInProgressError("idempotency_in_progress") from None
        await _raise_refunded_upstream_failure(
            reason="upstream_pre_dispatch_failed",
            terminal_payload=terminal_payload,
            dispatch_attempt=terminal,
            dispatch_service=dispatch_service,
            decision=decision,
            money=money,
            idem=idem,
            permit_model=permit_model,
            wallet_id=wallet_id,
            key_id=key_id,
            endpoint=endpoint,
            idempotency_endpoint=idempotency_endpoint,
            transport=transport,
            idempotency_key=idempotency_key,
            tool_name=tool_name,
            request_payload=request_payload,
            arguments=arguments,
            registered_cost=registered_cost,
            credits_charged=credits_charged,
            ledger_entry_id=ledger_entry_id,
            description=description,
            policy_metadata=policy_metadata,
            approval_check=approval_check,
        )
        raise AssertionError("unreachable")
    except UpstreamMcpDeliveryUncertainError as exc:
        terminal_payload = {"error": "delivery_uncertain"}
        terminal = await dispatch_service.complete(
            attempt_id=dispatch_attempt.attempt_id,
            state="delivery_uncertain",
            result_payload=terminal_payload,
            error_code=exc.http_error_code or "delivery_uncertain",
            max_result_bytes=settings.MCP_UPSTREAM_MAX_RESPONSE_BYTES,
        )
        logger.warning(
            "mcp_upstream_delivery_uncertain",
            extra={
                "dispatch_attempt_id": terminal.attempt_id,
                "public_tool_id": terminal.public_tool_id,
                "upstream_origin": terminal.upstream_origin,
            },
        )
        await _raise_charged_upstream_failure(
            reason="delivery_uncertain",
            outcome="delivery_uncertain",
            status_code=504,
            jsonrpc_code=-32005,
            terminal_payload=terminal_payload,
            dispatch_attempt=terminal,
            decision=decision,
            idem=idem,
            permit_model=permit_model,
            wallet_id=wallet_id,
            key_id=key_id,
            endpoint=endpoint,
            idempotency_endpoint=idempotency_endpoint,
            transport=transport,
            idempotency_key=idempotency_key,
            tool_name=tool_name,
            request_payload=request_payload,
            arguments=arguments,
            registered_cost=registered_cost,
            credits_charged=credits_charged,
            ledger_entry_id=ledger_entry_id,
            policy_metadata=policy_metadata,
            approval_check=approval_check,
            forwarded_idempotency_key_hash=(
                None
                if marker_failed and terminal.upstream_send_started_at is None
                else forwarded_key_hash
            ),
        )
        raise AssertionError("unreachable")
    except UpstreamMcpResponseRejectedError as exc:
        await raise_response_rejected(exc.code)
        raise AssertionError("unreachable")

    try:
        terminal = await dispatch_service.complete(
            attempt_id=dispatch_attempt.attempt_id,
            state="succeeded",
            result_payload=upstream_result.payload,
            error_code=None,
            max_result_bytes=settings.MCP_UPSTREAM_MAX_RESPONSE_BYTES,
        )
    except DispatchResultRejectedError as persistence_error:
        await raise_response_rejected(
            persistence_rejection_code(persistence_error),
            persist_terminal_payload=False,
        )
        raise AssertionError("unreachable")
    audit_event = await _audit_mcp_invocation(
        effects_committed=True,
        decision=decision,
        endpoint=endpoint,
        transport=transport,
        ok=True,
        error=None,
        dispatch_attempt=terminal,
        extra_metadata={
            **policy_metadata,
            **_trust_metadata(
                permit_id=permit_model.permit_id,
                idempotency_key=idempotency_key,
                request_payload=request_payload,
                arguments=arguments,
                ledger_entry_id=ledger_entry_id,
            ),
            **_dispatch_audit_metadata(terminal),
            **_approval_metadata(approval_check),
        },
    )
    try:
        receipt = await get_receipt_service().create_receipt(
            permit_id=permit_model.permit_id,
            wallet_id=wallet_id,
            key_id=key_id,
            tool=tool_name,
            request_payload=request_payload,
            response_payload=upstream_result.payload,
            ledger_entry_id=ledger_entry_id,
            credits_authorized=registered_cost,
            credits_charged=credits_charged,
            outcome="success",
            audit_event_id=audit_event.event_id,
            idempotency_record_id=idempotency_record_id,
            dispatch_attempt_id=terminal.attempt_id,
            response_hash_override=terminal.response_hash,
            approval_id=(approval_check.approval_id if approval_check else None),
            counterparty=extract_recipient_identity(terminal.upstream_origin),
            constraints_evaluated=_permit_constraints_snapshot(permit_model),
            forwarded_idempotency_key_hash=forwarded_key_hash,
        )
    except ReceiptWriteContendedError as exc:
        # Post-charge: the tool ran and the wallet moved, so a lost receipt
        # insert is neither retryable nor safe to unwind. See
        # _receipt_contention_after_effects.
        raise _receipt_contention_after_effects() from exc
    response_payload = dict(upstream_result.payload)
    response_payload["receipt"] = _receipt_response_payload(receipt)
    await idem.complete(
        wallet_id=wallet_id,
        endpoint=idempotency_endpoint,
        idempotency_key=idempotency_key,
        response_reference=receipt.receipt_id,
        response_json=response_payload,
        status_code=200,
    )
    return response_payload


async def _raise_refunded_upstream_failure(
    *,
    reason: str,
    terminal_payload: dict[str, Any],
    dispatch_attempt: Any,
    dispatch_service: McpDispatchAttemptService,
    decision: PolicyDecision,
    money: AgentMoney,
    idem: Any,
    permit_model: Any,
    wallet_id: str,
    key_id: str | None,
    endpoint: str,
    idempotency_endpoint: str,
    transport: str,
    idempotency_key: str,
    tool_name: str,
    request_payload: dict[str, Any],
    arguments: dict[str, Any],
    registered_cost: Decimal,
    credits_charged: Decimal,
    ledger_entry_id: str,
    description: str,
    policy_metadata: dict[str, Any],
    approval_check: Any | None,
    forwarded_idempotency_key_hash: str | None = None,
) -> None:
    """Compensate a confirmed failure and sign its terminal evidence."""
    try:
        await money.refund_charge(
            wallet_id=wallet_id,
            charge_entry_id=ledger_entry_id,
            description=f"Refund {description}",
            caller=CallerIdentity.for_wallet(wallet_id),
        )
        await dispatch_service.mark_debit_refunded(
            attempt_id=dispatch_attempt.attempt_id,
            ledger_entry_id=ledger_entry_id,
        )
    except Exception as refund_exc:
        # The text that travels names only the upstream reason. The refund
        # store's own error is kept in the server log, as it is for a local
        # tool, so an operator can see why the refund did not complete.
        logger.error(
            "Failed to refund upstream MCP charge %s after upstream error: %s",
            ledger_entry_id,
            _sanitize_log_message(refund_exc),
        )
        error = f"refund_failed; upstream_error:{reason}"
        audit_event = await _audit_mcp_invocation(
            effects_committed=True,
            decision=decision,
            endpoint=endpoint,
            transport=transport,
            ok=False,
            error=error,
            dispatch_attempt=dispatch_attempt,
            extra_metadata={
                **policy_metadata,
                **_trust_metadata(
                    permit_id=permit_model.permit_id,
                    idempotency_key=idempotency_key,
                    request_payload=request_payload,
                    arguments=arguments,
                    ledger_entry_id=ledger_entry_id,
                ),
                **_dispatch_audit_metadata(dispatch_attempt),
                "refund_reconciliation_status": "pending",
                **_approval_metadata(approval_check),
            },
        )
        receipt_payload, reconciliation = await _finalize_unrefunded_failure(
            permit_model=permit_model,
            wallet_id=wallet_id,
            key_id=key_id,
            endpoint=idempotency_endpoint,
            idempotency_key=idempotency_key,
            tool_name=tool_name,
            request_payload=request_payload,
            arguments=arguments,
            registered_cost=registered_cost,
            credits_charged=credits_charged,
            audit_event_id=audit_event.event_id,
            ledger_entry_id=ledger_entry_id,
            reason=error,
            dispatch_attempt_id=dispatch_attempt.attempt_id,
            response_payload=terminal_payload,
            response_hash_override=dispatch_attempt.response_hash,
            approval_id=(approval_check.approval_id if approval_check else None),
            counterparty=extract_recipient_identity(dispatch_attempt.upstream_origin),
            forwarded_idempotency_key_hash=forwarded_idempotency_key_hash,
        )
        raise GovernedToolError(
            error,
            receipt=receipt_payload,
            extra_data={"refund_reconciliation": reconciliation},
            status_code=500,
            jsonrpc_code=-32603,
        ) from refund_exc

    try:
        await get_permit_service().release_dispatch_budget_once(
            dispatch_attempt.attempt_id,
            caller=CallerIdentity.for_wallet(permit_model.subject_wallet_id),
        )
    except PermitWriteContendedError:
        # The upstream half of the guard above, and the safer of the two: this
        # reservation is attempt-keyed and release_dispatch_budget_once is
        # idempotent on that key, so reconciliation re-runs it from the attempt
        # row (mcp_dispatch_reconciliation) without needing the caller.
        # Escalating instead would skip the audit event and the receipt below
        # for a call that already ran and was refunded.
        logger.exception(
            "mcp_release_dispatch_budget_contended_after_effects",
            extra={
                "attempt_id": dispatch_attempt.attempt_id,
                "permit_id": permit_model.permit_id,
                "credits": str(registered_cost),
            },
        )
        # No billing alert here, unlike the release_budget site. That drift
        # persists until the permit expires and needs somewhere durable to be
        # seen; this one is attempt-keyed and mcp_dispatch_reconciliation
        # re-runs the release from the attempt row within a cleanup pass. An
        # alert for a condition that clears itself in minutes would teach
        # operators to skim past the alert type, costing the site that does
        # need it its signal.
    audit_event = await _audit_mcp_invocation(
        effects_committed=True,
        decision=decision,
        endpoint=endpoint,
        transport=transport,
        ok=False,
        error=reason,
        dispatch_attempt=dispatch_attempt,
        extra_metadata={
            **policy_metadata,
            **_trust_metadata(
                permit_id=permit_model.permit_id,
                idempotency_key=idempotency_key,
                request_payload=request_payload,
                arguments=arguments,
                ledger_entry_id=ledger_entry_id,
            ),
            **_dispatch_audit_metadata(dispatch_attempt),
            **_approval_metadata(approval_check),
        },
    )
    response_extra_data = {
        "upstream_result": terminal_payload,
        "dispatch": _dispatch_response_metadata(dispatch_attempt),
    }
    receipt_payload = await _finalize_governed_denial(
        idem=idem,
        effects_committed=True,
        approval_consumed=approval_check is not None,
        permit_model=permit_model,
        wallet_id=wallet_id,
        key_id=key_id,
        endpoint=idempotency_endpoint,
        idempotency_key=idempotency_key,
        tool_name=tool_name,
        request_payload=request_payload,
        arguments=arguments,
        registered_cost=registered_cost,
        audit_event_id=audit_event.event_id,
        reason=reason,
        reason_code=reason,
        outcome="failed_refunded",
        status_code=502,
        ledger_entry_id=ledger_entry_id,
        idempotency_record_id=dispatch_attempt.idempotency_record_id,
        dispatch_attempt_id=dispatch_attempt.attempt_id,
        response_payload=terminal_payload,
        response_hash_override=dispatch_attempt.response_hash,
        response_extra_data=response_extra_data,
        approval_id=(approval_check.approval_id if approval_check else None),
        counterparty=extract_recipient_identity(dispatch_attempt.upstream_origin),
        forwarded_idempotency_key_hash=forwarded_idempotency_key_hash,
    )
    raise GovernedToolError(
        reason,
        receipt=receipt_payload,
        extra_data=response_extra_data,
        status_code=502,
        jsonrpc_code=-32006,
    )


async def _raise_charged_upstream_failure(
    *,
    reason: str,
    outcome: str,
    status_code: int,
    jsonrpc_code: int,
    terminal_payload: dict[str, Any],
    dispatch_attempt: Any,
    decision: PolicyDecision,
    idem: Any,
    permit_model: Any,
    wallet_id: str,
    key_id: str | None,
    endpoint: str,
    idempotency_endpoint: str,
    transport: str,
    idempotency_key: str,
    tool_name: str,
    request_payload: dict[str, Any],
    arguments: dict[str, Any],
    registered_cost: Decimal,
    credits_charged: Decimal,
    ledger_entry_id: str,
    policy_metadata: dict[str, Any],
    approval_check: Any | None,
    forwarded_idempotency_key_hash: str | None = None,
) -> None:
    """Sign an ambiguous/rejected response without refunding or releasing budget."""
    audit_event = await _audit_mcp_invocation(
        effects_committed=True,
        decision=decision,
        endpoint=endpoint,
        transport=transport,
        ok=False,
        error=reason,
        dispatch_attempt=dispatch_attempt,
        extra_metadata={
            **policy_metadata,
            **_trust_metadata(
                permit_id=permit_model.permit_id,
                idempotency_key=idempotency_key,
                request_payload=request_payload,
                arguments=arguments,
                ledger_entry_id=ledger_entry_id,
            ),
            **_dispatch_audit_metadata(dispatch_attempt),
            **_approval_metadata(approval_check),
        },
    )
    try:
        receipt = await get_receipt_service().create_receipt(
            permit_id=permit_model.permit_id,
            wallet_id=wallet_id,
            key_id=key_id,
            tool=tool_name,
            request_payload=request_payload,
            response_payload=(
                terminal_payload if dispatch_attempt.response_hash is not None else None
            ),
            response_hash_override=dispatch_attempt.response_hash,
            ledger_entry_id=ledger_entry_id,
            credits_authorized=registered_cost,
            credits_charged=credits_charged,
            outcome=outcome,
            reason_code=reason,
            audit_event_id=audit_event.event_id,
            idempotency_record_id=dispatch_attempt.idempotency_record_id,
            dispatch_attempt_id=dispatch_attempt.attempt_id,
            approval_id=(approval_check.approval_id if approval_check else None),
            counterparty=extract_recipient_identity(dispatch_attempt.upstream_origin),
            constraints_evaluated=_permit_constraints_snapshot(permit_model),
            forwarded_idempotency_key_hash=forwarded_idempotency_key_hash,
        )
    except ReceiptWriteContendedError as exc:
        # Post-charge: the tool ran and the wallet moved, so a lost receipt
        # insert is neither retryable nor safe to unwind. See
        # _receipt_contention_after_effects.
        raise _receipt_contention_after_effects() from exc
    receipt_payload = _receipt_response_payload(receipt)
    response_extra_data = {"dispatch": _dispatch_response_metadata(dispatch_attempt)}
    await idem.complete(
        wallet_id=wallet_id,
        endpoint=idempotency_endpoint,
        idempotency_key=idempotency_key,
        response_reference=receipt.receipt_id,
        response_json=_governed_error_payload(
            reason,
            receipt_payload,
            extra_data=response_extra_data,
        ),
        status_code=status_code,
    )
    raise GovernedToolError(
        reason,
        receipt=receipt_payload,
        extra_data=response_extra_data,
        status_code=status_code,
        jsonrpc_code=jsonrpc_code,
    )


def _permit_constraints_snapshot(permit_model: Any) -> dict[str, Any]:
    """Build a snapshot of permit v2 constraints for receipt signing."""
    return permit_constraints_snapshot(permit_model)


def _registered_tool_cost(
    service: dict[str, Any],
    category: ServiceCategory,
) -> Decimal:
    # Shared with the quote endpoint so a locked quote and the charge that
    # honors it are computed from one definition of price. A price that is
    # not finite and non-negative raises ValueError("tool_price_invalid").
    # At the quote endpoint that happens before any idempotency state exists.
    # On a permitted invoke it happens after the idempotency record is granted
    # and before the permit reserve, so the wrapper's pre-charge release frees
    # the key. It is deliberately not a classified ValueError, so the caller
    # gets the opaque internal_error and the operator gets the logged
    # traceback.
    return tool_price(service, category)


def _charge_units_for_registered_cost(
    registered_cost: Decimal,
    category: ServiceCategory,
) -> Decimal:
    return charge_units_for(registered_cost, category)


_ACTION_PERMIT_FIELDS = (
    "action_contract_version",
    "action_payload_hash",
    "action_schema_id",
    "action_schema_version",
    "action_public_tool_id",
    "action_upstream_binding_hash",
)


async def _action_permit_identity_denial_reason(
    *,
    model: PermitModel,
    wallet_id: str,
    key_id: str | None,
) -> str | None:
    """Return an authenticity denial reason, or None when the caller is bound.

    Check order matches ``validate_action_request`` (wallet, key, status,
    expiry, signature) so action denial surfaces stay stable. Stops before
    allowlist, scopes, budget, and max_calls — those must not influence
    branch selection for an unauthenticated row, and max_calls must not run
    before action idempotency replay can short-circuit.
    """
    if model.subject_wallet_id != wallet_id:
        return "permit_wallet_mismatch"
    if model.subject_key_id and model.subject_key_id != key_id:
        return "permit_key_mismatch"
    if model.status != "active":
        return f"permit_{model.status}"
    if to_naive_utc(model.expires_at) <= utc_now():
        return "permit_expired"
    if not await get_permit_service().verify_signature(model):
        return "permit_signature_invalid"
    return None


async def _action_permit_authenticated_for_caller(
    *,
    model: PermitModel,
    wallet_id: str,
    key_id: str | None,
) -> bool:
    """True when the action permit row is authentic for this caller.

    Used only to decide whether unsigned ``allowed_tools`` may influence
    action-vs-governed routing. A False result must not depend on which tool
    was requested, and must not read the allowlist.
    """
    reason = await _action_permit_identity_denial_reason(
        model=model,
        wallet_id=wallet_id,
        key_id=key_id,
    )
    return reason is None


def _permit_allowed_tools(model: Any) -> list[str]:
    """The permit row's allowed_tools; malformed storage reads as empty."""
    try:
        value = json.loads(model.allowed_tools_json or "[]")
    except (TypeError, ValueError):
        return []
    return [str(item) for item in value] if isinstance(value, list) else []


async def _release_unresolved_tool_idempotency(
    *,
    idem: Any,
    idem_begin: IdempotencyBegin | None,
    wallet_id: str,
    endpoint: str,
    idempotency_key: str | None,
) -> None:
    """Release a governed claim when the tool cannot run yet.

    "Tool not found" / "Tool not executable" depend on the current registry,
    not on the request, so they must not be stored as the key's final answer:
    a same-key retry after the tool is registered or made executable has to
    execute instead of replaying the old failure. Nothing has run and nothing
    was charged, so the pinned record is simply deleted.
    """
    if idem_begin is None or not idempotency_key:
        return
    await idem.abandon(
        wallet_id=wallet_id,
        endpoint=endpoint,
        idempotency_key=idempotency_key,
        expected_record_id=idem_begin.record_id,
    )


async def _complete_governed_denial_idempotency(
    *,
    idem: Any,
    unaccepted_action_owner_id: str | None = None,
    unaccepted_iga_use: tuple[EnterprisePrincipal, str, str, IGAUseReservation | None]
    | None = None,
    idem_started: bool,
    wallet_id: str,
    endpoint: str,
    idempotency_key: str | None,
    reason: str,
    status_code: int = 403,
    tool_name: str = "",
    approval_consumed: bool = False,
) -> None:
    if not idem_started or not idempotency_key:
        return
    if unaccepted_action_owner_id is not None and (
        endpoint == "/mcp/action/v1"
        or (
            endpoint == GOVERNED_MCP_IDEMPOTENCY_ENDPOINT
            and not approval_consumed
            and get_settings().MCP_RELEASE_EFFECT_FREE_DENIALS
        )
    ):
        if not await _abandon_unaccepted_owner(
            idem=idem,
            wallet_id=wallet_id,
            endpoint=endpoint,
            idempotency_key=idempotency_key,
            expected_record_id=unaccepted_action_owner_id,
            unaccepted_iga_use=unaccepted_iga_use,
            tool_name=tool_name,
            reason=reason,
        ):
            raise IdempotencyInProgressError("idempotency_in_progress")
        return
    await idem.complete(
        wallet_id=wallet_id,
        endpoint=endpoint,
        idempotency_key=idempotency_key,
        expected_record_id=unaccepted_action_owner_id,
        response_reference=None,
        response_json=_governed_error_payload(reason, None),
        status_code=status_code,
    )


async def _release_iga_use(
    iga_granted_use: tuple[Any, str, str, IGAUseReservation | None] | None,
    tool_name: str,
    *,
    reason: str,
) -> None:
    """Hand back the enterprise use consumed by an action that never happened.

    ``enforce_tool_call`` records a use atomically with its ALLOW, before any
    of the pre-dispatch gates run. A refusal that charges nothing and
    dispatches nothing must therefore give that use back, or a ``max_uses``
    budget and the velocity window burn down on an action nobody took --
    ``release_tool_use`` names the worst case, a ``max_uses=1`` principal
    locked out forever by a single refusal.

    Best-effort: compensation must never replace the refusal the caller is
    actually being given.
    """
    if iga_granted_use is None:
        return
    try:
        await release_tool_use(
            iga_granted_use[0],
            tool_name,
            group=iga_granted_use[1],
            policy_id=iga_granted_use[2],
            reservation=iga_granted_use[3],
        )
    except Exception:
        logger.exception(
            "iga_use_release_failed",
            extra={"tool": tool_name, "reason": reason},
        )


async def _release_local_permit_reservation(
    permit_model: Any,
    registered_cost: Decimal,
    tool_name: str,
    *,
    reason: str,
) -> bool:
    """Give a local governed reservation back in full: the credits and the call.

    ``authorize_and_reserve`` increments the ``max_calls_per_tool`` counter
    atomically with the budget reservation, so handing back only the credits
    leaves the use consumed. A permit capped at one call is then finished, and
    answers its holder's next attempt ``permit_max_calls_exceeded`` for a call
    that never ran, never charged and never dispatched.
    ``PermitService.release_tool_call`` is the documented compensation partner
    and is a no-op on a permit that configures no cap for this tool.

    Local reservations only. The upstream path reserves credits alone --
    ``authorize_reserve_and_prepare`` never touches the counter -- and a permit
    that configures ``max_calls_per_tool`` is refused that backend outright as
    ``permit_constraint_unsupported_for_upstream``, so no remote reservation
    can ever hold a per-tool use to give back. Remote budget goes back through
    ``release_dispatch_budget_once`` instead, which is attempt-keyed.

    Each half is guarded on its own. Compensation runs on paths whose real
    answer to the caller is a denial or a failure, and a release that loses its
    own writes must neither replace that answer with a less informative one nor
    stop the other half from running. Return true only if both succeeded.
    """
    released = True
    permits = get_permit_service()
    try:
        await permits.release_budget(
            permit_model.permit_id,
            registered_cost,
            caller=CallerIdentity.for_wallet(permit_model.subject_wallet_id),
        )
    except Exception:
        released = False
        logger.exception(
            "mcp_release_budget_failed",
            extra={"permit_id": permit_model.permit_id, "reason": reason},
        )
    try:
        await permits.release_tool_call(
            permit_model.permit_id,
            tool_name,
            caller=CallerIdentity.for_wallet(permit_model.subject_wallet_id),
        )
    except Exception:
        released = False
        logger.exception(
            "mcp_release_tool_call_failed",
            extra={
                "permit_id": permit_model.permit_id,
                "tool": tool_name,
                "reason": reason,
            },
        )
    return released


async def _finalize_governed_denial(
    *,
    idem: Any,
    unaccepted_action_owner_id: str | None = None,
    unaccepted_iga_use: tuple[EnterprisePrincipal, str, str, IGAUseReservation | None]
    | None = None,
    permit_model: Any,
    wallet_id: str,
    key_id: str | None,
    endpoint: str,
    idempotency_key: str | None,
    tool_name: str,
    request_payload: dict[str, Any] | None,
    arguments: dict[str, Any],
    registered_cost: Decimal,
    audit_event_id: str,
    reason: str,
    reason_code: str,
    outcome: str,
    status_code: int,
    effects_committed: bool,
    approval_consumed: bool,
    ledger_entry_id: str | None = None,
    idempotency_record_id: str | None = None,
    dispatch_attempt_id: str | None = None,
    response_payload: dict[str, Any] | None = None,
    response_hash_override: str | None = None,
    response_extra_data: dict[str, Any] | None = None,
    approval_id: str | None = None,
    counterparty: str | None = None,
    forwarded_idempotency_key_hash: str | None = None,
    request_hash: str | None = None,
) -> dict[str, Any]:
    """Sign a non-success governed receipt and record the idempotent outcome.

    Shared by every governed terminal-failure branch (permit denied, policy
    denied, insufficient funds, tool execution failure) so the receipt contract
    and idempotency completion are written in exactly one place.

    ``effects_committed`` carries the same fact, and is read the same way, as
    the argument of that name on ``_audit_mcp_invocation``: it says whether the
    call has already run or the wallet has already moved. It exists here
    because the receipt insert can lose a write conflict for its whole budget,
    and what that loss means to the caller depends entirely on the answer.
    Pass the value the branch's own audit call passes.

    ``approval_consumed`` says whether THIS invocation spent the single-use
    human approval named by ``approval_id``. ``approval_id`` alone cannot: a
    rejected, expired or lost-race approval rides on the denial receipt as
    evidence, but ``HumanApprovalService._finalize`` consumes only an approved
    one, so that denial left nothing spent and its key may be retried. It is
    true exactly when ``_require_human_approval`` returned, which it does
    solely for the approval this call consumed.
    """
    detached_action = (
        endpoint == "/mcp/action/v1" and unaccepted_action_owner_id is not None
    )
    if detached_action:
        # Delete only this invocation's still-unprepared owner, under the same
        # lock and accounting invariants used by action cleanup. A concurrent
        # preparation or uncertain checkpoint must keep its authority intact.
        if not await _abandon_unaccepted_owner(
            idem=idem,
            wallet_id=wallet_id,
            endpoint=endpoint,
            idempotency_key=idempotency_key or "",
            expected_record_id=unaccepted_action_owner_id,
            unaccepted_iga_use=unaccepted_iga_use,
            tool_name=tool_name,
            reason=reason,
        ):
            raise IdempotencyInProgressError("idempotency_in_progress")
        idempotency_record_id = None
    elif unaccepted_action_owner_id is not None:
        # Only the row granted by begin() belongs to this invocation. Looking
        # up the key again after cleanup could link a retry's owner instead.
        idempotency_record_id = unaccepted_action_owner_id
    if not detached_action and idempotency_record_id is None and idempotency_key:
        record = await idem.get_record(
            wallet_id=wallet_id,
            endpoint=endpoint,
            idempotency_key=idempotency_key,
        )
        idempotency_record_id = record.record_id if record is not None else None
    try:
        receipt = await get_receipt_service().create_receipt(
            permit_id=permit_model.permit_id,
            wallet_id=wallet_id,
            key_id=key_id,
            tool=tool_name,
            request_payload=(
                (request_payload or arguments) if request_hash is None else None
            ),
            request_hash=request_hash,
            response_payload=response_payload or {"error": reason},
            ledger_entry_id=ledger_entry_id,
            credits_authorized=registered_cost,
            credits_charged=Decimal("0"),
            outcome=outcome,
            reason_code=_stable_receipt_reason(reason_code),
            audit_event_id=audit_event_id,
            idempotency_record_id=idempotency_record_id,
            dispatch_attempt_id=dispatch_attempt_id,
            response_hash_override=response_hash_override,
            approval_id=approval_id,
            counterparty=counterparty,
            constraints_evaluated=(
                _permit_constraints_snapshot(permit_model)
                if dispatch_attempt_id is not None
                else None
            ),
            forwarded_idempotency_key_hash=forwarded_idempotency_key_hash,
        )
    except ReceiptWriteContendedError as exc:
        if effects_committed:
            raise _receipt_contention_after_effects() from exc
        if dispatch_attempt_id is not None:
            # Remote, and already terminal: complete_pre_dispatch_failure ran
            # before this receipt, so a durable mcp_dispatch_attempts row
            # exists and its NOT NULL idempotency_record_id pins the record.
            # The unwind cannot free what it advertises -- the DELETE raises on
            # the foreign key and is only logged -- so the caller would be told
            # to retry a key that answers idempotency_in_progress until the
            # dispatch reconciler writes the receipt. Name that owner instead:
            # a winner is mid-flight, which is exactly what this error means
            # everywhere else on the dispatch path, and unlike the loss below
            # it resolves on its own.
            raise IdempotencyInProgressError("idempotency_in_progress") from exc
        if approval_consumed:
            # This call spent a single-use human approval before the denial
            # (HumanApprovalService._finalize), and unlike the quote released
            # on the insufficient-funds path it is not compensated. Freeing the
            # key would advertise a retry that cannot reproduce this call: the
            # same key re-reads the same approval and is refused for having
            # consumed it. That spent approval is a committed effect, so this
            # is the after-effects outcome, not a retry the caller cannot make.
            # Keyed on consumption, not on approval_id: a rejected or expired
            # approval is evidence on this receipt too, but nothing was spent,
            # and its denial is exactly the retry the branch below advertises.
            raise _receipt_contention_after_effects() from exc
        # Nothing ran, nothing was charged, and nothing durable pins the key:
        # the receipt service proved no row is durable, and idem.complete()
        # below never ran, so this key holds nothing terminal. Propagated as
        # itself so the retryable handlers can name it and, first, so the
        # wrapper can free the idempotency record this invocation still owns.
        raise
    receipt_payload = _receipt_response_payload(receipt)
    if detached_action:
        return receipt_payload
    release_denial = (
        get_settings().MCP_RELEASE_EFFECT_FREE_DENIALS
        and endpoint == GOVERNED_MCP_IDEMPOTENCY_ENDPOINT
        and not effects_committed
        and not approval_consumed
    )
    async with _iga_transition(
        wallet_id, idempotency_key if release_denial and unaccepted_iga_use else None
    ):
        await idem.complete(
            expected_record_id=idempotency_record_id,
            release_denial=release_denial,
            key_id=key_id,
            wallet_id=wallet_id,
            endpoint=endpoint,
            idempotency_key=idempotency_key or "",
            response_reference=receipt.receipt_id,
            response_json=_governed_error_payload(
                reason,
                receipt_payload,
                extra_data=response_extra_data,
            ),
            status_code=status_code,
        )
        if release_denial:
            await _release_iga_use(unaccepted_iga_use, tool_name, reason=reason)
    return receipt_payload


async def _finalize_unrefunded_failure(
    *,
    permit_model: Any,
    wallet_id: str,
    key_id: str | None,
    endpoint: str,
    idempotency_key: str,
    tool_name: str,
    request_payload: dict[str, Any] | None,
    arguments: dict[str, Any],
    registered_cost: Decimal,
    credits_charged: Decimal,
    audit_event_id: str | None,
    ledger_entry_id: str,
    reason: str,
    dispatch_attempt_id: str | None = None,
    response_payload: dict[str, Any] | None = None,
    response_hash_override: str | None = None,
    approval_id: str | None = None,
    counterparty: str | None = None,
    forwarded_idempotency_key_hash: str | None = None,
    request_hash: str | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Persist the signed failure and its exact-once operator work item.

    The receipt payload is ``None`` when the receipt could not be signed (the
    signing key became unusable after the call was admitted). The work item is
    recorded all the same, marked ``receipt_status: unsigned``, and a replica
    whose key can sign signs the receipt later.

    Both call sites reach here having already charged the caller, run the tool
    and failed the refund, so this is unconditionally a post-effects site --
    unlike ``_finalize_governed_denial``, which serves both sides of the charge
    and has to be told which one it is through ``effects_committed``.

    That is also the whole of the contention handling: ``create_pending`` owns
    one transaction and restarts it itself, and what arrives here is only the
    exhausted case. Re-typing it at this single choke point is what carries the
    answer to every surface -- the two call sites raise through untyped
    ``except Exception`` bodies that do not catch what they raise, the unwind
    in ``_execute_registered_tool`` deliberately does not catch
    ``TerminalRecordContendedError``, and all three transports already answer
    that type. None of those four places needs to know this path exists.
    """
    reconciliation_service = get_refund_reconciliation_service()
    try:
        receipt, reconciliation = await reconciliation_service.create_pending(
            wallet_id=wallet_id,
            endpoint=endpoint,
            idempotency_key=idempotency_key,
            permit_id=permit_model.permit_id,
            key_id=key_id,
            tool_name=tool_name,
            request_payload=(
                (request_payload or arguments) if request_hash is None else None
            ),
            request_hash=request_hash,
            ledger_entry_id=ledger_entry_id,
            credits_authorized=registered_cost,
            credits_charged=credits_charged,
            audit_event_id=audit_event_id,
            reason=reason,
            dispatch_attempt_id=dispatch_attempt_id,
            response_payload=response_payload,
            response_hash_override=response_hash_override,
            approval_id=approval_id,
            counterparty=counterparty,
            forwarded_idempotency_key_hash=forwarded_idempotency_key_hash,
        )
    except RefundReconciliationContendedError as exc:
        # The receipt and the operator work item were lost together, so nobody
        # downstream learns that money is owed. That is strictly worse than the
        # losses at the other post-effects sites, and it still may not be
        # called retryable: the charge stands and the tool already ran.
        raise _receipt_contention_after_effects() from exc
    if receipt is None:
        logger.error(
            "mcp_refund_reconciliation_receipt_unsigned ledger_entry_id=%s wallet_id=%s",
            ledger_entry_id,
            wallet_id,
        )
        return None, reconciliation
    receipt_payload = _receipt_response_payload(receipt)
    return receipt_payload, reconciliation


async def _assert_governed_replay_access(
    *,
    permit_id: str | None,
    wallet_id: str,
    tool_name: str,
    key_id: str | None,
    replay: Any,
) -> None:
    """Keep terminal replay bound to its original caller and permit."""
    validation = await get_permit_service().validate_replay_access(
        permit_id=permit_id or "",
        wallet_id=wallet_id,
        tool_name=tool_name,
        key_id=key_id,
    )
    response = replay.response_json if replay is not None else None
    receipt = response.get("receipt") if isinstance(response, dict) else None
    if not validation.allowed:
        if (
            validation.reason == "permit_wallet_mismatch"
            and replay is not None
            and replay.status_code == 403
            and response is not None
            and response.get("error") == validation.reason
            and isinstance(receipt, dict)
            and receipt.get("wallet_id") == wallet_id
            and receipt.get("key_id") == key_id
            and receipt.get("permit_id") == permit_id
            and receipt.get("tool") == tool_name
            and receipt.get("outcome") == "denied"
        ):
            # The original denial is evidence for this wallet and key, even
            # though the foreign permit cannot authorize an execution.
            return
        raise ToolPermissionDenied(validation.reason or "permit_denied")
    # A recovered refusal is evidence for the caller on its signed audit
    # event, even if the permit itself allowed more than one key.
    if (
        response
        and response.get("recovered_local_denial")
        and (not isinstance(receipt, dict) or receipt.get("key_id") != key_id)
    ):
        raise ToolPermissionDenied("permit_key_mismatch")


def _approval_metadata(approval_check: Any) -> dict[str, Any]:
    """Audit-metadata fragment for the human-approval gate (signed via chain)."""
    if approval_check is None:
        return {}
    metadata: dict[str, Any] = {
        "approval_id": approval_check.approval_id,
        "approval_status": approval_check.status,
    }
    if approval_check.sentinel_action_id:
        metadata["sentinel_action_id"] = approval_check.sentinel_action_id
    if approval_check.simulated:
        metadata["approval_simulated"] = True
    return metadata


async def _require_human_approval(
    *,
    decision: PolicyDecision,
    permit_model: Any,
    wallet_id: str,
    key_id: str | None,
    endpoint: str,
    idempotency_endpoint: str,
    transport: str,
    idem: Any,
    idempotency_key: str | None,
    tool_name: str,
    request_payload: dict[str, Any] | None,
    arguments: dict[str, Any],
    registered_cost: Decimal,
    advisory_metadata: dict[str, Any] | None = None,
    idem_record_id: str | None = None,
    unaccepted_iga_use: tuple[EnterprisePrincipal, str, str, IGAUseReservation | None]
    | None = None,
) -> Any:
    """Enforce the permit's human-approval gate before any budget moves.

    Returns the approved ``ApprovalCheck`` or raises:

    - ``HumanApprovalPendingSignal`` (decision pending / Sentinel unreachable):
      retryable — the idempotency record is abandoned so the same key can be
      retried, and no receipt is written because nothing terminal happened.
    - ``ToolPermissionDenied`` (rejected / expired / misconfigured): terminal —
      a denied receipt is signed and the idempotency record completes, so
      replays of this key return the same denial.
    """
    trust_metadata = _trust_metadata(
        permit_id=permit_model.permit_id,
        idempotency_key=idempotency_key,
        request_payload=request_payload,
        arguments=arguments,
    )
    trust_metadata.update(advisory_metadata or {})

    async def _terminal_denial(reason: str, approval_id: str | None) -> NoReturn:
        audit_event = await _audit_mcp_invocation(
            effects_committed=False,
            decision=decision,
            endpoint=endpoint,
            transport=transport,
            ok=False,
            error=reason,
            extra_metadata=trust_metadata,
        )
        receipt_payload = await _finalize_governed_denial(
            idempotency_record_id=idem_record_id,
            unaccepted_iga_use=unaccepted_iga_use,
            idem=idem,
            effects_committed=False,
            approval_consumed=False,
            permit_model=permit_model,
            wallet_id=wallet_id,
            key_id=key_id,
            endpoint=idempotency_endpoint,
            idempotency_key=idempotency_key,
            tool_name=tool_name,
            request_payload=request_payload,
            arguments=arguments,
            registered_cost=registered_cost,
            audit_event_id=audit_event.event_id,
            reason=reason,
            reason_code=reason,
            outcome="denied",
            status_code=403,
            approval_id=approval_id,
        )
        raise ToolPermissionDenied(reason, receipt=receipt_payload)

    async def _retryable(
        reason: str, *, data: dict[str, Any], status_code: int
    ) -> NoReturn:
        await _audit_mcp_invocation(
            effects_committed=False,
            decision=decision,
            endpoint=endpoint,
            transport=transport,
            ok=False,
            error=reason,
            extra_metadata={**trust_metadata, **data},
        )
        # Nothing was charged and no terminal outcome exists: free the key so
        # the same invoke can be retried once the condition clears.
        await _abandon_unaccepted_owner(
            idem=idem,
            wallet_id=wallet_id,
            endpoint=idempotency_endpoint,
            idempotency_key=idempotency_key or "",
            expected_record_id=idem_record_id,
            unaccepted_iga_use=unaccepted_iga_use,
            tool_name=tool_name,
            reason=reason,
        )
        raise HumanApprovalPendingSignal(reason, data=data, status_code=status_code)

    try:
        approval_check = await get_human_approval_service().ensure_approval(
            wallet_id=wallet_id,
            permit_id=permit_model.permit_id,
            tool_name=tool_name,
            idempotency_key=idempotency_key or "",
            arguments=arguments,
            estimated_credits=registered_cost,
        )
    except HumanApprovalUnavailableError as exc:
        await _retryable(exc.reason, data={}, status_code=503)
    except HumanApprovalError as exc:
        await _terminal_denial(exc.reason, None)
    except Exception:
        # Never let an unexpected error strand the caller's in-progress
        # idempotency record (reconcile can't repair an uncharged one). Fail
        # closed and retryable: release the key, execute nothing, surface an
        # outage. Logged loudly so it isn't silently swallowed.
        logger.exception("human_approval_gate_unexpected_error")
        await _retryable("human_approval_unavailable", data={}, status_code=503)

    approval_data = _approval_metadata(approval_check)
    if approval_check.status == APPROVAL_STATUS_PENDING:
        await _retryable(
            "human_approval_pending",
            data={
                **approval_data,
                "expires_at": approval_check.expires_at.isoformat(),
            },
            status_code=202,
        )
    if approval_check.status != APPROVAL_STATUS_APPROVED:
        # rejected or expired
        await _terminal_denial(
            f"human_approval_{approval_check.status}", approval_check.approval_id
        )
    return approval_check


async def _raise_replayed_error(replay: Any) -> None:
    if replay.status_code < 400 or not replay.response_json:
        return
    reason = str(replay.response_json.get("error") or "governed_call_failed")
    receipt = replay.response_json.get("receipt")
    details = replay.response_json.get("details")
    extra_data = {}
    reconciliation = replay.response_json.get("refund_reconciliation")
    if isinstance(reconciliation, dict):
        if reconciliation.get("status") == "resolved":
            try:
                receipt_id = replay.response_reference
                if (
                    not isinstance(receipt_id, str)
                    or reconciliation.get("receipt_id") != receipt_id
                ):
                    raise ValueError("resolved_replay_linkage_invalid")
                validated = (
                    await get_refund_reconciliation_service().validate_resolved_claim(
                        receipt_id=receipt_id
                    )
                )
                if validated.status != "resolved":
                    raise ValueError("resolved_replay_state_invalid")
            except Exception as exc:
                # Do not replay the claimed resolution or its attached receipt
                # when the ledger cannot substantiate it.
                raise GovernedToolError(
                    "refund_reconciliation_resolution_invalid",
                    status_code=409,
                    jsonrpc_code=-32603,
                ) from exc
        extra_data["refund_reconciliation"] = reconciliation
    upstream_result = replay.response_json.get("upstream_result")
    if isinstance(upstream_result, dict):
        extra_data["upstream_result"] = upstream_result
    dispatch = replay.response_json.get("dispatch")
    if isinstance(dispatch, dict):
        extra_data["dispatch"] = dispatch
    if replay.status_code == 403:
        raise ToolPermissionDenied(
            reason,
            receipt=receipt,
            details=details if isinstance(details, dict) else None,
        )
    tool_originated = (
        isinstance(receipt, dict)
        and receipt.get("reason_code") == "tool_execution_failed"
    )
    raise GovernedToolError(
        reason,
        receipt=receipt,
        extra_data=extra_data,
        status_code=replay.status_code,
        # A replay answers with the code the live call answered.
        jsonrpc_code=(
            TOOL_FAILURE_JSONRPC_CODE
            if tool_originated
            else _status_to_jsonrpc_code(replay.status_code, reason)
        ),
        tool_originated=tool_originated,
    )


def _status_to_jsonrpc_code(status_code: int, reason: str) -> int:
    if status_code == 402 or reason == "insufficient_funds":
        return -32004
    if reason.startswith("Tool not found"):
        return -32001
    if reason.startswith("Tool not executable"):
        return -32002
    if status_code == 403:
        return -32003
    if reason == "delivery_uncertain":
        return -32005
    if reason == "response_rejected":
        return -32006
    if reason in {"upstream_returned_error", "upstream_pre_dispatch_failed"}:
        return -32006
    return -32603


def _trust_metadata(
    *,
    permit_id: str | None,
    idempotency_key: str | None,
    request_payload: dict[str, Any] | None,
    arguments: dict[str, Any],
    ledger_entry_id: str | None = None,
    request_hash: str | None = None,
) -> dict[str, Any]:
    # Callers that already hashed the admitted request pass it in: the
    # payload object can be mutated by a local handler after admission,
    # and the audit hash must stay the admission hash the receipt carries.
    metadata: dict[str, Any] = {
        "request_hash": (
            request_hash
            if request_hash is not None
            else sha256_hex(request_payload or arguments)
        ),
    }
    if permit_id:
        metadata["permit_id"] = permit_id
    if idempotency_key:
        metadata["idempotency_key"] = idempotency_key
    if ledger_entry_id:
        metadata["ledger_entry_id"] = ledger_entry_id
    return metadata


def _value_error_jsonrpc_code(message: str) -> int | None:
    """JSON-RPC code for a ``ValueError`` the pipeline raised on purpose.

    Classification inspects the exception text; the client-facing message is a
    canned constant from ``_public_jsonrpc_message``. ``None`` means the text
    is not one of ours — a library or driver error that happens to subclass
    ``ValueError`` — and the route must answer with ``internal_error`` instead
    of echoing it.
    """
    if message in {"Missing tool name", "Missing wallet_id in mcpContext"}:
        return -32602
    if message.startswith(
        ("Invalid params", "invalid_idempotency_key", "invalid_intent_id")
    ):
        return -32602
    if message.startswith("Tool not found"):
        return -32001
    if message.startswith("Tool not executable"):
        return -32002
    if message == "idempotency_key_required":
        return -32003
    if message == "idempotency_in_progress":
        return -32005
    if message == "insufficient_funds":
        return -32004
    if message in {"wallet_frozen", "wallet_expired"}:
        return -32003
    if message == "idempotency_key_reused":
        # Re-raised from IdempotencyConflictError. Stays on -32603 because
        # clients (and the SDK) match the message, not the code.
        return -32603
    return None


def _receipt_contention_after_effects() -> TerminalRecordContendedError:
    """Re-type a receipt-write loss that happened after the call had effects.

    The mirror of ``_audit_mcp_invocation``'s ``effects_committed`` branch, and
    it exists for two reasons rather than one. The retryable handlers must not
    catch it, because "retry this key" would invite a second execution of
    something the caller has already paid for. And the contention unwind in
    ``_execute_registered_tool`` must not catch it either: that unwind frees
    the idempotency record, which is only safe while the call has no effects to
    protect. A charged call with no receipt has no terminal outcome to publish,
    so reconciliation owns the record from here.
    """
    return TerminalRecordContendedError(RECEIPT_WRITE_CONTENDED_AFTER_EFFECTS)


def _internal_error(
    exc: BaseException, *, surface: str, request_id: object
) -> dict[str, Any]:
    """Log an unclassified failure and build the client-facing JSON-RPC error.

    The exception text stays on the server. These catch-all branches used to
    return ``str(exc)``, which for a database driver failure is the SQL
    statement itself. The caller gets a fixed message and a correlation id;
    the traceback is logged under that id for the operator.
    """
    correlation_id = uuid.uuid4().hex
    logger.exception(
        "mcp_unclassified_error surface=%s correlation_id=%s request_id=%s",
        surface,
        correlation_id,
        request_id,
        exc_info=exc,
    )
    return {
        "code": -32603,
        "message": INTERNAL_ERROR_MESSAGE,
        "data": {"correlation_id": correlation_id},
    }


def _internal_error_tool_result(
    exc: BaseException, *, surface: str
) -> ToolCallResponse:
    """The legacy HTTP route's shape for the same unclassified failure."""
    error = _internal_error(exc, surface=surface, request_id=None)
    return ToolCallResponse(
        content=[{"type": "text", "text": f"Error: {INTERNAL_ERROR_MESSAGE}"}],
        structuredContent={"error": INTERNAL_ERROR_MESSAGE, **error["data"]},
        isError=True,
    )


async def _audit_mcp_invocation(
    *,
    decision: PolicyDecision,
    endpoint: str,
    transport: str,
    ok: bool,
    error: str | None,
    effects_committed: bool,
    extra_metadata: dict[str, Any] | None = None,
    dispatch_attempt: Any | None = None,
) -> Any:
    """Write the invocation's audit event, answering contention by what ran.

    ``effects_committed`` states whether anything irreversible has already
    happened for this call -- the tool executed, the wallet was charged, or an
    upstream dispatch went out. It has no default on purpose. An audit-chain
    loss is retryable exactly when the answer is no, and every site that writes
    one has to say which side of the charge it is on, so a site added later
    cannot inherit the retryable answer by omission. That inheritance is the
    defect this parameter exists to make unrepresentable: guarding the finalize
    loop alone left the upstream helpers and the local refund-success path free
    to hand a caller who had already run and paid a "retry".

    "No" is necessary but not sufficient, which is what ``dispatch_attempt``
    answers for. A retryable loss is unwound by ``_execute_registered_tool``,
    which frees the idempotency record so the -32005 names a retry the caller
    can actually make -- and a durable dispatch attempt makes that release
    impossible, because its NOT NULL foreign key pins the record.
    """
    chain_wallet_id = audit_chain_wallet_for_event(decision, error=error)
    # The requested wallet is payload, never the chain key, on this denial.
    requested_wallet_id = (
        decision.wallet_id if error == "wallet_access_denied" else None
    )
    audit_log_fields: dict[str, Any] = {
        "tool": decision.tool_name,
        "wallet_id": chain_wallet_id,
        "transport": transport,
        "auth_source": decision.auth_source,
        "key_id": decision.key_id,
        "policy_decision_id": decision.decision_id,
        "request_id": decision.request_id,
        "ok": ok,
        "error": error,
    }
    if requested_wallet_id is not None:
        audit_log_fields["requested_wallet_id"] = requested_wallet_id
    record_audit("mcp.invoke", **audit_log_fields)
    try:
        if dispatch_attempt is not None:
            metadata_attempt_id = (extra_metadata or {}).get("dispatch_attempt_id")
            if metadata_attempt_id != dispatch_attempt.attempt_id:
                raise RuntimeError("dispatch_audit_identity_mismatch")
            # Its own append can lose the chain head too: the terminal-dispatch
            # audit goes through record_audit_event like any other.
            terminal = await get_mcp_dispatch_reconciliation_service().get_or_create_terminal_audit(
                dispatch_attempt.attempt_id
            )
            if context := invocation_audit.get():
                context.recorded = True
            return terminal
        audit_context = invocation_audit.get()
        if not ok and audit_context and audit_context.request_hash:
            extra_metadata = {
                "request_hash": audit_context.request_hash,
                **(extra_metadata or {}),
            }
        metadata: dict[str, Any] = {
            "transport": transport,
            **({"estimated_cost": decision.estimated_cost} if ok else {}),
            "policy_reason": decision.reason,
            **(extra_metadata or {}),
        }
        if requested_wallet_id is not None:
            metadata["requested_wallet_id"] = requested_wallet_id
        event = await record_audit_event(
            event="mcp.invoke",
            wallet_id=chain_wallet_id,
            tool=decision.tool_name,
            endpoint=endpoint,
            auth_source=decision.auth_source,
            key_id=decision.key_id,
            policy_decision_id=decision.decision_id,
            request_id=decision.request_id,
            ok=ok,
            error=error,
            metadata=metadata,
        )
        if audit_context:
            audit_context.recorded = True
        return event
    except AuditChainContendedError as exc:
        if not effects_committed:
            if dispatch_attempt is not None:
                # Remote, and already terminal: complete_pre_dispatch_failure
                # ran before this audit, so a durable mcp_dispatch_attempts row
                # exists and its NOT NULL idempotency_record_id pins the
                # record. The unwind cannot free what the retryable answer
                # advertises -- its DELETE hits the foreign key, raises, and is
                # only logged -- so the caller would be told to retry a key
                # that answers idempotency_in_progress until the dispatch
                # reconciler writes the receipt. Name that owner instead: a
                # winner is mid-flight, which is what this error already means
                # everywhere else on the dispatch path, it is mapped on all
                # three ladders, and the unwind does not catch it, so nothing
                # attempts the impossible delete.
                raise IdempotencyInProgressError("idempotency_in_progress") from exc
            # Nothing ran, nothing was charged, and nothing durable pins the
            # key, so the unwind can release the record this invocation owns.
            #
            # A single-use human approval spent earlier on this path is NOT a
            # reason to withhold that release. The retry does re-read the
            # consumed approval and is refused -- but that refusal is
            # human_approval_consumed, a signed and receipted terminal denial,
            # so the retry reaches an answer. Keeping the key instead would
            # strand it: an uncharged local record matches no
            # reconcile_stuck_records pass (the orphaned-local pass adopts a
            # row only on proof of a committed debit, and there is none when
            # the charge is what refused), so every later use of that key would
            # answer idempotency_in_progress forever, with no receipt, no audit
            # event and no manual-review count. Nor is -32007 owed instead:
            # nothing was charged and nothing ran, so there is no committed
            # effect for that code to name. An accurate retryable answer that
            # terminates beats a deliberated one that wedges.
            raise
        # The call already ran or the wallet already moved, so "retry" would
        # invite a second execution of something the caller has paid for. It
        # cannot be softened into a success either: the receipt is built from
        # this event's id, so no audit event means no signed receipt, and
        # reconcile_stuck_records can only complete a stuck record when a
        # receipt exists -- without one it counts the record for manual review.
        # Re-raised under a type the retryable handlers do not catch, which
        # names the state on the wire instead of spending the unclassified
        # -32603 on a case the code classified deliberately.
        raise TerminalRecordContendedError(AUDIT_CHAIN_CONTENDED_AFTER_EFFECTS) from exc


def _demo_echo_replay_only(auth: AuthContext, tool_name: str) -> bool:
    """A missing or replaced dedicated echo cannot authorize a new permit."""
    return (
        auth.tenant == DEMO_TENANT_LABEL
        and tool_name == DEMO_TOOL
        and get_settings().MCP_DEMO_ECHO_ENABLED
        and not is_demo_echo_registered(get_service_registry())
    )


async def _maybe_mint_demo_permit(request: GovernedRequest) -> str | None:
    """Use the standard MCP mint for a demo call without a permit."""
    if (
        request.tool_name in get_settings().MCP_INTENT_POLICIES
        or getattr(request, "intent_header", None) is not None
    ):
        return None
    if request.auth.tenant != "demo" or request.permit_id is not None:
        return None
    if not request.auth.wallet_id or request.wallet_id != request.auth.wallet_id:
        raise ToolPermissionDenied("wallet_access_denied")
    demo_tools = get_settings().demo_allowed_tools_list
    if (
        request.tool_name != "partner.echo"
        or request.tool_name not in demo_tools
        or (
            request.auth.allowed_tools is not None
            and request.tool_name not in request.auth.allowed_tools
        )
    ):
        raise OriginDenied("demo_tool_not_allowed")
    _ensure_local_mcp_tools_registered()
    registry = get_service_registry()
    record = registry.get_local(request.tool_name)
    if _demo_echo_replay_only(request.auth, request.tool_name):
        record = None
    elif record is None:
        raise ValueError(f"Tool not found: {request.tool_name}")
    elif registry.get_action_binding(record) is not None:
        raise ToolPermissionDenied("action_permit_required")

    from .mcp_standard import (
        _mint_auto_permit,
        _permit_error,
        _resolve_unkeyed_retry,
    )

    try:
        requires_approval = await wallet_human_approval_required(request.auth.wallet_id)
        resolved = None
        if not request.idempotency_key:
            # Deterministic retry slot for unkeyed calls so a retry resolves
            # to the same auto permit and replays instead of dispatching
            # twice (SEL-484).
            resolved = await _resolve_unkeyed_retry(
                auth=request.auth,
                tool_name=request.tool_name,
                record=record,
                arguments=request.arguments,
                requires_human_approval=requires_approval,
                map_mcp_errors=False,
            )
        if resolved is not None:
            request.idempotency_key, permit_id = resolved
        elif not request.idempotency_key:
            # No deterministic retry slot and no client key: refuse rather
            # than mint a random per-attempt key that would let a retry
            # dispatch and bill twice (SEL-498 / #208).
            raise ValueError("idempotency_key_required")
        else:
            permit_id = await _mint_auto_permit(
                auth=request.auth,
                tool_name=request.tool_name,
                record=record,
                client_key=request.idempotency_key,
                requires_human_approval=requires_approval,
                map_mcp_errors=False,
            )
    except PermitWriteContendedError:
        raise
    except PermitError as exc:
        mapped = _permit_error(exc, tool_name=request.tool_name, record=record)
        if mapped.error.code == -32004:
            raise GovernedToolError(
                exc.reason,
                extra_data=mapped.error.data,
                status_code=402,
                jsonrpc_code=mapped.error.code,
            ) from exc
        raise ToolPermissionDenied(exc.reason) from exc
    except IdempotencyConflictError as exc:
        raise ValueError("idempotency_key_reused") from exc
    request.permit_id = permit_id
    return permit_id


async def _handle_tools_call(
    params: dict,
    *,
    auth: AuthContext,
    money: AgentMoney,
    transport: str,
    endpoint: str,
    request_id: str | None,
    idempotency_key: str | None = None,
    intent_header: str | None = None,
    request_payload: dict[str, Any] | None = None,
) -> dict:
    governed_request = await _mcp_adapter.normalize_request(
        params,
        auth=auth,
        money=money,
        transport=transport,
        endpoint=endpoint,
        request_id=request_id,
        idempotency_key=idempotency_key,
        request_payload=request_payload,
    )
    governed_request.intent_header = intent_header
    governed_request.wallet_id = governed_request.wallet_id or auth.wallet_id
    if auth.tenant == "demo" and governed_request.permit_id is None:
        await get_signing_key_service().assert_ready_to_sign()
    auto_permit_id = await _maybe_mint_demo_permit(governed_request)
    result = await _mcp_adapter.invoke(governed_request)
    response = await _mcp_adapter.normalize_response(result)
    if auto_permit_id:
        response["permit_id"] = auto_permit_id
    if result.trace_id is not None:
        response["trace_id"] = result.trace_id
    return response


# Public error text for the legacy HTTP invoke route (follow-up to #242's
# JSON-RPC fix). Exception text is logged with a request id and never copied
# into the response body. The request id travels in the X-Request-ID response
# header so an idempotent replay body stays byte-identical to the original.
_INVOKE_SURFACE = "/mcp/tools/{service_id}/invoke"
# Gateway-chosen reason codes echoed verbatim. Anything else, including any
# snake_case text a tool raised, maps to a canned message.
_INVOKE_PUBLIC_REASONS: frozenset[str] = frozenset(
    {
        "Missing wallet_id",
        "idempotency_key_required",
        "idempotency_in_progress",
        "invalid_idempotency_key",
        "permit_required",
        "human_approval_pending",
        "human_approval_unavailable",
        "human_approval_request_mismatch",
        "approval_window_elapsed",
        "ledger_write_contended",
        "audit_chain_head_contention",
        "receipt_write_contended",
        "permit_write_contended",
        "preacceptance_write_contended",
        "tool_execution_failed",
        "quote_not_found",
        "quote_wallet_mismatch",
        "quote_tool_mismatch",
        "quote_expired",
        "quote_already_consumed",
        "jev_risk_review_required",
        "duplicate_request_new_key",
        "intent_id_reused",
        "invalid_intent_id",
        "action_permit_required",
        "action_quote_unsupported",
        "action_tool_binding_required",
        "key_tool_not_allowed",
        "demo_tool_not_allowed",
        "anomalous_spend",
        "iga_no_matching_role",
        "insufficient_funds",
        "wallet_frozen",
        "wallet_expired",
        "wallet_not_found",
        "wallet_access_denied",
        "signing_key_unavailable",
        "dispatch_attempt_not_found",
        "refund_failed",
        "refund_reconciliation_failed",
        "refund_reconciliation_resolution_invalid",
        "refund_reconciliation_write_contended",
        "upstream_pre_dispatch_failed",
        "upstream_prepare_failed",
        "upstream_returned_error",
        "x402_settled_unrecoverable_replay",
        "x402_settlement_needs_review",
    }
)
# extra_data keys a GovernedToolError may expose on this route. upstream_result
# is the raw upstream payload and stays server-side here. POST /mcp and
# POST /mcp/messages send extra_data whole, so their error.data can carry it;
# this route answers an allowlist only. The difference is documented in
# docs/denial-details.md.
_INVOKE_PUBLIC_EXTRA_KEYS: tuple[str, ...] = (
    "dispatch",
    "refund_reconciliation",
    "reason_code",
    "remediation",
    "requested",
)
# extra_data["error"] replaces the canned message only when it is one of these
# server-built codes (the demo auto-mint budget refusal sets it).
_INVOKE_PUBLIC_EXTRA_ERRORS: frozenset[str] = frozenset({"authority_required"})
_INVOKE_PUBLIC_MESSAGE_BY_TYPE: tuple[tuple[type[BaseException], str], ...] = (
    (HumanApprovalPendingSignal, "human_approval_pending"),
    (IdempotencyInProgressError, "idempotency_in_progress"),
    (LedgerWriteContendedError, "ledger_write_contended"),
    (AuditChainContendedError, "audit_chain_head_contention"),
    (ReceiptWriteContendedError, "receipt_write_contended"),
    (PermitWriteContendedError, "permit_write_contended"),
    (SigningKeyUnavailableError, SigningKeyUnavailableError.reason),
    (ToolPermissionDenied, "Permission denied"),
    (PermissionError, "Permission denied"),
    (ToolExecutionError, "tool_execution_failed"),
    (ToolArgumentsInvalid, "invalid_arguments"),
    (InvalidIdempotencyKeyError, "invalid_idempotency_key"),
)


def _invoke_public_message(exc: BaseException) -> str:
    """Canned client message for ``exc`` on the invoke route. Never ``str(exc)``."""
    if isinstance(exc, GovernedToolError) and exc.tool_originated:
        return "tool_execution_failed"
    text = str(exc)
    if text in REFUSAL_REASON_CODES or text in _INVOKE_PUBLIC_REASONS:
        return text
    # Match JSON-RPC: a ``code: detail`` refusal still returns the bare code.
    if is_refusal_reason_code(text):
        return text.split(":", 1)[0].strip()
    for prefix in ("Tool not found", "Tool not executable", "refund_failed"):
        if text.startswith(prefix):
            return prefix
    for exc_type, message in _INVOKE_PUBLIC_MESSAGE_BY_TYPE:
        if isinstance(exc, exc_type):
            return message
    if isinstance(exc, GovernedToolError):
        return "tool_call_refused"
    return "Invalid request"


def _invoke_public_extra_data(exc: GovernedToolError) -> dict[str, Any]:
    public = {
        k: exc.extra_data[k] for k in _INVOKE_PUBLIC_EXTRA_KEYS if k in exc.extra_data
    }
    if exc.extra_data.get("error") in _INVOKE_PUBLIC_EXTRA_ERRORS:
        public["error"] = exc.extra_data["error"]
    return public


def _invoke_log_error(exc: BaseException, request_id: str) -> str:
    """Log the error class under ``request_id``; return the canned message.

    The exception text is not logged: it can carry upstream payloads or key
    material.
    """
    logger.error(
        "mcp_invoke_error surface=%s request_id=%s class=%s",
        _INVOKE_SURFACE,
        request_id,
        type(exc).__name__,
    )
    return _invoke_public_message(exc)


@router.post(
    "/tools/{service_id}/invoke",
    name="Invoke MCP Tool",
    summary="Invoke a registered MCP tool",
    deprecated=True,
    description=(
        "Legacy REST-shaped invoke, kept for existing clients. New "
        "integrations should call tools through the standard MCP Streamable "
        "HTTP endpoint at POST /mcp (or the legacy JSON-RPC POST "
        "/mcp/messages); every entry point runs the same governed "
        "permit→meter→receipt path."
    ),
)
async def invoke_tool(
    service_id: str,
    request: ToolCallRequest,
    http_request: Request,
    http_response: Response,
    auth: AuthContext = Depends(get_auth_context),
    money: AgentMoney = Depends(get_agent_money),
) -> ToolCallResponse:
    """
    Invoke an MCP-enabled service.

    This endpoint verifies the API key, applies the governed billing path, and
    executes either a registered local callable or the single configured
    upstream MCP tool. Metadata-only database service registrations are not
    executable through MCP.
    """
    diagnostics = diagnostics_requested(http_request)
    permit_id = request.mcp_context.permit_id if request.mcp_context else None
    try:
        result = await _invoke_tool_response(
            service_id, request, http_request, http_response, auth, money
        )
    except HTTPException as exc:
        if diagnostics:
            detail: dict[str, Any] = (
                dict(exc.detail)
                if isinstance(exc.detail, dict)
                else {"error": exc.detail}
            )
            detail["diagnostics"] = await invocation_diagnostics(
                auth,
                tool=service_id,
                permit_id=permit_id,
                data=detail,
                message=detail.get("error") or detail.get("message"),
            )
            raise HTTPException(
                status_code=exc.status_code, detail=detail, headers=exc.headers
            ) from exc
        raise
    if diagnostics:
        result.diagnostics = await invocation_diagnostics(
            auth,
            tool=service_id,
            permit_id=permit_id,
            data={"receipt": result.receipt},
            message=(result.structuredContent or {}).get("error")
            if result.isError
            else None,
        )
    return result


async def _invoke_tool_response(
    service_id: str,
    request: ToolCallRequest,
    http_request: Request,
    http_response: Response,
    auth: AuthContext,
    money: AgentMoney,
) -> ToolCallResponse:
    mcp_context = request.mcp_context
    if not mcp_context:
        # Legacy shape: the wallet rides in the arguments. Check its type
        # here; McpContext would otherwise raise a pydantic ValidationError
        # inside the handler, which is a 500, not the 400 it should be.
        argument_wallet = request.arguments.get("wallet_id", "")
        if argument_wallet is not None and not isinstance(argument_wallet, str):
            raise HTTPException(status_code=400, detail="Missing wallet_id")
        mcp_context = McpContext(
            wallet_id=argument_wallet,
            request_path=None,
            permit_id=None,
            quote_id=None,
            idempotency_key=None,
            intent_id=None,
        )

    wallet_id = mcp_context.wallet_id or auth.wallet_id
    if not wallet_id:
        raise HTTPException(status_code=400, detail="Missing wallet_id")

    # Same rule as the JSON-RPC transports: a present-but-unusable key in the
    # header or the typed context is refused, two present keys must agree, and
    # only a truly absent key proceeds as an un-keyed call.
    try:
        client_idempotency_key = resolve_client_idempotency_key(
            [
                *_header_idempotency_key_sources(http_request),
                *(
                    [("mcp_context.idempotency_key", mcp_context.idempotency_key)]
                    if mcp_context.idempotency_key is not None
                    else []
                ),
            ]
        )
    except InvalidIdempotencyKeyError as exc:
        rid = _mcp_request_id(http_request)
        raise HTTPException(
            status_code=400,
            detail={"message": _invoke_log_error(exc, rid), **exc.as_error_data()},
            headers={"X-Request-ID": rid},
        ) from exc

    mcp_payload = {
        "name": service_id,
        "arguments": request.arguments,
        "mcpContext": {
            "wallet_id": wallet_id,
            "permit_id": mcp_context.permit_id,
            "quote_id": mcp_context.quote_id,
            "idempotency_key": mcp_context.idempotency_key,
            "intent_id": mcp_context.intent_id,
        },
    }
    try:
        governed_request = await _mcp_adapter.normalize_request(
            mcp_payload,
            auth=auth,
            money=money,
            transport="http",
            endpoint=f"/mcp/tools/{service_id}/invoke",
            request_id=None,
            idempotency_key=client_idempotency_key,
            request_payload=request.model_dump(mode="json"),
        )
        if auth.tenant == "demo" and governed_request.permit_id is None:
            await get_signing_key_service().assert_ready_to_sign()
        governed_request.intent_header = _intent_header(http_request)
        auto_permit_id = await _maybe_mint_demo_permit(governed_request)
        result = await _mcp_adapter.invoke(governed_request)
        response = await _mcp_adapter.normalize_response(result)
        if auto_permit_id:
            response["permit_id"] = auto_permit_id
        if result.trace_id is not None:
            response["trace_id"] = result.trace_id
        return ToolCallResponse(**response)
    except HumanApprovalPendingSignal as exc:
        rid = _mcp_request_id(http_request)
        detail: dict[str, Any] = {"error": _invoke_log_error(exc, rid)}
        if exc.data:
            detail["approval"] = exc.data
        raise HTTPException(
            status_code=exc.status_code, detail=detail, headers={"X-Request-ID": rid}
        )
    except (
        IdempotencyInProgressError,
        LedgerWriteContendedError,
        AuditChainContendedError,
        ReceiptWriteContendedError,
        PermitWriteContendedError,
        SigningKeyUnavailableError,
    ) as exc:
        # Same retryable family as /mcp/messages: the caller may
        # retry the same idempotency key. A pre-effect
        # ReceiptWriteContendedError that reached here without this entry fell
        # through to except Exception and answered 200 isError internal_error,
        # which a client cannot tell from an unclassified fault.
        # PermitWriteContendedError was the same omission one write earlier --
        # the contended permit reserve on the way in -- and is matched as its
        # own type rather than as PermitError, whose other reasons
        # (permit_not_found, dispatch_attempt_not_found, the budget denials)
        # are not retryable contention and must keep falling through.
        #
        # What makes the retry safe is NOT "nothing was charged". That holds
        # for the three contention types, but IdempotencyInProgressError also
        # arrives from _execute_upstream_after_charge, which runs past
        # money.charge -- so this branch does answer 409 for an already-debited
        # wallet. It is safe there for a different reason: that debit is
        # operation-keyed on the idempotency record, so the retry deduplicates
        # against the same charge instead of making a second one. Harden this
        # ladder from the operation key, not from an assumption that nothing
        # moved.
        #
        # A contention loss whose effects committed does not arrive here at
        # all: the five receipt sites and the audit site re-raise it as
        # TerminalRecordContendedError, which the next branch answers.
        rid = _mcp_request_id(http_request)
        raise HTTPException(
            status_code=409,
            detail={"error": _invoke_log_error(exc, rid)},
            headers={"X-Request-ID": rid},
        ) from exc
    except TerminalRecordContendedError as exc:
        # Stays 500 -- the server did fail to record the call, and this surface
        # has no better status for "effects committed, outcome indeterminate".
        # What changes is the body: a named reason and its remediation instead
        # of an opaque internal_error, matching the -32007 the JSON-RPC
        # surfaces return for the identical state.
        rid = _mcp_request_id(http_request)
        _invoke_log_error(exc, rid)
        raise HTTPException(
            status_code=exc.status_code,
            detail=_terminal_record_contended_data(exc.reason),
            headers={"X-Request-ID": rid},
        ) from exc
    except ToolPermissionDenied as exc:
        rid = _mcp_request_id(http_request)
        detail = {"error": _invoke_log_error(exc, rid)}
        if exc.receipt:
            detail["receipt"] = exc.receipt
        if exc.details:
            detail["details"] = exc.details
        raise HTTPException(
            status_code=403, detail=detail, headers={"X-Request-ID": rid}
        )
    except GovernedToolError as exc:
        rid = _mcp_request_id(http_request)
        detail = {"error": _invoke_log_error(exc, rid)}
        if exc.receipt:
            detail["receipt"] = exc.receipt
        detail.update(_invoke_public_extra_data(exc))
        raise HTTPException(
            status_code=exc.status_code, detail=detail, headers={"X-Request-ID": rid}
        )
    except PermissionError as exc:
        rid = _mcp_request_id(http_request)
        raise HTTPException(
            status_code=403,
            detail=_invoke_log_error(exc, rid),
            headers={"X-Request-ID": rid},
        )
    except ToolExecutionError as exc:
        # Legacy (unpermitted) tool failure: compensation is complete. The
        # tool's own error stays in the server log under the request id.
        rid = _mcp_request_id(http_request)
        _invoke_log_error(exc, rid)
        http_response.headers["X-Request-ID"] = rid
        public = "tool_execution_failed"
        return ToolCallResponse(
            content=[{"type": "text", "text": f"Error: {public}"}],
            structuredContent={"error": public},
            isError=True,
        )
    except ToolArgumentsInvalid as exc:
        rid = _mcp_request_id(http_request)
        raise HTTPException(
            status_code=400,
            detail={"message": _invoke_log_error(exc, rid), **exc.as_error_data()},
            headers={"X-Request-ID": rid},
        ) from exc
    except InvalidIntentIdError as exc:
        rid = _mcp_request_id(http_request)
        raise HTTPException(
            status_code=400,
            detail={"message": _invoke_log_error(exc, rid), **exc.as_error_data()},
            headers={"X-Request-ID": rid},
        ) from exc
    except ValueError as exc:
        message = str(exc)
        if _value_error_jsonrpc_code(message) is None:
            return _internal_error_tool_result(
                exc, surface="/mcp/tools/{service_id}/invoke"
            )
        if message == "insufficient_funds":
            rid = _mcp_request_id(http_request)
            _invoke_log_error(exc, rid)
            raise HTTPException(
                status_code=402,
                detail={"error": "insufficient_funds"},
                headers={"X-Request-ID": rid},
            )
        if message == "idempotency_key_reused":
            rid = _mcp_request_id(http_request)
            _invoke_log_error(exc, rid)
            raise HTTPException(
                status_code=409,
                detail={"error": "idempotency_key_reused"},
                headers={"X-Request-ID": rid},
            )
        if message in {"wallet_frozen", "wallet_expired"}:
            rid = _mcp_request_id(http_request)
            _invoke_log_error(exc, rid)
            raise HTTPException(
                status_code=403,
                detail={"error": message},
                headers={"X-Request-ID": rid},
            )
        rid = _mcp_request_id(http_request)
        public = _invoke_log_error(exc, rid)
        if message.startswith("Tool not found"):
            status = 404
        elif message.startswith("Tool not executable"):
            status = 501
        else:
            status = 400
        raise HTTPException(
            status_code=status,
            detail={"error": public},
            headers={"X-Request-ID": rid},
        )
    except Exception as exc:
        return _internal_error_tool_result(
            exc, surface="/mcp/tools/{service_id}/invoke"
        )


@router.get(
    "/tools",
    name="List MCP Tools",
    summary="List all available MCP tools (paginated)",
)
async def list_tools(
    request: Request,
    category: ServiceCategory | None = None,
    limit: int = Query(default=100, ge=1, le=500, description="Max tools to return"),
    offset: int = Query(default=0, ge=0, description="Number of tools to skip"),
) -> dict[str, Any]:
    """
    List all available MCP-enabled services with pagination.

    Query Parameters:
        category: Optional service category filter
        limit: Maximum number of tools to return (default 100, max 500)
        offset: Number of tools to skip for pagination

    Returns:
        Paginated list of tool definitions with schemas
    """
    await reject_anonymous_production_catalog(request)
    manifest = await build_mcp_tools_manifest(category=category)
    tools = manifest["tools"]
    total = len(tools)

    paginated_tools = tools[offset : offset + limit]

    return {
        "tools": paginated_tools,
        "count": len(paginated_tools),
        "total": total,
        "limit": limit,
        "offset": offset,
        "has_more": offset + len(paginated_tools) < total,
        "generated_at": manifest["generated_at"],
    }


@router.get(
    "/tools/{service_id}",
    name="Get MCP Tool",
    summary="Get a specific MCP tool definition",
)
async def get_tool(service_id: str, request: Request) -> dict[str, Any]:
    """
    Get the MCP tool definition for a specific service.

    Returns the full tool schema including:
    - inputSchema
    - output schema availability metadata
    - pricing and category annotations
    """
    await reject_anonymous_production_catalog(request)
    _ensure_local_mcp_tools_registered()
    registry = get_service_registry()

    service = registry.get_local(service_id)

    if not service:
        raise HTTPException(
            status_code=404,
            detail=f"Executable tool not found: {service_id}",
        )

    generator = get_mcp_generator()
    tool = generator._service_to_mcp_tool(service)
    return tool
