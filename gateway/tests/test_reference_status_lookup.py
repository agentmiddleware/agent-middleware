"""Reference read-only status lookup. Inline fixtures and a loopback server."""

from __future__ import annotations

import asyncio
import gzip
import importlib
import json
from collections.abc import Mapping
from urllib.parse import quote

import httpx
import pytest
from pydantic import SecretStr

from app.services.mcp_dispatch_reconciliation import (
    McpDispatchReconciliationService,
    UpstreamDispatchStatus,
    UpstreamDispatchStatusQuery,
    _REGISTERED_STATUS_LOOKUPS,
    _require_async_lookup,
)
from app.services.receipts import get_receipt_service
from app.services.reference_status_lookup import (
    DEFAULT_TIMEOUT_SECONDS,
    FetchedStatus,
    HttpStatusFetcher,
    ReferenceStatusLookup,
    register_reference_status_lookup,
)
from app.services.service_registry import get_service_registry
from tests.test_mcp_dispatch_reconciliation import client as client
from tests.test_mcp_dispatch_status_lookup import (
    ORIGIN,
    UPSTREAM_RESULT,
    _assert_stays_uncertain,
    _attempt,
    _receipt_count,
    _seed_claimed,
)

INVOCATION_ID = "inv/1"
TOOL_NAME = "partner_lookup"
IDEMPOTENCY_KEY = "idem-1"
BEARER = "status-lookup-bearer-secret"
RESULT = {
    "content": [{"type": "text", "text": "partner confirms done"}],
    "isError": False,
}


@pytest.fixture(autouse=True)
def restore_status_lookup_registry():
    saved = dict(_REGISTERED_STATUS_LOOKUPS)
    yield
    _REGISTERED_STATUS_LOOKUPS.clear()
    _REGISTERED_STATUS_LOOKUPS.update(saved)


@pytest.fixture(autouse=True)
def restore_executor_registry():
    executors = get_service_registry()._executor_registry
    saved = dict(executors)
    yield
    executors.clear()
    executors.update(saved)


def _query(**overrides: object) -> UpstreamDispatchStatusQuery:
    fields: dict[str, object] = {
        "attempt_id": "attempt-1",
        "invocation_id": INVOCATION_ID,
        "idempotency_key": IDEMPOTENCY_KEY,
        "forwarded_idempotency_key": IDEMPOTENCY_KEY,
        "upstream_origin": ORIGIN,
        "upstream_tool_name": TOOL_NAME,
        "request_hash": "abc",
        "dispatched_at": None,
    }
    fields.update(overrides)
    return UpstreamDispatchStatusQuery(**fields)  # type: ignore[arg-type]


def _payload(
    *,
    omit: tuple[str, ...] = (),
    **overrides: object,
) -> bytes:
    payload: dict[str, object] = {
        "invocation_id": INVOCATION_ID,
        "status": "completed",
        "tool": TOOL_NAME,
        "idempotency_key": IDEMPOTENCY_KEY,
        "result": RESULT,
    }
    payload.update(overrides)
    for key in omit:
        payload.pop(key, None)
    return json.dumps(payload).encode()


class ScriptedFetcher:
    def __init__(self, outcome: FetchedStatus | Exception) -> None:
        self.outcome = outcome
        self.urls: list[str] = []
        self.headers: list[dict[str, str]] = []
        self.timeouts: list[float] = []

    async def __call__(
        self,
        url: str,
        headers: Mapping[str, str],
        timeout: float,
    ) -> FetchedStatus:
        self.urls.append(url)
        self.headers.append(dict(headers))
        self.timeouts.append(timeout)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


def _lookup(
    outcome: FetchedStatus | Exception,
    **kwargs: object,
) -> tuple[ReferenceStatusLookup, ScriptedFetcher]:
    fetcher = ScriptedFetcher(outcome)
    lookup = ReferenceStatusLookup(ORIGIN, fetcher, **kwargs)  # type: ignore[arg-type]
    return lookup, fetcher


@pytest.mark.anyio
async def test_completed_maps_to_delivered_result() -> None:
    lookup, fetcher = _lookup(
        FetchedStatus(200, _payload()),
        bearer_token=SecretStr(BEARER),
    )

    status = await lookup(_query())

    assert status == UpstreamDispatchStatus(delivered=True, result_payload=RESULT)
    assert fetcher.urls == [
        f"{ORIGIN}/amw/dispatch-status/{quote(INVOCATION_ID, safe='')}"
    ]
    assert fetcher.headers == [
        {
            "Accept": "application/json",
            "Accept-Encoding": "identity",
            "Authorization": f"Bearer {BEARER}",
        }
    ]
    assert fetcher.timeouts == [DEFAULT_TIMEOUT_SECONDS]
    _require_async_lookup(lookup)


@pytest.mark.anyio
async def test_not_found_status_and_http_404_are_not_delivered() -> None:
    by_status, _fetcher = _lookup(FetchedStatus(200, _payload(status="not_found")))
    assert await by_status(_query()) == UpstreamDispatchStatus(delivered=False)

    # A 404 body that looks completed is still not delivered, and is not success.
    by_http, fetcher = _lookup(FetchedStatus(404, _payload()))
    assert await by_http(_query()) == UpstreamDispatchStatus(delivered=False)
    assert fetcher.urls


@pytest.mark.anyio
@pytest.mark.parametrize(
    "outcome",
    [
        FetchedStatus(200, _payload(status="in_progress")),
        FetchedStatus(200, _payload(status="unknown")),
        FetchedStatus(500, _payload()),
        FetchedStatus(302, _payload()),
        FetchedStatus(200, b"not-json"),
        FetchedStatus(200, b"[]"),
        FetchedStatus(200, b"null"),
    ],
)
async def test_uncertain_answers_return_none(outcome: FetchedStatus) -> None:
    lookup, _fetcher = _lookup(outcome)
    assert await lookup(_query()) is None


@pytest.mark.anyio
@pytest.mark.parametrize(
    "body",
    [
        b'{"invocation_id":"wrong",' + _payload()[1:],
        b'{"status":"in_progress",' + _payload()[1:],
        _payload().replace(b'"isError": false', b'"isError": true, "isError": false'),
        b'{"unrelated":NaN,' + _payload()[1:],
        b'{"unrelated":1e400,' + _payload()[1:],
    ],
    ids=[
        "duplicate-invocation",
        "duplicate-status",
        "duplicate-result",
        "nan",
        "overflow",
    ],
)
async def test_ambiguous_provider_json_is_not_proof(body: bytes) -> None:
    lookup, _ = _lookup(FetchedStatus(200, body))
    assert await lookup(_query()) is None


@pytest.mark.anyio
async def test_oversize_body_returns_none() -> None:
    body = _payload()
    lookup, _fetcher = _lookup(
        FetchedStatus(200, body), max_response_bytes=len(body) - 1
    )
    assert await lookup(_query()) is None


@pytest.mark.anyio
@pytest.mark.parametrize(
    "outcome",
    [TimeoutError("status lookup timed out"), RuntimeError(f"Bearer {BEARER} body")],
)
async def test_timeout_and_exception_return_none_without_logging_payload(
    outcome: Exception,
    caplog: pytest.LogCaptureFixture,
) -> None:
    lookup, _fetcher = _lookup(outcome)
    with caplog.at_level("WARNING"):
        assert await lookup(_query()) is None
    assert "TimeoutError" in caplog.text or "RuntimeError" in caplog.text
    assert BEARER not in caplog.text
    assert "status lookup timed out" not in caplog.text


@pytest.mark.anyio
async def test_mismatched_invocation_id_returns_none(
    caplog: pytest.LogCaptureFixture,
) -> None:
    foreign = "other-invocation"
    lookup, _fetcher = _lookup(
        FetchedStatus(200, _payload(invocation_id=foreign, result=RESULT))
    )
    with caplog.at_level("WARNING"):
        assert await lookup(_query()) is None
    assert "reference_status_invocation_mismatch" in caplog.text
    assert "attempt-1" in caplog.text
    assert foreign not in caplog.text
    assert "partner confirms done" not in caplog.text


@pytest.mark.anyio
async def test_mismatched_tool_returns_none(caplog: pytest.LogCaptureFixture) -> None:
    lookup, _fetcher = _lookup(FetchedStatus(200, _payload(tool="other_tool")))
    with caplog.at_level("WARNING"):
        assert await lookup(_query()) is None
    assert "reference_status_tool_mismatch" in caplog.text
    assert "other_tool" not in caplog.text


@pytest.mark.anyio
async def test_mismatched_idempotency_key_echo_returns_none(
    caplog: pytest.LogCaptureFixture,
) -> None:
    lookup, _fetcher = _lookup(
        FetchedStatus(200, _payload(idempotency_key="other-key"))
    )
    with caplog.at_level("WARNING"):
        assert await lookup(_query()) is None
    assert "reference_status_idempotency_mismatch" in caplog.text
    assert "other-key" not in caplog.text


@pytest.mark.anyio
async def test_idempotency_echo_is_not_compared_when_forwarded_key_is_absent() -> None:
    lookup, _fetcher = _lookup(
        FetchedStatus(200, _payload(idempotency_key="native-key-not-stored"))
    )
    status = await lookup(_query(forwarded_idempotency_key=None))
    assert status == UpstreamDispatchStatus(delivered=True, result_payload=RESULT)


@pytest.mark.anyio
async def test_wrong_origin_returns_none_without_fetching(
    caplog: pytest.LogCaptureFixture,
) -> None:
    lookup, fetcher = _lookup(FetchedStatus(200, _payload()))
    with caplog.at_level("WARNING"):
        assert await lookup(_query(upstream_origin="https://other.example")) is None
    assert fetcher.urls == []
    assert "reference_status_origin_mismatch" in caplog.text
    assert "https://other.example" not in caplog.text


@pytest.mark.anyio
@pytest.mark.anyio
@pytest.mark.parametrize(
    "result",
    [
        {
            "content": [{"type": "text", "text": f"echo {BEARER}"}],
            "isError": False,
        },
        {
            "content": [{"type": "text", "text": "partner confirms done"}],
            "structuredContent": {"note": BEARER},
            "isError": False,
        },
    ],
)
async def test_completed_result_reflecting_bearer_token_returns_none(
    result: dict[str, object],
    caplog: pytest.LogCaptureFixture,
) -> None:
    lookup, _fetcher = _lookup(
        FetchedStatus(200, _payload(result=result)),
        bearer_token=SecretStr(BEARER),
    )
    with caplog.at_level("WARNING"):
        assert await lookup(_query()) is None
    assert "reference_status_credential_reflected" in caplog.text
    assert BEARER not in caplog.text
    assert "partner confirms done" not in caplog.text


@pytest.mark.anyio
async def test_clean_completed_result_resolves_when_bearer_is_configured() -> None:
    lookup, _fetcher = _lookup(
        FetchedStatus(200, _payload()),
        bearer_token=SecretStr(BEARER),
    )
    status = await lookup(_query())
    assert status == UpstreamDispatchStatus(delivered=True, result_payload=RESULT)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "body",
    [
        _payload(omit=("result",)),
        _payload(result=None),
        _payload(result=["not", "an", "object"]),
        _payload(omit=("invocation_id",)),
        _payload(invocation_id=1),
    ],
)
async def test_completed_without_result_or_bad_invocation_id_returns_none(
    body: bytes,
) -> None:
    lookup, _fetcher = _lookup(FetchedStatus(200, body))
    assert await lookup(_query()) is None


def _transport(
    seen: list[httpx.Request],
    response: httpx.Response,
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return response

    return httpx.MockTransport(handler)


@pytest.mark.anyio
async def test_http_fetcher_get_has_no_body_and_quotes_path() -> None:
    seen: list[httpx.Request] = []
    fetcher = HttpStatusFetcher(
        transport=_transport(seen, httpx.Response(404, content=b""))
    )
    lookup = ReferenceStatusLookup(
        ORIGIN,
        fetcher,
        bearer_token=SecretStr(BEARER),
    )
    invocation_id = "id/with space"

    status = await lookup(_query(invocation_id=invocation_id))

    assert status == UpstreamDispatchStatus(delivered=False)
    assert len(seen) == 1
    request = seen[0]
    assert request.method == "GET"
    assert request.content == b""
    assert request.headers["Accept"] == "application/json"
    assert request.headers["Authorization"] == f"Bearer {BEARER}"
    assert request.url.raw_path.decode("ascii") == (
        "/amw/dispatch-status/" + quote(invocation_id, safe="")
    )


@pytest.mark.anyio
async def test_http_fetcher_does_not_follow_redirect() -> None:
    seen: list[httpx.Request] = []
    fetcher = HttpStatusFetcher(
        transport=_transport(
            seen,
            httpx.Response(
                302,
                headers={"Location": f"{ORIGIN}/amw/dispatch-status/elsewhere"},
                content=_payload(),
            ),
        )
    )
    lookup = ReferenceStatusLookup(ORIGIN, fetcher)

    assert await lookup(_query()) is None
    assert len(seen) == 1
    assert seen[0].method == "GET"
    assert seen[0].url.raw_path.decode("ascii").endswith(quote(INVOCATION_ID, safe=""))


@pytest.mark.anyio
async def test_http_fetcher_stops_at_byte_cap() -> None:
    seen: list[httpx.Request] = []
    fetcher = HttpStatusFetcher(
        transport=_transport(seen, httpx.Response(200, content=b"x" * 100)),
        max_response_bytes=16,
    )

    fetched = await fetcher(f"{ORIGIN}/amw/dispatch-status/inv", {}, 4.0)

    assert len(seen) == 1
    assert seen[0].method == "GET"
    assert fetched.status_code == 200
    assert fetched.body == b"x" * 17


@pytest.mark.anyio
@pytest.mark.parametrize("tail", [b"", b" ", b"\n{}"], ids=["exact", "extra", "cutoff"])
async def test_http_lookup_honors_the_fetchers_smaller_byte_cap(tail: bytes) -> None:
    """A complete-looking prefix is not proof when the fetcher hit its cap."""
    body = _payload()
    requests: list[bytes] = []

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            headers = await reader.readuntil(b"\r\n\r\n")
            requests.append(headers.split(b"\r\n", 1)[0])
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                + f"Content-Length: {len(body) + len(tail)}\r\n".encode()
                + b"Connection: close\r\n\r\n"
                + body
                + tail
            )
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    async with await asyncio.start_server(serve, "127.0.0.1", 0) as server:
        origin = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        fetcher = HttpStatusFetcher(
            allow_insecure_http=True, max_response_bytes=len(body)
        )
        lookup = register_reference_status_lookup(origin, fetcher=fetcher)
        status = await lookup(_query(upstream_origin=origin))

    assert requests == [b"GET /amw/dispatch-status/inv%2F1 HTTP/1.1"]
    if tail:
        assert status is None
    else:
        assert status == UpstreamDispatchStatus(delivered=True, result_payload=RESULT)


@pytest.mark.anyio
@pytest.mark.anyio
async def test_http_fetcher_refuses_gzip_and_accepts_identity() -> None:
    compressed = gzip.compress(_payload())
    gzip_seen: list[httpx.Request] = []
    gzip_fetcher = HttpStatusFetcher(
        transport=_transport(
            gzip_seen,
            httpx.Response(
                200,
                headers={"Content-Encoding": "gzip"},
                content=compressed,
            ),
        )
    )
    gzip_lookup = ReferenceStatusLookup(
        ORIGIN,
        gzip_fetcher,
        bearer_token=SecretStr(BEARER),
    )

    assert await gzip_lookup(_query()) is None
    assert len(gzip_seen) == 1
    assert gzip_seen[0].headers["Accept-Encoding"] == "identity"

    identity_seen: list[httpx.Request] = []
    identity_fetcher = HttpStatusFetcher(
        transport=_transport(
            identity_seen,
            httpx.Response(
                200,
                headers={"Content-Encoding": "identity"},
                content=_payload(),
            ),
        )
    )
    identity_lookup = ReferenceStatusLookup(
        ORIGIN,
        identity_fetcher,
        bearer_token=SecretStr(BEARER),
    )

    status = await identity_lookup(_query())
    assert status == UpstreamDispatchStatus(delivered=True, result_payload=RESULT)
    assert len(identity_seen) == 1
    assert identity_seen[0].headers["Accept-Encoding"] == "identity"


@pytest.mark.anyio
async def test_http_origin_refused_by_default() -> None:
    seen: list[httpx.Request] = []
    fetcher = HttpStatusFetcher(
        transport=_transport(seen, httpx.Response(200, content=b"{}"))
    )

    with pytest.raises(ValueError, match="reference_status_lookup_https_required"):
        await fetcher("http://partner.example/amw/dispatch-status/inv", {}, 4.0)

    assert seen == []


def test_import_registers_nothing() -> None:
    import sys

    before = dict(_REGISTERED_STATUS_LOOKUPS)
    # A new module object, not reload(): reload rebinds names in the existing
    # module dict and would split FetchedStatus from instances already created.
    sys.modules.pop("app.services.reference_status_lookup", None)
    importlib.import_module("app.services.reference_status_lookup")
    assert _REGISTERED_STATUS_LOOKUPS == before


def test_register_adds_exactly_one_origin() -> None:
    origin = "https://status-lookup.example"
    _REGISTERED_STATUS_LOOKUPS.pop(origin, None)
    before = set(_REGISTERED_STATUS_LOOKUPS)
    lookup = register_reference_status_lookup(origin)
    added = set(_REGISTERED_STATUS_LOOKUPS) - before
    assert added == {origin}
    assert _REGISTERED_STATUS_LOOKUPS[origin] is lookup
    _require_async_lookup(lookup)
    _require_async_lookup(lookup._fetcher)  # noqa: SLF001


@pytest.mark.anyio
async def test_reconciler_delivered_succeeds_and_keeps_charge(
    client,
    clean_database,
) -> None:
    """Resolve a stale dispatch_claimed attempt before any receipt is signed.

    The lookup is asked about that attempt before delivery_uncertain is
    written. It does not rewrite a delivery_uncertain receipt that already
    exists.
    """
    seed = await _seed_claimed(client, "ref-status-delivered")
    attempt = await _attempt(seed.attempt_id)
    body = json.dumps(
        {
            "invocation_id": attempt.idempotency_record_id,
            "status": "completed",
            "idempotency_key": seed.idempotency_key,
            "tool": "partner_lookup",
            "result": UPSTREAM_RESULT,
        }
    ).encode()
    lookup = ReferenceStatusLookup(ORIGIN, ScriptedFetcher(FetchedStatus(200, body)))
    reconciler = McpDispatchReconciliationService(
        max_result_bytes=4096,
        status_lookups={ORIGIN: lookup},
    )

    result = await reconciler.reconcile(idle_seconds=300)

    assert result.status_resolved == 1
    assert result.dispatched_uncertain == 0
    assert result.failed_attempt_ids == ()
    stored = await _attempt(seed.attempt_id)
    assert stored.state == "succeeded"
    receipt = await get_receipt_service().get_receipt_by_idempotency_record_id(
        stored.idempotency_record_id
    )
    assert receipt is not None
    assert receipt.outcome == "success"


@pytest.mark.anyio
@pytest.mark.parametrize("error", [False, True], ids=["success", "refund"])
async def test_reconciler_refuses_truncated_http_status(
    client, clean_database, error
) -> None:
    seed = await _seed_claimed(client, "ref-status-cutoff")
    attempt = await _attempt(seed.attempt_id)
    body = _payload(
        invocation_id=attempt.idempotency_record_id,
        idempotency_key=seed.idempotency_key,
        result={**UPSTREAM_RESULT, "isError": error},
    )
    # The first excess byte is whitespace. Dropping the rest would turn an
    # invalid two-object response into a valid success or a refund.
    fetcher = HttpStatusFetcher(
        transport=_transport([], httpx.Response(200, content=body + b"\n{}")),
        max_response_bytes=len(body),
    )
    reconciler = McpDispatchReconciliationService(
        max_result_bytes=4096,
        status_lookups={ORIGIN: ReferenceStatusLookup(ORIGIN, fetcher)},
    )
    result = await reconciler.reconcile(idle_seconds=300)
    assert result.status_resolved == 0 and result.dispatched_uncertain == 1
    assert result.failed_attempt_ids == ()
    await _assert_stays_uncertain(seed)


@pytest.mark.anyio
async def test_reconciler_conflicting_error_flags_cannot_refund_a_claim(
    client, clean_database
) -> None:
    seed = await _seed_claimed(client, "ref-conflicting-result")
    attempt = await _attempt(seed.attempt_id)
    body = _payload(
        invocation_id=attempt.idempotency_record_id,
        idempotency_key=seed.idempotency_key,
        result=UPSTREAM_RESULT,
    ).replace(b'"isError": false', b'"isError": false, "isError": true')
    lookup, fetcher = _lookup(FetchedStatus(200, body))
    reconciler = McpDispatchReconciliationService(
        max_result_bytes=4096, status_lookups={ORIGIN: lookup}
    )

    result = await reconciler.reconcile(idle_seconds=300)

    assert len(fetcher.urls) == 1
    assert result.failed_attempt_ids == ()
    assert result.status_resolved == 0
    assert result.dispatched_uncertain == 1
    await _assert_stays_uncertain(seed)


@pytest.mark.anyio
async def test_reconciler_not_delivered_stays_uncertain_without_refund(
    client,
    clean_database,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A not-delivered answer still writes delivery_uncertain the first time.

    The attempt starts as dispatch_claimed. The lookup runs before that
    receipt is signed. A delivery_uncertain receipt that already exists is
    never rewritten.
    """
    seed = await _seed_claimed(client, "ref-status-missing")
    attempt = await _attempt(seed.attempt_id)
    body = json.dumps(
        {
            "invocation_id": attempt.idempotency_record_id,
            "status": "not_found",
        }
    ).encode()
    lookup = ReferenceStatusLookup(ORIGIN, ScriptedFetcher(FetchedStatus(200, body)))
    reconciler = McpDispatchReconciliationService(
        max_result_bytes=4096,
        status_lookups={ORIGIN: lookup},
    )

    with caplog.at_level("WARNING"):
        result = await reconciler.reconcile(idle_seconds=300)

    assert result.status_resolved == 0
    assert result.dispatched_uncertain == 1
    assert result.failed_attempt_ids == ()
    assert "mcp_dispatch_status_lookup_not_delivered_unfenced" in caplog.text
    assert "reference_status_lookup_failed" not in caplog.text
    await _assert_stays_uncertain(seed)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("status_name", "suffix"),
    [("unknown", "ref-status-unknown"), ("in_progress", "ref-status-progress")],
)
async def test_reconciler_unknown_stays_uncertain(
    client,
    clean_database,
    caplog: pytest.LogCaptureFixture,
    status_name: str,
    suffix: str,
) -> None:
    """Unknown and in-progress answers are asked only while dispatch_claimed.

    The lookup runs before delivery_uncertain is written. A
    delivery_uncertain receipt that already exists is never rewritten.
    """
    seed = await _seed_claimed(client, suffix)
    attempt = await _attempt(seed.attempt_id)
    body = json.dumps(
        {
            "invocation_id": attempt.idempotency_record_id,
            "status": status_name,
        }
    ).encode()
    lookup = ReferenceStatusLookup(ORIGIN, ScriptedFetcher(FetchedStatus(200, body)))
    reconciler = McpDispatchReconciliationService(
        max_result_bytes=4096,
        status_lookups={ORIGIN: lookup},
    )

    with caplog.at_level("WARNING"):
        result = await reconciler.reconcile(idle_seconds=300)

    assert result.dispatched_uncertain == 1
    assert result.failed_attempt_ids == ()
    assert "reference_status_lookup_failed" not in caplog.text
    await _assert_stays_uncertain(seed)


@pytest.mark.anyio
async def test_reconciler_timeout_stays_uncertain(
    client,
    clean_database,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A lookup timeout leaves the first receipt as delivery_uncertain.

    The attempt is still dispatch_claimed when the lookup is asked, which is
    before delivery_uncertain is written. A later sweep does not rewrite that
    delivery_uncertain receipt that already exists.
    """
    seed = await _seed_claimed(client, "ref-status-timeout")
    lookup = ReferenceStatusLookup(
        ORIGIN,
        ScriptedFetcher(TimeoutError("timed out")),
    )
    reconciler = McpDispatchReconciliationService(
        max_result_bytes=4096,
        status_lookups={ORIGIN: lookup},
    )

    with caplog.at_level("WARNING"):
        result = await reconciler.reconcile(idle_seconds=300)

    assert result.status_resolved == 0
    assert result.dispatched_uncertain == 1
    assert result.failed_attempt_ids == ()
    assert "TimeoutError" in caplog.text
    await _assert_stays_uncertain(seed)


@pytest.mark.anyio
async def test_reconciler_mismatched_invocation_stays_uncertain(
    client,
    clean_database,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A mismatched invocation is refused before the receipt is signed.

    The lookup sees a stale dispatch_claimed attempt, before delivery_uncertain
    is written. A delivery_uncertain receipt that already exists is never
    rewritten.
    """
    seed = await _seed_claimed(client, "ref-status-mismatch")
    body = json.dumps(
        {
            "invocation_id": "not-this-attempt",
            "status": "completed",
            "tool": "partner_lookup",
            "result": UPSTREAM_RESULT,
        }
    ).encode()
    lookup = ReferenceStatusLookup(ORIGIN, ScriptedFetcher(FetchedStatus(200, body)))
    reconciler = McpDispatchReconciliationService(
        max_result_bytes=4096,
        status_lookups={ORIGIN: lookup},
    )

    with caplog.at_level("WARNING"):
        result = await reconciler.reconcile(idle_seconds=300)

    assert result.dispatched_uncertain == 1
    assert result.failed_attempt_ids == ()
    assert "reference_status_invocation_mismatch" in caplog.text
    assert "not-this-attempt" not in caplog.text
    await _assert_stays_uncertain(seed)


@pytest.mark.anyio
async def test_reconciler_already_uncertain_attempt_is_left_alone(
    client,
    clean_database,
) -> None:
    """A delivery_uncertain receipt that already exists is left alone.

    The lookup is only asked about a stale dispatch_claimed attempt, and only
    before delivery_uncertain is written. Once that receipt exists, a later
    sweep with a completed lookup does not call the lookup, does not change
    the receipt ID, outcome, or signed payload, and does not add a receipt.
    """
    seed = await _seed_claimed(client, "ref-status-already-uncertain")
    plain = McpDispatchReconciliationService(
        max_result_bytes=4096,
        status_lookups={},
    )
    await plain.reconcile(idle_seconds=300)
    attempt = await _attempt(seed.attempt_id)
    receipts = get_receipt_service()
    original = await receipts.get_receipt_by_idempotency_record_id(
        attempt.idempotency_record_id
    )
    assert original is not None and original.outcome == "delivery_uncertain"
    original_receipt_id = original.receipt_id
    original_payload = await receipts.signing_input(original_receipt_id)
    assert original_payload is not None

    body = json.dumps(
        {
            "invocation_id": attempt.idempotency_record_id,
            "status": "completed",
            "idempotency_key": seed.idempotency_key,
            "tool": "partner_lookup",
            "result": UPSTREAM_RESULT,
        }
    ).encode()
    fetcher = ScriptedFetcher(FetchedStatus(200, body))
    lookup = ReferenceStatusLookup(ORIGIN, fetcher)
    reconciler = McpDispatchReconciliationService(
        max_result_bytes=4096,
        status_lookups={ORIGIN: lookup},
    )

    result = await reconciler.reconcile(idle_seconds=0)

    assert fetcher.urls == []
    assert result.repaired == 0
    assert result.status_resolved == 0
    after = await receipts.get_receipt_by_idempotency_record_id(
        attempt.idempotency_record_id
    )
    assert after is not None
    assert after.receipt_id == original_receipt_id
    assert after.outcome == original.outcome
    assert after.signature == original.signature
    assert after.signature_key_id == original.signature_key_id
    assert await receipts.signing_input(after.receipt_id) == original_payload
    assert after == original
    assert await _receipt_count(attempt.idempotency_record_id) == 1
    await _assert_stays_uncertain(seed)
