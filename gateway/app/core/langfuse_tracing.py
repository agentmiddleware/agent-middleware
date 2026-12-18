"""Optional Langfuse tracing for governed invokes.

One Langfuse trace per governed invoke, emitted from the adapter seam
(``app.trust.adapters.McpGovernedAdapter.invoke``) where every invoke
outcome is known: the receipted successes and failures that return, and
the typed governance exceptions that raise carrying their receipt.

The trace is deliberately thin. It names the tool by the name it was
invoked under (the registry public ID for upstream tools), and carries
only linkage and outcome metadata: permit id, receipt id, outcome,
latency, and a SHA-256 hash of the idempotency key. The raw idempotency
key, API keys, and request/response bodies never leave the gateway.

Cross-reference: the trace metadata carries the receipt id on every
path that knows it, so a receipt can be located from its trace and a
trace can be found by searching Langfuse for the receipt id. The
adapter opens an :func:`invoke_trace_scope` around the pipeline call,
which mints the trace id up front and publishes it through a context
variable (:func:`current_invoke_trace_id`) for any in-process consumer.
Storing the id on the receipt row itself — the reverse link — is
deliberately not part of this port: the gateway receipts table has no
such column, and adding one is a schema migration that must land on
its own. Until then the trace id is available in-process at receipt
time through the context variable, and the trace remains discoverable
from the receipt id it carries.

Hard contract: FAIL-OPEN and NON-BLOCKING. Tracing is enabled only when
``LANGFUSE_PUBLIC_KEY``, ``LANGFUSE_SECRET_KEY`` and ``LANGFUSE_HOST``
are all set. Emission runs in a background task under a short total
deadline over a shared, lifecycle-managed HTTP client, in-flight emits
are capped so a down Langfuse drops traces instead of piling up tasks,
and every failure is swallowed at warning level — an unconfigured,
unreachable, slow, or erroring Langfuse must leave governed invokes
behaving exactly as they do without it. At app shutdown,
:func:`shutdown` drains in-flight emits (bounded) and closes the
client.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import httpx

logger = logging.getLogger(__name__)

_TIMEOUT_SECONDS = 2.0

# In-flight emits are capped; beyond this, new traces are dropped so a
# slow or down Langfuse can never pile up unbounded tasks (the same
# bound app.core.product_analytics puts on its pending sends).
_MAX_PENDING_TRACES = 256

# Background emit tasks are held here so the event loop cannot garbage
# collect them mid-flight; each task removes itself when it finishes.
_pending_tasks: set[asyncio.Task[None]] = set()

# Shared emit client, built lazily by _get_client and closed by
# shutdown(). Rebuilding an AsyncClient per trace rebuilds its TLS
# context and connection pool every time; the client is keyed to the
# config it was built for because the credentials are baked into it.
_client: httpx.AsyncClient | None = None
_client_config: LangfuseConfig | None = None

# Trace id of the governed invoke currently running in this context, set
# by invoke_trace_scope at the adapter seam. In-process consumers (for
# example a future receipt-storage link) read it to associate records
# they persist for this invoke with its trace. A context variable (not
# a plain global) keeps concurrent invokes on separate tasks from
# seeing each other's ids.
_current_invoke_trace_id: ContextVar[str | None] = ContextVar(
    "langfuse_invoke_trace_id", default=None
)


def current_invoke_trace_id() -> str | None:
    """Return the trace id of the invoke running in this context, if any."""
    return _current_invoke_trace_id.get()


@contextmanager
def invoke_trace_scope() -> Iterator[str | None]:
    """Mint the trace id for one governed invoke and publish it in context.

    Yields the trace id when tracing is configured, ``None`` otherwise.
    The id is generated before the invoke runs — rather than inside the
    background emit — so records the invoke produces can be linked to
    it in-process while it runs. Never raises: a tracing failure must
    not reach the invoke, so a scope that cannot be established
    degrades to ``None``.
    """
    trace_id: str | None = None
    token = None
    try:
        if load_config() is not None:
            # Use the OTLP form so the receipt's reverse link is identical
            # to the trace id Langfuse indexes.
            trace_id = uuid.uuid4().hex
            token = _current_invoke_trace_id.set(trace_id)
    except Exception:  # noqa: BLE001 -- tracing boundary: establishing the trace scope is best-effort; the governed invoke must proceed untraced rather than fail
        logger.warning(
            "langfuse trace scope setup failed; invoke will proceed untraced",
            exc_info=True,
        )
        trace_id = None
        token = None
    try:
        yield trace_id
    finally:
        if token is not None:
            _current_invoke_trace_id.reset(token)


@dataclass(frozen=True)
class LangfuseConfig:
    """Langfuse OTEL endpoint and credentials, from the environment."""

    public_key: str
    secret_key: str
    host: str

    @property
    def traces_url(self) -> str:
        # Langfuse Cloud is v4-only: the legacy /api/public/ingestion
        # endpoint was removed 2026-11-16 (HTTP 410). Traces go to the
        # OpenTelemetry endpoint as OTLP/HTTP JSON instead.
        return f"{self.host.rstrip('/')}/api/public/otel/v1/traces"


def load_config(env: Mapping[str, str] | None = None) -> LangfuseConfig | None:
    """Return the Langfuse config, or None when tracing is not configured.

    All three variables must be set and non-blank; a partial configuration
    disables tracing rather than guessing a host or sending to a default.
    """
    source: Mapping[str, str] = os.environ if env is None else env
    public_key = (source.get("LANGFUSE_PUBLIC_KEY") or "").strip()
    secret_key = (source.get("LANGFUSE_SECRET_KEY") or "").strip()
    host = (source.get("LANGFUSE_HOST") or "").strip()
    if not (public_key and secret_key and host):
        return None
    return LangfuseConfig(public_key=public_key, secret_key=secret_key, host=host)


_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _unix_nano(value: datetime) -> str:
    delta = value.astimezone(timezone.utc) - _EPOCH
    return str(
        (delta.days * 86400 + delta.seconds) * 1_000_000_000 + delta.microseconds * 1000
    )


def _attribute(key: str, value: str) -> dict[str, Any]:
    return {"key": key, "value": {"stringValue": value}}


def build_invoke_payload(
    *,
    trace_id: str,
    tool_name: str,
    permit_id: str | None,
    receipt_id: str | None,
    outcome: str,
    latency_ms: int,
    idempotency_key: str | None,
    started_at: datetime,
    ended_at: datetime,
    error_type: str | None = None,
) -> dict[str, Any]:
    """Build the OTLP payload for one governed invoke: trace + one span.

    The root span carries the trace (named for the tool), and the child
    span covers the governed dispatch itself (permit check through
    receipt). Only the fields named here are sent — no arguments, no
    response payloads, no raw idempotency key.
    """
    metadata: dict[str, Any] = {
        "outcome": outcome,
        "latency_ms": latency_ms,
    }
    if permit_id is not None:
        metadata["permit_id"] = permit_id
    if receipt_id is not None:
        metadata["receipt_id"] = receipt_id
    if idempotency_key is not None:
        metadata["idempotency_key_hash"] = hashlib.sha256(
            idempotency_key.encode("utf-8")
        ).hexdigest()
    if error_type is not None:
        metadata["error_type"] = error_type

    otlp_trace_id = trace_id
    root_span_id = uuid.uuid4().hex[:16]
    start_nano = _unix_nano(started_at)
    end_nano = _unix_nano(ended_at)

    root_span = {
        "traceId": otlp_trace_id,
        "spanId": root_span_id,
        "name": tool_name,
        "kind": 1,
        "startTimeUnixNano": start_nano,
        "endTimeUnixNano": end_nano,
        "attributes": [
            _attribute("langfuse.trace.name", tool_name),
            _attribute("langfuse.observation.type", "SPAN"),
            *(
                _attribute(f"langfuse.trace.metadata.{key}", str(value))
                for key, value in metadata.items()
            ),
            _attribute("langfuse.trace.public", "false"),
        ],
    }
    child_span = {
        "traceId": otlp_trace_id,
        "spanId": uuid.uuid4().hex[:16],
        "parentSpanId": root_span_id,
        "name": "governed_dispatch",
        "kind": 1,
        "startTimeUnixNano": start_nano,
        "endTimeUnixNano": end_nano,
        "attributes": [
            _attribute("langfuse.observation.type", "SPAN"),
            _attribute("langfuse.observation.metadata.outcome", outcome),
        ],
    }
    return {
        "resourceSpans": [
            {
                "resource": {"attributes": [_attribute("service.name", "amw-gateway")]},
                "scopeSpans": [
                    {
                        "scope": {"name": "amw.langfuse_tracing"},
                        "spans": [root_span, child_span],
                    }
                ],
            }
        ]
    }


def _get_client(config: LangfuseConfig) -> httpx.AsyncClient:
    """Return the shared emit client, building it on first use.

    Mirrors ``app.core.product_analytics._get_client``: one
    lifecycle-managed client for the process instead of a fresh TLS
    context and connection pool per trace. The client is rebuilt when
    the config changes (the credentials are baked into it) or after
    :func:`shutdown` closed it; a replaced client is abandoned
    unclosed, as in product_analytics — config changes are boot-time
    events in practice, and the old pool idles out.
    """
    global _client, _client_config
    if _client is None or _client.is_closed or _client_config != config:
        _client = httpx.AsyncClient(
            timeout=_TIMEOUT_SECONDS,
            auth=(config.public_key, config.secret_key),
        )
        _client_config = config
    return _client


async def emit_invoke_trace(
    config: LangfuseConfig,
    *,
    tool_name: str,
    permit_id: str | None,
    receipt_id: str | None,
    outcome: str,
    latency_ms: int,
    idempotency_key: str | None,
    started_at: datetime,
    ended_at: datetime,
    error_type: str | None = None,
    trace_id: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> None:
    """POST one invoke trace to Langfuse. Never raises.

    Any failure — payload construction, connection, timeout, HTTP
    error — is logged at warning and swallowed: the governed invoke
    that produced this trace has already completed on its own terms.
    ``trace_id`` is the id minted by the caller's invoke scope; when
    omitted, a fresh id is generated for this emit only.

    The whole emission — payload build plus POST — runs under a total
    deadline of ``_TIMEOUT_SECONDS``: the httpx timeout alone caps each
    network operation separately, so a slow-drip response could
    otherwise hold an emit task open far longer. When no transport is
    injected (the production path), the POST goes through the shared
    client from :func:`_get_client`; an injected transport keeps a
    per-call client so tests stay isolated.
    """
    try:
        payload = build_invoke_payload(
            trace_id=trace_id or uuid.uuid4().hex,
            tool_name=tool_name,
            permit_id=permit_id,
            receipt_id=receipt_id,
            outcome=outcome,
            latency_ms=latency_ms,
            idempotency_key=idempotency_key,
            started_at=started_at,
            ended_at=ended_at,
            error_type=error_type,
        )
        async with asyncio.timeout(_TIMEOUT_SECONDS):
            if transport is not None:
                async with httpx.AsyncClient(
                    timeout=_TIMEOUT_SECONDS,
                    transport=transport,
                    auth=(config.public_key, config.secret_key),
                ) as client:
                    response = await client.post(
                        config.traces_url,
                        json=payload,
                        headers={"x-langfuse-ingestion-version": "4"},
                    )
            else:
                response = await _get_client(config).post(
                    config.traces_url,
                    json=payload,
                    headers={"x-langfuse-ingestion-version": "4"},
                )
            response.raise_for_status()
    except Exception:  # noqa: BLE001 -- tracing boundary: a Langfuse failure must never reach the governed invoke path; the trace is best-effort and the invoke outcome is already final
        logger.warning(
            "langfuse trace emit failed for tool %s (outcome %s)",
            tool_name,
            outcome,
            exc_info=True,
        )


def schedule_invoke_trace(
    *,
    tool_name: str,
    permit_id: str | None,
    receipt_id: str | None,
    outcome: str,
    latency_ms: int,
    idempotency_key: str | None,
    started_at: datetime,
    ended_at: datetime,
    error_type: str | None = None,
    trace_id: str | None = None,
) -> None:
    """Schedule a background emit for one governed invoke. Never raises.

    A no-op when Langfuse is unconfigured or no event loop is running, so
    callers on the invoke path can call this unconditionally. ``trace_id``
    carries the invoke scope's id through to the emit so the trace lands
    under the same id the scope published in context.
    """
    try:
        config = load_config()
        if config is None:
            return
        if len(_pending_tasks) >= _MAX_PENDING_TRACES:
            # Saturation drops the trace, loudly: queueing it would pile
            # up tasks behind a slow or down Langfuse, and blocking here
            # would break the non-blocking contract outright.
            logger.warning(
                "langfuse trace dropped for tool %s (outcome %s): "
                "%d emits already in flight",
                tool_name,
                outcome,
                len(_pending_tasks),
            )
            return
        task = asyncio.get_running_loop().create_task(
            emit_invoke_trace(
                config,
                tool_name=tool_name,
                permit_id=permit_id,
                receipt_id=receipt_id,
                outcome=outcome,
                latency_ms=latency_ms,
                idempotency_key=idempotency_key,
                started_at=started_at,
                ended_at=ended_at,
                error_type=error_type,
                trace_id=trace_id,
            )
        )
    except Exception:  # noqa: BLE001 -- tracing boundary: scheduling a best-effort trace must never fail the governed invoke it observes
        logger.warning(
            "langfuse trace scheduling failed for tool %s (outcome %s)",
            tool_name,
            outcome,
            exc_info=True,
        )
        return
    _pending_tasks.add(task)
    task.add_done_callback(_pending_tasks.discard)


async def drain_pending() -> None:
    """Await in-flight emits (tests and graceful shutdown)."""
    if _pending_tasks:
        await asyncio.gather(*list(_pending_tasks), return_exceptions=True)


async def shutdown() -> None:
    """Drain in-flight emits and close the shared client (app shutdown).

    Wired into the app lifespan next to ``product_analytics.shutdown()``.
    The drain is bounded — one emit deadline plus a second — so a hung
    Langfuse cannot hold shutdown hostage: emits still pending after the
    bound are cancelled, and the shared client is closed either way,
    after the drain settles so closing never yanks a connection from an
    emit still inside its deadline. The bounds cohere: the pending cap
    limits how many tasks this can ever wait on, and the per-emit total
    deadline (shorter than the drain bound) means in-flight emits
    normally finish inside the window rather than being cancelled.
    Never raises — a tracing failure must not reach app teardown.
    """
    global _client, _client_config
    try:
        await asyncio.wait_for(drain_pending(), timeout=_TIMEOUT_SECONDS + 1)
    except Exception:  # noqa: BLE001 -- tracing boundary: shutdown must proceed even if the drain times out or errors
        logger.warning(
            "langfuse trace drain did not complete at shutdown", exc_info=True
        )
        for task in list(_pending_tasks):
            task.cancel()
        if _pending_tasks:
            try:
                await asyncio.wait_for(
                    asyncio.gather(*list(_pending_tasks), return_exceptions=True),
                    timeout=1.0,
                )
            except Exception:  # noqa: BLE001 -- tracing boundary: stragglers are abandoned with the process
                pass
    client, _client = _client, None
    _client_config = None
    if client is not None and not client.is_closed:
        try:
            await client.aclose()
        except Exception:  # noqa: BLE001 -- tracing boundary: a failed close must not fail shutdown
            logger.warning(
                "langfuse shared client close failed at shutdown", exc_info=True
            )


__all__ = [
    "LangfuseConfig",
    "build_invoke_payload",
    "current_invoke_trace_id",
    "drain_pending",
    "emit_invoke_trace",
    "invoke_trace_scope",
    "load_config",
    "schedule_invoke_trace",
    "shutdown",
]
