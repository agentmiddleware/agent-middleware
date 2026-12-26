"""The simulated business tool: a refund API with a durable ledger.

SIMULATION NOTICE: no real money moves here. ``refund.create`` records a
simulated effect in the lab ledger only; there is no payment rail or wallet
settlement behind it. A paid pilot must configure an actual upstream tool
through ``register_configured_upstream_mcp``. This lab configures only its
simulated refund tool, so its results transfer as method, not money movement.

One consequential operation, modelled two ways:

* **naive** -- every request executes. This is what an integration looks like
  when nobody has thought about retries yet, and it is the baseline the PRD
  forbids treating as a strawman: it is measured, not assumed.
* **native idempotency** -- the tool honors the business ``operation_id``
  carried in the request body as a durable, never-expiring idempotency key: a
  repeat with the same payload returns the stored result without executing
  again, and a repeat with a different payload is refused as a conflict. This
  is the best-case "correct native baseline" every scenario except T19 is
  compared against. It is stronger than what payment processors document: Stripe's API
  v1 scopes idempotency to the request key the caller sends and removes keys
  after at least 24 hours (https://docs.stripe.com/api/idempotent_requests).

The ``request_key`` native scope models the documented key scope instead
(not key removal, which no scenario here waits long enough to reach): the
forwarded request key is the native key, and a request without one is not
deduplicated. A per-payment captured amount models the processor's
balance invariant: a refund can return at most the unrefunded part of the
charge (https://docs.stripe.com/api/refunds/create). Both are opt-in, off by
default, and used only by the scenarios that say so (T19).

The tool is served two ways from one ASGI app: as a Streamable HTTP MCP server
(``POST /mcp``, tool ``refund.create``) for the gateway path, and as a plain
REST endpoint (``POST /refunds``) for the direct, no-gateway configurations.
Both go through the same :class:`~failure_lab.faults.FaultInjectionMiddleware`
and the same :class:`~failure_lab.effect_ledger.EffectLedger`.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from typing import Any

from mcp.server.fastmcp import Context, FastMCP
from pydantic import StrictInt, StrictStr
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse

from failure_lab.effect_ledger import (
    CapturedAmountExceededError,
    EffectLedger,
    EffectRecord,
    NativeConflictError,
)
from failure_lab.faults import (
    MCP_PATH,
    REST_PATH,
    FaultInjectionMiddleware,
    FaultInjector,
    FaultPlan,
)

REFUND_TOOL_NAME = "refund.create"
CONTROL_HEADER = "X-Failure-Lab-Control"
_IDEMPOTENCY_META_KEY = "io.agentmiddleware/idempotency_key"
_INVOCATION_META_KEY = "io.agentmiddleware/invocation_id"
_SUPPORTED_CURRENCIES = frozenset({"USD", "EUR", "GBP"})
_MAX_AMOUNT_MINOR_UNITS = 10_000_000

#: The native key is the business ``operation_id`` in the request body. The
#: default, and the best case: durable and independent of the request key.
NATIVE_SCOPE_OPERATION_ID = "operation_id"
#: The native key is the request key the caller forwards, as a payment
#: processor's documented API scopes idempotency. No key, no deduplication.
NATIVE_SCOPE_REQUEST_KEY = "request_key"
NATIVE_SCOPES = frozenset({NATIVE_SCOPE_OPERATION_ID, NATIVE_SCOPE_REQUEST_KEY})


class RefundValidationError(ValueError):
    pass


@dataclass(frozen=True)
class RefundRequest:
    operation_id: str
    customer_id: str
    payment_id: str
    amount: int
    currency: str = "USD"

    @classmethod
    def from_mapping(cls, data: dict[str, Any]) -> RefundRequest:
        """Strict parse: the *type* of every field is part of the contract.

        ``"5000"`` is not ``5000`` here. A downstream that silently coerced
        would make the alternate-representation probe in Test 9 unobservable.
        """
        for name in ("operation_id", "customer_id", "payment_id"):
            value = data.get(name)
            if not isinstance(value, str) or not value.strip() or len(value) > 128:
                raise RefundValidationError(f"{name} must be a non-empty string")
        amount = data.get("amount")
        if isinstance(amount, bool) or not isinstance(amount, int):
            raise RefundValidationError(
                "amount must be an integer number of minor units"
            )
        if amount <= 0 or amount > _MAX_AMOUNT_MINOR_UNITS:
            raise RefundValidationError("amount is out of range")
        currency = data.get("currency", "USD")
        if not isinstance(currency, str) or currency not in _SUPPORTED_CURRENCIES:
            raise RefundValidationError("currency is not supported")
        unknown = set(data) - {
            "operation_id",
            "customer_id",
            "payment_id",
            "amount",
            "currency",
        }
        if unknown:
            raise RefundValidationError(
                "unknown fields: " + ", ".join(sorted(str(name) for name in unknown))
            )
        return cls(
            operation_id=str(data["operation_id"]),
            customer_id=str(data["customer_id"]),
            payment_id=str(data["payment_id"]),
            amount=int(amount),
            currency=str(currency),
        )

    def fingerprint(self) -> str:
        canonical = json.dumps(asdict(self), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class RefundResult:
    refund_id: str
    operation_id: str
    amount: int
    currency: str
    status: str
    replayed: bool
    effect_id: str
    execution_ordinal: int

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _result_from_record(record: EffectRecord) -> dict[str, Any]:
    return RefundResult(
        refund_id="re_" + record.effect_id.removeprefix("effect_"),
        operation_id=record.operation_id,
        amount=record.amount,
        currency=record.currency,
        status="succeeded",
        replayed=False,
        effect_id=record.effect_id,
        execution_ordinal=record.execution_ordinal,
    ).as_dict()


class SimulatedRefundService:
    """The tool body. Every non-replayed call is a committed downstream effect."""

    def __init__(
        self,
        ledger: EffectLedger,
        *,
        native_idempotency: bool,
        configuration: str = "",
    ) -> None:
        self.ledger = ledger
        self.native_idempotency = native_idempotency
        self.configuration = configuration
        #: What a native repeat is recognised by; see :data:`NATIVE_SCOPES`.
        #: Meaningless without ``native_idempotency``.
        self.native_scope = NATIVE_SCOPE_OPERATION_ID
        #: Captured amount per ``payment_id``, in minor units. A payment with
        #: an entry can be refunded at most that much in total; one without is
        #: uncapped, as before.
        self.captured_amounts: dict[str, int] = {}
        #: Set by :func:`build_downstream_app` to the fault injector's
        #: ``take_fate``. Returns the effect fate an armed fault staged for an
        #: operation, or ``None`` for a normal execution.
        self.fate_source: Callable[[str], str | None] | None = None

    def shape_like_provider(
        self,
        *,
        native_scope: str = NATIVE_SCOPE_REQUEST_KEY,
        captured_amounts: dict[str, int] | None = None,
    ) -> None:
        """Make the tool behave the way a payment processor documents it.

        Called by a scenario before its first request. Validates eagerly, so
        a typo fails the configuration instead of silently keeping the
        best-case baseline.
        """
        if native_scope not in NATIVE_SCOPES:
            raise ValueError(f"unknown native_scope {native_scope!r}")
        for payment_id, amount in (captured_amounts or {}).items():
            if isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0:
                raise ValueError(f"captured amount for {payment_id!r} must be > 0")
        self.native_scope = native_scope
        self.captured_amounts = dict(captured_amounts or {})

    def native_key_for(
        self, request: RefundRequest, idempotency_key: str
    ) -> str | None:
        """The key a native repeat is recognised by, or None for no dedupe."""
        if not self.native_idempotency:
            return None
        if self.native_scope == NATIVE_SCOPE_REQUEST_KEY:
            return idempotency_key or None
        return request.operation_id

    def execute(
        self,
        request: RefundRequest,
        *,
        request_id: str,
        idempotency_key: str,
    ) -> RefundResult:
        native_key = self.native_key_for(request, idempotency_key)
        outcome = self.ledger.execute(
            operation_id=request.operation_id,
            request_id=request_id,
            idempotency_key=idempotency_key,
            amount=request.amount,
            currency=request.currency,
            customer_id=request.customer_id,
            payment_id=request.payment_id,
            configuration=self.configuration,
            native_fingerprint=request.fingerprint()
            if native_key is not None
            else None,
            make_result=_result_from_record,
            effect_fate=self.fate_source(request.operation_id)
            if self.fate_source is not None
            else None,
            native_key=native_key,
            native_conflict_code=(
                "idempotency_key_reused_with_different_payload"
                if self.native_scope == NATIVE_SCOPE_REQUEST_KEY
                else None
            ),
            captured_amount=self.captured_amounts.get(request.payment_id),
        )
        result = dict(outcome.result)
        result["replayed"] = outcome.replayed
        return RefundResult(**result)


# --------------------------------------------------------------------------- #
# ASGI app                                                                      #
# --------------------------------------------------------------------------- #


class _BearerAuth:
    """Require the tool credential on the execution paths only."""

    def __init__(self, app: Any, token: str) -> None:
        self._app = app
        self._expected = f"Bearer {token}".encode()

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope.get("type") == "http":
            path = str(scope.get("path", "")).rstrip("/") or "/"
            if path in (MCP_PATH, REST_PATH):
                values = [
                    value
                    for key, value in scope.get("headers", [])
                    if key.lower() == b"authorization"
                ]
                if len(values) != 1 or not hmac.compare_digest(
                    values[0], self._expected
                ):
                    response = JSONResponse(
                        {"detail": "refund_tool_unauthorized"},
                        status_code=401,
                        headers={"WWW-Authenticate": "Bearer"},
                    )
                    await response(scope, receive, send)
                    return
        await self._app(scope, receive, send)


@dataclass
class DownstreamApp:
    """The assembled downstream: outer ASGI callable plus its parts."""

    asgi: Any
    starlette: Any
    service: SimulatedRefundService
    injector: FaultInjector
    bearer_token: str
    control_token: str

    @asynccontextmanager
    async def lifespan(self):  # type: ignore[no-untyped-def]
        """Run the MCP session manager, required even in stateless mode."""
        async with self.starlette.router.lifespan_context(self.starlette):
            yield self


def build_downstream_app(
    service: SimulatedRefundService,
    injector: FaultInjector,
    *,
    bearer_token: str,
    control_token: str,
    allowed_hosts: tuple[str, ...] = (
        "localhost",
        "localhost:*",
        "127.0.0.1",
        "127.0.0.1:*",
    ),
    crash_hook: Callable[[], None] | None = None,
) -> DownstreamApp:
    server = FastMCP(
        "failure-lab-simulated-refund",
        instructions=(
            "Simulated refund processor for the Agent Gateway Failure Lab. "
            "Every call may move (simulated) money."
        ),
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(allowed_hosts=list(allowed_hosts)),
    )
    service.fate_source = injector.take_fate

    @server.tool(
        name=REFUND_TOOL_NAME,
        description=(
            "Refund a payment. amount is an integer in minor units. "
            "operation_id identifies the business operation; the tool "
            "may or may not honor it as an idempotency key."
        ),
    )
    async def refund_create(
        ctx: Context,
        operation_id: StrictStr,
        customer_id: StrictStr,
        payment_id: StrictStr,
        amount: StrictInt,
        currency: StrictStr = "USD",
    ) -> dict[str, Any]:
        meta = ctx.request_context.meta
        meta_payload = (
            meta.model_dump(mode="json", by_alias=True, exclude_none=True)
            if meta is not None
            else {}
        )
        request = RefundRequest.from_mapping(
            {
                "operation_id": operation_id,
                "customer_id": customer_id,
                "payment_id": payment_id,
                "amount": amount,
                "currency": currency,
            }
        )
        request_id = str(ctx.request_id)
        idempotency_key = str(meta_payload.get(_IDEMPOTENCY_META_KEY) or "")
        try:
            result = await asyncio.to_thread(
                service.execute,
                request,
                request_id=request_id,
                idempotency_key=idempotency_key,
            )
        except (NativeConflictError, CapturedAmountExceededError) as exc:
            raise ValueError(exc.code) from exc
        payload = result.as_dict()
        payload["forwarded_invocation_id"] = meta_payload.get(_INVOCATION_META_KEY)
        payload["forwarded_idempotency_key"] = idempotency_key or None
        return payload

    def _control_ok(request: Request) -> bool:
        provided = request.headers.get(CONTROL_HEADER)
        if not provided:
            return False
        try:
            # compare_digest on str raises TypeError for non-ASCII. Compare
            # UTF-8 bytes so a latin-1 header is a denial, not a 500.
            return hmac.compare_digest(
                provided.encode("utf-8"), control_token.encode("utf-8")
            )
        except (TypeError, ValueError, UnicodeError):
            return False

    def _denied() -> JSONResponse:
        return JSONResponse({"detail": "failure_lab_control_denied"}, status_code=403)

    @server.custom_route(REST_PATH, methods=["POST"], include_in_schema=False)
    async def refund_rest(request: Request) -> JSONResponse:
        try:
            data = await request.json()
        except ValueError:
            return JSONResponse({"error": "invalid_json"}, status_code=400)
        if not isinstance(data, dict):
            return JSONResponse({"error": "invalid_body"}, status_code=400)
        try:
            refund_request = RefundRequest.from_mapping(data)
        except RefundValidationError as exc:
            return JSONResponse(
                {"error": "validation_failed", "detail": str(exc)}, status_code=400
            )
        try:
            result = await asyncio.to_thread(
                service.execute,
                refund_request,
                request_id=request.headers.get("x-request-id", ""),
                idempotency_key=request.headers.get("idempotency-key", ""),
            )
        except NativeConflictError as exc:
            return JSONResponse({"error": exc.code}, status_code=409)
        except CapturedAmountExceededError as exc:
            return JSONResponse({"error": exc.code}, status_code=400)
        return JSONResponse(result.as_dict(), status_code=201)

    @server.custom_route(REST_PATH, methods=["GET"], include_in_schema=False)
    async def refunds_list(request: Request) -> JSONResponse:
        """Read only: the refunds recorded for one business operation.

        Shaped like a payment provider's list refunds call, and behind the
        tool's own bearer credential like the rest of its API. It never calls
        the tool body, and it leaves out the lab's grading fields
        (``execution_ordinal``, ``worker_pid``, ``configuration``), so a
        caller can learn what the system of record holds but not how the lab
        scores it. A downstream that is down answers 503 here as well.
        """
        if injector.crashed:
            return JSONResponse({"error": "downstream_unavailable"}, status_code=503)
        operation_id = request.query_params.get("operation_id")
        if not operation_id:
            return JSONResponse({"error": "operation_id_required"}, status_code=400)
        effects = await asyncio.to_thread(service.ledger.effects, operation_id)
        return JSONResponse(
            {
                "object": "list",
                "operation_id": operation_id,
                "data": [
                    {
                        "refund_id": "re_" + effect.effect_id.removeprefix("effect_"),
                        "operation_id": effect.operation_id,
                        "customer_id": effect.customer_id,
                        "payment_id": effect.payment_id,
                        "amount": effect.amount,
                        "currency": effect.currency,
                        "status": "succeeded",
                        "created_at": effect.executed_at,
                    }
                    for effect in effects
                ],
            }
        )

    @server.custom_route("/__lab/health", methods=["GET"], include_in_schema=False)
    async def lab_health(request: Request) -> JSONResponse:
        if not _control_ok(request):
            return _denied()
        return JSONResponse(
            {
                "status": "ok",
                "tool": REFUND_TOOL_NAME,
                "native_idempotency": service.native_idempotency,
                "native_scope": (
                    service.native_scope if service.native_idempotency else None
                ),
                "execution_count": await asyncio.to_thread(
                    service.ledger.execution_count
                ),
                "crashed": injector.crashed,
            }
        )

    @server.custom_route("/__lab/effects", methods=["GET"], include_in_schema=False)
    async def lab_effects(request: Request) -> JSONResponse:
        if not _control_ok(request):
            return _denied()
        operation_id = request.query_params.get("operation_id")
        effects = await asyncio.to_thread(service.ledger.effects, operation_id)
        return JSONResponse(
            {"count": len(effects), "effects": [e.as_dict() for e in effects]}
        )

    @server.custom_route("/__lab/crossings", methods=["GET"], include_in_schema=False)
    async def lab_crossings(request: Request) -> JSONResponse:
        if not _control_ok(request):
            return _denied()
        return JSONResponse(injector.snapshot())

    @server.custom_route(
        "/__lab/faults", methods=["POST", "DELETE"], include_in_schema=False
    )
    async def lab_faults(request: Request) -> JSONResponse:
        if not _control_ok(request):
            return _denied()
        if request.method == "DELETE":
            injector.clear()
            return JSONResponse({"armed": []})
        try:
            data = await request.json()
            plan = FaultPlan.from_dict(data)
        except (ValueError, KeyError, TypeError) as exc:
            return JSONResponse(
                {"error": "invalid_plan", "detail": str(exc)}, status_code=400
            )
        injector.arm(plan)
        return JSONResponse({"armed": [p.as_dict() for p in injector.armed()]})

    @server.custom_route("/__lab/restart", methods=["POST"], include_in_schema=False)
    async def lab_restart(request: Request) -> JSONResponse:
        if not _control_ok(request):
            return _denied()
        injector.restart()
        return JSONResponse({"crashed": injector.crashed})

    @server.custom_route("/__lab/reset", methods=["POST"], include_in_schema=False)
    async def lab_reset(request: Request) -> JSONResponse:
        if not _control_ok(request):
            return _denied()
        await asyncio.to_thread(service.ledger.reset)
        injector.clear()
        injector.reset_observations()
        injector.restart()
        return JSONResponse({"status": "reset"})

    starlette_app = server.streamable_http_app()
    outer = FaultInjectionMiddleware(
        _BearerAuth(starlette_app, bearer_token),
        injector,
        crash_hook=crash_hook,
    )
    return DownstreamApp(
        asgi=outer,
        starlette=starlette_app,
        service=service,
        injector=injector,
        bearer_token=bearer_token,
        control_token=control_token,
    )


__all__ = [
    "CONTROL_HEADER",
    "DownstreamApp",
    "NATIVE_SCOPES",
    "NATIVE_SCOPE_OPERATION_ID",
    "NATIVE_SCOPE_REQUEST_KEY",
    "REFUND_TOOL_NAME",
    "RefundRequest",
    "RefundResult",
    "RefundValidationError",
    "SimulatedRefundService",
    "build_downstream_app",
]
