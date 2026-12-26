"""Streamable HTTP MCP adapter for the design-partner pilot.

The adapter deliberately owns only remote transport concerns. Permit checks,
metering, dispatch-attempt persistence, compensation, receipts, and audit stay
in the governed MCP invocation layer. ``before_dispatch`` is the boundary
between refundable setup failures and an externally ambiguous tool call.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import logging
import math
import re
import socket
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import timedelta
from decimal import Decimal, InvalidOperation, localcontext
from enum import StrEnum
from typing import Any, Protocol, cast
from urllib.parse import SplitResult, urlsplit

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult
from pydantic import SecretStr, ValidationError

from ..core.config import Settings, get_settings
from ..core.trust_mode import is_production_like_environment
from ..core.url_guard import address_is_blocked, is_ambiguous_ipv4_literal
from ..schemas.billing import ServiceCategory
from .demo_tenant import DEMO_TOOL
from .mcp_dispatch_attempts import (
    MAX_UPSTREAM_CALL_TIMEOUT_SECONDS,
    MAX_UPSTREAM_CONNECT_TIMEOUT_SECONDS,
)
from .pricing import tool_price
from .service_registry import ServiceRegistry, get_service_registry
from .signing_keys import canonical_json

logger = logging.getLogger(__name__)

_SAFE_TOOL_ID = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_BLOCKED_HOSTNAMES = frozenset(
    {
        "metadata.google.internal",
        "metadata.aws.internal",
        "instance-data",
    }
)
_BLOCKED_HOST_SUFFIXES = (".internal", ".local")
_DEMO_STARTUP_TIMEOUT_SECONDS = 10.0
_DEMO_PROBE_TIMEOUT_SECONDS = 2.0
_DEMO_PROBE_TTL_SECONDS = 5.0
_MAX_DISCOVERY_PAGES = 100
_MAX_DISCOVERY_TOOLS = 1024
_CREDITS_QUANTUM = Decimal("0.00000001")
_MAX_NUMERIC_20_8 = Decimal("999999999999.99999999")
_GATEWAY_TOOL_DESCRIPTION = (
    "Configured remote MCP tool dispatched through the Agent Middleware "
    "transaction-integrity boundary."
)
_METRICS_LOCK = threading.Lock()
_CALL_OUTCOMES = (
    "succeeded",
    "returned_error",
    "delivery_uncertain",
    "response_rejected",
    "pre_dispatch_failure",
    "internal_failure",
)
_CALL_METRICS: dict[str, Any] = {
    "calls_total": 0,
    "latency_seconds_total": 0.0,
    "latency_seconds_max": 0.0,
    "outcomes": dict.fromkeys(_CALL_OUTCOMES, 0),
}


class McpSession(Protocol):
    async def initialize(self) -> Any: ...

    async def list_tools(self, cursor: str | None = None) -> Any: ...

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        read_timeout_seconds: timedelta | None = None,
        *,
        meta: dict[str, Any] | None = None,
    ) -> CallToolResult: ...


Resolver = Callable[[str, int | None], Awaitable[Sequence[str]]]
BeforeDispatch = Callable[[], Awaitable[None]]


class UpstreamMcpError(RuntimeError):
    """Base error with a stable code and dispatch-boundary signal."""

    def __init__(self, code: str, *, dispatch_started: bool) -> None:
        super().__init__(code)
        self.code = code
        self.dispatch_started = dispatch_started


class UpstreamMcpPreDispatchError(UpstreamMcpError):
    """Connection, initialization, or dispatch-checkpoint failure."""

    def __init__(
        self,
        code: str = "upstream_pre_dispatch_failed",
        *,
        http_error_code: str | None = None,
    ) -> None:
        super().__init__(code, dispatch_started=False)
        self.http_error_code = http_error_code


class UpstreamMcpDispatchClaimUnavailableError(UpstreamMcpError):
    """Another activation already owns the durable right to send."""

    def __init__(self) -> None:
        super().__init__("idempotency_in_progress", dispatch_started=False)


class UpstreamMcpConfigurationError(UpstreamMcpPreDispatchError):
    """Unsafe or incomplete operator configuration."""

    def __init__(self, detail: str) -> None:
        super().__init__("upstream_mcp_configuration_invalid")
        self.detail = detail


class DemoEchoFailureReason(StrEnum):
    REGISTRATION_MISSING = "registration_missing"
    REGISTRATION_INACTIVE = "registration_inactive"
    NOT_EXECUTABLE = "not_executable"
    LOCAL_EXECUTOR_NOT_ALLOWED = "local_executor_not_allowed"
    EXECUTOR_MISSING = "executor_missing"
    INVALID_EXECUTOR = "invalid_executor"
    INVALID_BINDING = "invalid_binding"
    PRICE_OR_BUDGET_INVALID = "price_or_budget_invalid"
    INVALID_DEDICATED_BINDING = "invalid_dedicated_binding"
    BUDGET_EXCEEDED = "budget_exceeded"
    ECHO_ONLY_ALLOWLIST_REQUIRED = "echo_only_allowlist_required"
    INVALID_CONFIGURATION = "invalid_configuration"
    TOOL_ID_CONFLICT = "tool_id_conflict"
    PRIMARY_UPSTREAM_DISABLED = "primary_upstream_disabled"
    DISCOVERY_FAILED = "discovery_failed"
    DISCOVERY_TIMEOUT = "discovery_timeout"
    STARTUP_TIMEOUT = "startup_timeout"
    REGISTRATION_FAILED = "registration_failed"


class _DemoEchoConfigurationError(UpstreamMcpConfigurationError):
    def __init__(self, reason: DemoEchoFailureReason) -> None:
        super().__init__(reason.value)
        self.reason = reason


class UpstreamMcpDeliveryUncertainError(UpstreamMcpError):
    """The call began but no trustworthy terminal response was obtained."""

    def __init__(self, http_error_code: str | None = None) -> None:
        super().__init__("upstream_delivery_uncertain", dispatch_started=True)
        self.http_error_code = http_error_code


class UpstreamMcpResponseRejectedError(UpstreamMcpError):
    """A confirmed response could not be safely retained."""

    def __init__(self, code: str = "upstream_response_rejected") -> None:
        super().__init__(code, dispatch_started=True)


@dataclass(frozen=True)
class UpstreamMcpResult:
    """Canonical, bounded representation of one upstream MCP result."""

    payload: dict[str, Any]
    canonical_json: str
    response_hash: str
    size_bytes: int
    is_error: bool


class UpstreamMcpReturnedError(UpstreamMcpError):
    """The upstream returned a valid MCP tool-level error result."""

    def __init__(self, result: UpstreamMcpResult) -> None:
        super().__init__("upstream_returned_error", dispatch_started=True)
        self.result = result


@dataclass(frozen=True)
class DiscoveredUpstreamTool:
    name: str
    description: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any] | None


@dataclass(frozen=True)
class UpstreamMcpConfiguration:
    url: str
    origin: str
    tool_name: str
    public_tool_id: str
    bearer_token: SecretStr = field(repr=False)
    credits_per_call: Decimal
    connect_timeout_seconds: float
    call_timeout_seconds: float
    max_response_bytes: int
    environment: str
    multi_tool_enabled: bool = False
    tool_allowlist: tuple[str, ...] = ()
    dedicated_demo_echo: bool = False

    @classmethod
    def from_settings(cls, settings: Settings) -> UpstreamMcpConfiguration:
        """Build validated non-network configuration from application settings."""
        required_strings = {
            "MCP_UPSTREAM_URL": settings.MCP_UPSTREAM_URL,
            "MCP_UPSTREAM_PUBLIC_TOOL_ID": settings.MCP_UPSTREAM_PUBLIC_TOOL_ID,
        }
        if not settings.MCP_UPSTREAM_MULTI_TOOL_ENABLED:
            required_strings["MCP_UPSTREAM_TOOL_NAME"] = settings.MCP_UPSTREAM_TOOL_NAME
        missing = sorted(name for name, value in required_strings.items() if not value)
        token = settings.MCP_UPSTREAM_BEARER_TOKEN.get_secret_value()
        if not token:
            missing.append("MCP_UPSTREAM_BEARER_TOKEN")
        if missing:
            raise UpstreamMcpConfigurationError(
                "missing required settings: " + ", ".join(missing)
            )

        if token != token.strip() or any(ord(char) < 32 for char in token):
            raise UpstreamMcpConfigurationError(
                "MCP_UPSTREAM_BEARER_TOKEN contains surrounding whitespace or control characters"
            )

        public_configuration = (
            settings.MCP_UPSTREAM_URL,
            settings.MCP_UPSTREAM_TOOL_NAME,
            settings.MCP_UPSTREAM_PUBLIC_TOOL_ID,
            settings.MCP_UPSTREAM_TOOL_ALLOWLIST,
            _GATEWAY_TOOL_DESCRIPTION,
        )
        if any(token in value for value in public_configuration):
            raise UpstreamMcpConfigurationError(
                "MCP_UPSTREAM_BEARER_TOKEN must differ from public upstream configuration"
            )

        for setting_name, tool_id in (
            *(
                (("MCP_UPSTREAM_TOOL_NAME", settings.MCP_UPSTREAM_TOOL_NAME),)
                if settings.MCP_UPSTREAM_TOOL_NAME
                else ()
            ),
            ("MCP_UPSTREAM_PUBLIC_TOOL_ID", settings.MCP_UPSTREAM_PUBLIC_TOOL_ID),
        ):
            if not _SAFE_TOOL_ID.fullmatch(tool_id):
                raise UpstreamMcpConfigurationError(
                    f"{setting_name} must use only the MCP tool-name characters A-Z, a-z, 0-9, _, -, and ."
                )
        if settings.MCP_UPSTREAM_MULTI_TOOL_ENABLED and settings.MCP_UPSTREAM_TOOL_NAME:
            raise UpstreamMcpConfigurationError(
                "MCP_UPSTREAM_TOOL_NAME must be empty in multi-tool mode"
            )
        if (
            settings.MCP_UPSTREAM_MULTI_TOOL_ENABLED
            and len(settings.MCP_UPSTREAM_PUBLIC_TOOL_ID) > 63
        ):
            raise UpstreamMcpConfigurationError(
                "MCP_UPSTREAM_PUBLIC_TOOL_ID prefix must be at most 63 characters"
            )
        if (
            not settings.MCP_UPSTREAM_MULTI_TOOL_ENABLED
            and settings.MCP_UPSTREAM_TOOL_ALLOWLIST
        ):
            raise UpstreamMcpConfigurationError(
                "MCP_UPSTREAM_TOOL_ALLOWLIST requires multi-tool mode"
            )
        allowlist = tuple(
            name.strip()
            for name in settings.MCP_UPSTREAM_TOOL_ALLOWLIST.split(",")
            if name.strip()
        )
        if settings.MCP_UPSTREAM_TOOL_ALLOWLIST and not allowlist:
            raise UpstreamMcpConfigurationError(
                "MCP_UPSTREAM_TOOL_ALLOWLIST must name at least one tool when set"
            )
        if len(allowlist) != len(set(allowlist)) or any(
            any(ord(char) < 32 for char in name) for name in allowlist
        ):
            raise UpstreamMcpConfigurationError(
                "MCP_UPSTREAM_TOOL_ALLOWLIST contains duplicate or invalid tool names"
            )

        credits = settings.MCP_UPSTREAM_CREDITS_PER_CALL
        if not credits.is_finite() or credits <= 0:
            raise UpstreamMcpConfigurationError(
                "MCP_UPSTREAM_CREDITS_PER_CALL must be finite and greater than zero"
            )
        if credits > _MAX_NUMERIC_20_8:
            raise UpstreamMcpConfigurationError(
                "MCP_UPSTREAM_CREDITS_PER_CALL must fit NUMERIC(20,8)"
            )
        try:
            with localcontext() as context:
                context.prec = 64
                quantized_credits = credits.quantize(_CREDITS_QUANTUM)
        except InvalidOperation:
            raise UpstreamMcpConfigurationError(
                "MCP_UPSTREAM_CREDITS_PER_CALL must fit NUMERIC(20,8)"
            ) from None
        if quantized_credits != credits:
            raise UpstreamMcpConfigurationError(
                "MCP_UPSTREAM_CREDITS_PER_CALL must use at most 8 decimal places"
            )
        if (
            not math.isfinite(settings.MCP_UPSTREAM_CONNECT_TIMEOUT_SECONDS)
            or settings.MCP_UPSTREAM_CONNECT_TIMEOUT_SECONDS <= 0
            or settings.MCP_UPSTREAM_CONNECT_TIMEOUT_SECONDS
            > MAX_UPSTREAM_CONNECT_TIMEOUT_SECONDS
        ):
            raise UpstreamMcpConfigurationError(
                "MCP_UPSTREAM_CONNECT_TIMEOUT_SECONDS must be finite, greater than zero, "
                f"and no greater than {MAX_UPSTREAM_CONNECT_TIMEOUT_SECONDS} seconds"
            )
        if (
            not math.isfinite(settings.MCP_UPSTREAM_CALL_TIMEOUT_SECONDS)
            or settings.MCP_UPSTREAM_CALL_TIMEOUT_SECONDS <= 0
            or settings.MCP_UPSTREAM_CALL_TIMEOUT_SECONDS
            > MAX_UPSTREAM_CALL_TIMEOUT_SECONDS
        ):
            raise UpstreamMcpConfigurationError(
                "MCP_UPSTREAM_CALL_TIMEOUT_SECONDS must be finite, greater than zero, "
                f"and no greater than {MAX_UPSTREAM_CALL_TIMEOUT_SECONDS} seconds"
            )
        if settings.MCP_UPSTREAM_MAX_RESPONSE_BYTES <= 0:
            raise UpstreamMcpConfigurationError(
                "MCP_UPSTREAM_MAX_RESPONSE_BYTES must be greater than zero"
            )
        if not math.isfinite(float(credits)):
            raise UpstreamMcpConfigurationError(
                "MCP_UPSTREAM_CREDITS_PER_CALL is too large"
            )

        parts = _parse_url_shape(settings.MCP_UPSTREAM_URL)
        return cls(
            url=settings.MCP_UPSTREAM_URL,
            origin=_sanitized_origin(parts),
            tool_name=settings.MCP_UPSTREAM_TOOL_NAME,
            public_tool_id=settings.MCP_UPSTREAM_PUBLIC_TOOL_ID,
            bearer_token=settings.MCP_UPSTREAM_BEARER_TOKEN,
            credits_per_call=quantized_credits,
            connect_timeout_seconds=settings.MCP_UPSTREAM_CONNECT_TIMEOUT_SECONDS,
            call_timeout_seconds=settings.MCP_UPSTREAM_CALL_TIMEOUT_SECONDS,
            max_response_bytes=settings.MCP_UPSTREAM_MAX_RESPONSE_BYTES,
            environment=settings.ENVIRONMENT,
            multi_tool_enabled=settings.MCP_UPSTREAM_MULTI_TOOL_ENABLED,
            tool_allowlist=allowlist,
        )


def _parse_url_shape(url: str) -> SplitResult:
    if not url or url != url.strip() or any(ord(char) < 32 for char in url):
        raise UpstreamMcpConfigurationError(
            "MCP_UPSTREAM_URL must be a non-empty URL without whitespace or control characters"
        )
    if "?" in url:
        raise UpstreamMcpConfigurationError("MCP_UPSTREAM_URL must not contain a query")
    if "#" in url:
        raise UpstreamMcpConfigurationError(
            "MCP_UPSTREAM_URL must not contain a fragment"
        )
    try:
        parts = urlsplit(url)
        # Accessing ``port`` validates malformed/out-of-range port text.
        _ = parts.port
    except ValueError as exc:
        raise UpstreamMcpConfigurationError("MCP_UPSTREAM_URL is malformed") from exc
    if parts.scheme.lower() not in {"http", "https"}:
        raise UpstreamMcpConfigurationError("MCP_UPSTREAM_URL must use http or https")
    if not parts.hostname:
        raise UpstreamMcpConfigurationError("MCP_UPSTREAM_URL must include a host")
    if parts.username is not None or parts.password is not None:
        raise UpstreamMcpConfigurationError(
            "MCP_UPSTREAM_URL must not contain embedded credentials"
        )
    return parts


def _sanitized_origin(parts: SplitResult) -> str:
    host = (parts.hostname or "").rstrip(".").lower()
    rendered_host = f"[{host}]" if ":" in host else host
    port = parts.port
    default_port = 443 if parts.scheme.lower() == "https" else 80
    suffix = f":{port}" if port is not None and port != default_port else ""
    return f"{parts.scheme.lower()}://{rendered_host}{suffix}"


async def _default_resolver(host: str, port: int | None) -> Sequence[str]:
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(
            host,
            port,
            type=socket.SOCK_STREAM,
        )
    except socket.gaierror as exc:
        raise UpstreamMcpConfigurationError(
            "MCP_UPSTREAM_URL host could not be resolved"
        ) from exc
    return tuple(dict.fromkeys(str(info[4][0]) for info in infos))


async def validate_upstream_url(
    configuration: UpstreamMcpConfiguration,
    *,
    resolver: Resolver | None = None,
) -> str:
    """Validate the destination and return the address to pin for connection."""
    parts = _parse_url_shape(configuration.url)
    host = (parts.hostname or "").strip("[]").rstrip(".").lower()
    if host in _BLOCKED_HOSTNAMES or host.endswith(_BLOCKED_HOST_SUFFIXES):
        raise UpstreamMcpConfigurationError(
            "MCP_UPSTREAM_URL host is reserved for internal infrastructure"
        )

    literal: ipaddress.IPv4Address | ipaddress.IPv6Address | None
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
        if is_ambiguous_ipv4_literal(host):
            raise UpstreamMcpConfigurationError(
                "MCP_UPSTREAM_URL must not use an ambiguous numeric host"
            )

    explicit_loopback = host == "localhost" or host.endswith(".localhost")
    addresses: Sequence[str]
    if literal is not None:
        explicit_loopback = literal.is_loopback
        addresses = (str(literal),)
    elif explicit_loopback:
        addresses = ("127.0.0.1", "::1")
    else:
        try:
            async with asyncio.timeout(configuration.connect_timeout_seconds):
                addresses = tuple(
                    await (resolver or _default_resolver)(host, parts.port)
                )
        except UpstreamMcpConfigurationError:
            raise
        except Exception:
            raise UpstreamMcpConfigurationError(
                "MCP_UPSTREAM_URL host could not be resolved"
            ) from None

    if not addresses:
        raise UpstreamMcpConfigurationError(
            "MCP_UPSTREAM_URL host resolved to no addresses"
        )

    parsed_addresses: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for address in addresses:
        try:
            parsed_addresses.append(ipaddress.ip_address(address))
        except ValueError as exc:
            raise UpstreamMcpConfigurationError(
                "MCP_UPSTREAM_URL resolution returned an invalid address"
            ) from exc

    local_environment = not is_production_like_environment(configuration.environment)
    loopback_exception = (
        local_environment
        and explicit_loopback
        and all(address.is_loopback for address in parsed_addresses)
    )
    if parts.scheme.lower() == "http" and not loopback_exception:
        raise UpstreamMcpConfigurationError(
            "MCP_UPSTREAM_URL must use https except for loopback local/test servers"
        )
    # is_global alone admits multicast, site-local fec0::/10, and IPv6
    # literals that embed a private IPv4 (compatible, translated, NAT64).
    # address_is_blocked is the same predicate the outbound URL guard uses.
    if not loopback_exception and any(
        address_is_blocked(address) for address in parsed_addresses
    ):
        raise UpstreamMcpConfigurationError(
            "MCP_UPSTREAM_URL must not resolve to private, loopback, link-local, "
            "metadata, multicast, or reserved addresses"
        )
    return str(parsed_addresses[0])


@dataclass
class _ResponseGuardState:
    rejection_code: str | None = None
    http_error_code: str | None = None
    rejected: asyncio.Event = field(default_factory=asyncio.Event, repr=False)

    def reject(self, code: str) -> None:
        if self.rejection_code is None:
            self.rejection_code = code
            self.rejected.set()


class _GuardedResponseRejected(RuntimeError):
    """Internal marker for a response rejected before buffering or parsing."""


class _BoundedResponseStream(httpx.AsyncByteStream):
    def __init__(
        self,
        stream: httpx.AsyncByteStream,
        *,
        limit: int,
        state: _ResponseGuardState,
    ) -> None:
        self._stream = stream
        self._limit = limit
        self._state = state

    async def __aiter__(self) -> AsyncIterator[bytes]:
        received = 0
        async for chunk in self._stream:
            received += len(chunk)
            if received > self._limit:
                self._state.reject("upstream_response_too_large")
                await self._stream.aclose()
                raise _GuardedResponseRejected("upstream_response_too_large")
            yield chunk

    async def aclose(self) -> None:
        await self._stream.aclose()


class _DelegatedResponseStream(httpx.AsyncByteStream):
    """Keep an injected client's streamed response alive without owning the client."""

    def __init__(self, response: httpx.Response) -> None:
        self._response = response

    async def __aiter__(self) -> AsyncIterator[bytes]:
        if self._response.is_stream_consumed:
            if self._response.content:
                yield self._response.content
            return
        async for chunk in self._response.aiter_raw():
            yield chunk

    async def aclose(self) -> None:
        await self._response.aclose()


class _InjectedClientTransport(httpx.AsyncBaseTransport):
    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        response = await self._client.send(
            request,
            follow_redirects=False,
            stream=True,
        )
        return httpx.Response(
            response.status_code,
            headers=response.headers,
            stream=_DelegatedResponseStream(response),
            extensions=response.extensions,
        )


class _PinnedAsyncTransport(httpx.AsyncBaseTransport):
    """Connect to one validated address while retaining HTTP Host and TLS SNI."""

    def __init__(
        self,
        configuration: UpstreamMcpConfiguration,
        *,
        pinned_address: str,
        response_guard: _ResponseGuardState,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        parts = _parse_url_shape(configuration.url)
        self._expected_url = httpx.URL(configuration.url)
        self._expected_host_header = self._expected_url.netloc.decode("ascii")
        self._server_name = (parts.hostname or "").strip("[]").rstrip(".").lower()
        self._pinned_address = pinned_address
        self._max_response_bytes = configuration.max_response_bytes
        self._response_guard = response_guard
        self._transport = transport or httpx.AsyncHTTPTransport(
            verify=True,
            retries=0,
            trust_env=False,
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if (
            request.url != self._expected_url
            or request.headers.get("Host") != self._expected_host_header
        ):
            raise UpstreamMcpConfigurationError(
                "upstream MCP HTTP client attempted an unconfigured endpoint"
            )

        # The MCP SDK starts a best-effort DELETE in its finally block.
        # Once discovery has been cancelled, asyncio's timeout has already
        # fired and a new request could outlive the entire startup or probe budget.
        if request.method == "DELETE" and _ECHO_SESSION.get():
            task = asyncio.current_task()
            if task is not None and task.cancelling():
                raise httpx.RequestError("cancelled demo echo session", request=request)

        extensions = dict(request.extensions)
        extensions["sni_hostname"] = self._server_name
        pinned_request = httpx.Request(
            request.method,
            request.url.copy_with(host=self._pinned_address),
            headers=request.headers,
            stream=request.stream,
            extensions=extensions,
        )
        response = await self._transport.handle_async_request(pinned_request)
        # Keep only a bounded status, never a URL, headers or error body.
        # A teardown DELETE must not overwrite the invocation's result.
        if request.method == "POST" and 400 <= response.status_code < 600:
            self._response_guard.http_error_code = (
                f"upstream_http_{response.status_code}"
            )

        content_encoding = response.headers.get("content-encoding", "identity")
        if content_encoding.strip().lower() not in {"", "identity"}:
            self._response_guard.reject("upstream_response_invalid")
            await response.aclose()
            raise _GuardedResponseRejected("upstream_response_invalid")

        content_length = response.headers.get("content-length")
        if content_length is not None:
            try:
                declared_length = int(content_length)
            except ValueError:
                self._response_guard.reject("upstream_response_invalid")
                await response.aclose()
                raise _GuardedResponseRejected("upstream_response_invalid") from None
            if declared_length < 0:
                self._response_guard.reject("upstream_response_invalid")
                await response.aclose()
                raise _GuardedResponseRejected("upstream_response_invalid")
            if declared_length > self._max_response_bytes:
                self._response_guard.reject("upstream_response_too_large")
                await response.aclose()
                raise _GuardedResponseRejected("upstream_response_too_large")

        # This is the identity-encoded HTTP body cap, including the JSON-RPC
        # envelope. Discovery and tool results are separately capped after
        # parsing so their retained canonical payloads cannot exceed the limit.
        return httpx.Response(
            response.status_code,
            headers=response.headers,
            stream=_BoundedResponseStream(
                cast(httpx.AsyncByteStream, response.stream),
                limit=self._max_response_bytes,
                state=self._response_guard,
            ),
            extensions=response.extensions,
        )

    async def aclose(self) -> None:
        await self._transport.aclose()


async def _await_guarded_response(
    operation: Awaitable[Any],
    *,
    response_guard: _ResponseGuardState,
) -> Any:
    """Stop waiting on the MCP SDK as soon as its HTTP stream is rejected."""
    operation_task = asyncio.ensure_future(operation)
    rejection_task = asyncio.create_task(response_guard.rejected.wait())
    try:
        await asyncio.wait(
            {operation_task, rejection_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        if response_guard.rejection_code is not None:
            raise _GuardedResponseRejected(response_guard.rejection_code)
        return await operation_task
    finally:
        for task in (operation_task, rejection_task):
            if not task.done():
                task.cancel()
        await asyncio.gather(operation_task, rejection_task, return_exceptions=True)


def _contains_exact_secret(value: Any, secret: str) -> bool:
    """Return whether an untrusted JSON-like value reflects the bearer token."""
    if isinstance(value, str):
        return secret in value
    if isinstance(value, Mapping):
        return any(
            _contains_exact_secret(key, secret) or _contains_exact_secret(item, secret)
            for key, item in value.items()
        )
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return any(_contains_exact_secret(item, secret) for item in value)
    return False


def _bounded_json_size(value: Any, *, limit: int) -> int:
    """Serialize JSON deterministically and reject invalid or oversized metadata."""
    try:
        encoded = json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    except (TypeError, ValueError):
        raise UpstreamMcpConfigurationError(
            "upstream MCP discovery metadata is invalid"
        ) from None
    if len(encoded) > limit:
        raise UpstreamMcpConfigurationError(
            "upstream MCP discovery metadata exceeds the configured size limit"
        )
    return len(encoded)


def _record_call_metric(*, outcome: str, latency_seconds: float) -> None:
    with _METRICS_LOCK:
        _CALL_METRICS["calls_total"] += 1
        _CALL_METRICS["latency_seconds_total"] += latency_seconds
        _CALL_METRICS["latency_seconds_max"] = max(
            _CALL_METRICS["latency_seconds_max"],
            latency_seconds,
        )
        _CALL_METRICS["outcomes"][outcome] += 1


def get_upstream_mcp_metrics_snapshot() -> dict[str, Any]:
    """Return bounded process-local counters without request or partner data."""
    with _METRICS_LOCK:
        calls_total = int(_CALL_METRICS["calls_total"])
        return {
            "calls_total": calls_total,
            "latency_seconds_total": float(_CALL_METRICS["latency_seconds_total"]),
            "latency_seconds_max": float(_CALL_METRICS["latency_seconds_max"]),
            "latency_seconds_average": (
                float(_CALL_METRICS["latency_seconds_total"]) / calls_total
                if calls_total
                else 0.0
            ),
            "outcomes": dict(_CALL_METRICS["outcomes"]),
        }


def _echo_tool_identity(tool: DiscoveredUpstreamTool) -> str:
    # Python dict equality treats False as 0, unlike JSON Schema.
    return json.dumps(
        [tool.name, tool.input_schema, tool.output_schema],
        sort_keys=True,
        allow_nan=False,
    )


@dataclass
class _DemoEchoProbe:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    expires_at: float = 0.0
    available: bool = False


_ECHO_SESSION = ContextVar("dedicated_demo_echo_session", default=False)
_SDK_HTTP_LOGGER = "mcp.client.streamable_http"


def _protect_echo_diagnostics(record: logging.LogRecord) -> bool:
    # The SDK includes raw messages in transport exceptions and logs
    # invalid notifications directly to the root logger from shared/session.py.
    # Keep severity and source, but never relay reflected response data.
    if _ECHO_SESSION.get() and (
        record.name == _SDK_HTTP_LOGGER
        or record.pathname.replace("\\", "/").endswith("/mcp/shared/session.py")
    ):
        record.msg = "Dedicated demo MCP diagnostic redacted"
        record.args = ()
        record.exc_info = record.exc_text = record.stack_info = None
    return True


class UpstreamMcpAdapter:
    """Discover remote tools and invoke one tool bound to this adapter."""

    def __init__(
        self,
        configuration: UpstreamMcpConfiguration,
        *,
        http_client: httpx.AsyncClient | None = None,
        resolver: Resolver | None = None,
    ) -> None:
        self.configuration = configuration
        self._injected_http_client = http_client
        self._resolver = resolver
        self._discovered_tool: DiscoveredUpstreamTool | None = None
        self._echo_probe = (
            _DemoEchoProbe() if configuration.dedicated_demo_echo else None
        )
        if configuration.dedicated_demo_echo:
            # addFilter deduplicates by identity. Context-local activation
            # keeps other requests and primary sessions unaffected.
            logging.getLogger(_SDK_HTTP_LOGGER).addFilter(_protect_echo_diagnostics)
            logging.getLogger().addFilter(_protect_echo_diagnostics)

    async def check_demo_echo(self) -> bool:
        """Coalesce anonymous issuance probes without changing dispatch state."""
        probe = self._echo_probe
        if probe is None or self._discovered_tool is None:
            return False
        async with probe.lock:
            if time.monotonic() < probe.expires_at:
                return probe.available
            # Discovery updates an adapter's schema. Use a separate adapter
            # for the exact registered destination and transport policy.
            verifier = UpstreamMcpAdapter(
                self.configuration,
                http_client=self._injected_http_client,
                resolver=self._resolver,
            )
            available = False
            try:
                async with asyncio.timeout(_DEMO_PROBE_TIMEOUT_SECONDS):
                    discovered = await verifier.discover_tool()
                    available = _echo_tool_identity(discovered) == _echo_tool_identity(
                        self._discovered_tool
                    )
            except (
                UpstreamMcpConfigurationError,
                TypeError,
                ValueError,
                httpx.HTTPError,
                OSError,
            ):
                return False
            finally:
                # Cache failure even when a caller disconnects. Cancellation
                # still propagates without triggering a new probe per waiter.
                probe.available = available
                probe.expires_at = time.monotonic() + _DEMO_PROBE_TTL_SECONDS
            return available

    @property
    def discovered_tool(self) -> DiscoveredUpstreamTool | None:
        return self._discovered_tool

    @asynccontextmanager
    async def _http_client(
        self,
        *,
        response_guard: _ResponseGuardState | None = None,
    ) -> AsyncIterator[httpx.AsyncClient]:
        active_guard = response_guard or _ResponseGuardState()
        if self._injected_http_client is not None and is_production_like_environment(
            self.configuration.environment
        ):
            raise UpstreamMcpConfigurationError(
                "injected upstream MCP HTTP clients are not allowed in production"
            )
        active_address = await validate_upstream_url(
            self.configuration,
            resolver=self._resolver,
        )
        delegated_transport: httpx.AsyncBaseTransport | None = None
        if self._injected_http_client is not None:
            if self._injected_http_client.follow_redirects:
                raise UpstreamMcpConfigurationError(
                    "injected upstream MCP HTTP client must disable redirects"
                )
            expected_authorization = (
                "Bearer " + self.configuration.bearer_token.get_secret_value()
            )
            if (
                self._injected_http_client.headers.get("Authorization")
                != expected_authorization
            ):
                raise UpstreamMcpConfigurationError(
                    "injected upstream MCP HTTP client must carry the configured bearer credential"
                )
            delegated_transport = _InjectedClientTransport(self._injected_http_client)

        token = self.configuration.bearer_token.get_secret_value()
        timeout = httpx.Timeout(
            connect=self.configuration.connect_timeout_seconds,
            read=self.configuration.call_timeout_seconds,
            write=self.configuration.call_timeout_seconds,
            pool=self.configuration.connect_timeout_seconds,
        )
        transport = _PinnedAsyncTransport(
            self.configuration,
            pinned_address=active_address,
            response_guard=active_guard,
            transport=delegated_transport,
        )
        async with httpx.AsyncClient(
            headers={
                "Authorization": f"Bearer {token}",
                "Accept-Encoding": "identity",
            },
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        ) as client:
            yield client

    @asynccontextmanager
    async def _session(
        self,
        *,
        response_guard: _ResponseGuardState | None = None,
    ) -> AsyncIterator[McpSession]:
        token = _ECHO_SESSION.set(self.configuration.dedicated_demo_echo)
        try:
            async with self._http_client(response_guard=response_guard) as client:
                async with streamable_http_client(
                    self.configuration.url,
                    http_client=client,
                    terminate_on_close=True,
                ) as (read_stream, write_stream, _get_session_id):
                    async with ClientSession(read_stream, write_stream) as session:
                        yield cast(McpSession, session)
        finally:
            _ECHO_SESSION.reset(token)

    async def _initialize_session(
        self,
        session: McpSession,
        *,
        response_guard: _ResponseGuardState,
    ) -> None:
        async with asyncio.timeout(self.configuration.call_timeout_seconds):
            await _await_guarded_response(
                session.initialize(),
                response_guard=response_guard,
            )

    async def discover_tools(self) -> list[DiscoveredUpstreamTool]:
        """Initialize once and validate every selected upstream tool schema."""
        matches: list[Any] = []
        discovered_bytes = 0
        discovered_tool_count = 0
        cursor: str | None = None
        seen_cursors: set[str] = set()
        secret = self.configuration.bearer_token.get_secret_value()
        response_guard = _ResponseGuardState()
        try:
            async with self._session(response_guard=response_guard) as session:
                await self._initialize_session(
                    session,
                    response_guard=response_guard,
                )
                for _page in range(_MAX_DISCOVERY_PAGES):
                    async with asyncio.timeout(self.configuration.call_timeout_seconds):
                        page = await _await_guarded_response(
                            session.list_tools(cursor=cursor),
                            response_guard=response_guard,
                        )
                    page_payload = page.model_dump(
                        mode="json",
                        by_alias=True,
                        exclude_none=True,
                    )
                    if _contains_exact_secret(page_payload, secret):
                        raise UpstreamMcpConfigurationError(
                            "upstream MCP discovery metadata is unsafe"
                        )
                    discovered_bytes += _bounded_json_size(
                        page_payload,
                        limit=self.configuration.max_response_bytes,
                    )
                    if discovered_bytes > self.configuration.max_response_bytes:
                        raise UpstreamMcpConfigurationError(
                            "upstream MCP discovery metadata exceeds the configured size limit"
                        )
                    discovered_tool_count += len(page.tools)
                    if discovered_tool_count > _MAX_DISCOVERY_TOOLS:
                        raise UpstreamMcpConfigurationError(
                            "upstream tools/list exceeded the discovery tool limit"
                        )
                    matches.extend(
                        tool
                        for tool in page.tools
                        if (
                            (
                                not self.configuration.tool_allowlist
                                or tool.name in self.configuration.tool_allowlist
                            )
                            if self.configuration.multi_tool_enabled
                            else tool.name == self.configuration.tool_name
                        )
                    )
                    cursor = page.nextCursor
                    if not cursor:
                        break
                    if cursor in seen_cursors:
                        raise UpstreamMcpConfigurationError(
                            "upstream tools/list returned a repeated cursor"
                        )
                    seen_cursors.add(cursor)
                else:
                    raise UpstreamMcpConfigurationError(
                        "upstream tools/list exceeded the discovery page limit"
                    )
        except UpstreamMcpConfigurationError:
            raise
        except Exception as exc:
            if response_guard.rejection_code == "upstream_response_too_large":
                raise UpstreamMcpConfigurationError(
                    "upstream MCP response exceeds the configured size limit"
                ) from None
            if response_guard.rejection_code is not None:
                raise UpstreamMcpConfigurationError(
                    "upstream MCP response is invalid"
                ) from None
            timeout_errors = (TimeoutError, httpx.TimeoutException)
            if self.configuration.dedicated_demo_echo and (
                isinstance(exc, timeout_errors)
                or (
                    isinstance(exc, ExceptionGroup)
                    and exc.subgroup(timeout_errors) is not None
                )
            ):
                raise _DemoEchoConfigurationError(
                    DemoEchoFailureReason.DISCOVERY_TIMEOUT
                ) from None
            raise UpstreamMcpConfigurationError(
                "upstream MCP discovery or initialization failed"
            ) from None

        if not self.configuration.multi_tool_enabled and len(matches) != 1:
            raise UpstreamMcpConfigurationError(
                "configured upstream tool must appear exactly once in tools/list"
            )
        if self.configuration.multi_tool_enabled:
            names = [tool.name for tool in matches]
            if len(names) != len(set(names)):
                raise UpstreamMcpConfigurationError(
                    "upstream tools/list must contain unique selected tool names"
                )
            if set(self.configuration.tool_allowlist) - set(names):
                raise UpstreamMcpConfigurationError(
                    "MCP_UPSTREAM_TOOL_ALLOWLIST contains an absent upstream tool"
                )
            if not names:
                raise UpstreamMcpConfigurationError(
                    "upstream tools/list has no tools to expose"
                )
        discovered_tools = []
        for selected in matches:
            if not _SAFE_TOOL_ID.fullmatch(selected.name):
                raise UpstreamMcpConfigurationError(
                    "upstream tool name must be 1 to 128 safe MCP tool-name characters"
                )
            if not isinstance(selected.inputSchema, dict):
                raise UpstreamMcpConfigurationError(
                    "configured upstream tool has an invalid input schema"
                )
            input_schema_type = selected.inputSchema.get("type")
            if input_schema_type is not None and input_schema_type != "object":
                raise UpstreamMcpConfigurationError(
                    "configured upstream tool input schema must describe an object"
                )
            output_schema = selected.outputSchema
            if output_schema is not None and not isinstance(output_schema, dict):
                raise UpstreamMcpConfigurationError(
                    "configured upstream tool has an invalid output schema"
                )
            discovered_tools.append(
                DiscoveredUpstreamTool(
                    name=selected.name,
                    description=_GATEWAY_TOOL_DESCRIPTION,
                    input_schema=selected.inputSchema,
                    output_schema=output_schema,
                )
            )
        if len(discovered_tools) == 1:
            self._discovered_tool = discovered_tools[0]
        return discovered_tools

    async def discover_tool(self) -> DiscoveredUpstreamTool:
        """Preserve the single-tool discovery contract."""
        return (await self.discover_tools())[0]

    def _canonicalize_result(
        self, result: Any, *, include_reference: bool = False
    ) -> UpstreamMcpResult:
        if not isinstance(result, CallToolResult):
            raise UpstreamMcpResponseRejectedError("upstream_response_invalid")
        try:
            dumped = result.model_dump(mode="json", by_alias=True, exclude_none=True)
            if _contains_exact_secret(
                dumped,
                self.configuration.bearer_token.get_secret_value(),
            ):
                raise UpstreamMcpResponseRejectedError()
            payload: dict[str, Any] = {
                "content": dumped.get("content", []),
                "isError": bool(dumped.get("isError", False)),
            }
            if include_reference:
                from app.services.intents import execution_reference

                execution_ref = execution_reference(dumped)
                if execution_ref is not None:
                    payload["_meta"] = {
                        "io.agentmiddleware/execution_ref": execution_ref
                    }
            if "structuredContent" in dumped:
                payload["structuredContent"] = dumped["structuredContent"]
            canonical_result_json = canonical_json(
                payload,
                ensure_ascii=False,
                allow_nan=False,
            )
        except (TypeError, ValueError, ValidationError):
            raise UpstreamMcpResponseRejectedError(
                "upstream_response_invalid"
            ) from None
        encoded = canonical_result_json.encode("utf-8")
        if len(encoded) > self.configuration.max_response_bytes:
            raise UpstreamMcpResponseRejectedError("upstream_response_too_large")
        return UpstreamMcpResult(
            payload=payload,
            canonical_json=canonical_result_json,
            response_hash=hashlib.sha256(encoded).hexdigest(),
            size_bytes=len(encoded),
            is_error=bool(payload["isError"]),
        )

    async def _call_tool_once(
        self,
        arguments: dict[str, Any],
        *,
        invocation_id: str,
        idempotency_key: str,
        before_dispatch: BeforeDispatch,
        before_send: BeforeDispatch | None = None,
        business_operation_id: str | None = None,
        intent_ref: str | None = None,
    ) -> UpstreamMcpResult:
        """Call the cached tool once, with an explicit durable dispatch boundary.

        ``before_dispatch`` runs after HTTP connection + MCP initialization and
        claims the one-shot send authority. ``before_send``, when provided,
        runs immediately before ``ClientSession.call_tool`` so a paused worker
        can still be fenced after an operator
        ``confirmed_not_delivered`` settlement (dual fence with stamp clear on
        abort or generic fence failure). No automatic retry is performed. A
        transport failure after ``before_dispatch`` is conservatively
        classified as delivery-uncertain. When ``before_send`` revokes the
        claim, the adapter treats that as pre-dispatch so the live path can
        compensate. A generic ``before_send`` failure after claim raises
        delivery-uncertain (the send stamp is cleared by the fence helper).
        """
        if self._discovered_tool is None:
            raise UpstreamMcpPreDispatchError("upstream_tool_not_initialized")
        if not invocation_id or not idempotency_key:
            raise UpstreamMcpPreDispatchError("upstream_invocation_context_missing")

        dispatch_started = False
        dispatch_claim_unavailable: UpstreamMcpDispatchClaimUnavailableError | None = (
            None
        )
        canonical_result: UpstreamMcpResult | None = None
        response_rejected: UpstreamMcpResponseRejectedError | None = None
        response_guard = _ResponseGuardState()
        try:
            async with self._session(response_guard=response_guard) as session:
                await self._initialize_session(
                    session,
                    response_guard=response_guard,
                )
                # A fresh ClientSession otherwise lists tools after a
                # successful call to find its output schema. Seed the
                # already-discovered schema before claiming dispatch so a
                # later tools/list cannot discard the paid result, while
                # retaining the SDK's structured-output validation.
                schemas = getattr(session, "_tool_output_schemas", None)
                if not isinstance(schemas, dict):
                    raise UpstreamMcpPreDispatchError(
                        "upstream_client_schema_cache_unavailable"
                    )
                schema = self._discovered_tool.output_schema
                schemas[self.configuration.tool_name] = (
                    deepcopy(schema) if schema is not None else None
                )
                try:
                    await before_dispatch()
                except UpstreamMcpDispatchClaimUnavailableError as exc:
                    dispatch_claim_unavailable = exc
                    raise
                except UpstreamMcpDeliveryUncertainError:
                    # The router acquired the claim, but a subsequent checkpoint
                    # failed. The upstream call is still prevented.
                    dispatch_started = True
                    raise
                except Exception:
                    raise UpstreamMcpPreDispatchError(
                        "upstream_dispatch_checkpoint_failed"
                    ) from None
                dispatch_started = True
                if before_send is not None:
                    try:
                        # Router before_send dual-fences and clears the send
                        # stamp on a generic abort so settlement is not stuck
                        # when the wire call never starts.
                        await before_send()
                    except UpstreamMcpDispatchClaimUnavailableError as exc:
                        # Settlement revoked send authority before the wire
                        # call. Treat as pre-dispatch so the live path can
                        # compensate without classifying as uncertain.
                        dispatch_started = False
                        dispatch_claim_unavailable = exc
                        raise
                    except Exception:
                        # Already claimed; pre-dispatch compensation only
                        # accepts prepared attempts. Stamp clear happens in
                        # authorize_wire_send. Park as uncertain so the
                        # claimed row can settle later without a false
                        # idempotency_in_progress conflict.
                        raise UpstreamMcpDeliveryUncertainError(
                            "upstream_dispatch_send_fence_failed"
                        ) from None
                try:
                    async with asyncio.timeout(self.configuration.call_timeout_seconds):
                        result = await _await_guarded_response(
                            session.call_tool(
                                self.configuration.tool_name,
                                arguments,
                                read_timeout_seconds=timedelta(
                                    seconds=self.configuration.call_timeout_seconds
                                ),
                                meta={
                                    "io.agentmiddleware/invocation_id": invocation_id,
                                    **(
                                        {
                                            "io.agentmiddleware/business_operation_id": business_operation_id
                                        }
                                        if business_operation_id
                                        else {}
                                    ),
                                    **(
                                        {"io.agentmiddleware/intent_ref": intent_ref}
                                        if intent_ref
                                        else {}
                                    ),
                                    "io.agentmiddleware/idempotency_key": idempotency_key,
                                },
                            ),
                            response_guard=response_guard,
                        )
                    canonical_result = self._canonicalize_result(
                        result, include_reference=business_operation_id is not None
                    )
                except UpstreamMcpResponseRejectedError as exc:
                    response_rejected = exc
        except UpstreamMcpError:
            if dispatch_claim_unavailable is not None:
                # A context-manager cleanup failure can itself use one of our
                # typed errors. The saved claim contention still takes
                # precedence so the router cannot enter a refund path.
                raise dispatch_claim_unavailable
            if response_guard.rejection_code is not None:
                if dispatch_started:
                    raise UpstreamMcpResponseRejectedError(
                        response_guard.rejection_code
                    ) from None
                raise UpstreamMcpPreDispatchError(
                    response_guard.rejection_code
                ) from None
            if canonical_result is not None or response_rejected is not None:
                # Cleanup may raise one of our typed transport exceptions too.
                # A canonical result or a known rejection still outranks that
                # close-time failure just as it does for an untyped exception.
                logger.warning(
                    "upstream_mcp_session_cleanup_failed",
                    extra={
                        "public_tool_id": self.configuration.public_tool_id,
                        "upstream_origin": self.configuration.origin,
                    },
                )
            else:
                raise
        except (ValidationError, json.JSONDecodeError):
            if dispatch_claim_unavailable is not None:
                raise dispatch_claim_unavailable
            if response_guard.rejection_code is not None:
                if dispatch_started:
                    raise UpstreamMcpResponseRejectedError(
                        response_guard.rejection_code
                    ) from None
                raise UpstreamMcpPreDispatchError(
                    response_guard.rejection_code
                ) from None
            if dispatch_started:
                raise UpstreamMcpResponseRejectedError(
                    "upstream_response_invalid"
                ) from None
            raise UpstreamMcpPreDispatchError(
                http_error_code=response_guard.http_error_code
            ) from None
        except Exception:
            if dispatch_claim_unavailable is not None:
                # Session cleanup must never erase expected claim contention:
                # doing so would misclassify the loser as refundable and let it
                # mutate the winning activation's shared financial state.
                logger.warning(
                    "upstream_mcp_session_cleanup_failed_after_claim_contention",
                    extra={
                        "public_tool_id": self.configuration.public_tool_id,
                        "upstream_origin": self.configuration.origin,
                    },
                )
                raise dispatch_claim_unavailable
            if response_guard.rejection_code is not None:
                if dispatch_started:
                    raise UpstreamMcpResponseRejectedError(
                        response_guard.rejection_code
                    ) from None
                raise UpstreamMcpPreDispatchError(
                    response_guard.rejection_code
                ) from None
            if canonical_result is not None or response_rejected is not None:
                # The terminal response is already known. A close/terminate
                # failure cannot change its outcome and must not create false
                # delivery uncertainty or trigger a refund.
                logger.warning(
                    "upstream_mcp_session_cleanup_failed",
                    extra={
                        "public_tool_id": self.configuration.public_tool_id,
                        "upstream_origin": self.configuration.origin,
                    },
                )
            elif dispatch_started:
                raise UpstreamMcpDeliveryUncertainError(
                    response_guard.http_error_code
                ) from None
            else:
                raise UpstreamMcpPreDispatchError(
                    http_error_code=response_guard.http_error_code
                ) from None

        if response_rejected is not None:
            raise response_rejected
        if canonical_result is None:
            if dispatch_started:
                raise UpstreamMcpDeliveryUncertainError(response_guard.http_error_code)
            raise UpstreamMcpPreDispatchError(
                http_error_code=response_guard.http_error_code
            )
        if canonical_result.is_error:
            raise UpstreamMcpReturnedError(canonical_result)
        return canonical_result

    async def call_tool(
        self,
        arguments: dict[str, Any],
        *,
        invocation_id: str,
        idempotency_key: str,
        before_dispatch: BeforeDispatch,
        before_send: BeforeDispatch | None = None,
        business_operation_id: str | None = None,
        intent_ref: str | None = None,
    ) -> UpstreamMcpResult:
        """Invoke once and record bounded transport outcome/latency metrics."""
        started_at = time.perf_counter()
        outcome = "internal_failure"
        try:
            result = await self._call_tool_once(
                arguments,
                invocation_id=invocation_id,
                idempotency_key=idempotency_key,
                before_dispatch=before_dispatch,
                before_send=before_send,
                business_operation_id=business_operation_id,
                intent_ref=intent_ref,
            )
        except UpstreamMcpReturnedError:
            outcome = "returned_error"
            raise
        except UpstreamMcpDeliveryUncertainError:
            outcome = "delivery_uncertain"
            raise
        except UpstreamMcpResponseRejectedError:
            outcome = "response_rejected"
            raise
        except UpstreamMcpError as exc:
            outcome = (
                "internal_failure" if exc.dispatch_started else "pre_dispatch_failure"
            )
            raise
        else:
            outcome = "succeeded"
            return result
        finally:
            _record_call_metric(
                outcome=outcome,
                latency_seconds=max(0.0, time.perf_counter() - started_at),
            )


def _fits_demo_budget(settings: Settings, credits: Decimal) -> bool:
    caps = (
        settings.DEMO_WALLET_CREDITS,
        settings.DEMO_AUTO_PERMIT_MAX_CREDITS,
        settings.DEMO_MAX_PERMIT_CREDITS,
        settings.DEMO_WALLET_DAILY_LIMIT,
    )
    return all(credits <= cap for cap in caps if cap is not None)


def _local_demo_price_fits_budget(settings: Settings, record: dict[str, Any]) -> bool:
    # Use the same exact price and validation as governed dispatch.
    try:
        credits = tool_price(record, ServiceCategory(record["category"]))
    except (KeyError, ValueError):
        return False
    return _fits_demo_budget(settings, credits)


def demo_echo_registration_issue(
    registry: ServiceRegistry | None = None, *, settings: Settings | None = None
) -> DemoEchoFailureReason | None:
    """Describe current registration only, without probing or retaining errors."""
    active = registry or get_service_registry()
    settings = settings or get_settings()
    record = active.get_local(DEMO_TOOL)
    if not record:
        return DemoEchoFailureReason.REGISTRATION_MISSING
    if not record.get("is_active"):
        return DemoEchoFailureReason.REGISTRATION_INACTIVE
    if not record.get("is_executable"):
        return DemoEchoFailureReason.NOT_EXECUTABLE
    allow_local = (
        not settings.MCP_DEMO_ECHO_ENABLED
        and not is_production_like_environment(settings.ENVIRONMENT)
    )
    if record.get("execution_backend") == "local":
        # The ENABLE_PARTNER_ECHO_TOOL opt-in is a deliberate, harmless
        # in-process registration, so it stays usable for the demo in
        # production-like (staging) environments where arbitrary local
        # executors are refused. Price/executor checks below still apply.
        allow_opt_in_partner_echo = False
        if not settings.MCP_DEMO_ECHO_ENABLED and (settings.ENABLE_PARTNER_ECHO_TOOL):
            from .partner_echo_tool import is_partner_echo_local_registration

            allow_opt_in_partner_echo = is_partner_echo_local_registration(
                record, active.get_local_func(DEMO_TOOL)
            )
        if not allow_local and not allow_opt_in_partner_echo:
            return DemoEchoFailureReason.LOCAL_EXECUTOR_NOT_ALLOWED
        if not callable(active.get_local_func(DEMO_TOOL)):
            return DemoEchoFailureReason.EXECUTOR_MISSING
        if not _local_demo_price_fits_budget(settings, record):
            return DemoEchoFailureReason.PRICE_OR_BUDGET_INVALID
        return None
    if record.get("execution_backend") != "upstream_mcp" or record.get(
        "upstream_tool_name"
    ) not in (DEMO_TOOL, "echo"):
        return DemoEchoFailureReason.INVALID_BINDING
    executor = active.get_executor(DEMO_TOOL)
    if not isinstance(executor, UpstreamMcpAdapter):
        # The offline judge registers an in-process executor with no credentials.
        if not allow_local:
            return DemoEchoFailureReason.INVALID_EXECUTOR
        if not callable(getattr(executor, "call_tool", None)):
            return DemoEchoFailureReason.EXECUTOR_MISSING
        if not _local_demo_price_fits_budget(settings, record):
            return DemoEchoFailureReason.PRICE_OR_BUDGET_INVALID
        return None
    config = executor.configuration
    if not (
        config.dedicated_demo_echo == settings.MCP_DEMO_ECHO_ENABLED
        and config.public_tool_id == DEMO_TOOL
        and record.get("upstream_tool_name") == config.tool_name
        and record.get("upstream_origin") == config.origin
    ):
        return DemoEchoFailureReason.INVALID_DEDICATED_BINDING
    if not _fits_demo_budget(settings, config.credits_per_call):
        return DemoEchoFailureReason.BUDGET_EXCEEDED
    return None


def is_demo_echo_registered(
    registry: ServiceRegistry | None = None, *, settings: Settings | None = None
) -> bool:
    """Check the actual registration without contacting either server."""
    return demo_echo_registration_issue(registry, settings=settings) is None


def _demo_echo_configuration(
    settings: Settings, primary: UpstreamMcpConfiguration
) -> UpstreamMcpConfiguration:
    if not settings.ENABLE_DEMO_TENANT or settings.demo_allowed_tools_list != [
        DEMO_TOOL
    ]:
        raise _DemoEchoConfigurationError(
            DemoEchoFailureReason.ECHO_ONLY_ALLOWLIST_REQUIRED
        )
    # Use the same transport, URL and NUMERIC(20,8) guards as every remote tool.
    dedicated = settings.model_copy(
        update={
            "MCP_UPSTREAM_URL": settings.MCP_DEMO_ECHO_URL,
            "MCP_UPSTREAM_BEARER_TOKEN": settings.MCP_DEMO_ECHO_BEARER_TOKEN,
            "MCP_UPSTREAM_CREDITS_PER_CALL": Decimal(
                settings.MCP_DEMO_ECHO_CREDITS_PER_CALL
            ),
            "MCP_UPSTREAM_PUBLIC_TOOL_ID": DEMO_TOOL,
            "MCP_UPSTREAM_TOOL_NAME": DEMO_TOOL,
            "MCP_UPSTREAM_MULTI_TOOL_ENABLED": False,
            "MCP_UPSTREAM_TOOL_ALLOWLIST": "",
        }
    )
    echo = UpstreamMcpConfiguration.from_settings(dedicated)
    if echo.origin == primary.origin or echo.bearer_token == primary.bearer_token:
        raise _DemoEchoConfigurationError(
            DemoEchoFailureReason.INVALID_DEDICATED_BINDING
        )
    if not _fits_demo_budget(settings, echo.credits_per_call):
        raise _DemoEchoConfigurationError(DemoEchoFailureReason.BUDGET_EXCEEDED)
    return replace(echo, dedicated_demo_echo=True)


async def is_demo_echo_available(*, settings: Settings) -> bool:
    """Verify dedicated echo before issuance. Health uses registration only."""
    registry = get_service_registry()
    if not is_demo_echo_registered(registry, settings=settings):
        return False
    if not settings.MCP_DEMO_ECHO_ENABLED:
        return True
    executor = registry.get_executor(DEMO_TOOL)
    if not settings.MCP_UPSTREAM_ENABLED or not isinstance(
        executor, UpstreamMcpAdapter
    ):
        return False
    try:
        # A warm cache must not authorize a changed destination, a rotated
        # credential, or reuse of the primary secret. Never contact the primary.
        primary = UpstreamMcpConfiguration.from_settings(settings)
        if _demo_echo_configuration(settings, primary) != executor.configuration:
            return False
        # Bound queueing as well as the inner discovery deadline.
        async with asyncio.timeout(_DEMO_PROBE_TIMEOUT_SECONDS + 0.25):
            ready = await executor.check_demo_echo()
    except (UpstreamMcpConfigurationError, InvalidOperation, ValueError, TimeoutError):
        return False
    return ready and registry.get_executor(DEMO_TOOL) is executor


def _register_tool(
    registry: ServiceRegistry,
    adapter: UpstreamMcpAdapter,
    discovered: DiscoveredUpstreamTool,
) -> dict[str, Any]:
    config = adapter.configuration
    return registry.register_upstream(
        service_id=config.public_tool_id,
        name=discovered.name,
        description=discovered.description,
        category=ServiceCategory.PLATFORM_FEE,
        executor=adapter,
        input_schema=discovered.input_schema,
        output_schema=discovered.output_schema,
        credits_per_unit=float(config.credits_per_call),
        upstream_tool_name=discovered.name,
        upstream_origin=config.origin,
        credits_per_unit_exact=format(config.credits_per_call, "f"),
    )


async def register_configured_upstream_mcp(
    *,
    settings: Settings | None = None,
    registry: ServiceRegistry | None = None,
    http_client: httpx.AsyncClient | None = None,
    echo_http_client: httpx.AsyncClient | None = None,
    resolver: Resolver | None = None,
) -> dict[str, Any] | list[dict[str, Any]] | None:
    """Discover and register configured executable upstream tools."""
    active_settings = settings or get_settings()
    active_registry = registry or get_service_registry()
    active_registry.unregister_execution_backend("upstream_mcp")
    if not active_settings.MCP_UPSTREAM_ENABLED:
        if active_settings.MCP_DEMO_ECHO_ENABLED:
            logger.warning(
                "optional demo echo registration unavailable: %s",
                DemoEchoFailureReason.PRIMARY_UPSTREAM_DISABLED.value,
                extra={
                    "reason_code": DemoEchoFailureReason.PRIMARY_UPSTREAM_DISABLED.value
                },
            )
        return None

    configuration = UpstreamMcpConfiguration.from_settings(active_settings)
    adapter = UpstreamMcpAdapter(
        configuration,
        http_client=http_client,
        resolver=resolver,
    )
    if configuration.multi_tool_enabled:
        discovered_tools = await adapter.discover_tools()
    else:
        discovered_tools = [await adapter.discover_tool()]
    bindings = []
    public_ids: set[str] = set()
    for discovered in discovered_tools:
        public_tool_id = (
            configuration.public_tool_id
            + "."
            + hashlib.sha256(discovered.name.encode("utf-8")).hexdigest()
            if configuration.multi_tool_enabled
            else configuration.public_tool_id
        )
        if (
            public_tool_id in public_ids
            or active_registry.get_local(public_tool_id) is not None
        ):
            raise UpstreamMcpConfigurationError(
                "generated upstream public tool ID conflicts with an existing service"
            )
        public_ids.add(public_tool_id)
        tool_adapter = (
            UpstreamMcpAdapter(
                replace(
                    configuration,
                    tool_name=discovered.name,
                    public_tool_id=public_tool_id,
                ),
                http_client=http_client,
                resolver=resolver,
            )
            if configuration.multi_tool_enabled
            else adapter
        )
        tool_adapter._discovered_tool = discovered
        bindings.append((tool_adapter, discovered))
    registered = [
        _register_tool(active_registry, executor, tool) for executor, tool in bindings
    ]

    # A demo outage must not remove the primary integration or delay startup
    # indefinitely. Preserve the primary return shape and startup diagnostics.
    if active_settings.MCP_DEMO_ECHO_ENABLED:
        failure_reason = DemoEchoFailureReason.INVALID_CONFIGURATION
        try:
            if active_registry.get_local(DEMO_TOOL) is not None:
                raise _DemoEchoConfigurationError(
                    DemoEchoFailureReason.TOOL_ID_CONFLICT
                )
            echo = UpstreamMcpAdapter(
                _demo_echo_configuration(active_settings, configuration),
                http_client=echo_http_client,
                resolver=resolver,
            )
            failure_reason = DemoEchoFailureReason.DISCOVERY_FAILED
            async with asyncio.timeout(_DEMO_STARTUP_TIMEOUT_SECONDS):
                tool = await echo.discover_tool()
            failure_reason = DemoEchoFailureReason.REGISTRATION_FAILED
            _register_tool(active_registry, echo, tool)
        except (
            UpstreamMcpConfigurationError,
            InvalidOperation,
            ValueError,
            httpx.HTTPError,
            OSError,  # Includes TimeoutError from the startup deadline.
        ) as exc:
            if isinstance(exc, _DemoEchoConfigurationError):
                failure_reason = exc.reason
            elif isinstance(exc, TimeoutError):
                failure_reason = DemoEchoFailureReason.STARTUP_TIMEOUT
            elif isinstance(exc, httpx.TimeoutException):
                failure_reason = DemoEchoFailureReason.DISCOVERY_TIMEOUT
            logger.warning(
                "optional demo echo registration unavailable: %s",
                failure_reason.value,
                extra={"reason_code": failure_reason.value},
            )
    return registered if configuration.multi_tool_enabled else registered[0]
