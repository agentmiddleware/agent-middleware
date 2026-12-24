"""The configurations every scenario is run against.

The PRD's product principle is that the diagnostic must be able to prove the
customer does not need the gateway. That only means something if the
comparison includes a *correct* integration built with native controls, so
the lab runs each workload against:

``A_direct_naive``
    The agent calls the refund tool directly; the tool executes every request.
    This is what an integration looks like before anyone thought about
    retries. It is measured, not assumed.

``B_direct_native_idempotency``
    The agent calls the tool directly; the tool honors the business
    ``operation_id`` carried in the request body as a durable, never-expiring
    idempotency key and refuses a changed payload. This is the best-case
    native baseline, stronger than what payment processors document (T19
    measures a provider-shaped one). When it handles a scenario, the report
    says the gateway added nothing for that scenario.

``C_gateway_with_native_idempotency``
    The same native-idempotent tool behind the gateway. Measures what the
    gateway adds *on top of* correct native controls.

``D_gateway_naive_downstream``
    The naive tool behind the gateway. Not one of the PRD's three mandatory
    configurations; included because it isolates the gateway's own guarantee
    from the downstream's, which is what the P0 gateway tests are about.

All four share one workload driver interface (:class:`Agent`) so a scenario
never special-cases a configuration.
"""

from __future__ import annotations

import asyncio
import contextlib
import secrets
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

import httpx

from failure_lab.effect_ledger import EffectLedger
from failure_lab.faults import FaultInjector
from failure_lab.gateway import (
    CLIENT_TERMINAL_OUTCOMES,
    DOWNSTREAM_BASE_URL,
    GATEWAY_TOOL_ID,
    GatewayOutcome,
    GatewayUnderTest,
    Tenant,
)
from failure_lab.identity import OperationIdentity
from failure_lab.intent import INTENT_HEADER
from failure_lab.refund_tool import (
    DownstreamApp,
    RefundRequest,
    SimulatedRefundService,
    build_downstream_app,
)


class Configuration(str, Enum):
    DIRECT_NAIVE = "A_direct_naive"
    DIRECT_NATIVE = "B_direct_native_idempotency"
    GATEWAY_NATIVE = "C_gateway_with_native_idempotency"
    GATEWAY_NAIVE = "D_gateway_naive_downstream"

    @property
    def uses_gateway(self) -> bool:
        return self in (Configuration.GATEWAY_NATIVE, Configuration.GATEWAY_NAIVE)

    @property
    def native_idempotency(self) -> bool:
        return self in (Configuration.DIRECT_NATIVE, Configuration.GATEWAY_NATIVE)

    @property
    def label(self) -> str:
        return CONFIGURATION_LABELS[self]


CONFIGURATION_LABELS: dict[Configuration, str] = {
    Configuration.DIRECT_NAIVE: "Existing integration (direct, no native idempotency)",
    Configuration.DIRECT_NATIVE: "Correct native baseline (direct, downstream honors operation_id)",
    Configuration.GATEWAY_NATIVE: "Native controls + Agent Middleware",
    Configuration.GATEWAY_NAIVE: "Agent Middleware only (naive downstream)",
}

MANDATORY_CONFIGURATIONS = (
    Configuration.DIRECT_NAIVE,
    Configuration.DIRECT_NATIVE,
    Configuration.GATEWAY_NATIVE,
)
ALL_CONFIGURATIONS = tuple(Configuration)
GATEWAY_CONFIGURATIONS = (Configuration.GATEWAY_NATIVE, Configuration.GATEWAY_NAIVE)


@dataclass(frozen=True)
class AttemptOutcome:
    """What the agent saw for one attempt, normalized across configurations."""

    configuration: str
    identity: dict[str, Any]
    #: ``succeeded`` | ``replayed`` | ``conflict`` | ``rejected`` | ``denied`` |
    #: ``timeout`` | ``transport_error`` | ``http_error`` |
    #: ``delivery_uncertain`` | ``failed_refunded`` | ``in_progress`` |
    #: ``gateway_process_died`` | ``insufficient_funds`` | ``error``
    status: str
    #: What the client can truthfully say about the business operation:
    #: ``confirmed_success`` | ``confirmed_replay`` | ``confirmed_rejected`` |
    #: ``explicit_uncertain`` | ``no_information``
    client_visible_state: str
    http_status: int | None
    latency_ms: float
    reason: str | None = None
    refund: dict[str, Any] | None = None
    receipt: dict[str, Any] | None = None
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def receipt_id(self) -> str | None:
        return self.receipt.get("receipt_id") if self.receipt else None

    @property
    def knows_outcome(self) -> bool:
        return self.client_visible_state.startswith("confirmed_")

    def as_dict(self) -> dict[str, Any]:
        return {
            "configuration": self.configuration,
            "identity": self.identity,
            "status": self.status,
            "client_visible_state": self.client_visible_state,
            "http_status": self.http_status,
            "latency_ms": round(self.latency_ms, 3),
            "reason": self.reason,
            "refund": self.refund,
            "receipt_id": self.receipt_id,
            "receipt_outcome": self.receipt.get("outcome") if self.receipt else None,
            "details": self.details,
        }


#: Returns the ``X-AMW-Intent`` header value for one call, given the permit the
#: call goes under and its arguments.
IntentSigner = Callable[[str | None, dict[str, Any]], str]


class Agent:
    """The workload driver: submit one refund attempt, report what came back."""

    configuration: Configuration

    async def submit(
        self,
        identity: OperationIdentity,
        refund: RefundRequest | dict[str, Any],
        *,
        timeout_seconds: float = 5.0,
    ) -> AttemptOutcome:
        raise NotImplementedError


def _refund_arguments(refund: RefundRequest | dict[str, Any]) -> dict[str, Any]:
    return refund.as_dict() if isinstance(refund, RefundRequest) else dict(refund)


class UnsafeTargetError(RuntimeError):
    """A direct configuration faced a downstream that is not the lab's own.

    Raised by :func:`configured_target` instead of yielding the target, so no
    request is ever sent. The direct configurations exist to measure what a
    naive integration does, which for some scenarios means *executing* a
    request it should have refused: ``T02`` expects ``A_direct_naive`` to pay a
    100x refund under a spent key. That is only harmless because the
    downstream is :class:`SimulatedRefundService`, in this process. If a direct
    agent could ever reach anything else, those scenarios would move real
    money and record it as the expected result.

    The gateway configurations are deliberately not fused here: there the
    gateway's own pre-dispatch refusal is the protection under test, as with
    the unfused ``gateway.key_conflict`` arm of ``scripts/failure_lab.py``.
    """


def _client_routes_only_to(client: httpx.AsyncClient, app: object) -> bool:
    """Whether every request ``client`` can send ends in ``app`` itself.

    Identity, not configuration: a URL, an environment variable or a settings
    field can change without changing where the bytes go, so this inspects the
    transport the client will actually use and compares its app by ``is``.
    The direct agent never wraps its transport, so any wrapper reads as
    foreign rather than being walked. The type is matched exactly: a subclass
    could keep the right ``app`` and still send its requests somewhere else.
    Mounted transports route some URLs elsewhere, so any mount reads as
    foreign too. Every attribute read here is read with a default: the
    client's transport and mounts are httpx internals, and the transport's
    ``app`` is read the same way, so a rename makes this return ``False`` and
    the lab refuse with :class:`UnsafeTargetError`, which is the safe
    direction.
    """
    transport = getattr(client, "_transport", None)
    if (
        type(transport) is not httpx.ASGITransport
        or getattr(transport, "app", None) is not app
    ):
        return False
    mounts = getattr(client, "_mounts", None)
    if mounts is None:
        return False
    return all(mounted is None for mounted in mounts.values())


class DirectAgent(Agent):
    """Calls the downstream REST endpoint itself, holding the tool credential."""

    def __init__(self, configuration: Configuration, downstream: DownstreamApp) -> None:
        self.configuration = configuration
        self._client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=downstream.asgi),
            base_url=DOWNSTREAM_BASE_URL,
            headers={"Authorization": f"Bearer {downstream.bearer_token}"},
        )

    def routes_only_to(self, downstream: DownstreamApp) -> bool:
        """Whether this agent's requests can only reach ``downstream``'s own app."""
        return _client_routes_only_to(self._client, downstream.asgi)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def submit(
        self,
        identity: OperationIdentity,
        refund: RefundRequest | dict[str, Any],
        *,
        timeout_seconds: float = 5.0,
    ) -> AttemptOutcome:
        arguments = _refund_arguments(refund)
        headers = {
            "Idempotency-Key": identity.idempotency_key,
            "X-Request-Id": identity.request_id,
        }
        started = time.perf_counter()
        try:
            async with asyncio.timeout(timeout_seconds):
                response = await self._client.post(
                    "/refunds", json=arguments, headers=headers
                )
        except TimeoutError:
            return AttemptOutcome(
                configuration=self.configuration.value,
                identity=identity.as_dict(),
                status="timeout",
                client_visible_state="no_information",
                http_status=None,
                latency_ms=(time.perf_counter() - started) * 1000,
                reason="client timed out waiting for the downstream response",
            )
        except httpx.TransportError as exc:
            return AttemptOutcome(
                configuration=self.configuration.value,
                identity=identity.as_dict(),
                status="transport_error",
                client_visible_state="no_information",
                http_status=None,
                latency_ms=(time.perf_counter() - started) * 1000,
                reason=f"{type(exc).__name__}: {exc}",
            )
        latency_ms = (time.perf_counter() - started) * 1000
        try:
            body = response.json()
        except ValueError:
            body = {}
        if response.status_code == 201:
            replayed = bool(body.get("replayed"))
            return AttemptOutcome(
                configuration=self.configuration.value,
                identity=identity.as_dict(),
                status="replayed" if replayed else "succeeded",
                client_visible_state="confirmed_replay"
                if replayed
                else "confirmed_success",
                http_status=201,
                latency_ms=latency_ms,
                refund=body,
            )
        if response.status_code == 409:
            return AttemptOutcome(
                configuration=self.configuration.value,
                identity=identity.as_dict(),
                status="conflict",
                client_visible_state="confirmed_rejected",
                http_status=409,
                latency_ms=latency_ms,
                reason=body.get("error"),
            )
        if 400 <= response.status_code < 500:
            return AttemptOutcome(
                configuration=self.configuration.value,
                identity=identity.as_dict(),
                status="rejected",
                client_visible_state="confirmed_rejected",
                http_status=response.status_code,
                latency_ms=latency_ms,
                reason=body.get("error") or body.get("detail"),
                details={"detail": body.get("detail")},
            )
        return AttemptOutcome(
            configuration=self.configuration.value,
            identity=identity.as_dict(),
            status="http_error",
            client_visible_state="no_information",
            http_status=response.status_code,
            latency_ms=latency_ms,
            reason=body.get("error") if isinstance(body, dict) else None,
        )


def _gateway_visible_state(outcome: GatewayOutcome) -> str:
    if outcome.status == "success":
        return "confirmed_success"
    if outcome.status == "delivery_uncertain":
        return "explicit_uncertain"
    if outcome.status in CLIENT_TERMINAL_OUTCOMES:
        return "confirmed_rejected"
    return "no_information"


class GatewayAgent(Agent):
    """Calls the gateway with a wallet-scoped key and a permit; never holds the tool credential."""

    def __init__(
        self,
        configuration: Configuration,
        gateway: GatewayUnderTest,
        tenant: Tenant,
        permit_id: str | None,
        *,
        transport: str = "jsonrpc",
        intent_signer: IntentSigner | None = None,
    ) -> None:
        self.configuration = configuration
        self.gateway = gateway
        self.tenant = tenant
        self.permit_id = permit_id
        self.transport = transport
        #: Signs an ``X-AMW-Intent`` header for each call (the signed intent
        #: pilot, T20). ``None`` sends no header, as every other scenario does.
        self.intent_signer = intent_signer

    def with_permit(self, permit_id: str | None) -> GatewayAgent:
        return GatewayAgent(
            self.configuration,
            self.gateway,
            self.tenant,
            permit_id,
            transport=self.transport,
            intent_signer=self.intent_signer,
        )

    async def submit(
        self,
        identity: OperationIdentity,
        refund: RefundRequest | dict[str, Any],
        *,
        timeout_seconds: float = 5.0,
    ) -> AttemptOutcome:
        arguments = _refund_arguments(refund)
        journal_entry: dict[str, Any] = {
            "tool": GATEWAY_TOOL_ID,
            "arguments": dict(arguments),
            "wallet_id": self.tenant.wallet_id,
            "permit_id": self.permit_id,
            "receipt_id": None,
        }
        self.tenant.call_journal.append(journal_entry)
        invoke = (
            self.gateway.invoke_rest
            if self.transport == "rest"
            else self.gateway.invoke
        )
        extra_headers = (
            {INTENT_HEADER: self.intent_signer(self.permit_id, dict(arguments))}
            if self.intent_signer is not None
            else None
        )
        started = time.perf_counter()
        try:
            async with asyncio.timeout(timeout_seconds):
                outcome = await invoke(
                    self.tenant,
                    permit_id=self.permit_id,
                    identity=identity,
                    arguments=arguments,
                    extra_headers=extra_headers,
                )
        except TimeoutError:
            return AttemptOutcome(
                configuration=self.configuration.value,
                identity=identity.as_dict(),
                status="timeout",
                client_visible_state="no_information",
                http_status=None,
                latency_ms=(time.perf_counter() - started) * 1000,
                reason="client timed out waiting for the gateway response",
            )
        if outcome.receipt:
            journal_entry["receipt_id"] = outcome.receipt.get("receipt_id")
        refund_result: dict[str, Any] | None = None
        if outcome.structured and "refund_id" in outcome.structured:
            refund_result = dict(outcome.structured)
        status = outcome.status
        visible = _gateway_visible_state(outcome)
        if (
            status == "success"
            and refund_result is not None
            and refund_result.get("replayed")
        ):
            visible = "confirmed_replay"
        return AttemptOutcome(
            configuration=self.configuration.value,
            identity=identity.as_dict(),
            status=status,
            client_visible_state=visible,
            http_status=outcome.http_status,
            latency_ms=outcome.latency_ms,
            reason=outcome.reason,
            refund=refund_result,
            receipt=outcome.receipt,
            details=outcome.details,
        )


@dataclass
class Target:
    """Everything a scenario needs to drive one configuration and observe it."""

    configuration: Configuration
    ledger: EffectLedger
    injector: FaultInjector
    downstream: DownstreamApp
    agent: Agent
    gateway: GatewayUnderTest | None = None
    tenant: Tenant | None = None
    permit: dict[str, Any] | None = None
    #: What :func:`configured_target` checked, and found true, before it
    #: yielded this direct target. ``None`` on the gateway configurations,
    #: which are deliberately not fused. ``Scenario.result`` copies it into
    #: the evidence of every direct result as ``target_safety_fuse``.
    safety_fuse: dict[str, Any] | None = None

    @property
    def uses_gateway(self) -> bool:
        return self.gateway is not None

    def require_gateway(self) -> tuple[GatewayUnderTest, Tenant, dict[str, Any]]:
        if self.gateway is None or self.tenant is None or self.permit is None:
            raise RuntimeError(f"{self.configuration.value} has no gateway")
        return self.gateway, self.tenant, self.permit

    def gateway_agent(
        self,
        permit_id: str | None,
        *,
        transport: str = "jsonrpc",
        intent_signer: IntentSigner | None = None,
    ) -> GatewayAgent:
        gateway, tenant, _ = self.require_gateway()
        return GatewayAgent(
            self.configuration,
            gateway,
            tenant,
            permit_id,
            transport=transport,
            intent_signer=intent_signer,
        )


#: Key under which a gateway configuration's ``extra`` carries the read back
#: report. Kept here, not in :mod:`failure_lab.readback`, because that module
#: needs the SDK and a run without ``--readback`` must not.
READBACK_KEY = "readback"


@dataclass
class LabEnvironment:
    """Process-wide handles a run shares across configurations."""

    run_dir: Path
    app: Any
    admin_api_key: str
    downstream_bearer_token: str = field(
        default_factory=lambda: secrets.token_urlsafe(24)
    )
    control_token: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    credits_per_call: str = "5"
    call_timeout_seconds: float = 2.0
    permit_max_credits: str = "1000"
    #: Run the independent read back check (:mod:`failure_lab.readback`)
    #: after every gateway configuration. It never changes a verdict.
    readback: bool = False
    #: The checker's signing key, made on first use and kept for the run so
    #: every configuration's records verify against one published key.
    readback_key: Any = None
    #: Secret values a scenario minted during the run (T20's pilot keys and
    #: intent headers). The runner adds them to the evidence bundle's exact-
    #: value leak scan; they are never written anywhere.
    scenario_secrets: list[str] = field(default_factory=list, repr=False)


@contextlib.asynccontextmanager
async def configured_target(
    env: LabEnvironment,
    configuration: Configuration,
    *,
    ledger_suffix: str = "",
) -> AsyncIterator[Target]:
    """Build the downstream for ``configuration`` and, if needed, the gateway in front of it."""
    from decimal import Decimal

    ledger_name = f"effects-{configuration.value}{ledger_suffix}.db"
    ledger = EffectLedger(env.run_dir / ledger_name)
    injector = FaultInjector()
    service = SimulatedRefundService(
        ledger,
        native_idempotency=configuration.native_idempotency,
        configuration=configuration.value,
    )
    downstream = build_downstream_app(
        service,
        injector,
        bearer_token=env.downstream_bearer_token,
        control_token=env.control_token,
    )
    direct_agent: DirectAgent | None = None
    safety_fuse: dict[str, Any] | None = None
    if not configuration.uses_gateway:
        direct_agent = DirectAgent(configuration, downstream)
        # Checked before the downstream's lifespan starts, so a refusal happens
        # before any scenario can send a request and before any task group can
        # wrap it: the scenario report then names UnsafeTargetError instead of
        # an anonymous ExceptionGroup. It surfaces as a harness error for this
        # configuration (see Scenario.run), never as a measurement.
        try:
            wraps_built_service = downstream.service is service
            if not wraps_built_service:
                raise UnsafeTargetError(
                    f"{configuration.value}: the downstream does not wrap the "
                    "simulated refund service this target built; refusing to "
                    "drive a direct configuration against it"
                )
            routes_only_to_own_app = direct_agent.routes_only_to(downstream)
            if not routes_only_to_own_app:
                raise UnsafeTargetError(
                    f"{configuration.value}: the direct agent's requests do not "
                    "end in this target's own in-process downstream app; "
                    "refusing before any request is sent"
                )
        except BaseException:
            await direct_agent.aclose()
            raise
        # Built from the same two results the checks above acted on, so the
        # record cannot say a check passed that did not run.
        safety_fuse = {
            "enforced_by": "failure_lab.configurations.configured_target",
            "checked": (
                "before the downstream started, so before this configuration "
                "could send any request"
            ),
            "downstream_wraps_the_simulated_service_this_target_built": (
                wraps_built_service
            ),
            "agent_requests_end_only_in_this_targets_in_process_app": (
                routes_only_to_own_app
            ),
            "on_refusal": (
                "UnsafeTargetError before any request, recorded as this "
                "configuration's ERROR result, never as a measurement"
            ),
        }
    if direct_agent is not None:
        # The agent now exists before the lifespan, so its client is closed
        # even if the lifespan itself fails to start.
        try:
            async with downstream.lifespan():
                yield Target(
                    configuration=configuration,
                    ledger=ledger,
                    injector=injector,
                    downstream=downstream,
                    agent=direct_agent,
                    safety_fuse=safety_fuse,
                )
        finally:
            await direct_agent.aclose()
        return
    async with downstream.lifespan():
        async with GatewayUnderTest(
            downstream=downstream,
            app=env.app,
            admin_api_key=env.admin_api_key,
            credits_per_call=Decimal(env.credits_per_call),
            call_timeout_seconds=env.call_timeout_seconds,
        ) as gateway:
            tenant = await gateway.provision(label=configuration.value)
            permit = await gateway.issue_permit(
                tenant, max_credits=Decimal(env.permit_max_credits)
            )
            yield Target(
                configuration=configuration,
                ledger=ledger,
                injector=injector,
                downstream=downstream,
                agent=GatewayAgent(configuration, gateway, tenant, permit["permit_id"]),
                gateway=gateway,
                tenant=tenant,
                permit=permit,
            )


__all__ = [
    "ALL_CONFIGURATIONS",
    "Agent",
    "AttemptOutcome",
    "CONFIGURATION_LABELS",
    "Configuration",
    "DirectAgent",
    "GATEWAY_CONFIGURATIONS",
    "GatewayAgent",
    "LabEnvironment",
    "MANDATORY_CONFIGURATIONS",
    "Target",
    "UnsafeTargetError",
    "configured_target",
]
