"""Opt-in read-only status lookup for one upstream origin.

The gateway does not call ``register_reference_status_lookup`` at import or
startup, and there is no environment setting. A deployment that wants this
contract calls it from its own startup code.

Wire contract, read-only: ``GET {origin}{status_path}`` with no request body.
The default path is ``/amw/dispatch-status/{invocation_id}`` and
``invocation_id`` is URL-path-quoted (``safe=""``). The request sends ``Accept: application/json``, ``Accept-Encoding: identity``,
and, when a bearer token is configured, ``Authorization: Bearer <token>``.
The token is a ``SecretStr`` and is never logged. A completed ``result`` whose
serialized JSON contains that token is refused. A response whose
``Content-Encoding`` is anything other than identity is refused before the
body is read. The byte cap counts raw bytes from the wire.

Duplicate JSON fields and non-finite numbers invalidate the whole response.
A 200 JSON object carries string ``invocation_id`` and ``status``
(``completed``, ``not_found``, ``in_progress``, or ``unknown``). Optional
``tool`` and ``idempotency_key`` echoes are checked when present. The
idempotency echo is compared only when the query's
``forwarded_idempotency_key`` is not None, because action-permit calls do not
record the native key. ``completed`` requires an object ``result`` (the MCP
``CallToolResult``). HTTP 404 and status ``not_found`` map to
``delivered=False``, which the reconciler keeps as ``delivery_uncertain``
with no refund. Every other outcome returns None, so the attempt stays
``delivery_uncertain``. The partner must honor the forwarded idempotency key.
"""

from __future__ import annotations

import json
import logging
import math
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlsplit

import httpx
from pydantic import SecretStr

from app.services.mcp_dispatch_reconciliation import (
    STATUS_LOOKUP_TIMEOUT_SECONDS,
    UpstreamDispatchStatus,
    UpstreamDispatchStatusQuery,
    register_upstream_status_lookup,
)

logger = logging.getLogger(__name__)

DEFAULT_STATUS_PATH = "/amw/dispatch-status/{invocation_id}"
DEFAULT_TIMEOUT_SECONDS = 4.0
DEFAULT_MAX_RESPONSE_BYTES = 65536

_CODE_ORIGIN_MISMATCH = "reference_status_origin_mismatch"
_CODE_INVOCATION_MISMATCH = "reference_status_invocation_mismatch"
_CODE_TOOL_MISMATCH = "reference_status_tool_mismatch"
_CODE_IDEMPOTENCY_MISMATCH = "reference_status_idempotency_mismatch"
_CODE_CREDENTIAL_REFLECTED = "reference_status_credential_reflected"
_IDENTITY_ENCODINGS = frozenset({"", "identity"})


@dataclass(frozen=True)
class FetchedStatus:
    """One status response after the body has been capped.

    ``content_encoding`` is the raw ``Content-Encoding`` value, lowercased and
    stripped. Anything other than identity means the body was not read.
    A fetcher that caps the body must mark an oversized response even if
    the retained prefix would be valid JSON under the lookup's own limit.
    """

    status_code: int
    body: bytes
    content_encoding: str = "identity"
    over_limit: bool = False


StatusFetcher = Callable[[str, Mapping[str, str], float], Awaitable[FetchedStatus]]


def _log_mismatch(query: UpstreamDispatchStatusQuery, code: str) -> None:
    logger.warning(
        "reference_status_lookup_mismatch attempt_id=%s code=%s",
        query.attempt_id,
        code,
    )


def _status_url(origin: str, status_path: str, invocation_id: str) -> str:
    quoted = quote(invocation_id, safe="")
    path = status_path.replace("{invocation_id}", quoted)
    return f"{origin}{path}"


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    # Last-value-wins parsing can flip an invocation ID or an isError flag.
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate_status_field")
    return result


def _finite_number(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("non_finite_status_number")
    return value


def _value_contains_secret(value: object, secret: str) -> bool:
    """True when ``secret`` occurs in a string or object key of ``value``.

    JSON escaping can hide a token from a single ``json.dumps`` substring
    check (a quote in the token becomes a backslash). Walking the decoded
    value catches that case. The dumps check still runs, because the token
    can also sit in the serialized text itself.
    """
    if isinstance(value, str):
        return secret in value
    if isinstance(value, Mapping):
        return any(
            _value_contains_secret(key, secret) or _value_contains_secret(item, secret)
            for key, item in value.items()
        )
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return any(_value_contains_secret(item, secret) for item in value)
    return False


def _result_reflects_secret(
    result: Mapping[object, object], secret: str
) -> bool | None:
    """Whether serialized ``result`` contains ``secret``.

    ``None`` means the result is not JSON-serializable, so it cannot be
    scanned and must be refused. ``True`` means the token appears in the
    serialized JSON or in a decoded string or key.
    """
    try:
        serialized = json.dumps(result, ensure_ascii=False)
    except (TypeError, ValueError):
        return None
    if secret in serialized or _value_contains_secret(result, secret):
        return True
    return False


async def _read_limited(response: httpx.Response, limit: int) -> bytes:
    """Read at most ``limit + 1`` raw bytes so the caller can tell a cutoff happened.

    The caller rejects any ``Content-Encoding`` other than identity before
    this runs, so the iterator is not a decompressor. ``aiter_bytes`` then
    yields the wire bytes. ``aiter_raw`` cannot be used here: an ``httpx``
    response built with ``content=`` (the mock transport) has already been
    read in its constructor, and calling ``aiter_raw`` on it raises the
    httpx stream-consumed error.
    """
    chunks: list[bytes] = []
    total = 0
    cap = limit + 1
    async for chunk in response.aiter_bytes():
        take = cap - total
        if len(chunk) >= take:
            chunks.append(chunk[:take])
            break
        chunks.append(chunk)
        total += len(chunk)
    return b"".join(chunks)


class HttpStatusFetcher:
    """GET a status URL with ``httpx``, never following redirects.

    Sends ``Accept-Encoding: identity`` and does not read a body whose
    ``Content-Encoding`` is anything else. The byte cap applies to raw bytes.

    ``transport`` is for tests. Nothing in this class opens a real connection
    until ``__call__``. ``allow_insecure_http`` defaults to False, so an
    ``http`` origin is refused before a client is created.
    """

    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        allow_insecure_http: bool = False,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
    ) -> None:
        if max_response_bytes < 1:
            raise ValueError("reference_status_lookup_max_response_bytes_invalid")
        self._transport = transport
        self._allow_insecure_http = allow_insecure_http
        self._max_response_bytes = max_response_bytes

    async def __call__(
        self,
        url: str,
        headers: Mapping[str, str],
        timeout: float,
    ) -> FetchedStatus:
        scheme = urlsplit(url).scheme
        if scheme != "https" and not (scheme == "http" and self._allow_insecure_http):
            raise ValueError("reference_status_lookup_https_required")
        request_headers = dict(headers)
        # Force identity even if the caller asked for compression. httpx would
        # otherwise advertise gzip and decode it before this cap runs.
        request_headers["Accept-Encoding"] = "identity"
        async with httpx.AsyncClient(
            transport=self._transport,
            follow_redirects=False,
            timeout=httpx.Timeout(timeout),
            trust_env=False,
        ) as client:
            async with client.stream(
                "GET",
                url,
                headers=request_headers,
            ) as response:
                encoding = response.headers.get("content-encoding", "identity")
                normalized = encoding.strip().lower()
                if normalized not in _IDENTITY_ENCODINGS:
                    # Do not read the body. Reading would decode it.
                    return FetchedStatus(
                        status_code=response.status_code,
                        body=b"",
                        content_encoding=normalized,
                    )
                body = await _read_limited(response, self._max_response_bytes)
                return FetchedStatus(
                    status_code=response.status_code,
                    body=body,
                    content_encoding=normalized or "identity",
                    over_limit=len(body) > self._max_response_bytes,
                )


class ReferenceStatusLookup:
    """Map the reference status response onto ``UpstreamDispatchStatus`` or None."""

    def __init__(
        self,
        origin: str,
        fetcher: StatusFetcher,
        status_path: str = DEFAULT_STATUS_PATH,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
        bearer_token: SecretStr | None = None,
    ) -> None:
        # Stay inside the reconciler's wait_for. A longer client timeout would
        # be cancelled mid-read instead of returning None cleanly.
        if not 0 < timeout_seconds < STATUS_LOOKUP_TIMEOUT_SECONDS:
            raise ValueError("reference_status_lookup_timeout_invalid")
        if max_response_bytes < 1:
            raise ValueError("reference_status_lookup_max_response_bytes_invalid")
        self._origin = origin
        self._fetcher = fetcher
        self._status_path = status_path
        self._timeout_seconds = timeout_seconds
        self._max_response_bytes = max_response_bytes
        self._bearer_token = bearer_token

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "Accept-Encoding": "identity",
        }
        if self._bearer_token is not None:
            secret = self._bearer_token.get_secret_value()
            headers["Authorization"] = f"Bearer {secret}"
        return headers

    def _bearer_secret(self) -> str | None:
        if self._bearer_token is None:
            return None
        secret = self._bearer_token.get_secret_value()
        if secret == "":
            return None
        return secret

    async def __call__(
        self,
        query: UpstreamDispatchStatusQuery,
    ) -> UpstreamDispatchStatus | None:
        if query.upstream_origin != self._origin:
            _log_mismatch(query, _CODE_ORIGIN_MISMATCH)
            return None
        try:
            fetched = await self._fetcher(
                _status_url(self._origin, self._status_path, query.invocation_id),
                self._headers(),
                self._timeout_seconds,
            )
            return self._interpret(query, fetched)
        except Exception as exc:
            # Type name and attempt id only. Exception text can quote the body
            # or the URL, and the body can echo upstream data.
            logger.warning(
                "reference_status_lookup_failed attempt_id=%s error=%s",
                query.attempt_id,
                type(exc).__name__,
            )
            return None

    def _interpret(
        self,
        query: UpstreamDispatchStatusQuery,
        fetched: object,
    ) -> UpstreamDispatchStatus | None:
        if not isinstance(fetched, FetchedStatus):
            raise TypeError("reference_status_lookup_fetcher_invalid")
        if type(fetched.status_code) is not int:
            raise TypeError("reference_status_lookup_fetcher_invalid")
        if not isinstance(fetched.body, (bytes, bytearray)):
            raise TypeError("reference_status_lookup_fetcher_invalid")
        if fetched.content_encoding.strip().lower() not in _IDENTITY_ENCODINGS:
            return None
        body = bytes(fetched.body)
        if fetched.over_limit is not False or len(body) > self._max_response_bytes:
            return None
        if fetched.status_code == 404:
            return UpstreamDispatchStatus(delivered=False)
        if fetched.status_code != 200:
            return None
        payload = json.loads(
            body.decode("utf-8"),
            object_pairs_hook=_unique_fields,
            parse_constant=_finite_number,
            parse_float=_finite_number,
        )
        return _map_payload(query, payload, bearer_secret=self._bearer_secret())


def _map_payload(
    query: UpstreamDispatchStatusQuery,
    payload: object,
    *,
    bearer_secret: str | None,
) -> UpstreamDispatchStatus | None:
    if not isinstance(payload, dict):
        return None
    invocation_id = payload.get("invocation_id")
    if not isinstance(invocation_id, str):
        return None
    if invocation_id != query.invocation_id:
        _log_mismatch(query, _CODE_INVOCATION_MISMATCH)
        return None
    if "tool" in payload:
        tool = payload["tool"]
        if not isinstance(tool, str) or tool != query.upstream_tool_name:
            _log_mismatch(query, _CODE_TOOL_MISMATCH)
            return None
    if "idempotency_key" in payload and query.forwarded_idempotency_key is not None:
        echoed = payload["idempotency_key"]
        if not isinstance(echoed, str) or echoed != query.forwarded_idempotency_key:
            _log_mismatch(query, _CODE_IDEMPOTENCY_MISMATCH)
            return None
    status = payload.get("status")
    if not isinstance(status, str):
        return None
    if status == "completed":
        result = payload.get("result")
        if not isinstance(result, dict):
            return None
        if bearer_secret is not None:
            reflected = _result_reflects_secret(result, bearer_secret)
            if reflected is None or reflected:
                if reflected:
                    _log_mismatch(query, _CODE_CREDENTIAL_REFLECTED)
                return None
        return UpstreamDispatchStatus(
            delivered=True,
            result_payload=_string_key_dict(result),
        )
    if status == "not_found":
        return UpstreamDispatchStatus(delivered=False)
    return None


def _string_key_dict(result: dict[object, object]) -> dict[str, Any]:
    copied: dict[str, Any] = {}
    for key, value in result.items():
        if not isinstance(key, str):
            raise TypeError("reference_status_lookup_result_invalid")
        copied[key] = value
    return copied


def register_reference_status_lookup(
    origin: str,
    *,
    status_path: str = DEFAULT_STATUS_PATH,
    bearer_token: SecretStr | None = None,
    fetcher: StatusFetcher | None = None,
    allow_insecure_http: bool = False,
) -> ReferenceStatusLookup:
    """Build the reference lookup and register it for ``origin``.

    Not called at import or startup. Passing ``fetcher`` skips
    ``HttpStatusFetcher`` (tests and custom transports). Otherwise the HTTP
    fetcher is used, and ``allow_insecure_http`` applies only to that fetcher.
    """
    if fetcher is None:
        fetcher = HttpStatusFetcher(allow_insecure_http=allow_insecure_http)
    lookup = ReferenceStatusLookup(
        origin,
        fetcher,
        status_path=status_path,
        bearer_token=bearer_token,
    )
    register_upstream_status_lookup(origin, lookup)
    return lookup
