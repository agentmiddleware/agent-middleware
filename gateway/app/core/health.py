"""
Dependency health probes for /health/dependencies.

Each check returns a structured result so operators can tell at a glance
whether a specific external dependency is reachable. Runs in parallel
with a short per-check timeout — health endpoints must not hang on a
slow dependency.

Checks that are gated on simulation_mode return ``status="not_used"`` to
distinguish \"intentionally bypassed\" from \"broken\". Unconfigured deps
return ``status="not_configured"``. Neither counts as unhealthy.

See issue #27.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Awaitable, Callable

from .build_metadata import get_build_commit_sha, get_build_provenance
from .config import get_settings
from .runtime_mode import get_simulation_modes
from .runtime_degradation import get_runtime_degradation
from .sentinel_target import (
    SentinelTargetError,
    sentinel_api_key_is_valid,
    sentinel_health_url,
)
from .trust_mode import is_production_like_environment
from ..services.signing_keys import (
    SigningKeyError,
    get_signing_key_service,
    validate_signing_key_configuration,
)

logger = logging.getLogger(__name__)


CHECK_TIMEOUT_SECONDS: float = 2.0

# Statuses that do not degrade the overall health verdict.
_OK_STATUSES = {"up", "not_configured", "not_used"}

# Metrics exposed by the upstream MCP health check do not all share the same
# durability boundary. Keep this metadata present even when no upstream tool is
# configured so monitoring clients never have to infer semantics from values.
_METRIC_SCOPES = {
    "upstream_mcp.call_metrics": {
        "scope": "process_local",
        "durable": False,
        "reset_on": "process_restart",
        "description": "In-memory counters for this API process only.",
    },
    "upstream_mcp.dispatch_metrics": {
        "scope": "durable",
        "durable": True,
        "source": "mcp_dispatch_attempts",
        "description": "Dispatch history summarized from the durable state backend.",
    },
}


async def _run_check(
    name: str,
    check: Callable[[], Awaitable[dict[str, Any]]],
) -> dict[str, Any]:
    """Run a dependency check, capturing latency and errors uniformly."""
    start = time.monotonic()
    try:
        result = await asyncio.wait_for(check(), timeout=CHECK_TIMEOUT_SECONDS)
    except TimeoutError:
        result = {
            "status": "down",
            "error": f"timeout after {CHECK_TIMEOUT_SECONDS}s",
        }
    except Exception as exc:
        # Driver messages name internal hosts, ports, and database roles, and
        # /health/dependencies is unauthenticated. The report carries only the
        # exception class; the full text goes to the operator log.
        logger.warning("dependency check '%s' raised", name, exc_info=True)
        result = {"status": "down", "error": type(exc).__name__}

    result.setdefault("error", None)
    result["latency_ms"] = round((time.monotonic() - start) * 1000, 2)
    return result


# ---------------------------------------------------------------------------
# Individual checks
# ---------------------------------------------------------------------------


async def _check_postgres() -> dict[str, Any]:
    settings = get_settings()
    if not settings.DATABASE_URL:
        return {"status": "not_configured"}

    from ..db.database import get_engine

    engine = get_engine()
    if engine is None:
        return {"status": "not_configured"}

    async with engine.connect() as conn:
        from sqlalchemy import text

        await conn.execute(text("SELECT 1"))
    return {"status": "up"}


async def _check_redis() -> dict[str, Any]:
    settings = get_settings()
    redis_url = (settings.REDIS_URL or "").strip()
    if not redis_url:
        return {"status": "not_configured"}

    import redis.asyncio as redis

    client = redis.from_url(redis_url, decode_responses=True)
    try:
        await client.ping()
        return {"status": "up"}
    finally:
        await client.aclose()


# ---------------------------------------------------------------------------
# Liveness Redis ping (/health)
# ---------------------------------------------------------------------------

# /health is polled by Railway, uptime monitors, and the operator dashboard, so
# it must answer fast even when Redis hangs: one PING bounded by a short
# timeout, a reused client, and a result cached briefly so unauthenticated
# polling cannot turn into Redis load.
LIVENESS_REDIS_TIMEOUT_SECONDS: float = 1.0
LIVENESS_REDIS_CACHE_SECONDS: float = 2.0

_liveness_client: Any = None
_liveness_client_url: str | None = None
# (monotonic time, verdict, the REDIS_URL that verdict is for)
_liveness_cache: tuple[float, str, str] | None = None
# Single flight: when the cache expires under a burst of /health requests, one
# coroutine pings and the rest wait for its verdict. Bound to the running loop.
_liveness_lock: tuple[Any, asyncio.Lock] | None = None


def _liveness_single_flight() -> asyncio.Lock:
    global _liveness_lock
    loop = asyncio.get_running_loop()
    if _liveness_lock is None or _liveness_lock[0] is not loop:
        _liveness_lock = (loop, asyncio.Lock())
    return _liveness_lock[1]


def _liveness_redis_client(redis_url: str) -> Any:
    import redis.asyncio as redis

    from .rate_limiter import enforce_redis_timeouts

    return enforce_redis_timeouts(
        redis.from_url(
            redis_url,
            decode_responses=True,
            socket_connect_timeout=LIVENESS_REDIS_TIMEOUT_SECONDS,
            socket_timeout=LIVENESS_REDIS_TIMEOUT_SECONDS,
            health_check_interval=15,
        ),
        connect_timeout=LIVENESS_REDIS_TIMEOUT_SECONDS,
        read_timeout=LIVENESS_REDIS_TIMEOUT_SECONDS,
    )


async def _drop_liveness_client() -> None:
    global _liveness_client
    client, _liveness_client = _liveness_client, None
    if client is None:
        return
    try:
        await asyncio.wait_for(client.aclose(), timeout=LIVENESS_REDIS_TIMEOUT_SECONDS)
    except Exception:
        logger.debug("closing the liveness Redis client failed", exc_info=True)


def reset_liveness_redis_cache() -> None:
    """Forget the cached verdict (tests, and after configuration changes)."""
    global _liveness_cache
    _liveness_cache = None


async def check_redis_liveness() -> str:
    """PING Redis for /health. Returns ``up``, ``down``, or ``not_configured``.

    Only the verdict is returned: error text names internal hosts and ports
    and /health is unauthenticated, so details go to the server log only.
    """
    redis_url = (get_settings().REDIS_URL or "").strip()
    if not redis_url:
        return "not_configured"

    cached = _cached_liveness(redis_url)
    if cached is not None:
        return cached
    async with _liveness_single_flight():
        # Another request may have refreshed the verdict while we waited.
        cached = _cached_liveness(redis_url)
        if cached is not None:
            return cached
        return await _ping_liveness_redis(redis_url)


def _cached_liveness(redis_url: str) -> str | None:
    if _liveness_cache is None:
        return None
    at, status, url = _liveness_cache
    if url != redis_url:
        return None
    return status if time.monotonic() - at < LIVENESS_REDIS_CACHE_SECONDS else None


async def _ping_liveness_redis(redis_url: str) -> str:
    global _liveness_client, _liveness_client_url, _liveness_cache

    if _liveness_client is not None and _liveness_client_url != redis_url:
        # REDIS_URL changed under a running process: never report the old
        # endpoint's health for the new one.
        await _drop_liveness_client()
    status = "up"
    try:
        if _liveness_client is None:
            _liveness_client = _liveness_redis_client(redis_url)
            _liveness_client_url = redis_url
        await asyncio.wait_for(
            _liveness_client.ping(), timeout=LIVENESS_REDIS_TIMEOUT_SECONDS
        )
    except Exception as exc:
        status = "down"
        logger.warning(
            "liveness Redis ping failed (%s)", type(exc).__name__, exc_info=True
        )
        # A client whose socket died with Redis would keep failing after Redis
        # recovers; start the next probe from a fresh connection.
        await _drop_liveness_client()

    _liveness_cache = (time.monotonic(), status, redis_url)
    return status


async def _check_mqtt(simulation_modes: dict[str, bool]) -> dict[str, Any]:
    # iot_bridge is the sole MQTT consumer. If it's in sim mode the broker
    # isn't actually touched — don't probe and don't fail the health check
    # just because a broker isn't up.
    if simulation_modes.get("iot_bridge", True):
        return {"status": "not_used", "reason": "iot_bridge in simulation mode"}

    settings = get_settings()
    broker_url = settings.MQTT_BROKER_URL
    if not broker_url:
        return {"status": "not_configured"}

    # Parse mqtt://host:port
    from urllib.parse import urlparse

    parsed = urlparse(broker_url)
    host = parsed.hostname or "localhost"
    port = parsed.port or 1883

    import aiomqtt

    async with aiomqtt.Client(hostname=host, port=port, timeout=CHECK_TIMEOUT_SECONDS):
        return {"status": "up", "host": host, "port": port}


def _public_mqtt_probe(result: dict[str, Any]) -> dict[str, Any]:
    """Project an MQTT probe onto the fields safe for unauthenticated output.

    The broker host and port name internal infrastructure, and every endpoint
    serving these reports (/health/ready always, /health/dependencies on
    proof-surface hosts) is unauthenticated, so they stay server-side.
    Status, reason, error, and latency are all a monitor needs.
    """
    return {
        key: value
        for key, value in result.items()
        if key in {"status", "reason", "error", "latency_ms"}
    }


async def _check_stripe() -> dict[str, Any]:
    settings = get_settings()
    if not settings.STRIPE_SECRET_KEY:
        return {"status": "not_configured"}

    import stripe

    # Stripe SDK is synchronous; run in the default executor so we don't
    # block the event loop.
    def _retrieve():
        stripe.api_key = settings.STRIPE_SECRET_KEY
        return stripe.Balance.retrieve()

    loop = asyncio.get_running_loop()
    balance = await loop.run_in_executor(None, _retrieve)
    mode = "live" if settings.STRIPE_SECRET_KEY.startswith("sk_live_") else "test"
    return {
        "status": "up",
        "mode": mode,
        "livemode": getattr(balance, "livemode", None),
    }


async def _check_llm(simulation_modes: dict[str, bool]) -> dict[str, Any]:
    # LLM is consumed by telemetry_pm (auto-PR) and the ai router. If
    # telemetry_pm is simulated and there's no key, don't probe.
    settings = get_settings()
    provider = settings.LLM_PROVIDER.lower().strip()

    if not settings.LLM_API_KEY and provider != "ollama":
        return {"status": "not_configured", "provider": provider}

    if simulation_modes.get("telemetry_pm", True):
        # Consumers are simulated — skip the probe to avoid needless API calls.
        return {
            "status": "not_used",
            "reason": "telemetry_pm in simulation mode",
            "provider": provider,
        }

    # Provider-specific lightweight probe.
    if provider in ("openai", "azure"):
        from openai import AsyncOpenAI

        client = AsyncOpenAI(
            api_key=settings.LLM_API_KEY,
            base_url=settings.LLM_BASE_URL or None,
        )
        models = await client.models.list()
        return {
            "status": "up",
            "provider": provider,
            "models_available": len(models.data),
        }

    if provider == "ollama":
        import httpx

        base = settings.OLLAMA_BASE_URL.rstrip("/")
        async with httpx.AsyncClient(timeout=CHECK_TIMEOUT_SECONDS) as http:
            r = await http.get(f"{base}/api/tags")
            r.raise_for_status()
            return {"status": "up", "provider": provider}

    # Providers we know about but don't probe yet.
    return {
        "status": "not_probed",
        "provider": provider,
        "reason": "no probe implemented for this provider",
    }


async def _check_upstream_mcp(*, include_metrics: bool = True) -> dict[str, Any]:
    """Report the fail-closed startup registration without exposing secrets.

    ``include_metrics=False`` skips the call and dispatch counters, and the
    database query behind them, for reports that would not serve them.
    """
    from ..services.demo_tenant import DEMO_TOOL
    from ..services.service_registry import get_service_registry
    from ..services.upstream_mcp import (
        configured_upstreams,
        demo_echo_registration_issue,
    )

    settings = get_settings()
    registry = get_service_registry()

    demo_enabled = (
        settings.ENABLE_DEMO_TENANT and DEMO_TOOL in settings.demo_allowed_tools_list
    )
    issue = (
        demo_echo_registration_issue(registry, settings=settings)
        if settings.MCP_DEMO_ECHO_ENABLED or demo_enabled
        else None
    )
    optional: dict[str, Any] = {}
    for name, enabled in (
        ("demo_echo", settings.MCP_DEMO_ECHO_ENABLED),
        ("demo_availability", demo_enabled),
    ):
        optional[name] = {
            "enabled": enabled,
            "status": (
                "not_configured"
                if not enabled
                else "registered"
                if issue is None
                else "unavailable"
            ),
        }
        if enabled and issue is not None:
            optional[name]["reason"] = issue.value
    descriptors = configured_upstreams(settings)
    if not descriptors:
        return {"status": "not_configured", "enabled": False, **optional}

    from ..services.upstream_mcp import UpstreamMcpAdapter

    def _descriptor_owns(descriptor, service: dict[str, Any]) -> bool:
        """Whether a registered service actually belongs to this descriptor.

        Namespace shape alone is not proof of ownership: a descriptor for
        an upstream that was skipped or rejected (for example for reusing
        another upstream's public tool ID) must not borrow that upstream's
        registrations and report itself up. When the registered executor
        is an upstream adapter, its configuration must name this
        descriptor's upstream and carry this descriptor's base public
        tool ID (exactly, or as the prefix of a derived per-tool ID in
        multi-tool mode), mirroring the ownership test registration uses.
        The dedicated demo echo adapter never proves a governed upstream
        is up. Executors that are not upstream adapters keep the plain
        namespace attribution they have always had.
        """
        executor = registry.get_executor(str(service.get("service_id", "")))
        if not isinstance(executor, UpstreamMcpAdapter):
            return True
        owner = executor.configuration
        if owner.dedicated_demo_echo:
            return False
        # Matching uses the descriptor's raw identity, never the
        # scrubbed display values: a configured identifier that contains
        # another upstream's token is displayed redacted, but the
        # registered adapter carries the raw configuration and must
        # still be recognized as this descriptor's own.
        if owner.name != descriptor.raw_name:
            return False
        if owner.public_tool_id == descriptor.raw_public_tool_id:
            return True
        return bool(
            descriptor.multi_tool_enabled
            and owner.public_tool_id.startswith(descriptor.raw_public_tool_id + ".")
        )

    async def _upstream_services(descriptor) -> list[dict[str, Any]]:
        if descriptor.multi_tool_enabled:
            return [
                service
                for service in await registry.list_local()
                if service.get("execution_backend") == "upstream_mcp"
                # The exact demo ID is never a primary prefix plus a digest.
                and not (
                    settings.MCP_DEMO_ECHO_ENABLED
                    and service.get("service_id") == DEMO_TOOL
                )
                and str(service.get("service_id", "")).startswith(
                    descriptor.raw_public_tool_id + "."
                )
                and _descriptor_owns(descriptor, service)
            ]
        service = registry.get_local(descriptor.raw_public_tool_id)
        return [service] if service and _descriptor_owns(descriptor, service) else []

    # Every configured upstream is checked under its own namespace. With a
    # single (legacy) upstream the payload below is exactly what it was
    # before named upstreams existed; with more, an additive "upstreams"
    # list reports each one and the top-level fields describe the first.
    per_upstream: list[dict[str, Any]] = []
    services: list[dict[str, Any]] = []
    for descriptor in descriptors:
        found = await _upstream_services(descriptor)
        healthy = bool(found) and all(
            service.get("execution_backend") == "upstream_mcp"
            and registry.get_executor(service["service_id"]) is not None
            for service in found
        )
        per_upstream.append(
            {
                "name": descriptor.name or "legacy",
                "public_tool_id": descriptor.public_tool_id,
                # Additive field: multi tool discovery is a Preview feature,
                # so health says so whenever it is on.
                "upstream_tool_mode": (
                    "multi_tool_preview"
                    if descriptor.multi_tool_enabled
                    else "single_tool"
                ),
                "upstream_tool_count": len(found),
                "upstream_origin": found[0].get("upstream_origin") if found else None,
                "status": "up" if healthy else "down",
            }
        )
        services.extend(found)
    primary = per_upstream[0]
    multi = len(descriptors) > 1
    # The top-level status follows the primary (first configured) upstream,
    # which is the legacy slot whenever it is enabled: only the primary
    # being down reports "down". A named upstream that is down degrades
    # its own entry in the "upstreams" list and the overall status, but
    # never flips the legacy health signal to down.
    if primary["status"] != "up":
        return {
            **optional,
            "status": "down",
            "enabled": True,
            "public_tool_id": primary["public_tool_id"],
            "upstream_tool_mode": primary["upstream_tool_mode"],
            "error": "configured upstream tool is not registered",
            **({"upstreams": per_upstream} if multi else {}),
        }
    secondary_down = any(entry["status"] != "up" for entry in per_upstream[1:])
    service = services[0]
    report: dict[str, Any] = {
        **optional,
        "status": "degraded" if secondary_down else "up",
        "enabled": True,
        "public_tool_id": (
            primary["public_tool_id"]
            if primary["upstream_tool_mode"] == "multi_tool_preview"
            else service.get("service_id")
        ),
        "upstream_tool_mode": primary["upstream_tool_mode"],
        # Top-level fields describe the primary upstream (the documented
        # preflight compares this count against the primary's tool count);
        # per-upstream counts live in the "upstreams" list.
        "upstream_tool_count": primary["upstream_tool_count"],
        "upstream_tool_name": (
            None
            if primary["upstream_tool_mode"] == "multi_tool_preview"
            else service.get("upstream_tool_name")
        ),
        "upstream_origin": service.get("upstream_origin"),
        **({"upstreams": per_upstream} if multi else {}),
    }
    if not include_metrics:
        return report

    from ..services.mcp_dispatch_attempts import (
        DISPATCH_TERMINAL_IDLE_SECONDS,
        dispatch_reconciliation_idle_seconds,
        get_mcp_dispatch_attempt_service,
    )
    from ..services.upstream_mcp import get_upstream_mcp_metrics_snapshot

    dispatch_metrics = await get_mcp_dispatch_attempt_service().summarize(
        idle_seconds=dispatch_reconciliation_idle_seconds(
            connect_timeout_seconds=settings.MCP_UPSTREAM_CONNECT_TIMEOUT_SECONDS,
            call_timeout_seconds=settings.MCP_UPSTREAM_CALL_TIMEOUT_SECONDS,
        ),
        terminal_idle_seconds=DISPATCH_TERMINAL_IDLE_SECONDS,
    )
    returned_errors = dispatch_metrics.state_counts.get("returned_error", 0)
    rejected = dispatch_metrics.state_counts.get("response_rejected", 0)
    uncertainty_count = dispatch_metrics.unresolved_delivery_count
    return {
        **report,
        "call_metrics": get_upstream_mcp_metrics_snapshot(),
        "dispatch_metrics": {
            "state_counts": dispatch_metrics.state_counts,
            "failures": returned_errors + rejected,
            "uncertainty_count": uncertainty_count,
            "active_idle_seconds": dispatch_metrics.active_idle_seconds,
            "terminal_idle_seconds": dispatch_metrics.terminal_idle_seconds,
            "stale_active": dispatch_metrics.stale_active,
            "releasable_budget": dispatch_metrics.releasable_budget,
            "budget_only": dispatch_metrics.budget_only,
            "unfinalized_terminal": dispatch_metrics.unfinalized_terminal,
            "terminal_idempotency_incomplete": (
                dispatch_metrics.terminal_idempotency_incomplete
            ),
            "reconciliation_backlog": dispatch_metrics.reconciliation_backlog,
        },
    }


async def _check_signing_key() -> dict[str, Any]:
    """Report signing readiness without signing, persisting, or leaking keys."""

    try:
        state = validate_signing_key_configuration()
    except SigningKeyError as exc:
        error = str(exc)
        if error not in {
            "trust_signing_private_key_required",
            "invalid_trust_signing_private_key",
        }:
            error = "signing_key_unavailable"
        return {"status": "down", "state": "invalid", "error": error}
    except Exception:
        logger.debug("signing key configuration check raised", exc_info=True)
        return {
            "status": "down",
            "state": "invalid",
            "error": "signing_key_unavailable",
        }

    # SELECT 1 can succeed while a lock or permissions prevent the signer
    # from reading its row. Only a successful lookup may report no problem,
    # including a missing row that the first signature would create.
    try:
        row_problem = await get_signing_key_service().configured_key_problem()
    except Exception as exc:
        # Driver messages and SQL parameters can include internal identifiers.
        logger.warning(
            "signing key row check raised", extra={"error_type": type(exc).__name__}
        )
        return {
            "status": "down",
            "state": "unreadable",
            "error": "signing_key_row_unavailable",
        }

    if row_problem is not None:
        return {"status": "down", "state": "unusable", "error": row_problem}

    if state == "ephemeral":
        return {
            "status": "up",
            "state": "ephemeral",
            "reason": "trust mode disabled; process-ephemeral signing key",
        }
    return {"status": "up", "state": "loaded"}


async def check_signing_key_readiness() -> dict[str, Any]:
    """``/health/ready`` entry for the signing key, shared with the full report.

    Down when this replica's configured key cannot sign: invalid or missing key
    material, or a key row that is unreadable, retired, disabled, in an unknown
    status or bound to other key material. A load balancer using readiness
    then stops sending governed calls to a replica that would refuse them.
    """
    return await _run_check("signing_key", _check_signing_key)


async def check_database_readiness() -> dict[str, Any]:
    """Probe the required ORM database with the shared timeout/sanitization."""
    result = await _run_check("database", _check_postgres)
    # A missing engine/configuration cannot serve the trust-plane ORM routes.
    if result["status"] != "up":
        result["status"] = "down"
    result["configured"] = bool(get_settings().DATABASE_URL)
    return result


async def check_mqtt_readiness() -> dict[str, Any]:
    """Sim-aware mqtt entry for ``/health/ready``.

    Shares ``_check_mqtt`` with ``/health/dependencies`` so the two endpoints
    can never disagree: when ``iot_bridge`` is in simulation mode both report
    ``not_used`` instead of ready claiming ``up`` for a broker nothing
    touches.
    """
    sim_modes = get_simulation_modes()
    return _public_mqtt_probe(await _run_check("mqtt", lambda: _check_mqtt(sim_modes)))


# ---------------------------------------------------------------------------
# Public aggregator
# ---------------------------------------------------------------------------


async def _check_sentinel(simulation_modes: dict[str, bool]) -> dict[str, Any]:
    # The human-approval gate is the sole Sentinel consumer. In sim mode the
    # service is never called — don't probe and don't degrade health over it.
    if simulation_modes.get("human_approval", True):
        return {"status": "not_used", "reason": "human_approval in simulation mode"}

    settings = get_settings()
    raw_url = settings.SENTINEL_API_URL or ""
    raw_key = settings.SENTINEL_API_KEY or ""
    if not raw_url.strip() and not raw_key.strip():
        return {"status": "not_configured"}
    if not sentinel_api_key_is_valid(raw_key):
        return {"status": "down", "reason": "human_approval_unavailable"}

    try:
        health_url = sentinel_health_url(
            raw_url,
            allow_loopback=not is_production_like_environment(settings.ENVIRONMENT),
        )
    except SentinelTargetError:
        return {"status": "down", "reason": "human_approval_unavailable"}

    import httpx

    try:
        async with httpx.AsyncClient(
            timeout=CHECK_TIMEOUT_SECONDS,
            follow_redirects=False,
        ) as http:
            # Deliberately unauthenticated and read-only. The health probe must
            # never transmit the Sentinel API key.
            resp = await http.get(health_url)
            resp.raise_for_status()
    except Exception:
        # Do not let transport exceptions echo a configured origin or embedded
        # credential into the full dependency report.
        return {"status": "down", "reason": "human_approval_unavailable"}
    return {"status": "up"}


async def gather_dependency_report(
    only: frozenset[str] | None = None,
) -> dict[str, Any]:
    """
    Run the dependency checks in parallel and return a consolidated report.

    Overall status degrades to ``degraded`` if any required dependency
    returns ``down``. ``not_configured`` and ``not_used`` are both
    considered healthy.

    ``only`` limits the probes that are started to the named dependencies and
    the report to their entries. A probe that is not named is never started,
    so it makes no outbound call. The unauthenticated route passes
    ``PUBLIC_DEPENDENCY_KEYS`` when proof surfaces are unmounted: it would
    discard the other verdicts, so probing Stripe, the LLM provider, the MQTT
    broker or Sentinel there is outbound work and latency that an anonymous
    caller could trigger for nothing. ``None`` runs every probe.
    """
    settings = get_settings()
    sim_modes = get_simulation_modes()

    # Declaration order is the order of the keys in the report.
    probes: dict[str, Callable[[], Awaitable[dict[str, Any]]]] = {
        "postgres": _check_postgres,
        "redis": _check_redis,
        "mqtt": lambda: _check_mqtt(sim_modes),
        "stripe": _check_stripe,
        "llm": lambda: _check_llm(sim_modes),
        "upstream_mcp": lambda: _check_upstream_mcp(include_metrics=False),
        "signing_key": _check_signing_key,
        "sentinel": lambda: _check_sentinel(sim_modes),
    }
    selected = [name for name in probes if only is None or name in only]
    results = await asyncio.gather(
        *(_run_check(name, probes[name]) for name in selected)
    )
    dependencies = dict(zip(selected, results, strict=True))
    if "mqtt" in dependencies:
        # The full report is served unauthenticated wherever proof surfaces
        # are mounted, so the broker address is projected out here too.
        dependencies["mqtt"] = _public_mqtt_probe(dependencies["mqtt"])
    if "upstream_mcp" in dependencies:
        dependencies["upstream_mcp"] = _public_upstream_mcp_entry(
            dependencies["upstream_mcp"]
        )

    unhealthy = [
        name for name, r in dependencies.items() if r.get("status") not in _OK_STATUSES
    ]
    runtime_degradation = get_runtime_degradation()
    if runtime_degradation.get("degraded"):
        overall = "degraded"
        if "runtime_degradation" not in unhealthy:
            unhealthy = [*unhealthy, "runtime_degradation"]
    else:
        overall = "healthy" if not unhealthy else "degraded"

    return {
        "status": overall,
        "version": settings.APP_VERSION,
        "commit_sha": get_build_commit_sha(),
        # How that SHA was established. "stamped" is the only value an image
        # built from the documented archive-stamped release context
        # path can produce; anything else means the running image was built by
        # something other than the release procedure. See build_metadata.
        "build_provenance": get_build_provenance(),
        "environment": settings.ENVIRONMENT,
        # Whether the production trust guardrails actually engage on this host.
        # ENVIRONMENT defaults to "local", so a deploy that never sets it runs
        # with those guardrails silently disabled; reporting the resolved value
        # makes that externally auditable instead of guesswork.
        "production_like": is_production_like_environment(settings.ENVIRONMENT),
        "dependencies": dependencies,
        "simulation_modes": sim_modes,
        "enable_proof_surfaces": bool(settings.ENABLE_PROOF_SURFACES),
        "enable_dogfood_tool": bool(settings.ENABLE_DOGFOOD_TOOL),
        "enable_dogfood_second_tool": bool(settings.ENABLE_DOGFOOD_SECOND_TOOL),
        "runtime_degradation": runtime_degradation,
        "metric_scopes": _METRIC_SCOPES,
        "unhealthy": unhealthy,
    }


# Dependencies the trust-plane wedge actually runs on. Everything else in the
# full report exists for proof-surface consumers (mqtt/iot, llm/telemetry_pm,
# sentinel/human_approval) or gated expansion surfaces (stripe: top-up, KYC).
PUBLIC_DEPENDENCY_KEYS: frozenset[str] = frozenset(
    {"postgres", "redis", "signing_key", "upstream_mcp"}
)


# Fields of the upstream MCP probe that unauthenticated reports serve. The
# uptime probe (.github/workflows/uptime-api.yml) needs ``enabled``, the tool
# count and the demo entries; scripts/human_preflight.sh also compares the
# public tool id and mode, which tools/list already serves. The upstream origin
# (an internal address), the upstream's own tool name, and the call and
# dispatch counters are left out.
_PUBLIC_UPSTREAM_MCP_ENTRY_KEYS = frozenset(
    {
        "status",
        "enabled",
        "public_tool_id",
        "upstream_tool_mode",
        "upstream_tool_count",
        "demo_echo",
        "demo_availability",
        "error",
        "latency_ms",
    }
)


def _public_upstream_mcp_entry(result: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in result.items()
        if key in _PUBLIC_UPSTREAM_MCP_ENTRY_KEYS
    }


def build_public_dependency_report(full_report: dict[str, Any]) -> dict[str, Any]:
    """Project the full dependency report onto the wedge's public surface.

    The unauthenticated ``/health/dependencies`` payload used to publish the
    per-service ``simulation_modes`` map and probe results for dependencies
    only frozen proof surfaces consume — a public billboard of everything the
    platform is *not* running. When proof surfaces are unmounted
    (``ENABLE_PROOF_SURFACES=false``, the required production posture) none of
    those services are reachable, so their flags describe nothing a caller can
    exercise. This projection reports only what the wedge runs on: postgres,
    redis, the signing key, the upstream MCP tool, version + commit SHA, and
    the resolved environment posture. The overall verdict and ``unhealthy``
    list are recomputed from the projected set so a hidden proof-surface
    dependency can never flip the public status.

    Entries pass through whole except ``upstream_mcp``, which is reduced to
    ``_PUBLIC_UPSTREAM_MCP_ENTRY_KEYS``.

    Simulation posture remains available to operators in the startup log
    (``phase="runtime_posture"``). The full report remains available on
    deployments that mount proof surfaces, where those flags and probes
    describe live, reachable routes.
    """
    dependencies = {
        name: (_public_upstream_mcp_entry(result) if name == "upstream_mcp" else result)
        for name, result in full_report["dependencies"].items()
        if name in PUBLIC_DEPENDENCY_KEYS
    }
    unhealthy = [
        name for name, r in dependencies.items() if r.get("status") not in _OK_STATUSES
    ]
    runtime_degradation = full_report["runtime_degradation"]
    if runtime_degradation.get("degraded"):
        overall = "degraded"
        if "runtime_degradation" not in unhealthy:
            unhealthy = [*unhealthy, "runtime_degradation"]
    else:
        overall = "healthy" if not unhealthy else "degraded"

    return {
        "status": overall,
        "version": full_report["version"],
        "commit_sha": full_report["commit_sha"],
        "build_provenance": full_report["build_provenance"],
        "environment": full_report["environment"],
        "production_like": full_report["production_like"],
        "dependencies": dependencies,
        "enable_proof_surfaces": full_report["enable_proof_surfaces"],
        "runtime_degradation": runtime_degradation,
        "metric_scopes": _METRIC_SCOPES,
        "unhealthy": unhealthy,
    }


# ---------------------------------------------------------------------------
# Cached public report
# ---------------------------------------------------------------------------

# (monotonic time the report was built, the public report)
_public_report_cache: tuple[float, dict[str, Any]] | None = None
# Single flight, bound to the running loop: when the cache expires under a
# burst of anonymous requests, one coroutine runs the probes and the rest
# wait for its report instead of each opening their own connections.
_public_report_lock: tuple[Any, asyncio.Lock] | None = None


def _public_report_single_flight() -> asyncio.Lock:
    global _public_report_lock
    loop = asyncio.get_running_loop()
    if _public_report_lock is None or _public_report_lock[0] is not loop:
        _public_report_lock = (loop, asyncio.Lock())
    return _public_report_lock[1]


def reset_public_dependency_report_cache() -> None:
    """Drop the cached public report (tests, and after config changes)."""
    global _public_report_cache
    _public_report_cache = None


def _cached_public_report(ttl: float) -> dict[str, Any] | None:
    if _public_report_cache is None:
        return None
    built_at, report = _public_report_cache
    if time.monotonic() - built_at >= ttl:
        return None
    return report


async def get_public_dependency_report() -> dict[str, Any]:
    """Return the public (wedge) dependency report, reused for a short TTL.

    The route is unauthenticated and each build probes Postgres, Redis, the
    signing key and the dispatch-attempt summary. Reusing the report for
    ``HEALTH_DEPENDENCIES_CACHE_SECONDS`` caps that work at one build per
    TTL per process, whatever the request rate. A TTL of 0 builds on every
    request.
    """
    global _public_report_cache
    ttl = float(get_settings().HEALTH_DEPENDENCIES_CACHE_SECONDS)
    if ttl <= 0:
        report = await gather_dependency_report(only=PUBLIC_DEPENDENCY_KEYS)
        return build_public_dependency_report(report)
    cached = _cached_public_report(ttl)
    if cached is not None:
        return cached
    async with _public_report_single_flight():
        cached = _cached_public_report(ttl)
        if cached is not None:
            return cached
        report = await gather_dependency_report(only=PUBLIC_DEPENDENCY_KEYS)
        public = build_public_dependency_report(report)
        _public_report_cache = (time.monotonic(), public)
        return public
