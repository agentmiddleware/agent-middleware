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

from ..core.config import McpUpstreamSettings, Settings, get_settings
from ..core.runtime_degradation import (
    clear_upstream_mcp_tool_unavailable,
    mark_upstream_mcp_tool_unavailable,
)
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


class UpstreamMcpToolCardinalityError(UpstreamMcpConfigurationError):
    """The configured upstream tool is missing from or duplicated in tools/list."""

    def __init__(self, detail: str, *, match_count: int) -> None:
        super().__init__(detail)
        self.match_count = match_count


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
    # Operator label for a named MCP_UPSTREAMS entry; empty for the legacy
    # MCP_UPSTREAM_* slot. Used only in logs and configuration errors.
    name: str = ""
    # Bearer tokens of the OTHER configured upstreams. This upstream's
    # discovery metadata and results are screened for them alongside its
    # own token, so one upstream cannot reflect another upstream's
    # credential through the gateway. Empty unless several upstreams are
    # configured; attached by build_upstream_configurations().
    peer_bearer_tokens: tuple[SecretStr, ...] = field(default=(), repr=False)

    @property
    def url_label(self) -> str:
        """Field label for this upstream's URL in operator-facing errors."""
        if not self.name:
            return "MCP_UPSTREAM_URL"
        return f"upstream '{self.name}' url"

    @classmethod
    def from_settings(cls, settings: Settings) -> UpstreamMcpConfiguration:
        """Build validated non-network configuration from application settings."""
        return cls._from_values(
            environment=settings.ENVIRONMENT,
            url=settings.MCP_UPSTREAM_URL,
            tool_name=settings.MCP_UPSTREAM_TOOL_NAME,
            public_tool_id=settings.MCP_UPSTREAM_PUBLIC_TOOL_ID,
            bearer_token=settings.MCP_UPSTREAM_BEARER_TOKEN,
            credits_per_call=settings.MCP_UPSTREAM_CREDITS_PER_CALL,
            connect_timeout_seconds=settings.MCP_UPSTREAM_CONNECT_TIMEOUT_SECONDS,
            call_timeout_seconds=settings.MCP_UPSTREAM_CALL_TIMEOUT_SECONDS,
            max_response_bytes=settings.MCP_UPSTREAM_MAX_RESPONSE_BYTES,
            multi_tool_enabled=settings.MCP_UPSTREAM_MULTI_TOOL_ENABLED,
            tool_allowlist=settings.MCP_UPSTREAM_TOOL_ALLOWLIST,
            name="",
            label=lambda field_name: f"MCP_UPSTREAM_{field_name}",
        )

    @classmethod
    def from_named_settings(
        cls, spec: McpUpstreamSettings, *, environment: str
    ) -> UpstreamMcpConfiguration:
        """Build validated non-network configuration for one named upstream."""
        return cls._from_values(
            environment=environment,
            url=spec.url,
            tool_name=spec.tool_name,
            public_tool_id=spec.public_tool_id,
            bearer_token=spec.bearer_token,
            credits_per_call=spec.credits_per_call,
            connect_timeout_seconds=spec.connect_timeout_seconds,
            call_timeout_seconds=spec.call_timeout_seconds,
            max_response_bytes=spec.max_response_bytes,
            multi_tool_enabled=spec.multi_tool_enabled,
            tool_allowlist=spec.tool_allowlist,
            name=spec.name,
            label=lambda field_name: f"upstream '{spec.name}' {field_name.lower()}",
        )

    @classmethod
    def _from_values(
        cls,
        *,
        environment: str,
        url: str,
        tool_name: str,
        public_tool_id: str,
        bearer_token: SecretStr,
        credits_per_call: Decimal,
        connect_timeout_seconds: float,
        call_timeout_seconds: float,
        max_response_bytes: int,
        multi_tool_enabled: bool,
        tool_allowlist: str,
        name: str,
        label: Callable[[str], str],
    ) -> UpstreamMcpConfiguration:
        """Validate one upstream's raw values into a configuration.

        ``label`` renders a field's operator-facing name so the legacy slot
        keeps its exact ``MCP_UPSTREAM_*`` error text while a named upstream
        is identified by its ``MCP_UPSTREAMS`` name.
        """
        required_strings = {
            label("URL"): url,
            label("PUBLIC_TOOL_ID"): public_tool_id,
        }
        if not multi_tool_enabled:
            required_strings[label("TOOL_NAME")] = tool_name
        missing = sorted(n for n, value in required_strings.items() if not value)
        token = bearer_token.get_secret_value()
        if not token:
            missing.append(label("BEARER_TOKEN"))
        if missing:
            raise UpstreamMcpConfigurationError(
                "missing required settings: " + ", ".join(missing)
            )

        if token != token.strip() or any(ord(char) < 32 for char in token):
            raise UpstreamMcpConfigurationError(
                f"{label('BEARER_TOKEN')} contains surrounding whitespace or "
                "control characters"
            )

        public_configuration = (
            url,
            tool_name,
            public_tool_id,
            tool_allowlist,
            _GATEWAY_TOOL_DESCRIPTION,
        )
        if any(token in value for value in public_configuration):
            raise UpstreamMcpConfigurationError(
                f"{label('BEARER_TOKEN')} must differ from public upstream "
                "configuration"
            )

        for field_name, tool_id in (
            *((("TOOL_NAME", tool_name),) if tool_name else ()),
            ("PUBLIC_TOOL_ID", public_tool_id),
        ):
            if not _SAFE_TOOL_ID.fullmatch(tool_id):
                raise UpstreamMcpConfigurationError(
                    f"{label(field_name)} must use only the MCP tool-name "
                    "characters A-Z, a-z, 0-9, _, -, and ."
                )
        if multi_tool_enabled and tool_name:
            raise UpstreamMcpConfigurationError(
                f"{label('TOOL_NAME')} must be empty in multi-tool mode"
            )
        if multi_tool_enabled and len(public_tool_id) > 63:
            raise UpstreamMcpConfigurationError(
                f"{label('PUBLIC_TOOL_ID')} prefix must be at most 63 characters"
            )
        if not multi_tool_enabled and tool_allowlist:
            raise UpstreamMcpConfigurationError(
                f"{label('TOOL_ALLOWLIST')} requires multi-tool mode"
            )
        allowlist = tuple(
            item.strip() for item in tool_allowlist.split(",") if item.strip()
        )
        if tool_allowlist and not allowlist:
            raise UpstreamMcpConfigurationError(
                f"{label('TOOL_ALLOWLIST')} must name at least one tool when set"
            )
        if len(allowlist) != len(set(allowlist)) or any(
            any(ord(char) < 32 for char in item) for item in allowlist
        ):
            raise UpstreamMcpConfigurationError(
                f"{label('TOOL_ALLOWLIST')} contains duplicate or invalid tool names"
            )

        credits = credits_per_call
        if not credits.is_finite() or credits <= 0:
            raise UpstreamMcpConfigurationError(
                f"{label('CREDITS_PER_CALL')} must be finite and greater than zero"
            )
        if credits > _MAX_NUMERIC_20_8:
            raise UpstreamMcpConfigurationError(
                f"{label('CREDITS_PER_CALL')} must fit NUMERIC(20,8)"
            )
        try:
            with localcontext() as context:
                context.prec = 64
                quantized_credits = credits.quantize(_CREDITS_QUANTUM)
        except InvalidOperation:
            raise UpstreamMcpConfigurationError(
                f"{label('CREDITS_PER_CALL')} must fit NUMERIC(20,8)"
            ) from None
        if quantized_credits != credits:
            raise UpstreamMcpConfigurationError(
                f"{label('CREDITS_PER_CALL')} must use at most 8 decimal places"
            )
        if (
            not math.isfinite(connect_timeout_seconds)
            or connect_timeout_seconds <= 0
            or connect_timeout_seconds > MAX_UPSTREAM_CONNECT_TIMEOUT_SECONDS
        ):
            raise UpstreamMcpConfigurationError(
                f"{label('CONNECT_TIMEOUT_SECONDS')} must be finite, greater "
                f"than zero, and no greater than "
                f"{MAX_UPSTREAM_CONNECT_TIMEOUT_SECONDS} seconds"
            )
        if (
            not math.isfinite(call_timeout_seconds)
            or call_timeout_seconds <= 0
            or call_timeout_seconds > MAX_UPSTREAM_CALL_TIMEOUT_SECONDS
        ):
            raise UpstreamMcpConfigurationError(
                f"{label('CALL_TIMEOUT_SECONDS')} must be finite, greater "
                f"than zero, and no greater than "
                f"{MAX_UPSTREAM_CALL_TIMEOUT_SECONDS} seconds"
            )
        if max_response_bytes <= 0:
            raise UpstreamMcpConfigurationError(
                f"{label('MAX_RESPONSE_BYTES')} must be greater than zero"
            )
        if not math.isfinite(float(credits)):
            raise UpstreamMcpConfigurationError(
                f"{label('CREDITS_PER_CALL')} is too large"
            )

        parts = _parse_url_shape(url, label=label("URL"))
        return cls(
            url=url,
            origin=_sanitized_origin(parts),
            tool_name=tool_name,
            public_tool_id=public_tool_id,
            bearer_token=bearer_token,
            credits_per_call=quantized_credits,
            connect_timeout_seconds=connect_timeout_seconds,
            call_timeout_seconds=call_timeout_seconds,
            max_response_bytes=max_response_bytes,
            environment=environment,
            multi_tool_enabled=multi_tool_enabled,
            tool_allowlist=allowlist,
            name=name,
        )


def _parse_url_shape(url: str, *, label: str = "MCP_UPSTREAM_URL") -> SplitResult:
    if not url or url != url.strip() or any(ord(char) < 32 for char in url):
        raise UpstreamMcpConfigurationError(
            f"{label} must be a non-empty URL without whitespace or control characters"
        )
    if "?" in url:
        raise UpstreamMcpConfigurationError(f"{label} must not contain a query")
    if "#" in url:
        raise UpstreamMcpConfigurationError(f"{label} must not contain a fragment")
    try:
        parts = urlsplit(url)
        # Accessing ``port`` validates malformed/out-of-range port text.
        _ = parts.port
    except ValueError as exc:
        raise UpstreamMcpConfigurationError(f"{label} is malformed") from exc
    if parts.scheme.lower() not in {"http", "https"}:
        raise UpstreamMcpConfigurationError(f"{label} must use http or https")
    if not parts.hostname:
        raise UpstreamMcpConfigurationError(f"{label} must include a host")
    if parts.username is not None or parts.password is not None:
        raise UpstreamMcpConfigurationError(
            f"{label} must not contain embedded credentials"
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
    label = configuration.url_label
    parts = _parse_url_shape(configuration.url, label=label)
    host = (parts.hostname or "").strip("[]").rstrip(".").lower()
    if host in _BLOCKED_HOSTNAMES or host.endswith(_BLOCKED_HOST_SUFFIXES):
        raise UpstreamMcpConfigurationError(
            f"{label} host is reserved for internal infrastructure"
        )

    literal: ipaddress.IPv4Address | ipaddress.IPv6Address | None
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
        if is_ambiguous_ipv4_literal(host):
            raise UpstreamMcpConfigurationError(
                f"{label} must not use an ambiguous numeric host"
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
        except UpstreamMcpConfigurationError as exc:
            if exc.detail == "MCP_UPSTREAM_URL host could not be resolved":
                # The default resolver only knows the legacy label; restate
                # its failure under this configuration's own label.
                raise UpstreamMcpConfigurationError(
                    f"{label} host could not be resolved"
                ) from None
            raise
        except Exception:
            raise UpstreamMcpConfigurationError(
                f"{label} host could not be resolved"
            ) from None

    if not addresses:
        raise UpstreamMcpConfigurationError(f"{label} host resolved to no addresses")

    parsed_addresses: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for address in addresses:
        try:
            parsed_addresses.append(ipaddress.ip_address(address))
        except ValueError as exc:
            raise UpstreamMcpConfigurationError(
                f"{label} resolution returned an invalid address"
            ) from exc

    local_environment = not is_production_like_environment(configuration.environment)
    loopback_exception = (
        local_environment
        and explicit_loopback
        and all(address.is_loopback for address in parsed_addresses)
    )
    if parts.scheme.lower() == "http" and not loopback_exception:
        raise UpstreamMcpConfigurationError(
            f"{label} must use https except for loopback local/test servers"
        )
    # is_global alone admits multicast, site-local fec0::/10, and IPv6
    # literals that embed a private IPv4 (compatible, translated, NAT64).
    # address_is_blocked is the same predicate the outbound URL guard uses.
    if not loopback_exception and any(
        address_is_blocked(address) for address in parsed_addresses
    ):
        raise UpstreamMcpConfigurationError(
            f"{label} must not resolve to private, loopback, link-local, "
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
        parts = _parse_url_shape(configuration.url, label=configuration.url_label)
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

    def _screened_secrets(self) -> tuple[str, ...]:
        """Tokens screened out of this upstream's payloads.

        The adapter's own bearer token plus every peer upstream's token:
        a payload from one upstream must never surface another upstream's
        credential through the gateway.
        """
        configuration = self.configuration
        return (
            configuration.bearer_token.get_secret_value(),
            *(token.get_secret_value() for token in configuration.peer_bearer_tokens),
        )

    async def discover_tools(self) -> list[DiscoveredUpstreamTool]:
        """Initialize once and validate every selected upstream tool schema."""
        matches: list[Any] = []
        discovered_bytes = 0
        discovered_tool_count = 0
        cursor: str | None = None
        seen_cursors: set[str] = set()
        secrets = self._screened_secrets()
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
                    if any(
                        _contains_exact_secret(page_payload, secret)
                        for secret in secrets
                    ):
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
            raise UpstreamMcpToolCardinalityError(
                "configured upstream tool must appear exactly once in tools/list",
                match_count=len(matches),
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
            if any(
                _contains_exact_secret(dumped, secret)
                for secret in self._screened_secrets()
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
        business_operation_id: str | None = None,
        intent_ref: str | None = None,
    ) -> UpstreamMcpResult:
        """Call the cached tool once, with an explicit durable dispatch boundary.

        ``before_dispatch`` runs after HTTP connection + MCP initialization and
        immediately before ``ClientSession.call_tool``. No automatic retry is
        performed. A transport failure after that callback is conservatively
        classified as delivery-uncertain.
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
                except Exception:
                    raise UpstreamMcpPreDispatchError(
                        "upstream_dispatch_checkpoint_failed"
                    ) from None
                dispatch_started = True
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
                **({"intent_ref": intent_ref} if intent_ref else {}),
                **(
                    {"business_operation_id": business_operation_id}
                    if business_operation_id
                    else {}
                ),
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
    settings: Settings,
    primary: UpstreamMcpConfiguration,
    governed: Sequence[UpstreamMcpConfiguration] | None = None,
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
    # The demo binding must be dedicated against EVERY governed upstream,
    # not just the legacy primary: governed upstreams are origin-unique
    # among themselves (dispatch status lookups are keyed by origin), and
    # the demo echo is one more governed destination. Callers that hold
    # the configurations they registered pass them in; the availability
    # probe rebuilds the same set from settings.
    if governed is None:
        governed_configurations, _ = build_upstream_configurations(settings)
    else:
        governed_configurations = list(governed)
    if primary not in governed_configurations:
        governed_configurations.insert(0, primary)
    for configuration in governed_configurations:
        if (
            echo.origin == configuration.origin
            or echo.bearer_token == configuration.bearer_token
        ):
            raise _DemoEchoConfigurationError(
                DemoEchoFailureReason.INVALID_DEDICATED_BINDING
            )
    if not _fits_demo_budget(settings, echo.credits_per_call):
        raise _DemoEchoConfigurationError(DemoEchoFailureReason.BUDGET_EXCEEDED)
    # Peer screening is symmetric: the demo adapter screens governed
    # tokens out of its payloads, just as governed adapters screen the
    # demo token out of theirs (see _attach_demo_peer_token).
    peer_tokens: list[SecretStr] = []
    seen_token_values: set[str] = set()
    for configuration in governed_configurations:
        value = configuration.bearer_token.get_secret_value()
        if value not in seen_token_values:
            seen_token_values.add(value)
            peer_tokens.append(configuration.bearer_token)
    return replace(
        echo, dedicated_demo_echo=True, peer_bearer_tokens=tuple(peer_tokens)
    )


def _attach_demo_peer_token(
    configurations: list[UpstreamMcpConfiguration], settings: Settings
) -> list[UpstreamMcpConfiguration]:
    """Add the demo echo token to each governed configuration's peer list.

    Peer-token screening then rejects a governed result that echoes the
    demo credential, matching the screening governed upstreams already
    apply to each other's tokens.
    """
    token = settings.MCP_DEMO_ECHO_BEARER_TOKEN
    value = token.get_secret_value()
    if not value:
        return configurations
    updated: list[UpstreamMcpConfiguration] = []
    for configuration in configurations:
        peer_values = {
            peer.get_secret_value() for peer in configuration.peer_bearer_tokens
        }
        if (
            value == configuration.bearer_token.get_secret_value()
            or value in peer_values
        ):
            updated.append(configuration)
        else:
            updated.append(
                replace(
                    configuration,
                    peer_bearer_tokens=(*configuration.peer_bearer_tokens, token),
                )
            )
    return updated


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


_UPSTREAM_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")


class _UpstreamEntryError(ValueError):
    """One raw ``MCP_UPSTREAMS`` entry failed schema validation.

    The detail names the failing fields and error kinds only; it never
    carries the entry's values, which may include a bearer token.
    """

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


def _validate_upstream_entry(raw: Any) -> McpUpstreamSettings:
    """Validate one raw ``MCP_UPSTREAMS`` entry against the entry schema.

    ``Settings`` stores entries raw so that one malformed entry cannot
    abort settings construction; this is where each entry is checked, so
    the failure can be scoped to that entry alone.
    """
    if isinstance(raw, McpUpstreamSettings):
        return raw
    if not isinstance(raw, Mapping):
        raise _UpstreamEntryError(
            "invalid MCP_UPSTREAMS entry: entry must be a JSON object"
        )
    try:
        return McpUpstreamSettings.model_validate(dict(raw))
    except ValidationError as exc:
        parts = []
        for error in exc.errors(include_input=False):
            location = ".".join(str(part) for part in error["loc"]) or "entry"
            parts.append(f"{location}: {error['msg']}")
        raise _UpstreamEntryError(
            "invalid MCP_UPSTREAMS entry: " + "; ".join(parts)
        ) from None


def _raw_entry_name(raw: Any, index: int) -> str:
    """Best-effort label for a raw entry that failed schema validation.

    Only a name that itself satisfies the upstream name rules is used;
    anything else is reported by position so an arbitrary configured
    string is never echoed into logs or failure records.
    """
    if isinstance(raw, Mapping):
        name = raw.get("name")
        if isinstance(name, str) and _UPSTREAM_NAME.fullmatch(name):
            return name
    return f"entry {index + 1}"


def _configured_bearer_tokens(settings: Settings) -> list[str]:
    """Every configured upstream bearer token value, for secret scrubbing."""
    tokens: list[str] = []
    for secret in (
        settings.MCP_UPSTREAM_BEARER_TOKEN,
        settings.MCP_DEMO_ECHO_BEARER_TOKEN,
    ):
        value = secret.get_secret_value()
        if value:
            tokens.append(value)
    for raw in settings.MCP_UPSTREAMS:
        value = ""
        if isinstance(raw, McpUpstreamSettings):
            value = raw.bearer_token.get_secret_value()
        elif isinstance(raw, Mapping):
            candidate = raw.get("bearer_token")
            if isinstance(candidate, SecretStr):
                value = candidate.get_secret_value()
            elif isinstance(candidate, str):
                value = candidate
        if value:
            tokens.append(value)
    return tokens


def _scrub_bearer_tokens(value: str, tokens: list[str]) -> str:
    """Remove any configured bearer token value from an operator string.

    Longest tokens are replaced first: when one configured token is a
    substring of another, replacing the shorter one first would leave
    the longer credential's remaining suffix in the scrubbed value.
    """
    for token in sorted((item for item in tokens if item), key=len, reverse=True):
        if token in value:
            value = value.replace(token, "***")
    return value


@dataclass(frozen=True)
class ConfiguredUpstream:
    """Operator-facing identity of one configured upstream, without secrets.

    ``name`` and ``public_tool_id`` are the display values, scrubbed of
    any configured bearer token value for the unauthenticated health
    endpoint. ``raw_name`` and ``raw_public_tool_id`` carry the identity
    exactly as configured, for internal matching only (health lookups
    and ownership checks must match the registered adapter's raw
    configuration); they are never rendered into a health response.
    """

    name: str
    public_tool_id: str
    multi_tool_enabled: bool
    raw_name: str = ""
    raw_public_tool_id: str = ""


def configured_upstreams(settings: Settings) -> list[ConfiguredUpstream]:
    """List every configured upstream's identity, legacy slot first.

    Reads settings only; no network or registry access, so health
    reporting can use it even if a configuration would not validate.
    These descriptors are served on the unauthenticated health endpoint,
    so two safeguards apply: a schema-invalid entry degrades to a generic
    descriptor carrying none of its raw fields, and every descriptor
    field is scrubbed of any configured bearer token value (an operator
    who pasted a token into a name or public tool ID must not publish it
    anonymously). An entry that duplicates an earlier entry's name is
    rejected at registration time, so it degrades the same way.
    """
    tokens = _configured_bearer_tokens(settings)
    upstreams: list[ConfiguredUpstream] = []
    # Mirror registration's duplicate handling: a later entry that
    # reuses an accepted entry's name (or its exact name + public tool
    # ID pair) is rejected by build_upstream_configurations, so its
    # descriptor must not keep the winner's identity either - health
    # ownership matching could not tell the two apart and the rejected
    # entry would borrow the winner's registrations and report up.
    # Such duplicates degrade to the generic descriptor, like
    # schema-invalid entries.
    seen_names: set[str] = set()
    seen_pairs: set[tuple[str, str]] = set()
    if settings.MCP_UPSTREAM_ENABLED:
        upstreams.append(
            ConfiguredUpstream(
                name="",
                public_tool_id=_scrub_bearer_tokens(
                    settings.MCP_UPSTREAM_PUBLIC_TOOL_ID, tokens
                ),
                multi_tool_enabled=settings.MCP_UPSTREAM_MULTI_TOOL_ENABLED,
                raw_name="",
                raw_public_tool_id=settings.MCP_UPSTREAM_PUBLIC_TOOL_ID,
            )
        )
        seen_names.add("")
        seen_pairs.add(("", settings.MCP_UPSTREAM_PUBLIC_TOOL_ID))
    for raw in settings.MCP_UPSTREAMS:
        try:
            spec = _validate_upstream_entry(raw)
        except _UpstreamEntryError:
            upstreams.append(
                ConfiguredUpstream(
                    name="invalid", public_tool_id="", multi_tool_enabled=False
                )
            )
            continue
        if spec.name in seen_names or (spec.name, spec.public_tool_id) in seen_pairs:
            upstreams.append(
                ConfiguredUpstream(
                    name="invalid", public_tool_id="", multi_tool_enabled=False
                )
            )
            continue
        seen_names.add(spec.name)
        seen_pairs.add((spec.name, spec.public_tool_id))
        upstreams.append(
            ConfiguredUpstream(
                name=_scrub_bearer_tokens(spec.name, tokens),
                public_tool_id=_scrub_bearer_tokens(spec.public_tool_id, tokens),
                multi_tool_enabled=spec.multi_tool_enabled,
                raw_name=spec.name,
                raw_public_tool_id=spec.public_tool_id,
            )
        )
    return upstreams


@dataclass(frozen=True)
class UpstreamConfigurationFailure:
    """One named upstream that failed validation, with the reason."""

    name: str
    detail: str


def build_upstream_configurations(
    settings: Settings,
) -> tuple[list[UpstreamMcpConfiguration], list[UpstreamConfigurationFailure]]:
    """Build every configured upstream, isolating named-upstream failures.

    The legacy ``MCP_UPSTREAM_*`` slot is validated first and raises on any
    problem (fail closed, as startup always has). Each ``MCP_UPSTREAMS``
    entry is then validated the same way and cross-checked against the
    upstreams accepted before it: unique name, unique public tool ID
    (that ID, or its prefix in multi-tool mode, is the namespace that
    keeps registered tool IDs apart), and a unique sanitized origin
    (dispatch status lookups are keyed by origin, so two upstreams must
    never share one). A failing entry is collected as a failure and
    skipped instead of aborting the set. Accepted configurations carry
    every other upstream's bearer token as a peer secret, so discovery
    and result screening reject cross-upstream token echoes.
    """
    configurations: list[UpstreamMcpConfiguration] = []
    failures: list[UpstreamConfigurationFailure] = []
    if settings.MCP_UPSTREAM_ENABLED:
        configurations.append(UpstreamMcpConfiguration.from_settings(settings))
    public_id_owners: dict[str, str] = {}
    origin_owners: dict[str, str] = {}
    if configurations:
        public_id_owners[configurations[0].public_tool_id] = (
            "the legacy MCP_UPSTREAM_* slot"
        )
        origin_owners[configurations[0].origin] = "the legacy MCP_UPSTREAM_* slot"
    seen_names: set[str] = set()
    for index, raw in enumerate(settings.MCP_UPSTREAMS):
        try:
            spec = _validate_upstream_entry(raw)
        except _UpstreamEntryError as exc:
            failures.append(
                UpstreamConfigurationFailure(
                    name=_raw_entry_name(raw, index), detail=exc.detail
                )
            )
            continue
        try:
            if not _UPSTREAM_NAME.fullmatch(spec.name):
                raise UpstreamMcpConfigurationError(
                    "MCP_UPSTREAMS names must start with a lowercase letter and "
                    "use only a-z, 0-9, _ and - (at most 32 characters)"
                )
            if spec.name in seen_names:
                raise UpstreamMcpConfigurationError(
                    f"MCP_UPSTREAMS contains a duplicate upstream name: {spec.name}"
                )
            configuration = UpstreamMcpConfiguration.from_named_settings(
                spec, environment=settings.ENVIRONMENT
            )
            owner = public_id_owners.get(configuration.public_tool_id)
            if owner is not None:
                raise UpstreamMcpConfigurationError(
                    f"upstream '{spec.name}' public_tool_id "
                    f"{configuration.public_tool_id} is already used by {owner}"
                )
            # Namespace separation is stronger than exact equality: an ID
            # inside an accepted owner's "prefix." namespace (or one that
            # is itself the prefix of an accepted owner's ID) would be
            # swept up by that owner's prefix consumers (health lookups,
            # scoped deregistration) even though it is not equal to any
            # registered ID, so reject dot-prefix relations in either
            # direction.
            for owner_id, owner in public_id_owners.items():
                if configuration.public_tool_id.startswith(
                    owner_id + "."
                ) or owner_id.startswith(configuration.public_tool_id + "."):
                    raise UpstreamMcpConfigurationError(
                        f"upstream '{spec.name}' public_tool_id "
                        f"{configuration.public_tool_id} conflicts with the "
                        f"public_tool_id namespace of {owner}"
                    )
            origin_owner = origin_owners.get(configuration.origin)
            if origin_owner is not None:
                raise UpstreamMcpConfigurationError(
                    f"upstream '{spec.name}' origin {configuration.origin} "
                    f"is already used by {origin_owner}"
                )
        except UpstreamMcpConfigurationError as exc:
            failures.append(
                UpstreamConfigurationFailure(name=spec.name, detail=exc.detail)
            )
            continue
        seen_names.add(spec.name)
        public_id_owners[configuration.public_tool_id] = f"upstream '{spec.name}'"
        origin_owners[configuration.origin] = f"upstream '{spec.name}'"
        configurations.append(configuration)
    if len(configurations) > 1:
        # Cross-token screening of public fields: per-configuration
        # validation rejects an upstream's OWN bearer token inside its
        # own public configuration, but one upstream's token can still
        # sit inside ANOTHER upstream's public fields (name, URL, tool
        # name, public tool ID, allowlist), and multi-tool public IDs
        # publish that prefix in tool names. Reject the later of any two
        # configurations whose public fields contain the other's token,
        # in either direction, like the uniqueness rejections above.
        accepted: list[UpstreamMcpConfiguration] = []
        for configuration in configurations:
            public_fields = (
                configuration.name,
                configuration.url,
                configuration.tool_name,
                configuration.public_tool_id,
                *configuration.tool_allowlist,
            )
            token = configuration.bearer_token.get_secret_value()
            conflict = any(
                other.bearer_token.get_secret_value() in value
                for other in accepted
                for value in public_fields
            ) or any(
                token in value
                for other in accepted
                for value in (
                    other.name,
                    other.url,
                    other.tool_name,
                    other.public_tool_id,
                    *other.tool_allowlist,
                )
            )
            if conflict:
                failures.append(
                    UpstreamConfigurationFailure(
                        name=configuration.name,
                        detail=(
                            f"upstream '{configuration.name}' public "
                            "configuration contains another configured "
                            "upstream's bearer token, or its bearer token "
                            "appears in another configured upstream's "
                            "public configuration"
                        ),
                    )
                )
                continue
            accepted.append(configuration)
        configurations = accepted
    if len(configurations) > 1:
        tokens = [configuration.bearer_token for configuration in configurations]
        configurations = [
            replace(
                configuration,
                peer_bearer_tokens=tuple(
                    token for index, token in enumerate(tokens) if index != position
                ),
            )
            for position, configuration in enumerate(configurations)
        ]
    return configurations, failures


def configured_upstream_configurations(
    settings: Settings,
) -> list[UpstreamMcpConfiguration]:
    """Build and cross-validate every configured upstream (no network).

    Strict variant of :func:`build_upstream_configurations`: the first
    named-upstream failure raises, for callers that want the whole set
    validated or nothing.
    """
    configurations, failures = build_upstream_configurations(settings)
    if failures:
        raise UpstreamMcpConfigurationError(failures[0].detail)
    return configurations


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


async def _discover_and_register_upstream(
    configuration: UpstreamMcpConfiguration,
    *,
    registry: ServiceRegistry,
    http_client: httpx.AsyncClient | None,
    resolver: Resolver | None,
) -> list[dict[str, Any]]:
    """Discover one upstream's tools and register each under its namespace."""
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
            or registry.get_local(public_tool_id) is not None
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
    return [_register_tool(registry, executor, tool) for executor, tool in bindings]


async def _register_demo_echo(
    active_settings: Settings,
    primary: UpstreamMcpConfiguration,
    *,
    registry: ServiceRegistry,
    echo_http_client: httpx.AsyncClient | None,
    resolver: Resolver | None,
    governed_configurations: Sequence[UpstreamMcpConfiguration] | None = None,
) -> None:
    """Register the optional demo echo tool bound to the primary upstream.

    A demo outage must not remove the primary integration or delay startup
    indefinitely, so every failure is logged and swallowed here.
    """
    failure_reason = DemoEchoFailureReason.INVALID_CONFIGURATION
    try:
        if registry.get_local(DEMO_TOOL) is not None:
            raise _DemoEchoConfigurationError(DemoEchoFailureReason.TOOL_ID_CONFLICT)
        echo = UpstreamMcpAdapter(
            _demo_echo_configuration(active_settings, primary, governed_configurations),
            http_client=echo_http_client,
            resolver=resolver,
        )
        failure_reason = DemoEchoFailureReason.DISCOVERY_FAILED
        async with asyncio.timeout(_DEMO_STARTUP_TIMEOUT_SECONDS):
            tool = await echo.discover_tool()
        failure_reason = DemoEchoFailureReason.REGISTRATION_FAILED
        _register_tool(registry, echo, tool)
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
    clear_upstream_mcp_tool_unavailable()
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
    if active_settings.MCP_DEMO_ECHO_ENABLED:
        configuration = _attach_demo_peer_token([configuration], active_settings)[0]
    adapter = UpstreamMcpAdapter(
        configuration,
        http_client=http_client,
        resolver=resolver,
    )
    try:
        if configuration.multi_tool_enabled:
            discovered_tools = await adapter.discover_tools()
        else:
            discovered_tools = [await adapter.discover_tool()]
    except UpstreamMcpToolCardinalityError as exc:
        if active_settings.MCP_UPSTREAM_REQUIRED:
            raise
        # Opt-in degraded startup: keep serving, but make the gap loud and
        # visible. The tool stays unregistered, so calls to it fail closed.
        logger.error(
            "upstream_mcp_configuration_invalid: %s "
            "(configured tool %r matched %d tools/list entries); "
            "MCP_UPSTREAM_REQUIRED=false, so startup continues with the "
            "upstream tool unregistered and /health/dependencies degraded",
            exc.detail,
            configuration.tool_name,
            exc.match_count,
            extra={
                "reason_code": "upstream_mcp_tool_unavailable",
                "match_count": exc.match_count,
            },
        )
        mark_upstream_mcp_tool_unavailable(exc.detail)
        discovered_tools = []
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

    # Preserve the primary return shape and startup diagnostics.
    if active_settings.MCP_DEMO_ECHO_ENABLED:
        await _register_demo_echo(
            active_settings,
            configuration,
            registry=active_registry,
            echo_http_client=echo_http_client,
            resolver=resolver,
            governed_configurations=[configuration],
        )
    if not registered:
        return None
    return registered if configuration.multi_tool_enabled else registered[0]


def _is_own_upstream_service(
    registry: ServiceRegistry,
    service: dict[str, Any],
    configuration: UpstreamMcpConfiguration,
) -> bool:
    """Whether a registered service belongs to this upstream.

    Ownership is read from the registered executor's adapter: a service is
    this upstream's only when its adapter was built for the same upstream
    name and public tool ID. Namespace shape alone is not proof of
    ownership: a misconfigured upstream whose verbatim public tool ID
    happens to equal another upstream's derived tool ID must not be able
    to deregister that tool; its registration then fails on the binding
    conflict check instead, leaving the other upstream untouched.
    """
    executor = registry.get_executor(str(service.get("service_id", "")))
    if not isinstance(executor, UpstreamMcpAdapter):
        return False
    owner = executor.configuration
    if owner.name != configuration.name:
        return False
    if owner.public_tool_id == configuration.public_tool_id:
        return True
    # Per-tool adapters carry the derived tool ID (public prefix plus the
    # sha256 of the upstream tool name), not the upstream's base prefix.
    return configuration.multi_tool_enabled and owner.public_tool_id.startswith(
        configuration.public_tool_id + "."
    )


async def _unregister_upstream_services(
    registry: ServiceRegistry,
    configuration: UpstreamMcpConfiguration,
) -> int:
    """Remove only this upstream's prior registrations from the registry.

    Scoped by the upstream's own namespace (its verbatim public tool ID in
    single-tool mode, or IDs under its ``public_tool_id + "."`` prefix in
    multi-tool mode) AND by ownership: only services whose registered
    adapter belongs to this same upstream are removed. Other upstreams'
    services are never touched; the demo echo record is managed by the
    demo path and is excluded here.
    """
    removed = 0
    for service in await registry.list_local():
        if service.get("execution_backend") != "upstream_mcp":
            continue
        service_id = str(service.get("service_id", ""))
        if service_id == DEMO_TOOL and _is_dedicated_demo_service(registry, service_id):
            # The demo echo record is managed by the demo path. Only the
            # dedicated demo adapter's record is excluded: an ordinary
            # operator upstream registered at the same public tool ID is
            # this registrar's business and must stay replaceable.
            continue
        if configuration.multi_tool_enabled:
            in_namespace = service_id.startswith(configuration.public_tool_id + ".")
        else:
            in_namespace = service_id == configuration.public_tool_id
        if (
            in_namespace
            and _is_own_upstream_service(registry, service, configuration)
            and registry.unregister_local(service_id)
        ):
            removed += 1
    return removed


def _is_dedicated_demo_service(registry: ServiceRegistry, service_id: str) -> bool:
    """Whether the record's executor is the dedicated demo echo adapter.

    Ownership is read from the executor, never from the service ID alone:
    ``partner.echo`` is also a supported ordinary upstream public tool ID,
    and an ordinary operator upstream registered there is not the demo
    echo and must never be removed or skipped over as if it were.
    """
    executor = registry.get_executor(service_id)
    return (
        isinstance(executor, UpstreamMcpAdapter)
        and executor.configuration.dedicated_demo_echo
    )


def _unregister_demo_echo_service(registry: ServiceRegistry) -> None:
    """Remove a prior demo echo registration so it can be re-registered.

    Only the dedicated demo adapter's own record is removed; an ordinary
    operator upstream at the same public tool ID is preserved (the demo
    registration then reports its tool ID conflict, exactly as the
    singular registrar does).
    """
    record = registry.get_local(DEMO_TOOL)
    if (
        record is not None
        and record.get("execution_backend") == "upstream_mcp"
        and _is_dedicated_demo_service(registry, DEMO_TOOL)
    ):
        registry.unregister_local(DEMO_TOOL)


async def register_upstream_mcp(
    configuration: UpstreamMcpConfiguration,
    *,
    registry: ServiceRegistry | None = None,
    http_client: httpx.AsyncClient | None = None,
    resolver: Resolver | None = None,
) -> list[dict[str, Any]]:
    """(Re)register one upstream under its own namespace.

    Only that upstream's prior registrations are removed first; every
    other upstream's tools and executors stay exactly as they were.
    """
    active_registry = registry or get_service_registry()
    await _unregister_upstream_services(active_registry, configuration)
    return await _discover_and_register_upstream(
        configuration,
        registry=active_registry,
        http_client=http_client,
        resolver=resolver,
    )


async def register_configured_upstream_mcps(
    *,
    settings: Settings | None = None,
    registry: ServiceRegistry | None = None,
    http_client: httpx.AsyncClient | None = None,
    echo_http_client: httpx.AsyncClient | None = None,
    resolver: Resolver | None = None,
) -> list[dict[str, Any]]:
    """Discover and register every configured upstream, legacy slot first.

    Each upstream is (re)registered under its own public tool ID namespace
    with a deregistration sweep scoped to that namespace, so one upstream's
    pass never removes another upstream's tools. Failure semantics differ
    by slot, deliberately:

    - The legacy ``MCP_UPSTREAM_*`` slot keeps today's fail-closed boot
      semantics: a configuration or discovery failure raises and aborts
      startup.
    - A named ``MCP_UPSTREAMS`` entry is optional, like the demo echo: a
      configuration, discovery, or registration failure is logged and that
      upstream is skipped (left unregistered), without affecting the
      legacy upstream or any other named upstream.

    The optional demo echo stays bound to the legacy primary, exactly as
    in the single-upstream registrar.
    """
    active_settings = settings or get_settings()
    active_registry = registry or get_service_registry()
    configurations, failures = build_upstream_configurations(active_settings)
    if active_settings.MCP_DEMO_ECHO_ENABLED and configurations:
        configurations = _attach_demo_peer_token(configurations, active_settings)
    for failure in failures:
        logger.warning(
            "optional upstream registration unavailable: upstream '%s': %s",
            failure.name,
            failure.detail,
            extra={
                "upstream_name": failure.name,
                "reason_code": "upstream_configuration_invalid",
            },
        )
    registered: list[dict[str, Any]] = []
    for configuration in configurations:
        if not configuration.name:
            # The legacy slot keeps fail-closed boot semantics.
            registered.extend(
                await register_upstream_mcp(
                    configuration,
                    registry=active_registry,
                    http_client=http_client,
                    resolver=resolver,
                )
            )
            continue
        try:
            registered.extend(
                await register_upstream_mcp(
                    configuration,
                    registry=active_registry,
                    http_client=http_client,
                    resolver=resolver,
                )
            )
        except (
            UpstreamMcpConfigurationError,
            httpx.HTTPError,
            OSError,
            TimeoutError,
        ) as exc:
            detail = (
                exc.detail
                if isinstance(exc, UpstreamMcpConfigurationError)
                else type(exc).__name__
            )
            logger.warning(
                "optional upstream registration unavailable: upstream '%s': %s",
                configuration.name,
                detail,
                extra={
                    "upstream_name": configuration.name,
                    "reason_code": "upstream_registration_failed",
                },
            )
    if active_settings.MCP_DEMO_ECHO_ENABLED:
        if active_settings.MCP_UPSTREAM_ENABLED:
            _unregister_demo_echo_service(active_registry)
            await _register_demo_echo(
                active_settings,
                configurations[0],
                registry=active_registry,
                echo_http_client=echo_http_client,
                resolver=resolver,
                governed_configurations=configurations,
            )
        else:
            logger.warning(
                "optional demo echo registration unavailable: %s",
                DemoEchoFailureReason.PRIMARY_UPSTREAM_DISABLED.value,
                extra={
                    "reason_code": DemoEchoFailureReason.PRIMARY_UPSTREAM_DISABLED.value
                },
            )
    return registered
