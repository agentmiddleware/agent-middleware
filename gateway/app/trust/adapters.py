"""Protocol-neutral governed-invocation adapter seam.

The trust plane governs *actions*, not a particular wire protocol. An adapter
normalizes a protocol-specific request into a :class:`GovernedRequest`, runs it
through the single governed-invocation pipeline (permit validation, policy
evaluation, idempotency, metering, signed receipt, audit), and normalizes the
:class:`GovernedResult` back into the protocol's response shape.

MCP is the first and currently only adapter. It delegates to the existing
governed path in ``app.routers.mcp`` (``_execute_registered_tool``) so there is
exactly one source of truth for governance: the adapter adds a stable seam,
not a second implementation. Other protocols (AWI, browser, WebMCP) can be
added later by implementing the same interface.
"""

from __future__ import annotations

import asyncio
import logging
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from app.core import langfuse_tracing
from app.core.auth import AuthContext
from app.services.agent_money import AgentMoney
from app.services.audit_chain import AuditChainContendedError
from app.services.idempotency import (
    IdempotencyInProgressError,
    validate_caller_intent_id,
    validate_client_idempotency_key,
)
from app.services.permits import PermitWriteContendedError
from app.services.receipts import ReceiptWriteContendedError
from app.services.signing_keys import SigningKeyUnavailableError

logger = logging.getLogger(__name__)


@dataclass
class GovernedRequest:
    """A protocol-neutral, governable tool invocation."""

    protocol: str
    tool_name: str
    arguments: dict[str, Any]
    wallet_id: str | None
    auth: AuthContext
    money: AgentMoney
    permit_id: str | None = None
    # Signed price commitment to charge against, if the caller holds one.
    quote_id: str | None = None
    idempotency_key: str | None = None
    # Opt-in caller binding for cross-key at-most-once. Absent leaves today's
    # behavior unchanged. Distinct from intent_header (signed intent pilot).
    intent_id: str | None = None
    transport: str = "adapter"
    endpoint: str = "/mcp/messages"
    request_id: str | None = None
    request_payload: dict[str, Any] | None = None
    intent_header: str | None = field(default=None, repr=False)


class GovernedRequestInvalid(ValueError):
    """The protocol request cannot be normalized into a governed request.

    Raised before any permit, idempotency, metering, or dispatch step runs.
    The ``ToolArgumentsInvalid`` subclass is the one exception: see its
    docstring.
    Transports map it to their invalid-params shape (JSON-RPC ``-32602``,
    HTTP 400); every message starts with ``Invalid params`` so the shared
    JSON-RPC code mapping recognizes it even when it propagates as a plain
    ``ValueError``.
    """


class ToolArgumentsInvalid(GovernedRequestInvalid):
    """The arguments do not match the tool's advertised ``inputSchema``.

    Unlike its parent, this is raised inside the governed pipeline: after the
    permit checks, so it cannot be used to probe a tool without authority, and
    before any reservation or debit. Nothing is recorded for it, and the
    idempotency claim is released so the same key works once the arguments
    are corrected.

    The message is a fixed string. The violations travel as structured data
    and name only schema-declared paths and JSON Schema keywords.
    """

    MESSAGE = "Invalid params: arguments do not match the tool inputSchema"

    def __init__(self, violations: list[dict[str, str]]) -> None:
        super().__init__(self.MESSAGE)
        self.violations = [dict(item) for item in violations]

    def as_error_data(self) -> dict[str, Any]:
        return {
            "error": "invalid_arguments",
            "reason_code": "invalid_arguments",
            "violations": [dict(item) for item in self.violations],
            "remediation": {
                "type": "fix_arguments_and_retry",
                "detail": (
                    "Send arguments that match the tool inputSchema from "
                    "tools/list. Nothing was charged or dispatched."
                ),
            },
        }


_CONTEXT_STRING_FIELDS = (
    "wallet_id",
    "permit_id",
    "quote_id",
    "request_path",
    "intent_id",
)


def validate_tools_call_params(raw: Any) -> dict[str, Any]:
    """Return the ``tools/call`` params as a well-shaped mapping, or refuse.

    Accepts either the full JSON-RPC body (``{"params": {...}}``) or the
    params object itself, as ``normalize_request`` always has. Every member
    the pipeline later reads is type-checked here so a malformed envelope is
    a controlled client error instead of an attribute error deep in the
    governed path. JSON ``null`` for ``arguments`` or ``mcpContext`` reads as
    the member being absent; any other non-object value is refused rather than
    coerced into an empty default.
    """
    if not isinstance(raw, dict):
        raise GovernedRequestInvalid(
            "Invalid params: tools/call params must be an object"
        )
    # A JSON-RPC envelope is known by its protocol members. An object without
    # them is unwrapped only when it carries no top-level tool ``name``, so a
    # params object that happens to contain a key called "params" is not
    # mistaken for an envelope, while an envelope that also carries a stray
    # top-level ``name`` member is still unwrapped.
    is_envelope = "params" in raw and (
        "method" in raw or "jsonrpc" in raw or "name" not in raw
    )
    params = raw["params"] if is_envelope else raw
    if not isinstance(params, dict):
        raise GovernedRequestInvalid("Invalid params: params must be an object")

    name = params.get("name")
    if name is None or name == "":
        # Same message the pipeline has always used for an absent tool name.
        raise GovernedRequestInvalid("Missing tool name")
    if not isinstance(name, str) or not name.strip():
        raise GovernedRequestInvalid("Invalid params: name must be a non-blank string")

    arguments = params.get("arguments")
    if arguments is None:
        arguments = {}
    elif not isinstance(arguments, dict):
        raise GovernedRequestInvalid("Invalid params: arguments must be an object")

    mcp_context = params.get("mcpContext")
    if mcp_context is None:
        mcp_context = {}
    elif not isinstance(mcp_context, dict):
        raise GovernedRequestInvalid("Invalid params: mcpContext must be an object")
    for field_name in _CONTEXT_STRING_FIELDS:
        value = mcp_context.get(field_name)
        if value is not None and not isinstance(value, str):
            raise GovernedRequestInvalid(
                f"Invalid params: mcpContext.{field_name} must be a string"
            )
    key = mcp_context.get("idempotency_key")
    if key is not None:
        # Raises InvalidIdempotencyKeyError, which carries its own
        # machine-actionable detail; callers surface it as invalid params.
        validate_client_idempotency_key(key, source="mcpContext.idempotency_key")
    intent_id = mcp_context.get("intent_id")
    if intent_id is not None:
        # Raises InvalidIntentIdError with machine-actionable detail.
        validate_caller_intent_id(intent_id, source="mcpContext.intent_id")

    return {
        **params,
        "name": name,
        "arguments": arguments,
        "mcpContext": mcp_context,
    }


@dataclass
class GovernedResult:
    """The outcome of a governed invocation, protocol-neutral."""

    protocol: str
    raw: dict[str, Any]
    is_error: bool = False
    receipt: dict[str, Any] | None = None
    outcome: str | None = None
    ledger_entry_id: str | None = None
    error: dict[str, Any] | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    # The trace id minted by the invoke's tracing scope, when tracing is
    # configured. Carried out so transports can surface it in the invoke
    # response; minting and emission are unchanged.
    trace_id: str | None = None


def _receipt_fields(receipt: Any) -> dict[str, Any]:
    """Normalize a receipt carried by a result or an exception into a dict.

    The governed pipeline carries receipts in two shapes: plain dicts on
    returned results, and ``ReceiptResponse`` models on the typed denial
    exceptions it raises. Both name the same fields; anything else yields
    an empty mapping so tracing can omit unverified caller fields.

    Only active traces need this conversion. Attribute access and
    serialization failures must leave the original result or governance
    exception unchanged.
    """
    if isinstance(receipt, dict):
        return receipt
    if receipt is None:
        return {}
    try:
        dump = getattr(receipt, "model_dump", None)
        if callable(dump):
            dumped = dump(mode="json")
            return dumped if isinstance(dumped, dict) else {}
        return {
            name: getattr(receipt, name, None)
            for name in ("tool", "permit_id", "receipt_id", "outcome")
        }
    except (asyncio.CancelledError, Exception) as exc:
        logger.warning(
            "receipt field extraction failed (%s), omitting trace identifiers",
            type(exc).__name__,
        )
        return {}


def _pending_or_retryable_outcome(exc: BaseException) -> str | None:
    """Non-error trace outcome for a retryable/pending pipeline pause.

    Human-approval waits, signing readiness failures, in-progress idempotency,
    and write contention escape ``invoke`` without a receipt outcome.
    The caller is expected to retry. Map them to the same
    reason codes the MCP routers already publish, instead of defaulting
    the Langfuse outcome to ``error``.
    """
    mapping: tuple[tuple[type[BaseException], str], ...] = (
        (SigningKeyUnavailableError, SigningKeyUnavailableError.reason),
        (IdempotencyInProgressError, "idempotency_in_progress"),
        (AuditChainContendedError, "audit_chain_head_contention"),
        (ReceiptWriteContendedError, "receipt_write_contended"),
        (PermitWriteContendedError, "permit_write_contended"),
    )
    for exc_type, outcome in mapping:
        if isinstance(exc, exc_type):
            return outcome
    # HumanApprovalPendingSignal and LedgerWriteContendedError live outside
    # the trust spine import allow-list (router / billing_engine). Match by
    # type name or published reason so they still map without a new
    # cross-boundary import (AMW006).
    if type(exc).__name__ == "HumanApprovalPendingSignal":
        # The signal carries either a pending decision or a Sentinel outage
        # as its message (``str(exc)``). Preserve both so Langfuse does not
        # label an outage as a waiting approval.
        reason = str(exc).strip()
        if reason in ("human_approval_pending", "human_approval_unavailable"):
            return reason
        return "human_approval_pending"
    if getattr(type(exc), "reason", None) == "ledger_write_contended":
        return "ledger_write_contended"
    return None


def _trace_attempt(
    trace_id: str,
    started_at: datetime,
    started_perf: float,
    *,
    receipt: Any,
    outcome: str,
    error_type: str | None = None,
) -> None:
    """Schedule a fail-open trace for one invoke outcome.

    Only receipt fields are used for linkage. A request can precede
    authorization. Any failure here must leave the invoke result or
    exception unchanged, including a raising receipt property.
    """
    try:
        fields = _receipt_fields(receipt)
        if not fields.get("receipt_id"):
            fields = {}
        # Prefer the receipt's stored outcome when present so Langfuse
        # keeps failed_refunded / insufficient_funds / denied instead of
        # a coarse adapter "error". Cancelled invokes are the exception:
        # keep outcome="cancelled" even when a success receipt was already
        # attached, so a disconnect is not labeled as success.
        if outcome == "cancelled":
            resolved_outcome = outcome
        else:
            resolved_outcome = fields.get("outcome") or outcome
        langfuse_tracing.schedule_invoke_trace(
            tool_name=fields.get("tool") or "mcp.invoke",
            permit_id=fields.get("permit_id"),
            receipt_id=fields.get("receipt_id"),
            outcome=resolved_outcome,
            latency_ms=int((time.perf_counter() - started_perf) * 1000),
            started_at=started_at,
            ended_at=datetime.now(timezone.utc),
            error_type=error_type,
            trace_id=trace_id,
            identity=langfuse_tracing.gateway_instance_identity(),
        )
    except (asyncio.CancelledError, Exception) as exc:
        logger.warning(
            "langfuse trace attempt failed (%s); invoke continues untraced",
            type(exc).__name__,
        )


class GovernedInvocationAdapter(ABC):
    """Base class for protocol adapters into the governed invocation pipeline."""

    protocol: str

    @abstractmethod
    async def normalize_request(self, raw: Any, **context: Any) -> GovernedRequest:
        """Translate a protocol-specific request into a GovernedRequest."""

    @abstractmethod
    async def invoke(self, request: GovernedRequest) -> GovernedResult:
        """Run the request through the governed invocation pipeline."""

    @abstractmethod
    async def normalize_response(self, result: GovernedResult) -> dict[str, Any]:
        """Translate a GovernedResult back into the protocol's response shape."""


class McpGovernedAdapter(GovernedInvocationAdapter):
    """First adapter: Model Context Protocol (JSON-RPC ``tools/call``)."""

    protocol = "mcp"

    async def normalize_request(self, raw: Any, **context: Any) -> GovernedRequest:
        """Translate an MCP ``tools/call`` body into a GovernedRequest.

        Required context: ``auth`` (AuthContext) and ``money`` (AgentMoney).
        Optional: ``transport``, ``endpoint``, ``request_id``,
        ``idempotency_key``, ``request_payload``.
        """
        auth: AuthContext = context["auth"]
        money: AgentMoney = context["money"]
        idempotency_key: str | None = context.get("idempotency_key")

        params = validate_tools_call_params(raw)
        mcp_context = params["mcpContext"]
        if idempotency_key is None:
            # The transport resolved no key of its own; the body's key, if
            # any, was validated above and is used exactly as sent.
            idempotency_key = mcp_context.get("idempotency_key")
        return GovernedRequest(
            protocol=self.protocol,
            tool_name=params["name"],
            arguments=params["arguments"],
            wallet_id=mcp_context.get("wallet_id"),
            auth=auth,
            money=money,
            permit_id=mcp_context.get("permit_id"),
            quote_id=mcp_context.get("quote_id"),
            idempotency_key=idempotency_key,
            intent_id=mcp_context.get("intent_id"),
            transport=context.get("transport", "adapter"),
            endpoint=context.get("endpoint", "/mcp/messages"),
            request_id=context.get("request_id"),
            request_payload=context.get("request_payload"),
        )

    async def invoke(self, request: GovernedRequest) -> GovernedResult:
        """Run the governed pipeline.

        Governance failures (denials, insufficient funds, tool errors) are
        raised as the pipeline's typed exceptions and propagate to the caller,
        which owns the protocol-specific error envelope. This keeps a single
        source of truth for both the happy path and the error semantics.
        """
        # Lazy import: the MCP router pulls in many services at import time, and
        # this keeps the trust package import-light and free of cycles.
        from app.routers.mcp import ToolPermissionDenied, _execute_registered_tool

        # All transports reach this adapter. Schedule tracing here for
        # returned results, governance exceptions, and cancellations.
        # Keep the idempotency key in the governed pipeline, outside the
        # tracing interface. The scope publishes the trace id in context
        # before dispatch so in-process records can link to the trace.
        started_at = datetime.now(timezone.utc)
        started_perf = time.perf_counter()
        with langfuse_tracing.invoke_trace_scope() as trace_id:
            try:
                raw = await _execute_registered_tool(
                    tool_name=request.tool_name,
                    arguments=request.arguments,
                    wallet_id=request.wallet_id,
                    auth=request.auth,
                    money=request.money,
                    transport=request.transport,
                    endpoint=request.endpoint,
                    request_id=request.request_id,
                    permit_id=request.permit_id,
                    quote_id=request.quote_id,
                    idempotency_key=request.idempotency_key,
                    intent_id=request.intent_id,
                    request_payload=request.request_payload,
                    intent_header=request.intent_header,
                )
                receipt = raw.get("receipt") if isinstance(raw, dict) else None
            except (asyncio.CancelledError, Exception) as exc:
                if trace_id is not None:
                    if isinstance(exc, asyncio.CancelledError):
                        outcome = "cancelled"
                    elif isinstance(exc, ToolPermissionDenied):
                        outcome = "denied"
                    else:
                        outcome = "error"
                    # Only inspect optional metadata inside a synchronous guard.
                    # A failing property must never replace the pipeline exception
                    # or cancellation re-raised below.
                    try:
                        if outcome == "error":
                            outcome = _pending_or_retryable_outcome(exc) or outcome
                        trace_receipt = getattr(exc, "receipt", None)
                    except (asyncio.CancelledError, Exception) as metadata_error:
                        trace_receipt = None
                        logger.warning(
                            "exception trace metadata unavailable (%s)",
                            type(metadata_error).__name__,
                        )
                    _trace_attempt(
                        trace_id,
                        started_at,
                        started_perf,
                        receipt=trace_receipt,
                        outcome=outcome,
                        error_type=type(exc).__name__,
                    )
                raise
            is_error = bool(raw.get("isError")) if isinstance(raw, dict) else False
            if trace_id is not None:
                _trace_attempt(
                    trace_id,
                    started_at,
                    started_perf,
                    receipt=receipt,
                    outcome="failed" if is_error else "succeeded",
                )

        return GovernedResult(
            protocol=self.protocol,
            raw=raw,
            is_error=is_error,
            receipt=receipt,
            outcome=(receipt or {}).get("outcome"),
            ledger_entry_id=(receipt or {}).get("ledger_entry_id"),
            trace_id=trace_id,
        )

    async def normalize_response(self, result: GovernedResult) -> dict[str, Any]:
        return result.raw


__all__ = [
    "GovernedRequest",
    "GovernedRequestInvalid",
    "GovernedResult",
    "GovernedInvocationAdapter",
    "McpGovernedAdapter",
    "validate_tools_call_params",
]
