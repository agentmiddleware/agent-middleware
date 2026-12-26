"""Optional Langfuse tracing for governed invokes.

One Langfuse trace per governed invoke, emitted from the adapter seam
(``app.trust.adapters.McpGovernedAdapter.invoke``) where every invoke
outcome is known: the receipted successes and failures that return, and
the typed governance exceptions that raise carrying their receipt.

Each trace describes an attempt. Replays can share the original
receipt without running the tool again. The adapter takes the tool
name and IDs from the receipt. Without a receipt it emits a generic
name, timing and outcome without identifiers from the request.
Idempotency keys and their digests, API keys, and request/response
bodies are excluded from traces.

Cross-reference: the trace metadata carries the receipt id on every
path that knows it, so a receipt can be located from its trace and a
trace can be found by searching Langfuse for the receipt id. The
adapter opens an :func:`invoke_trace_scope` around the pipeline call,
which mints the trace id up front and publishes it through a context
variable (:func:`current_invoke_trace_id`) for any in-process consumer.
Storing the id on the receipt row itself (the reverse link) is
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
and every failure is swallowed at warning level: an unconfigured,
unreachable, slow, or erroring Langfuse must leave governed invokes
behaving exactly as they do without it. At app shutdown,
:func:`shutdown` drains in-flight emits (bounded) and closes the
client.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

import httpx

logger = logging.getLogger(__name__)

_TIMEOUT_SECONDS = 2.0
_CLOSE_TIMEOUT_SECONDS = 1.0
_MAX_RESPONSE_BYTES = 16 * 1024
# Only fixed warning categories are used here. Never key this by caller
# data, credentials, URLs, tool names or exception text.
_last_warning: dict[str, float] = {}


def _should_warn(category: str) -> bool:
    now = time.monotonic()
    last = _last_warning.get(category)
    if last is not None and now - last < 60:
        return False
    _last_warning[category] = now
    return True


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
# Set for the duration of shutdown() so a late emit cannot stash a
# fresh shared client that shutdown would never close.
_shutting_down: bool = False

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
    The id is generated before the invoke runs, rather than inside the
    background emit, so records the invoke produces can be linked to
    it in-process while it runs. Never raises: a tracing failure must
    not reach the invoke, so a scope that cannot be established
    degrades to ``None``.
    """
    trace_id: str | None = None
    try:
        if load_config() is not None:
            # Use the OTLP form so the receipt's reverse link is identical
            # to the trace id Langfuse indexes.
            trace_id = uuid.uuid4().hex
    except (asyncio.CancelledError, Exception):
        if _should_warn("scope"):
            logger.warning(
                "langfuse trace scope setup failed; invoke will proceed untraced"
            )
    # A disabled nested invoke must hide its parent's ID until it exits.
    token = _current_invoke_trace_id.set(trace_id)
    try:
        yield trace_id
    finally:
        _current_invoke_trace_id.reset(token)


@dataclass(frozen=True)
class InstanceIdentity:
    """The emitting process's instance identity, carried in trace metadata.

    Resolved once per process by :func:`gateway_instance_identity` and
    emitted on the root span's trace metadata so dataset mining (rule
    E1) can attest which deployment and process emitted a trace.
    ``deployment_id`` is the externally checkable component (Railway's
    deployment history lists deployment ids); ``instance_id`` groups
    traces by process; ``instance_source`` labels how the identity was
    obtained so a local or configured emitter can never present as a
    platform one. Every component is self-reported by the emitting
    process: this is attestation against accidental foreign emitters
    (a local run sharing the Langfuse project), not authentication of
    origin. ``replica_id`` is resolved when the platform provides one
    so replicas of one deployment remain distinguishable to in-process
    consumers; it is not emitted as trace metadata.
    """

    instance_id: str
    deployment_id: str | None
    instance_source: str
    replica_id: str | None = None


_instance_identity: InstanceIdentity | None = None
_instance_identity_resolved: bool = False


def _resolve_instance_identity(env: Mapping[str, str]) -> InstanceIdentity:
    """Resolve the instance identity from an environment mapping.

    Platform first: a Railway deployment id anchors the identity to a
    deployment that mining can check against Railway's deployment
    history. A configured ``AMW_INSTANCE_ID`` is the fallback for a
    host with no platform identity and is labeled ``configured`` so it
    can never present as a platform identity. Anything else is a local
    run, labeled ``local``. Blank or whitespace values count as absent.
    """
    deployment_id = (env.get("RAILWAY_DEPLOYMENT_ID") or "").strip() or None
    replica_id = (env.get("RAILWAY_REPLICA_ID") or "").strip() or None
    configured_id = (env.get("AMW_INSTANCE_ID") or "").strip() or None
    if deployment_id is not None:
        return InstanceIdentity(
            instance_id=uuid.uuid4().hex,
            deployment_id=deployment_id,
            instance_source="railway",
            replica_id=replica_id,
        )
    if configured_id is not None:
        return InstanceIdentity(
            instance_id=configured_id,
            deployment_id=None,
            instance_source="configured",
            replica_id=replica_id,
        )
    return InstanceIdentity(
        instance_id=uuid.uuid4().hex,
        deployment_id=None,
        instance_source="local",
        replica_id=replica_id,
    )


def gateway_instance_identity() -> InstanceIdentity | None:
    """Return this process's instance identity, resolved once and cached.

    Resolution happens here, never on the invoke path, and never
    raises: a failure degrades to ``None``, which callers treat as
    "emit no identity fields", exactly as an unconfigured Langfuse
    emits no trace at all.
    """
    global _instance_identity, _instance_identity_resolved
    if not _instance_identity_resolved:
        try:
            _instance_identity = _resolve_instance_identity(os.environ)
        except Exception:
            _instance_identity = None
        _instance_identity_resolved = True
    return _instance_identity


@dataclass(frozen=True)
class LangfuseConfig:
    """Langfuse OTEL endpoint and credentials, from the environment."""

    public_key: str = field(repr=False)
    secret_key: str = field(repr=False)
    host: str

    @property
    def traces_url(self) -> str:
        # Langfuse Cloud is v4-only: the legacy /api/public/ingestion
        # endpoint was removed 2026-11-16 (HTTP 410). Traces go to the
        # OpenTelemetry endpoint as OTLP/HTTP JSON instead.
        return f"{self.host.rstrip('/')}/api/public/otel/v1/traces"


# Hosts reachable only from this machine, where an http Langfuse
# endpoint sends nothing over a network: local development only.
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def _host_is_allowed(host: str) -> bool:
    """Whether traces (and the secret) may be sent to ``host``.

    The emit client authenticates with the Langfuse secret as HTTP
    Basic auth, so a remote plaintext http endpoint would expose the
    secret and the trace metadata in cleartext. https is required for
    any real host; http is accepted only for loopback hosts, where the
    traffic never leaves the machine (a local development Langfuse).
    """
    if any(c.isspace() or c in "\\?#" for c in host):
        return False
    try:
        parsed = urlparse(host)
        if parsed.hostname is None or parsed.username is not None or parsed.port == 0:
            return False
    except ValueError:
        # Malformed IPv6 literals and invalid ports are configuration errors.
        return False
    if parsed.scheme == "https":
        return True
    return parsed.scheme == "http" and parsed.hostname in _LOOPBACK_HOSTS


def load_config(env: Mapping[str, str] | None = None) -> LangfuseConfig | None:
    """Return the Langfuse config, or None when tracing is not configured.

    All three variables must be set and non-blank; a partial configuration
    disables tracing rather than guessing a host or sending to a default.
    The host must also pass :func:`_host_is_allowed`: a remote plaintext
    http host disables tracing (loudly) instead of putting the secret on
    the wire in cleartext.

    When ``env`` is omitted, values come from the process environment
    first, then from Gateway :class:`~app.core.config.Settings` (which
    loads ``.env``). An explicit ``env`` mapping is used alone so tests
    stay isolated from ambient settings.
    """
    if env is not None:
        public_key = (env.get("LANGFUSE_PUBLIC_KEY") or "").strip()
        secret_key = (env.get("LANGFUSE_SECRET_KEY") or "").strip()
        host = (env.get("LANGFUSE_HOST") or "").strip()
    else:
        from app.core.config import get_settings

        settings = get_settings()
        public_key = (
            os.environ.get("LANGFUSE_PUBLIC_KEY", "").strip()
            or settings.LANGFUSE_PUBLIC_KEY.get_secret_value().strip()
        )
        secret_key = (
            os.environ.get("LANGFUSE_SECRET_KEY", "").strip()
            or settings.LANGFUSE_SECRET_KEY.get_secret_value().strip()
        )
        host = (
            os.environ.get("LANGFUSE_HOST", "").strip()
            or settings.LANGFUSE_HOST.strip()
        )
    if not (public_key and secret_key and host):
        return None
    if not _host_is_allowed(host):
        if _should_warn("host"):
            logger.warning(
                "LANGFUSE_HOST rejected: use HTTPS without credentials, query or "
                "fragment; plaintext http is allowed only for loopback"
            )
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
    started_at: datetime,
    ended_at: datetime,
    error_type: str | None = None,
    identity: InstanceIdentity | None = None,
) -> dict[str, Any]:
    """Build the OTLP payload for one governed invoke: trace + one span.

    The root span carries the trace (named for the tool), and the child
    span covers the invocation, including a denial or replay that
    never dispatches. Only these fields are sent: no arguments, no
    response payloads, idempotency keys or key digests.
    """
    metadata: dict[str, Any] = {
        "outcome": outcome,
        "latency_ms": latency_ms,
    }
    if permit_id is not None:
        metadata["permit_id"] = permit_id
    if receipt_id is not None:
        metadata["receipt_id"] = receipt_id
    if error_type is not None:
        metadata["error_type"] = error_type
    if identity is not None:
        metadata["instance_id"] = identity.instance_id
        if identity.deployment_id is not None:
            metadata["deployment_id"] = identity.deployment_id
        metadata["instance_source"] = identity.instance_source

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
        "name": "governed_invoke",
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


def _build_emit_client(
    config: LangfuseConfig,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> httpx.AsyncClient:
    """Build an emit client that never honors ambient proxy env vars.

    Disable environment proxies so the Langfuse credentials go only
    to the configured endpoint, including when testing on loopback.
    """
    kwargs: dict[str, Any] = {
        "timeout": _TIMEOUT_SECONDS,
        "auth": (config.public_key, config.secret_key),
        "trust_env": False,
    }
    if transport is not None:
        kwargs["transport"] = transport
    return httpx.AsyncClient(**kwargs)


def _get_client(config: LangfuseConfig) -> httpx.AsyncClient:
    """Return the shared emit client, building it on first use.

    Mirrors ``app.core.product_analytics._get_client``: one
    lifecycle-managed client for the process instead of a fresh TLS
    context and connection pool per trace. The client is rebuilt when
    the config changes (the credentials are baked into it) or after
    :func:`shutdown` closed it; a replaced client is abandoned
    unclosed, as in product_analytics: config changes are boot-time
    events in practice, and the old pool idles out.

    Queued exports may still create the first client during the drain.
    Shutdown captures and closes it once the queue has drained.
    """
    global _client, _client_config
    if _client is None or _client.is_closed or _client_config != config:
        if _shutting_down and asyncio.current_task() not in _pending_tasks:
            raise RuntimeError("langfuse client unavailable during shutdown")
        _client = _build_emit_client(config)
        _client_config = config
    return _client


async def _post_trace(
    client: httpx.AsyncClient, url: str, payload: dict[str, Any]
) -> None:
    """Read only a bounded OTLP acknowledgement within the emit deadline."""
    headers = {"x-langfuse-ingestion-version": "4", "Accept-Encoding": "identity"}
    body = bytearray()
    async with client.stream("POST", url, json=payload, headers=headers) as response:
        response.raise_for_status()
        # Apply the byte limit before any decompression or JSON parsing.
        encoding = response.headers.get("content-encoding", "").strip().lower()
        if encoding not in ("", "identity"):
            raise ValueError("Unexpected collector response encoding")
        async for chunk in response.aiter_bytes():
            if len(body) + len(chunk) > _MAX_RESPONSE_BYTES:
                raise ValueError("Collector response too large")
            body.extend(chunk)
    if body:
        # An OTLP 200 can still reject spans. Never log provider messages
        # or retry an entire partially accepted batch.
        result = await asyncio.to_thread(json.loads, body)
        partial = result.get("partialSuccess") or {}
        rejected = int(partial.get("rejectedSpans", 0))
        if rejected > 0 and _should_warn("partial"):
            logger.warning("langfuse rejected %d span(s)", rejected)


async def emit_invoke_trace(
    config: LangfuseConfig,
    *,
    tool_name: str,
    permit_id: str | None,
    receipt_id: str | None,
    outcome: str,
    latency_ms: int,
    started_at: datetime,
    ended_at: datetime,
    error_type: str | None = None,
    trace_id: str | None = None,
    identity: InstanceIdentity | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> None:
    """POST one invoke trace to Langfuse. Never raises.

    Any failure (payload construction, connection, timeout, HTTP
    error) is logged at warning and swallowed: the governed invoke
    that produced this trace has already completed on its own terms.
    ``trace_id`` is the id minted by the caller's invoke scope; when
    omitted, a fresh id is generated for this emit only.

    The whole emission (payload build plus POST) runs under a total
    deadline of ``_TIMEOUT_SECONDS``: the httpx timeout alone caps each
    network operation separately, so a slow-drip response could
    otherwise hold an emit task open far longer. When no transport is
    injected (the production path), the POST goes through the shared
    client from :func:`_get_client`; an injected transport keeps a
    per-call client so tests stay isolated.
    """
    try:
        async with asyncio.timeout(_TIMEOUT_SECONDS):
            # Payload construction can be CPU-bound. Run it off the event
            # loop so asyncio.timeout can cancel the wait when a slow
            # build exceeds the total emission deadline; a synchronous
            # build on the loop would finish before the deadline fires.
            payload = await asyncio.to_thread(
                build_invoke_payload,
                trace_id=trace_id or uuid.uuid4().hex,
                tool_name=tool_name,
                permit_id=permit_id,
                receipt_id=receipt_id,
                outcome=outcome,
                latency_ms=latency_ms,
                started_at=started_at,
                ended_at=ended_at,
                error_type=error_type,
                identity=identity,
            )
            if transport is not None:
                async with _build_emit_client(config, transport=transport) as client:
                    await _post_trace(client, config.traces_url, payload)
            else:
                await _post_trace(_get_client(config), config.traces_url, payload)
    except Exception as exc:
        if _should_warn("emit"):
            status = (
                exc.response.status_code
                if isinstance(exc, httpx.HTTPStatusError)
                else None
            )
            logger.warning(
                "langfuse trace emit failed (%s, status=%s)", type(exc).__name__, status
            )


def schedule_invoke_trace(
    *,
    tool_name: str,
    permit_id: str | None,
    receipt_id: str | None,
    outcome: str,
    latency_ms: int,
    started_at: datetime,
    ended_at: datetime,
    error_type: str | None = None,
    trace_id: str | None = None,
    identity: InstanceIdentity | None = None,
) -> None:
    """Schedule a background emit for one governed invoke. Never raises.

    A no-op when Langfuse is unconfigured or no event loop is running, so
    callers on the invoke path can call this unconditionally. ``trace_id``
    carries the invoke scope's id through to the emit so the trace lands
    under the same id the scope published in context.
    """
    if _shutting_down:
        return
    try:
        config = load_config()
        if config is None:
            return
        if len(_pending_tasks) >= _MAX_PENDING_TRACES:
            # Saturation drops the trace, loudly: queueing it would pile
            # up tasks behind a slow or down Langfuse, and blocking here
            # would break the non-blocking contract outright.
            if _should_warn("capacity"):
                logger.warning(
                    "langfuse trace dropped: %d emits in flight", len(_pending_tasks)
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
                started_at=started_at,
                ended_at=ended_at,
                error_type=error_type,
                trace_id=trace_id,
                identity=identity,
            )
        )
    except Exception:
        if _should_warn("schedule"):
            logger.warning("langfuse trace scheduling failed")
        return
    _pending_tasks.add(task)
    task.add_done_callback(_pending_tasks.discard)


async def drain_pending() -> None:
    """Await in-flight emits (tests and graceful shutdown)."""
    if _pending_tasks:
        await asyncio.gather(*list(_pending_tasks), return_exceptions=True)


async def _wait_for_pending(timeout: float) -> bool:
    """Wait up to ``timeout`` for in-flight emits; True if all finished.

    Built on :func:`asyncio.wait`, which returns when its timeout
    expires whether or not the tasks it watched have finished;
    unlike ``wait_for`` around a gather, it never waits for a
    cancellation to complete, so a task that suppresses its
    cancellation cannot hold the waiter hostage.
    """
    if not _pending_tasks:
        return True
    _, pending = await asyncio.wait(set(_pending_tasks), timeout=timeout)
    return not pending


async def _close_client(client: httpx.AsyncClient) -> None:
    try:
        await client.aclose()
    except Exception as exc:
        logger.warning("langfuse shared client close failed (%s)", type(exc).__name__)


async def shutdown() -> None:
    """Drain in-flight emits and close the shared client (app shutdown).

    Wired into the app lifespan next to ``product_analytics.shutdown()``.
    Every stage carries a hard bound that holds even against a task
    that suppresses its cancellation, and even when shutdown's own
    caller is being cancelled: the drain waits one emit deadline plus
    a second (via :func:`_wait_for_pending`, which never waits out a
    cancellation), emits still pending are cancelled and given one
    second to settle before being abandoned with the process, and the
    client close runs under its own one-second deadline. A tracing
    failure never reaches app teardown; a cancellation of the caller,
    however, is re-raised once teardown has proceeded: swallowing it
    would corrupt the caller's own cancellation accounting.

    Pending emits are drained (or cancelled) before the shared client
    is cleared, so an export that has not yet called :func:`_get_client`
    still uses the client shutdown will close rather than stashing a
    replacement that would leak.
    """
    global _client, _client_config, _shutting_down
    _shutting_down = True
    caller_cancelled = False
    try:
        try:
            drained = await _wait_for_pending(_TIMEOUT_SECONDS + 1)
        except asyncio.CancelledError:
            caller_cancelled = True
            drained = not _pending_tasks
        except Exception as exc:
            logger.warning("langfuse trace drain failed (%s)", type(exc).__name__)
            drained = not _pending_tasks
        if not drained:
            logger.warning(
                "langfuse trace drain exceeded its shutdown bound; abandoning "
                "%d in-flight emit(s)",
                len(_pending_tasks),
            )
            for task in list(_pending_tasks):
                task.cancel()
            try:
                # A bounded settle, not a wait: tasks that suppress their
                # cancellation are abandoned when this expires.
                await _wait_for_pending(1.0)
            except asyncio.CancelledError:
                caller_cancelled = True
            except Exception as exc:
                logger.warning(
                    "langfuse trace cancellation failed (%s)", type(exc).__name__
                )
        # Clear only after the drain: a pending emit that has not yet
        # reached _get_client must still see the shared client, and must
        # not create a replacement that this shutdown would never close.
        client, _client = _client, None
        _client_config = None
        if client is not None and not client.is_closed:
            # A close that suppresses cancellation must not block shutdown.
            close_task = asyncio.create_task(_close_client(client))
            try:
                _, pending = await asyncio.wait(
                    {close_task}, timeout=_CLOSE_TIMEOUT_SECONDS
                )
                if pending:
                    logger.warning(
                        "langfuse shared client close exceeded its shutdown bound"
                    )
            except asyncio.CancelledError:
                caller_cancelled = True
            finally:
                if not close_task.done():
                    close_task.cancel()
    finally:
        _shutting_down = False
    if caller_cancelled:
        raise asyncio.CancelledError


__all__ = [
    "InstanceIdentity",
    "LangfuseConfig",
    "build_invoke_payload",
    "current_invoke_trace_id",
    "drain_pending",
    "emit_invoke_trace",
    "gateway_instance_identity",
    "invoke_trace_scope",
    "load_config",
    "schedule_invoke_trace",
    "shutdown",
]
