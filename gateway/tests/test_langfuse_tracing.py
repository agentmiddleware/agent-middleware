"""Langfuse invoke tracing: payload shape, fail-open emit, adapter hook.

The service tests pin the OTLP contract (one trace + one child span per
governed invoke, no idempotency key or digest). The adapter tests
cover real successes, replays, and denials, including when the collector
is unavailable.

Ported from the agent-middleware-api suite. The receipt-row reverse link
(storing the trace id on the receipt) is not covered here: the gateway
receipts table has no trace-id column, and adding one is a schema
migration outside this port. The scope tests below pin the in-process
half of that link — the id the scope mints and publishes — instead.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from decimal import Decimal

import httpx
import pytest
from fastapi import Request, Response
from httpx import ASGITransport, AsyncClient

from app.core import langfuse_tracing
from app.core.auth import get_auth_context
from app.core.langfuse_tracing import (
    LangfuseConfig,
    build_invoke_payload,
    current_invoke_trace_id,
    emit_invoke_trace,
    invoke_trace_scope,
    load_config,
    schedule_invoke_trace,
)
from app.main import app
from app.routers.mcp import (
    HumanApprovalPendingSignal,
    McpContext,
    OriginDenied,
    ToolCallRequest,
    ToolCallResponse,
    ToolPermissionDenied,
    _handle_tools_call,
    _invoke_tool_response,
)
from app.schemas.billing import ServiceCategory
from app.services.agent_money import get_agent_money
from app.services.audit_log import record_audit_event
from app.services.idempotency import IdempotencyInProgressError
from app.services.billing_engine import LedgerWriteContendedError
from app.services.receipts import ReceiptWriteContendedError, get_receipt_service
from app.services.service_registry import get_service_registry
from app.services.signing_keys import SigningKeyError, SigningKeyUnavailableError
from app.trust.adapters import (
    McpGovernedAdapter,
    _pending_or_retryable_outcome,
    _receipt_fields,
    _trace_attempt,
)
from tests.test_trust_helpers import create_tool_permit, provision_agent_wallet

_CONFIG = LangfuseConfig(
    public_key="pk-test", secret_key="sk-test", host="https://langfuse.example.test"
)
_STARTED = datetime(2027, 1, 11, 10, 0, 0, tzinfo=timezone.utc)
_ENDED = datetime(2027, 1, 11, 10, 0, 1, 250000, tzinfo=timezone.utc)


# Trace ids are canonical 32-hex (the OTLP form) everywhere: the scope
# mints them in this form, the receipt stores them unchanged, and the
# payload emits them unchanged.
_TRACE_ID = "12345678123456789abcdef012345678"
_OTLP_TRACE_ID = "12345678123456789abcdef012345678"


def _payload_kwargs(*, receipt_id: str | None, **overrides):
    """When present, the receipt ID comes from the product."""
    kwargs = {
        "trace_id": _TRACE_ID,
        "tool_name": "finance.abc123",
        "permit_id": "permit-1",
        "receipt_id": receipt_id,
        "outcome": "succeeded",
        "latency_ms": 1250,
        "started_at": _STARTED,
        "ended_at": _ENDED,
    }
    kwargs.update(overrides)
    return kwargs


def _spans(payload):
    return payload["resourceSpans"][0]["scopeSpans"][0]["spans"]


def _attributes(span):
    return {
        attribute["key"]: attribute["value"]["stringValue"]
        for attribute in span["attributes"]
    }


@pytest.fixture(autouse=True)
def reset_warning_budget(monkeypatch):
    monkeypatch.setattr(langfuse_tracing, "_last_warning", {})


def test_shared_fixtures_disable_inherited_tracing(monkeypatch):
    from app.core.config import get_settings

    assert load_config() is None
    settings = get_settings()
    assert not settings.LANGFUSE_PUBLIC_KEY.get_secret_value()
    assert not settings.LANGFUSE_SECRET_KEY.get_secret_value()
    assert not settings.LANGFUSE_HOST
    for name in ("LANGFUSE_HOST", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"):
        monkeypatch.delenv(name, raising=False)
    assert load_config() is None


def test_load_config_requires_all_three_env_vars():
    assert load_config({}) is None
    assert load_config({"LANGFUSE_PUBLIC_KEY": "pk"}) is None
    assert (
        load_config({"LANGFUSE_PUBLIC_KEY": "pk", "LANGFUSE_SECRET_KEY": "sk"}) is None
    )
    assert (
        load_config(
            {
                "LANGFUSE_PUBLIC_KEY": "pk",
                "LANGFUSE_SECRET_KEY": "sk",
                "LANGFUSE_HOST": "  ",
            }
        )
        is None
    )
    config = load_config(
        {
            "LANGFUSE_PUBLIC_KEY": "pk",
            "LANGFUSE_SECRET_KEY": "sk",
            "LANGFUSE_HOST": "https://langfuse.example.test/",
        }
    )
    assert config is not None
    assert config.traces_url == (
        "https://langfuse.example.test/api/public/otel/v1/traces"
    )


def test_load_config_rejects_plaintext_http_for_remote_hosts(caplog):
    # The emit client sends the Langfuse secret as Basic auth: a remote
    # plaintext http host would put the secret and the trace metadata
    # on the wire in cleartext, so the config is rejected outright
    # (tracing disabled) rather than honored.
    env = {"LANGFUSE_PUBLIC_KEY": "pk", "LANGFUSE_SECRET_KEY": "sk"}
    with caplog.at_level(logging.WARNING, logger="app.core.langfuse_tracing"):
        assert (
            load_config({**env, "LANGFUSE_HOST": "http://langfuse.example.test"})
            is None
        )
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "plaintext http" in warnings[0].getMessage()
    # Missing or non-HTTP schemes are not Langfuse endpoints either.
    assert load_config({**env, "LANGFUSE_HOST": "langfuse.example.test"}) is None
    assert load_config({**env, "LANGFUSE_HOST": "ftp://langfuse.example.test"}) is None
    assert load_config({**env, "LANGFUSE_HOST": "https://"}) is None


def test_load_config_allows_http_only_for_loopback_hosts():
    # Local development against a local Langfuse keeps working: http is
    # accepted for loopback hosts only, where nothing leaves the machine.
    env = {"LANGFUSE_PUBLIC_KEY": "pk", "LANGFUSE_SECRET_KEY": "sk"}
    for host in ("http://localhost:3030", "http://127.0.0.1:3030", "http://[::1]:3030"):
        config = load_config({**env, "LANGFUSE_HOST": host})
        assert config is not None
        assert config.traces_url == f"{host}/api/public/otel/v1/traces"


@pytest.mark.anyio
async def test_payload_shape_and_metadata(product_receipt_id):
    payload = build_invoke_payload(**_payload_kwargs(receipt_id=product_receipt_id))

    resource = payload["resourceSpans"][0]["resource"]
    assert _attributes({"attributes": resource["attributes"]}) == {
        "service.name": "amw-gateway"
    }
    scope = payload["resourceSpans"][0]["scopeSpans"][0]["scope"]
    assert scope == {"name": "amw.langfuse_tracing"}

    root_span, child_span = _spans(payload)
    assert root_span["traceId"] == _OTLP_TRACE_ID
    assert len(root_span["traceId"]) == 32
    assert root_span["name"] == "finance.abc123"
    assert root_span["kind"] == 1
    assert root_span["startTimeUnixNano"] == "1799661600000000000"
    assert root_span["endTimeUnixNano"] == "1799661601250000000"
    root_attributes = _attributes(root_span)
    assert root_attributes["langfuse.trace.name"] == "finance.abc123"
    assert root_attributes["langfuse.observation.type"] == "SPAN"
    assert root_attributes["langfuse.trace.public"] == "false"
    assert root_attributes["langfuse.trace.metadata.permit_id"] == "permit-1"
    assert root_attributes["langfuse.trace.metadata.receipt_id"] == product_receipt_id
    assert root_attributes["langfuse.trace.metadata.outcome"] == "succeeded"
    assert root_attributes["langfuse.trace.metadata.latency_ms"] == "1250"
    assert not any("idempotency" in key for key in root_attributes)

    assert child_span["name"] == "governed_invoke"
    assert child_span["traceId"] == _OTLP_TRACE_ID
    assert child_span["parentSpanId"] == root_span["spanId"]
    assert child_span["spanId"] != root_span["spanId"]
    assert len(child_span["spanId"]) == 16
    child_attributes = _attributes(child_span)
    assert child_attributes["langfuse.observation.type"] == "SPAN"
    assert child_attributes["langfuse.observation.metadata.outcome"] == "succeeded"

    # The raw idempotency key and the credentials never appear in the payload.
    serialized = json.dumps(payload)
    assert "client-key-1" not in serialized
    assert "pk-test" not in serialized
    assert "sk-test" not in serialized


def test_payload_omits_absent_linkage():
    # Absent linkage uses None explicitly: no product receipt is claimed.
    payload = build_invoke_payload(
        trace_id=_TRACE_ID,
        tool_name="finance.abc123",
        permit_id=None,
        receipt_id=None,
        outcome="succeeded",
        latency_ms=1250,
        started_at=_STARTED,
        ended_at=_ENDED,
    )
    root_attributes = _attributes(_spans(payload)[0])
    metadata_attributes = {
        key: value
        for key, value in root_attributes.items()
        if key.startswith("langfuse.trace.metadata.")
    }
    assert metadata_attributes == {
        "langfuse.trace.metadata.outcome": "succeeded",
        "langfuse.trace.metadata.latency_ms": "1250",
    }


@pytest.mark.anyio
async def test_emit_posts_well_formed_otlp(product_receipt_id):
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["authorization"] = request.headers.get("authorization")
        captured["ingestion_version"] = request.headers.get(
            "x-langfuse-ingestion-version"
        )
        captured["content_type"] = request.headers.get("content-type")
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"successes": [], "errors": []})

    await emit_invoke_trace(
        _CONFIG,
        tool_name="finance.abc123",
        permit_id="permit-1",
        receipt_id=product_receipt_id,
        outcome="succeeded",
        latency_ms=1250,
        started_at=_STARTED,
        ended_at=_ENDED,
        transport=httpx.MockTransport(handler),
    )

    assert captured["url"] == (
        "https://langfuse.example.test/api/public/otel/v1/traces"
    )
    expected_auth = "Basic " + base64.b64encode(b"pk-test:sk-test").decode()
    assert captured["authorization"] == expected_auth
    assert captured["ingestion_version"] == "4"
    assert captured["content_type"] == "application/json"
    spans = _spans(captured["body"])
    assert [span["name"] for span in spans] == [
        "finance.abc123",
        "governed_invoke",
    ]
    assert (
        _attributes(spans[0])["langfuse.trace.metadata.receipt_id"]
        == product_receipt_id
    )


async def test_emit_swallows_transport_failure():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("unreachable", request=request)

    # Must return normally: a dead Langfuse cannot fail a governed invoke.
    # No receipt id asserted here — pass None rather than invent one.
    await emit_invoke_trace(
        _CONFIG,
        tool_name="finance.abc123",
        permit_id="permit-1",
        receipt_id=None,
        outcome="succeeded",
        latency_ms=10,
        started_at=_STARTED,
        ended_at=_ENDED,
        transport=httpx.MockTransport(handler),
    )


async def test_emit_swallows_http_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "boom"})

    await emit_invoke_trace(
        _CONFIG,
        tool_name="finance.abc123",
        permit_id=None,
        receipt_id=None,
        outcome="denied",
        latency_ms=10,
        started_at=_STARTED,
        ended_at=_ENDED,
        transport=httpx.MockTransport(handler),
    )


async def test_schedule_is_noop_when_unconfigured(monkeypatch):
    recorded: list = []

    async def fake_emit(config, **kwargs):
        recorded.append(kwargs)

    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_HOST", raising=False)
    monkeypatch.setattr(langfuse_tracing, "emit_invoke_trace", fake_emit)

    schedule_invoke_trace(
        tool_name="finance.abc123",
        permit_id="permit-1",
        receipt_id=None,
        outcome="succeeded",
        latency_ms=10,
        started_at=_STARTED,
        ended_at=_ENDED,
    )
    await asyncio.sleep(0)
    assert recorded == []


@pytest.mark.anyio
async def test_schedule_emits_in_background_when_configured(
    monkeypatch, product_receipt_id
):
    recorded: list = []

    async def fake_emit(config, **kwargs):
        recorded.append((config, kwargs))

    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-test")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-test")
    monkeypatch.setenv("LANGFUSE_HOST", "https://langfuse.example.test")
    monkeypatch.setattr(langfuse_tracing, "emit_invoke_trace", fake_emit)

    schedule_invoke_trace(
        tool_name="finance.abc123",
        permit_id="permit-1",
        receipt_id=product_receipt_id,
        outcome="delivery_uncertain",
        latency_ms=10,
        started_at=_STARTED,
        ended_at=_ENDED,
    )
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert len(recorded) == 1
    config, kwargs = recorded[0]
    assert config.public_key == "pk-test"
    assert kwargs["outcome"] == "delivery_uncertain"
    assert kwargs["receipt_id"] == product_receipt_id


# --- emit failure boundary, total deadline, and lifecycle --------------------
#
# Review round 2 (PR #542): payload construction belongs inside the emit
# failure boundary, emission carries a total deadline (httpx timeouts are
# per-operation), the production path reuses one lifecycle-managed client
# instead of rebuilding TLS state per trace, the pending-emit set is
# capped so a down Langfuse drops traces instead of piling up tasks, and
# shutdown drains in-flight emits (bounded) and closes the shared client.


async def test_emit_swallows_payload_construction_failure(monkeypatch, caplog):
    def broken_payload(**kwargs):
        raise ValueError("payload boom")

    monkeypatch.setattr(langfuse_tracing, "build_invoke_payload", broken_payload)
    with caplog.at_level(logging.WARNING, logger="app.core.langfuse_tracing"):
        # Must return normally: emit_invoke_trace's contract is
        # never-raises, and payload construction sits inside that
        # boundary — on the pre-fix code the ValueError escapes.
        await emit_invoke_trace(
            _CONFIG,
            tool_name="finance.abc123",
            permit_id="permit-1",
            receipt_id=None,
            outcome="succeeded",
            latency_ms=10,
            started_at=_STARTED,
            ended_at=_ENDED,
            transport=httpx.MockTransport(lambda request: httpx.Response(200)),
        )
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "langfuse trace emit failed" in warnings[0].getMessage()


class _DripStream(httpx.AsyncByteStream):
    """Response body yielding one chunk per delay: every individual read
    is fast, so per-operation HTTP timeouts never trip — only a total
    emission deadline bounds the emit."""

    def __init__(self, chunks: int = 20, delay: float = 0.3):
        self._chunks = chunks
        self._delay = delay

    async def __aiter__(self):
        for _ in range(self._chunks):
            await asyncio.sleep(self._delay)
            yield b"{}"

    async def aclose(self):
        pass


async def test_emit_enforces_total_deadline(monkeypatch):
    monkeypatch.setattr(langfuse_tracing, "_TIMEOUT_SECONDS", 0.2)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=_DripStream())

    started = time.monotonic()
    # wait_for is only a guard so a regression fails in seconds instead
    # of hanging: without a total deadline the drip runs ~6s.
    await asyncio.wait_for(
        emit_invoke_trace(
            _CONFIG,
            tool_name="finance.abc123",
            permit_id=None,
            receipt_id=None,
            outcome="succeeded",
            latency_ms=10,
            started_at=_STARTED,
            ended_at=_ENDED,
            transport=httpx.MockTransport(handler),
        ),
        timeout=4,
    )
    assert time.monotonic() - started < 4


async def test_emit_deadline_covers_payload_construction(monkeypatch, caplog):
    monkeypatch.setattr(langfuse_tracing, "_TIMEOUT_SECONDS", 0.2)
    real_build = langfuse_tracing.build_invoke_payload
    build_started = asyncio.Event()
    build_finished: list[bool] = []

    def slow_build(**kwargs):
        # Runs in a worker thread via asyncio.to_thread so the event loop
        # can still deliver the emission deadline while this sleeps.
        build_started.set()
        time.sleep(0.5)
        build_finished.append(True)
        return real_build(**kwargs)

    monkeypatch.setattr(langfuse_tracing, "build_invoke_payload", slow_build)
    posted: list = []

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc_info):
            return False

        @asynccontextmanager
        async def stream(self, method, url, **kwargs):
            posted.append(url)
            yield httpx.Response(200, json={}, request=httpx.Request(method, url))

    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    started = time.monotonic()
    with caplog.at_level(logging.WARNING, logger="app.core.langfuse_tracing"):
        await emit_invoke_trace(
            _CONFIG,
            tool_name="finance.abc123",
            permit_id=None,
            receipt_id=None,
            outcome="succeeded",
            latency_ms=10,
            started_at=_STARTED,
            ended_at=_ENDED,
            transport=httpx.MockTransport(lambda request: httpx.Response(200)),
        )
    elapsed = time.monotonic() - started
    # The wait on the 0.5s threaded build is cancelled by the 0.2s total
    # emission deadline, so the POST never starts and the emit returns
    # without waiting out the sleep. A synchronous on-loop build would
    # finish the sleep first and only then notice the overdue deadline.
    assert posted == []
    assert elapsed < 0.45
    assert any(
        "langfuse trace emit failed" in record.getMessage() for record in caplog.records
    )


async def test_emit_reuses_shared_client_and_shutdown_closes_it(monkeypatch, caplog):
    instances: list = []

    class FakeClient:
        def __init__(self, **kwargs):
            instances.append(self)
            self.is_closed = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc_info):
            return False

        @asynccontextmanager
        async def stream(self, method, url, **kwargs):
            # The response must carry its request: without one,
            # raise_for_status() raises even for HTTP 200, and the emit
            # would silently exercise its error path instead of the
            # success path this test means to pin.
            yield httpx.Response(200, json={}, request=httpx.Request(method, url))

        async def aclose(self):
            self.is_closed = True

    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(langfuse_tracing, "_client", None, raising=False)
    monkeypatch.setattr(langfuse_tracing, "_client_config", None, raising=False)

    emit_kwargs = {
        "tool_name": "finance.abc123",
        "permit_id": None,
        "receipt_id": None,
        "outcome": "succeeded",
        "latency_ms": 10,
        "started_at": _STARTED,
        "ended_at": _ENDED,
    }
    # No transport injected: the production path must reuse one
    # lifecycle-managed client instead of rebuilding TLS state per trace.
    with caplog.at_level(logging.WARNING, logger="app.core.langfuse_tracing"):
        await emit_invoke_trace(_CONFIG, **emit_kwargs)
        await emit_invoke_trace(_CONFIG, **emit_kwargs)
    assert len(instances) == 1
    # Both emits took the success path: no emit failure was swallowed
    # on the way (the FakeClient response carries its request, so
    # raise_for_status passes for the 200).
    assert not [
        record
        for record in caplog.records
        if "langfuse trace emit failed" in record.getMessage()
    ]

    await langfuse_tracing.shutdown()
    assert instances[0].is_closed

    # After shutdown the next emit builds a fresh client.
    await emit_invoke_trace(_CONFIG, **emit_kwargs)
    assert len(instances) == 2


async def test_schedule_drops_traces_when_emits_saturate(monkeypatch, caplog):
    _configure_langfuse_env(monkeypatch)
    monkeypatch.setattr(langfuse_tracing, "_MAX_PENDING_TRACES", 2, raising=False)
    release = asyncio.Event()
    started: list = []

    async def blocking_emit(config, **kwargs):
        started.append(kwargs)
        await release.wait()

    monkeypatch.setattr(langfuse_tracing, "emit_invoke_trace", blocking_emit)
    try:
        with caplog.at_level(logging.WARNING, logger="app.core.langfuse_tracing"):
            for _index in range(3):
                schedule_invoke_trace(
                    tool_name="finance.abc123",
                    permit_id="permit-1",
                    receipt_id=None,
                    outcome="succeeded",
                    latency_ms=10,
                    started_at=_STARTED,
                    ended_at=_ENDED,
                )
            await asyncio.sleep(0)
            await asyncio.sleep(0)
        # Two emits in flight; the third was dropped, not queued, and the
        # drop was loud at the module's warning level. Saturation drops
        # traces — it never blocks or fails the invoke path.
        assert len(started) == 2
        assert len(langfuse_tracing._pending_tasks) == 2
        drops = [r for r in caplog.records if "dropped" in r.getMessage()]
        assert len(drops) == 1
    finally:
        release.set()
        await asyncio.gather(
            *list(langfuse_tracing._pending_tasks), return_exceptions=True
        )


async def test_shutdown_drains_pending_emits(monkeypatch):
    _configure_langfuse_env(monkeypatch)
    completed: list = []

    async def quick_emit(config, **kwargs):
        await asyncio.sleep(0.05)
        completed.append(kwargs)

    monkeypatch.setattr(langfuse_tracing, "emit_invoke_trace", quick_emit)
    schedule_invoke_trace(
        tool_name="finance.abc123",
        permit_id="permit-1",
        receipt_id=None,
        outcome="succeeded",
        latency_ms=10,
        started_at=_STARTED,
        ended_at=_ENDED,
    )
    await langfuse_tracing.shutdown()
    assert len(completed) == 1
    assert langfuse_tracing._pending_tasks == set()


async def test_shutdown_cancels_straggler_emits(monkeypatch):
    _configure_langfuse_env(monkeypatch)
    never = asyncio.Event()
    cancelled: list = []

    async def hung_emit(config, **kwargs):
        try:
            await never.wait()
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    monkeypatch.setattr(langfuse_tracing, "emit_invoke_trace", hung_emit)
    schedule_invoke_trace(
        tool_name="finance.abc123",
        permit_id="permit-1",
        receipt_id=None,
        outcome="succeeded",
        latency_ms=10,
        started_at=_STARTED,
        ended_at=_ENDED,
    )
    await asyncio.sleep(0)
    started = time.monotonic()
    await asyncio.wait_for(langfuse_tracing.shutdown(), timeout=10)
    # Bounded by the drain budget (one emit deadline + 1s), not by the
    # straggler: shutdown cancelled it and moved on.
    assert time.monotonic() - started < 10
    assert cancelled == [True]
    assert langfuse_tracing._pending_tasks == set()


async def test_shutdown_abandons_emits_that_suppress_cancellation(monkeypatch):
    _configure_langfuse_env(monkeypatch)
    never = asyncio.Event()
    unwind = asyncio.Event()

    async def stubborn_emit(config, **kwargs):
        try:
            await never.wait()
        except asyncio.CancelledError:
            # Suppresses its cancellation and keeps running. A drain
            # built on wait_for waits for the cancellation to complete,
            # so it would wait on this task forever; shutdown must
            # abandon the task instead of waiting it out.
            await unwind.wait()

    monkeypatch.setattr(langfuse_tracing, "emit_invoke_trace", stubborn_emit)
    schedule_invoke_trace(
        tool_name="finance.abc123",
        permit_id="permit-1",
        receipt_id=None,
        outcome="succeeded",
        latency_ms=10,
        started_at=_STARTED,
        ended_at=_ENDED,
    )
    await asyncio.sleep(0)
    started = time.monotonic()
    try:
        # wait_for is only a guard so a regression fails in seconds
        # instead of hanging the suite: the drain bound (one emit
        # deadline + 1s) plus the settle bound (1s) is ~4s.
        await asyncio.wait_for(langfuse_tracing.shutdown(), timeout=8)
    finally:
        unwind.set()
        await asyncio.gather(
            *list(langfuse_tracing._pending_tasks), return_exceptions=True
        )
    assert time.monotonic() - started < 8
    assert langfuse_tracing._pending_tasks == set()


async def test_shutdown_stays_bounded_when_the_caller_is_cancelled(monkeypatch):
    _configure_langfuse_env(monkeypatch)
    never = asyncio.Event()
    emit_cancelled: list = []

    async def hung_emit(config, **kwargs):
        try:
            await never.wait()
        except asyncio.CancelledError:
            emit_cancelled.append(True)
            raise

    monkeypatch.setattr(langfuse_tracing, "emit_invoke_trace", hung_emit)
    schedule_invoke_trace(
        tool_name="finance.abc123",
        permit_id="permit-1",
        receipt_id=None,
        outcome="succeeded",
        latency_ms=10,
        started_at=_STARTED,
        ended_at=_ENDED,
    )
    await asyncio.sleep(0)
    task = asyncio.create_task(langfuse_tracing.shutdown())
    await asyncio.sleep(0.05)
    started = time.monotonic()
    task.cancel()
    # The caller's cancellation propagates back out of shutdown (it is
    # not swallowed), and shutdown does not first wait out the hung
    # emit or the full drain bound: the pending emit is cancelled and
    # teardown proceeds.
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=8)
    assert time.monotonic() - started < 8
    assert emit_cancelled == [True]


async def test_shutdown_bounds_a_hanging_client_close(monkeypatch):
    never = asyncio.Event()

    class HangingCloseClient:
        is_closed = False

        async def aclose(self):
            await never.wait()

    monkeypatch.setattr(
        langfuse_tracing, "_client", HangingCloseClient(), raising=False
    )
    monkeypatch.setattr(langfuse_tracing, "_client_config", _CONFIG, raising=False)
    started = time.monotonic()
    # wait_for is only a guard: the close carries its own 1s deadline,
    # so shutdown returns in ~1s even though aclose never completes.
    await asyncio.wait_for(langfuse_tracing.shutdown(), timeout=8)
    assert time.monotonic() - started < 8
    assert langfuse_tracing._client is None


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture
async def product_receipt_id(client, clean_database):
    """Issue a real receipt through the product; never invent the id."""
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    key_id = provisioned["key_id"]
    tool_name = f"langfuse-payload-{uuid.uuid4().hex[:12]}"
    registry = get_service_registry()
    registry.register_local(
        service_id=tool_name,
        name=tool_name,
        description="Governed tool for Langfuse payload receipt fixtures",
        category=ServiceCategory.AGENT_COMMS,
        func=lambda message="ok": {"message": message},
        credits_per_unit=2.0,
        unit_name="call",
    )
    try:
        permit = await create_tool_permit(
            client,
            wallet_id=wallet_id,
            key_id=key_id,
            tool_name=tool_name,
        )
        audit_event = await record_audit_event(
            event="mcp.invoke",
            wallet_id=wallet_id,
            key_id=key_id,
            tool=tool_name,
            endpoint="/mcp/messages",
            auth_source="db",
            ok=True,
        )
        receipt = await get_receipt_service().create_receipt(
            permit_id=permit["permit_id"],
            wallet_id=wallet_id,
            key_id=key_id,
            tool=tool_name,
            request_payload={"message": "hello"},
            response_payload={"message": "world"},
            ledger_entry_id=None,
            credits_authorized=Decimal("2"),
            credits_charged=Decimal("0"),
            outcome="success",
            audit_event_id=audit_event.event_id,
        )
        assert isinstance(receipt.receipt_id, str) and receipt.receipt_id
        assert receipt.receipt_id.startswith("rcpt-")
        return receipt.receipt_id
    finally:
        registry.unregister_local(tool_name)


@pytest.mark.anyio
async def test_adapter_hook_traces_success_and_denial(
    client, clean_database, monkeypatch
):
    _configure_langfuse_env(monkeypatch)
    recorded: list = []
    monkeypatch.setattr(
        langfuse_tracing,
        "schedule_invoke_trace",
        lambda **kwargs: recorded.append(kwargs),
    )

    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    api_key = provisioned["agent_headers"]["X-API-Key"]
    registry = get_service_registry()
    registry.register_local(
        service_id="langfuse-echo",
        name="Langfuse Echo",
        description="Governed tool for Langfuse hook tests",
        category=ServiceCategory.AGENT_COMMS,
        func=lambda message="ok": {"message": message},
        credits_per_unit=2.0,
        unit_name="call",
    )
    registry.register_local(
        service_id="langfuse-other",
        name="Langfuse Other",
        description="Second governed tool, outside the echo permit's scope",
        category=ServiceCategory.AGENT_COMMS,
        func=lambda message="ok": {"message": message},
        credits_per_unit=2.0,
        unit_name="call",
    )
    try:
        permit = await create_tool_permit(
            client,
            wallet_id=wallet_id,
            key_id=provisioned["key_id"],
            tool_name="langfuse-echo",
        )
        auth = await get_auth_context(api_key)
        money = get_agent_money()
        adapter = McpGovernedAdapter()

        raw = {
            "params": {
                "name": "langfuse-echo",
                "arguments": {"message": "hi"},
                "mcpContext": {
                    "wallet_id": wallet_id,
                    "permit_id": permit["permit_id"],
                    "idempotency_key": "langfuse-hook-1",
                },
            }
        }
        request = await adapter.normalize_request(raw, auth=auth, money=money)
        result = await adapter.invoke(request)

        assert result.receipt is not None
        assert len(recorded) == 1
        trace = recorded[0]
        assert trace["tool_name"] == "langfuse-echo"
        assert trace["permit_id"] == permit["permit_id"]
        assert trace["receipt_id"] == result.receipt["receipt_id"]
        assert trace["outcome"] == result.receipt["outcome"]
        assert "idempotency_key" not in trace
        assert isinstance(trace["latency_ms"], int)
        assert trace.get("error_type") is None

        # The id on the trace must be the id of the receipt the pipeline
        # actually persisted — read back through the real receipt service
        # and normalized with the adapter's own _receipt_fields, so this
        # fails if the hook ever wires a fabricated or stale id instead
        # of the invoke's own receipt.
        persisted, _persisted_total = await get_receipt_service().list_receipts(
            wallet_id=wallet_id, limit=50
        )
        persisted_ids = {_receipt_fields(r)["receipt_id"] for r in persisted}
        assert trace["receipt_id"] in persisted_ids

        # A scope denial against a real permit raises through the adapter
        # carrying its signed denial receipt; the hook must still fire,
        # with the receipt's own outcome and id. (A nonexistent permit
        # deliberately gets no denial receipt — see
        # _action_request_denial_receipt — so the denial is exercised
        # against the verified permit instead.)
        recorded.clear()
        denied_raw = {
            "params": {
                "name": "langfuse-other",
                "arguments": {"message": "hi"},
                "mcpContext": {
                    "wallet_id": wallet_id,
                    "permit_id": permit["permit_id"],
                    "idempotency_key": "langfuse-hook-2",
                },
            }
        }
        denied_request = await adapter.normalize_request(
            denied_raw, auth=auth, money=money
        )
        with pytest.raises(ToolPermissionDenied) as excinfo:
            await adapter.invoke(denied_request)
        # The denial receipt the exception actually carries, normalized
        # through the same _receipt_fields the adapter uses: the trace
        # must carry THIS receipt's id, not just any non-null id.
        denial_receipt = _receipt_fields(excinfo.value.receipt)
        assert denial_receipt["receipt_id"] is not None
        assert len(recorded) == 1
        denial_trace = recorded[0]
        assert "idempotency_key" not in denial_trace
        assert denial_trace["tool_name"] == "langfuse-other"
        assert denial_trace["error_type"] == "ToolPermissionDenied"
        assert denial_trace["outcome"] == "denied"
        assert denial_trace["receipt_id"] == denial_receipt["receipt_id"]
        assert denial_trace["permit_id"] == permit["permit_id"]
        # And that id is the persisted denial receipt's id, read back
        # through the real receipt service.
        persisted, _persisted_total = await get_receipt_service().list_receipts(
            wallet_id=wallet_id, limit=50
        )
        persisted_ids = {_receipt_fields(r)["receipt_id"] for r in persisted}
        assert denial_trace["receipt_id"] in persisted_ids
    finally:
        registry.unregister_local("langfuse-echo")
        registry.unregister_local("langfuse-other")


# --- adapter cancellation hook -------------------------------------------------
#
# A mid-flight cancellation (client disconnect, request timeout, shutdown)
# raises asyncio.CancelledError out of the pipeline. CancelledError inherits
# from BaseException, not Exception, so a bare ``except Exception`` never
# sees it. The adapter's shared cancel/exception clause schedules a cancelled
# trace, including when the pipeline already persisted a receipt and attached
# it to the CancelledError, and proves the cancellation itself is never
# swallowed.


def _configure_langfuse_env(monkeypatch):
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-test")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-test")
    monkeypatch.setenv("LANGFUSE_HOST", "https://langfuse.example.test")


def _record_schedule(monkeypatch) -> list:
    recorded: list = []
    monkeypatch.setattr(
        langfuse_tracing,
        "schedule_invoke_trace",
        lambda **kwargs: recorded.append(kwargs),
    )
    return recorded


async def _cancel_scenario(client, *, service_id, func, idempotency_key):
    """Provision a wallet + permit and build the adapter request for a tool."""
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    api_key = provisioned["agent_headers"]["X-API-Key"]
    registry = get_service_registry()
    registry.register_local(
        service_id=service_id,
        name=service_id,
        description="Governed tool for Langfuse cancellation tests",
        category=ServiceCategory.AGENT_COMMS,
        func=func,
        credits_per_unit=2.0,
        unit_name="call",
    )
    permit = await create_tool_permit(
        client,
        wallet_id=wallet_id,
        key_id=provisioned["key_id"],
        tool_name=service_id,
    )
    auth = await get_auth_context(api_key)
    money = get_agent_money()
    adapter = McpGovernedAdapter()
    raw = {
        "params": {
            "name": service_id,
            "arguments": {"message": "hi"},
            "mcpContext": {
                "wallet_id": wallet_id,
                "permit_id": permit["permit_id"],
                "idempotency_key": idempotency_key,
            },
        }
    }
    request = await adapter.normalize_request(raw, auth=auth, money=money)
    return adapter, request, permit, wallet_id


@pytest.mark.anyio
async def test_adapter_cancelled_invoke_schedules_cancelled_trace(
    client, clean_database, monkeypatch
):
    _configure_langfuse_env(monkeypatch)
    recorded = _record_schedule(monkeypatch)

    entered = asyncio.Event()
    never = asyncio.Event()
    scope_ids: list = []

    async def hung_tool(message="ok"):
        # Capture the trace id the adapter's scope published for this
        # invoke, from inside the running tool: the cancelled trace
        # must be emitted under exactly this id.
        scope_ids.append(current_invoke_trace_id())
        entered.set()
        await never.wait()
        return {"message": message}

    registry = get_service_registry()
    try:
        adapter, request, _permit, _wallet_id = await _cancel_scenario(
            client,
            service_id="langfuse-cancel-hung",
            func=hung_tool,
            idempotency_key="langfuse-cancel-1",
        )
        task = asyncio.create_task(adapter.invoke(request))
        await asyncio.wait_for(entered.wait(), timeout=10)
        task.cancel()
        # The cancellation itself must propagate unswallowed — asyncio's
        # cancellation accounting depends on it.
        with pytest.raises(asyncio.CancelledError):
            await task

        # On the pre-fix code this list is empty: the cancel matched
        # neither the success path nor the `except Exception` clause, so
        # no trace was ever scheduled for the cancelled invoke.
        assert len(recorded) == 1
        trace = recorded[0]
        assert trace["tool_name"] == "mcp.invoke"
        assert trace["permit_id"] is None
        assert trace["receipt_id"] is None
        assert trace["outcome"] == "cancelled"
        assert trace["error_type"] == "CancelledError"
        assert "idempotency_key" not in trace
        assert isinstance(trace["latency_ms"], int)
        # The emitted id is the scope-minted one: the id the scope
        # published in context while this invoke was running, captured
        # inside the tool above — not merely a well-formed id (an
        # unrelated, freshly generated id would pass a shape check).
        assert scope_ids[0] is not None
        assert trace["trace_id"] == scope_ids[0]
        assert uuid.UUID(trace["trace_id"]).hex == trace["trace_id"]
    finally:
        registry.unregister_local("langfuse-cancel-hung")


@pytest.mark.parametrize("base", [asyncio.CancelledError, RuntimeError])
async def test_unreadable_exception_receipt_preserves_invoke_error(
    client, clean_database, monkeypatch, base, caplog
):
    _configure_langfuse_env(monkeypatch)
    recorded = _record_schedule(monkeypatch)

    class PipelineFailure(base):
        @property
        def receipt(self):
            raise ValueError("private receipt diagnostic")

    failure = PipelineFailure()

    async def fail(**kwargs):
        raise failure

    monkeypatch.setattr("app.routers.mcp._execute_registered_tool", fail)
    provisioned = await provision_agent_wallet(client)
    adapter = McpGovernedAdapter()
    request = await adapter.normalize_request(
        {
            "params": {
                "name": "langfuse-unreadable-receipt",
                "arguments": {},
                "mcpContext": {
                    "wallet_id": provisioned["agent_wallet_id"],
                    "idempotency_key": "unreadable-receipt",
                },
            }
        },
        auth=await get_auth_context(provisioned["agent_headers"]["X-API-Key"]),
        money=get_agent_money(),
    )
    with pytest.raises(PipelineFailure) as caught:
        await adapter.invoke(request)
    assert caught.value is failure
    assert current_invoke_trace_id() is None
    assert len(recorded) == 1
    assert recorded[0]["outcome"] == (
        "cancelled" if base is asyncio.CancelledError else "error"
    )
    assert recorded[0]["receipt_id"] is recorded[0]["permit_id"] is None
    assert recorded[0]["tool_name"] == "mcp.invoke"
    assert "private receipt diagnostic" not in caplog.text


@pytest.mark.anyio
async def test_adapter_cancel_after_receipt_keeps_receipt_trace_link(
    client, clean_database, monkeypatch, product_receipt_id
):
    # After the pipeline has persisted a receipt, a disconnect can still
    # raise CancelledError carrying that receipt. The cancelled trace must
    # keep the receipt_id so the receipt → trace link does not dangle.
    _configure_langfuse_env(monkeypatch)
    recorded = _record_schedule(monkeypatch)
    persisted = await get_receipt_service().get_receipt(product_receipt_id)
    assert persisted is not None
    receipt_fields = _receipt_fields(persisted)
    assert receipt_fields["receipt_id"] == product_receipt_id

    async def raise_cancel_with_receipt(*args, **kwargs):
        err = asyncio.CancelledError()
        err.receipt = persisted
        raise err

    monkeypatch.setattr(
        "app.routers.mcp._execute_registered_tool", raise_cancel_with_receipt
    )

    provisioned = await provision_agent_wallet(client)
    auth = await get_auth_context(provisioned["agent_headers"]["X-API-Key"])
    money = get_agent_money()
    adapter = McpGovernedAdapter()
    request = await adapter.normalize_request(
        {
            "params": {
                "name": "langfuse-cancel-after-receipt",
                "arguments": {"message": "hi"},
                "mcpContext": {
                    "wallet_id": provisioned["agent_wallet_id"],
                    "idempotency_key": "langfuse-cancel-after-receipt-1",
                },
            }
        },
        auth=auth,
        money=money,
    )
    with pytest.raises(asyncio.CancelledError):
        await adapter.invoke(request)

    assert len(recorded) == 1
    trace = recorded[0]
    assert trace["outcome"] == "cancelled"
    assert trace["error_type"] == "CancelledError"
    assert trace["receipt_id"] == product_receipt_id
    assert trace["tool_name"] == receipt_fields["tool"]
    assert trace["permit_id"] == receipt_fields["permit_id"]


@pytest.mark.anyio
async def test_trace_attempt_keeps_receipt_outcome_on_governed_error(
    monkeypatch, product_receipt_id
):
    # A GovernedToolError (or similar) still carries the receipt the
    # gateway stored. Prefer that outcome over the adapter's coarse
    # "error" so Langfuse keeps failed_refunded / insufficient_funds.
    recorded = _record_schedule(monkeypatch)
    persisted = await get_receipt_service().get_receipt(product_receipt_id)
    assert persisted is not None
    fields = _receipt_fields(persisted)
    _trace_attempt(
        "a" * 32,
        _STARTED,
        time.perf_counter(),
        receipt={
            **fields,
            "outcome": "failed_refunded",
        },
        outcome="error",
        error_type="GovernedToolError",
    )
    assert len(recorded) == 1
    assert recorded[0]["outcome"] == "failed_refunded"
    assert recorded[0]["error_type"] == "GovernedToolError"
    assert recorded[0]["receipt_id"] == product_receipt_id

    recorded.clear()
    _trace_attempt(
        "b" * 32,
        _STARTED,
        time.perf_counter(),
        receipt={
            **fields,
            "outcome": "success",
        },
        outcome="cancelled",
        error_type="CustomCancellation",
    )
    assert recorded[0]["outcome"] == "cancelled"
    assert recorded[0]["receipt_id"] == product_receipt_id


def test_trace_attempt_and_receipt_fields_are_fail_open(monkeypatch, caplog):
    # A raising receipt property or a raising schedule must not replace a
    # completed invoke outcome or a governance exception with a tracing
    # failure.
    class ExplodingReceipt:
        @property
        def model_dump(self):
            raise RuntimeError("receipt dump boom")

        @property
        def receipt_id(self):
            raise RuntimeError("receipt id boom")

    with caplog.at_level(logging.WARNING, logger="app.trust.adapters"):
        assert _receipt_fields(ExplodingReceipt()) == {}
    assert any(
        "receipt field extraction failed" in record.getMessage()
        for record in caplog.records
    )
    assert "receipt dump boom" not in caplog.text

    caplog.clear()
    monkeypatch.setattr(
        langfuse_tracing,
        "schedule_invoke_trace",
        lambda **kwargs: (_ for _ in ()).throw(RuntimeError("schedule boom")),
    )
    with caplog.at_level(logging.WARNING, logger="app.trust.adapters"):
        _trace_attempt(
            "a" * 32,
            _STARTED,
            time.perf_counter(),
            receipt=None,
            outcome="succeeded",
        )
    assert any(
        "langfuse trace attempt failed" in record.getMessage()
        for record in caplog.records
    )
    assert "schedule boom" not in caplog.text


@pytest.mark.anyio
async def test_adapter_cancel_before_receipt_leaves_no_receipt(
    client, clean_database, monkeypatch
):
    _configure_langfuse_env(monkeypatch)
    recorded = _record_schedule(monkeypatch)

    entered = asyncio.Event()
    never = asyncio.Event()

    async def hung_tool(message="ok"):
        entered.set()
        await never.wait()
        return {"message": message}

    registry = get_service_registry()
    try:
        adapter, request, _permit, wallet_id = await _cancel_scenario(
            client,
            service_id="langfuse-cancel-early",
            func=hung_tool,
            idempotency_key="langfuse-cancel-3",
        )
        task = asyncio.create_task(adapter.invoke(request))
        await asyncio.wait_for(entered.wait(), timeout=10)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        # The tool was entered but never returned, so no receipt exists
        # for this invoke — nothing can dangle — yet the cancelled invoke
        # still gets its one trace, with no receipt id to point at.
        _, total = await get_receipt_service().list_receipts(
            wallet_id=wallet_id, tool="langfuse-cancel-early"
        )
        assert total == 0
        assert len(recorded) == 1
        assert recorded[0]["outcome"] == "cancelled"
        assert recorded[0]["error_type"] == "CancelledError"
        assert recorded[0]["receipt_id"] is None
    finally:
        registry.unregister_local("langfuse-cancel-early")


@pytest.mark.anyio
async def test_adapter_cancelled_invoke_unconfigured_emits_nothing(
    client, clean_database, monkeypatch
):
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_HOST", raising=False)
    emitted: list = []

    async def fake_emit(config, **kwargs):
        emitted.append(kwargs)

    # The real schedule_invoke_trace stays in place: unconfigured, it
    # must no-op even on the new cancellation path (fail-open contract).
    monkeypatch.setattr(langfuse_tracing, "emit_invoke_trace", fake_emit)

    entered = asyncio.Event()
    never = asyncio.Event()

    async def hung_tool(message="ok"):
        entered.set()
        await never.wait()
        return {"message": message}

    registry = get_service_registry()
    try:
        adapter, request, _permit, _wallet_id = await _cancel_scenario(
            client,
            service_id="langfuse-cancel-unconfigured",
            func=hung_tool,
            idempotency_key="langfuse-cancel-4",
        )
        task = asyncio.create_task(adapter.invoke(request))
        await asyncio.wait_for(entered.wait(), timeout=10)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert emitted == []
    finally:
        registry.unregister_local("langfuse-cancel-unconfigured")


# --- invoke trace scope ------------------------------------------------------
#
# Ported from the agent-middleware-api receipt-link suite: the scope is
# the in-process half of the receipt link. It mints the trace id before
# the pipeline runs and publishes it in context; storing that id on the
# receipt row is the half that needs a gateway schema migration and is
# out of scope for this port.


def test_scope_publishes_trace_id_only_while_open(monkeypatch):
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-test")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-test")
    monkeypatch.setenv("LANGFUSE_HOST", "https://langfuse.example.test")

    assert current_invoke_trace_id() is None
    with invoke_trace_scope() as trace_id:
        assert trace_id is not None
        # The yielded id uses the canonical 32-hex OTLP form.
        assert uuid.UUID(trace_id).hex == trace_id
        assert current_invoke_trace_id() == trace_id
    assert current_invoke_trace_id() is None


def test_scope_is_inert_when_unconfigured(monkeypatch):
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_HOST", raising=False)

    with invoke_trace_scope() as trace_id:
        assert trace_id is None
        assert current_invoke_trace_id() is None


@pytest.mark.parametrize("setup_error", [False, True])
def test_disabled_nested_scope_hides_and_restores_parent(monkeypatch, setup_error):
    _configure_langfuse_env(monkeypatch)

    def unavailable():
        if setup_error:
            raise RuntimeError("configuration unavailable")
        return None

    def nested_invoke():
        with invoke_trace_scope() as inner:
            assert inner is None
            assert current_invoke_trace_id() is None
            raise ValueError("invoke failed")

    with invoke_trace_scope() as outer:
        assert outer is not None
        monkeypatch.setattr(langfuse_tracing, "load_config", unavailable)
        with pytest.raises(ValueError, match="invoke failed"):
            nested_invoke()
        assert current_invoke_trace_id() == outer
    assert current_invoke_trace_id() is None


def test_scope_logs_a_warning_when_setup_fails(monkeypatch, caplog):
    # The scope still degrades to None (best-effort boundary), but the
    # failure is logged — a broad catch at this boundary must not be
    # silent (correction log, 2026-12-14).
    def failing_load_config(env=None):
        raise RuntimeError("config boom")

    monkeypatch.setattr(langfuse_tracing, "load_config", failing_load_config)
    with caplog.at_level(logging.WARNING, logger="app.core.langfuse_tracing"):
        with invoke_trace_scope() as trace_id:
            assert trace_id is None
    assert current_invoke_trace_id() is None
    warnings = [
        record for record in caplog.records if record.levelno == logging.WARNING
    ]
    assert len(warnings) == 1
    assert warnings[0].getMessage() == (
        "langfuse trace scope setup failed; invoke will proceed untraced"
    )
    assert warnings[0].exc_info is None
    assert "config boom" not in caplog.text


# --- receipt field extraction ------------------------------------------------
#
# _receipt_fields runs on the invoke path — on the success return and in
# the governance-exception handler — whether or not tracing is
# configured. Its contract is never-raises: a receipt whose serialization
# fails must degrade to no receipt fields, never replace the invoke's
# own outcome (a governance exception, or a completed result) with a
# tracing-side error.


@pytest.mark.anyio
async def test_receipt_fields_normalizes_models_dicts_and_none(product_receipt_id):
    class Receipt:
        def model_dump(self, mode="json"):
            assert mode == "json"
            return {"receipt_id": product_receipt_id, "outcome": "succeeded"}

    assert _receipt_fields(Receipt()) == {
        "receipt_id": product_receipt_id,
        "outcome": "succeeded",
    }
    assert _receipt_fields({"receipt_id": product_receipt_id}) == {
        "receipt_id": product_receipt_id
    }
    assert _receipt_fields(None) == {}


def test_receipt_fields_survives_a_failing_model_dump(caplog):
    class ExplodingReceipt:
        def model_dump(self, mode="json"):
            raise RuntimeError("serialization boom")

    with caplog.at_level(logging.WARNING, logger="app.trust.adapters"):
        assert _receipt_fields(ExplodingReceipt()) == {}
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert warnings[0].exc_info is None
    assert "RuntimeError" in caplog.text
    assert "serialization boom" not in caplog.text


# --- review-patch regressions (PR #593) --------------------------------------
#
# Each test pins one Codex/Bugbot finding: settings/.env config loading,
# pending/retryable outcome mapping, trust_env=False on emit clients,
# and drain-before-clear on shutdown.


def test_load_config_reads_settings_when_process_env_unset(monkeypatch):
    # Pre-fix: load_config() only read os.environ, so keys present only
    # via Settings (.env) left tracing silently disabled.
    from app.core.config import Settings, get_settings

    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_HOST", raising=False)
    s = Settings(
        _env_file=None,
        LANGFUSE_PUBLIC_KEY="pk-from-settings",
        LANGFUSE_SECRET_KEY="sk-from-settings",
        LANGFUSE_HOST="https://langfuse.example.test",
    )
    monkeypatch.setattr(get_settings(), "LANGFUSE_PUBLIC_KEY", s.LANGFUSE_PUBLIC_KEY)
    monkeypatch.setattr(get_settings(), "LANGFUSE_SECRET_KEY", s.LANGFUSE_SECRET_KEY)
    monkeypatch.setattr(get_settings(), "LANGFUSE_HOST", s.LANGFUSE_HOST)
    config = load_config()
    assert config is not None
    assert config.public_key == "pk-from-settings"
    assert config.secret_key == "sk-from-settings"
    assert config.host == "https://langfuse.example.test"


def test_settings_accepts_langfuse_entries_in_env_file(tmp_path, monkeypatch):
    from app.core.config import Settings

    env = tmp_path / ".env"
    env.write_text(
        "LANGFUSE_PUBLIC_KEY=pk-dotenv\n"
        "LANGFUSE_SECRET_KEY=sk-dotenv\n"
        "LANGFUSE_HOST=https://langfuse.example.test\n"
    )
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_HOST", raising=False)
    s = Settings(_env_file=str(env))
    assert s.LANGFUSE_PUBLIC_KEY.get_secret_value() == "pk-dotenv"
    assert s.LANGFUSE_SECRET_KEY.get_secret_value() == "sk-dotenv"
    assert s.LANGFUSE_HOST == "https://langfuse.example.test"


def test_pending_or_retryable_outcome_maps_non_error_statuses():
    # Pre-fix: adapter defaulted every exception without a receipt
    # outcome to "error", including human-approval waits and contention.
    assert (
        _pending_or_retryable_outcome(
            HumanApprovalPendingSignal("human_approval_pending")
        )
        == "human_approval_pending"
    )
    # Sentinel outage uses the same exception type with a distinct reason;
    # Langfuse must keep that reason, not collapse it to pending.
    assert (
        _pending_or_retryable_outcome(
            HumanApprovalPendingSignal("human_approval_unavailable")
        )
        == "human_approval_unavailable"
    )
    assert (
        _pending_or_retryable_outcome(
            IdempotencyInProgressError("idempotency_in_progress")
        )
        == "idempotency_in_progress"
    )
    assert (
        _pending_or_retryable_outcome(
            ReceiptWriteContendedError("receipt_write_contended")
        )
        == "receipt_write_contended"
    )
    assert (
        _pending_or_retryable_outcome(
            LedgerWriteContendedError("ledger_write_contended")
        )
        == "ledger_write_contended"
    )
    assert (
        _pending_or_retryable_outcome(SigningKeyUnavailableError("not ready"))
        == "signing_key_unavailable"
    )
    assert _pending_or_retryable_outcome(SigningKeyError("after charge")) is None
    assert _pending_or_retryable_outcome(RuntimeError("boom")) is None


@pytest.mark.anyio
async def test_adapter_retryable_pause_traces_non_error_outcome(
    client, clean_database, monkeypatch
):
    # Drive the adapter exception path with the pipeline's typed pause
    # signal (not a tool-body raise that routers might wrap).
    recorded = _record_schedule(monkeypatch)
    _configure_langfuse_env(monkeypatch)

    async def raise_pending(*args, **kwargs):
        raise HumanApprovalPendingSignal("human_approval_pending")

    monkeypatch.setattr("app.routers.mcp._execute_registered_tool", raise_pending)

    provisioned = await provision_agent_wallet(client)
    auth = await get_auth_context(provisioned["agent_headers"]["X-API-Key"])
    money = get_agent_money()
    adapter = McpGovernedAdapter()
    request = await adapter.normalize_request(
        {
            "params": {
                "name": "langfuse-pending-approval",
                "arguments": {"message": "hi"},
                "mcpContext": {
                    "wallet_id": provisioned["agent_wallet_id"],
                    "idempotency_key": "langfuse-pending-1",
                },
            }
        },
        auth=auth,
        money=money,
    )
    with pytest.raises(HumanApprovalPendingSignal):
        await adapter.invoke(request)
    assert len(recorded) == 1
    trace = recorded[0]
    assert trace["outcome"] == "human_approval_pending"
    assert trace["error_type"] == "HumanApprovalPendingSignal"
    assert trace["outcome"] != "error"
    assert trace["tool_name"] == "mcp.invoke"
    assert trace["permit_id"] is None


def test_emit_clients_disable_trust_env(monkeypatch):
    # Pre-fix: AsyncClient kept trust_env=True, so HTTP_PROXY/ALL_PROXY
    # could forward Basic-auth secrets (including loopback http) off-host.
    seen: list[dict] = []

    class RecordingClient:
        def __init__(self, **kwargs):
            seen.append(kwargs)
            self.is_closed = False
            self.trust_env = kwargs.get("trust_env", True)

        async def aclose(self):
            self.is_closed = True

    monkeypatch.setattr(httpx, "AsyncClient", RecordingClient)
    monkeypatch.setattr(langfuse_tracing, "_client", None, raising=False)
    monkeypatch.setattr(langfuse_tracing, "_client_config", None, raising=False)

    client = langfuse_tracing._get_client(_CONFIG)
    assert client.trust_env is False
    assert seen[0]["trust_env"] is False


async def test_emit_transport_client_disables_trust_env(monkeypatch):
    seen: list[dict] = []

    class RecordingClient:
        def __init__(self, **kwargs):
            seen.append(kwargs)
            self.is_closed = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc_info):
            return False

        @asynccontextmanager
        async def stream(self, method, url, **kwargs):
            yield httpx.Response(200, json={}, request=httpx.Request(method, url))

        async def aclose(self):
            self.is_closed = True

    monkeypatch.setattr(httpx, "AsyncClient", RecordingClient)
    await emit_invoke_trace(
        _CONFIG,
        tool_name="finance.abc123",
        permit_id=None,
        receipt_id=None,
        outcome="succeeded",
        latency_ms=1,
        started_at=_STARTED,
        ended_at=_ENDED,
        transport=httpx.MockTransport(lambda request: httpx.Response(200)),
    )
    assert seen
    assert all(entry.get("trust_env") is False for entry in seen)


@pytest.mark.parametrize("warm", [False, True])
async def test_shutdown_drains_before_clearing_shared_client(monkeypatch, warm):
    _configure_langfuse_env(monkeypatch)
    built, posted = [], []

    class TrackingClient:
        is_closed = False

        @asynccontextmanager
        async def stream(self, method, url, **kwargs):
            assert not self.is_closed
            posted.append(self)
            yield httpx.Response(200, json={}, request=httpx.Request(method, url))

        async def aclose(self):
            self.is_closed = True

    def build(config):
        built.append(TrackingClient())
        return built[-1]

    monkeypatch.setattr(langfuse_tracing, "_build_emit_client", build)
    monkeypatch.setattr(langfuse_tracing, "_client", None)
    monkeypatch.setattr(langfuse_tracing, "_client_config", None)
    if warm:
        schedule_invoke_trace(**_payload_kwargs(receipt_id=None))
        await langfuse_tracing.drain_pending()
        assert len(posted) == 1
    # No yield between scheduling and shutdown. An already queued export
    # must still obtain the client during the drain, even on first use.
    schedule_invoke_trace(**_payload_kwargs(receipt_id=None))
    await langfuse_tracing.shutdown()
    assert len(built) == 1
    assert posted == [built[0]] * (2 if warm else 1)
    assert built[0].is_closed
    assert langfuse_tracing._client is None
    assert not langfuse_tracing._pending_tasks


async def test_shutdown_blocks_new_work_during_drain(monkeypatch):
    _configure_langfuse_env(monkeypatch)
    monkeypatch.setattr(langfuse_tracing, "_client", None)
    monkeypatch.setattr(langfuse_tracing, "_shutting_down", True)
    schedule_invoke_trace(**_payload_kwargs(receipt_id=None))
    assert not langfuse_tracing._pending_tasks
    with pytest.raises(RuntimeError, match="unavailable during shutdown"):
        langfuse_tracing._get_client(_CONFIG)


async def test_close_that_suppresses_cancellation_does_not_hold_shutdown(monkeypatch):
    cancelled, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()

    class StubbornClient:
        is_closed = False

        async def aclose(self):
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelled.set()
                await release.wait()
            finally:
                finished.set()

    monkeypatch.setattr(langfuse_tracing, "_client", StubbornClient())
    monkeypatch.setattr(langfuse_tracing, "_CLOSE_TIMEOUT_SECONDS", 0.02)
    task = asyncio.create_task(langfuse_tracing.shutdown())
    try:
        done, _ = await asyncio.wait({task}, timeout=2)
        assert task in done
        await task
        await asyncio.wait_for(cancelled.wait(), timeout=1)
        assert not finished.is_set()
        assert langfuse_tracing._client is None
    finally:
        release.set()
        await asyncio.wait_for(finished.wait(), timeout=2)
        await task


def test_unsafe_hosts_are_rejected_without_logging_their_values(caplog):
    env = {"LANGFUSE_PUBLIC_KEY": "pk-test", "LANGFUSE_SECRET_KEY": "sk-test"}
    for host in (
        "https://user:private-value@example.test",
        "https://example.test/?secret=private-value",
        "https://example.test/#private-value",
        "http://private-value@localhost:3000",
        "https://[invalid",
        "https://example.test:99999",
    ):
        assert load_config({**env, "LANGFUSE_HOST": host}) is None
    assert "private-value" not in caplog.text
    assert caplog.text.count("LANGFUSE_HOST rejected") == 1
    assert "sk-test" not in repr(_CONFIG)


@pytest.mark.parametrize("mode", ["oversized", "encoded", "http_error"])
async def test_collector_stops_reading_and_closes_response(mode, caplog):
    events = []
    encodings = []

    class CollectorBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            events.append("start")
            yield b" " * 8192
            yield b" " * 8193
            events.append("read too far")
            yield b"private collector diagnostic"

        async def aclose(self):
            events.append("closed")

    def respond(request):
        encodings.append(request.headers.get("accept-encoding"))
        return httpx.Response(
            503 if mode == "http_error" else 200,
            headers={"content-encoding": "gzip"} if mode == "encoded" else {},
            stream=CollectorBody(),
        )

    await emit_invoke_trace(
        _CONFIG,
        **_payload_kwargs(receipt_id=None),
        transport=httpx.MockTransport(respond),
    )
    assert encodings == ["identity"]
    assert events == (["start", "closed"] if mode == "oversized" else ["closed"])
    assert "langfuse trace emit failed" in caplog.text
    assert "private collector diagnostic" not in caplog.text


@pytest.mark.parametrize("rejected", ["2", 2, 0])
async def test_partial_success_reports_only_the_rejection_count(caplog, rejected):
    def respond(request):
        return httpx.Response(
            200,
            json={
                "partialSuccess": {
                    "rejectedSpans": rejected,
                    "errorMessage": "private-value",
                }
            },
        )

    await emit_invoke_trace(
        _CONFIG,
        **_payload_kwargs(receipt_id=None),
        transport=httpx.MockTransport(respond),
    )
    assert ("langfuse rejected 2 span(s)" in caplog.text) == bool(rejected)
    assert "private-value" not in caplog.text
    assert "trace emit failed" not in caplog.text


async def test_outage_warnings_are_safe_and_rate_limited(monkeypatch, caplog):
    def fail(request):
        raise httpx.ConnectError("private-value", request=request)

    for _ in range(4):
        await emit_invoke_trace(
            _CONFIG,
            **_payload_kwargs(receipt_id=None),
            transport=httpx.MockTransport(fail),
        )
    assert caplog.text.count("langfuse trace emit failed") == 1
    assert "ConnectError" in caplog.text
    assert "private-value" not in caplog.text
    langfuse_tracing._last_warning["emit"] -= 61
    await emit_invoke_trace(
        _CONFIG,
        **_payload_kwargs(receipt_id=None),
        transport=httpx.MockTransport(lambda req: httpx.Response(503)),
    )
    assert caplog.text.count("langfuse trace emit failed") == 2
    assert "status=503" in caplog.text


@pytest.fixture
async def local_collector(monkeypatch, request):
    """Keep the adapter, scheduler and exporter real. Intercept only HTTP."""
    _configure_langfuse_env(monkeypatch)
    payloads = []
    status = getattr(request, "param", 200)

    def collect(export):
        payloads.append(json.loads(export.content))
        return httpx.Response(status, json={})

    build = langfuse_tracing._build_emit_client
    monkeypatch.setattr(langfuse_tracing, "_client", None)
    monkeypatch.setattr(langfuse_tracing, "_client_config", None)
    monkeypatch.setattr(
        langfuse_tracing,
        "_build_emit_client",
        lambda config: build(config, transport=httpx.MockTransport(collect)),
    )
    try:
        yield payloads
    finally:
        await langfuse_tracing.shutdown()


@pytest.mark.parametrize("local_collector", [200, 503], indirect=True)
async def test_governed_replay_exports_two_invokes_for_one_effect(
    client, clean_database, local_collector
):
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    headers = provisioned["agent_headers"]
    auth = await get_auth_context(headers["X-API-Key"])
    registry = get_service_registry()
    tool = "langfuse-replay"
    calls = []

    def echo(message):
        calls.append(message)
        return {"reply": "private-tool-result"}

    registry.register_local(
        service_id=tool,
        name=tool,
        description="Replay tracing test",
        category=ServiceCategory.AGENT_COMMS,
        func=echo,
        credits_per_unit=2.0,
        unit_name="call",
    )
    try:
        permit = await create_tool_permit(
            client, wallet_id=wallet_id, key_id=provisioned["key_id"], tool_name=tool
        )
        raw = {
            "params": {
                "name": tool,
                "arguments": {"message": "private-tool-input"},
                "mcpContext": {
                    "wallet_id": wallet_id,
                    "permit_id": permit["permit_id"],
                    "idempotency_key": "private-replay-key",
                },
            }
        }
        adapter = McpGovernedAdapter()
        request = await adapter.normalize_request(
            raw, auth=auth, money=get_agent_money()
        )
        first = await adapter.invoke(request)
        retry = await adapter.invoke(request)
        await langfuse_tracing.drain_pending()
        assert first.receipt is not None
        assert retry.receipt == first.receipt
        assert calls == ["private-tool-input"]
        stored, total = await get_receipt_service().list_receipts(
            wallet_id=wallet_id, tool=tool
        )
        assert total == 1
        assert _receipt_fields(stored[0])["receipt_id"] == first.receipt["receipt_id"]
        ledger = await client.get(f"/v1/billing/ledger/{wallet_id}", headers=headers)
        assert ledger.status_code == 200
        debits = [
            e
            for e in ledger.json()["entries"]
            if tool in e["description"] and e["service_category"] == "agent_comms"
        ]
        assert len(debits) == 1
        assert len(local_collector) == 2
        assert len({_spans(payload)[0]["traceId"] for payload in local_collector}) == 2
        for payload in local_collector:
            root, child = _spans(payload)
            assert child["parentSpanId"] == root["spanId"]
            assert (
                _attributes(root)["langfuse.trace.metadata.receipt_id"]
                == first.receipt["receipt_id"]
            )
            assert (
                _attributes(root)["langfuse.trace.metadata.permit_id"]
                == permit["permit_id"]
            )
            assert "private-" not in json.dumps(payload)
            assert child["name"] == "governed_invoke"
    finally:
        registry.unregister_local(tool)


async def test_unreceipted_denial_omits_caller_fields(
    client, clean_database, monkeypatch, local_collector
):
    async def refuse(**kwargs):
        raise OriginDenied("private-denial-detail")

    monkeypatch.setattr("app.routers.mcp._execute_registered_tool", refuse)
    provisioned = await provision_agent_wallet(client)
    auth = await get_auth_context(provisioned["agent_headers"]["X-API-Key"])
    adapter = McpGovernedAdapter()
    request = await adapter.normalize_request(
        {
            "params": {
                "name": "private-request-text",
                "arguments": {},
                "mcpContext": {
                    "wallet_id": provisioned["agent_wallet_id"],
                    "permit_id": "private-caller-input",
                },
            }
        },
        auth=auth,
        money=get_agent_money(),
    )
    with pytest.raises(OriginDenied, match="private-denial-detail"):
        await adapter.invoke(request)
    await langfuse_tracing.drain_pending()
    assert len(local_collector) == 1
    assert "private-" not in json.dumps(local_collector)
    root, child = _spans(local_collector[0])
    assert root["name"] == "mcp.invoke"
    assert child["name"] == "governed_invoke"
    attrs = _attributes(root)
    assert attrs["langfuse.trace.metadata.outcome"] == "denied"
    assert "langfuse.trace.metadata.permit_id" not in attrs
    assert "langfuse.trace.metadata.receipt_id" not in attrs


async def test_disabled_scope_stays_disabled_until_return(
    client, clean_database, monkeypatch, local_collector
):
    monkeypatch.setenv("LANGFUSE_HOST", "")

    async def pause(**kwargs):
        _configure_langfuse_env(monkeypatch)
        raise HumanApprovalPendingSignal("human_approval_pending")

    monkeypatch.setattr("app.routers.mcp._execute_registered_tool", pause)
    provisioned = await provision_agent_wallet(client)
    auth = await get_auth_context(provisioned["agent_headers"]["X-API-Key"])
    adapter = McpGovernedAdapter()
    request = await adapter.normalize_request(
        {
            "params": {
                "name": "langfuse-disabled",
                "arguments": {},
                "mcpContext": {"wallet_id": provisioned["agent_wallet_id"]},
            }
        },
        auth=auth,
        money=get_agent_money(),
    )
    with pytest.raises(HumanApprovalPendingSignal):
        await adapter.invoke(request)
    await langfuse_tracing.drain_pending()
    assert local_collector == []


# --- instance identity ---------------------------------------------------------
#
# Rule E1 (Self-Improving Loop dataset) attests a trace's emitter. The
# gateway resolves an instance identity once per process and carries it
# on the root span's trace metadata: deployment_id anchors the identity
# to a Railway deployment mining can check against deployment history,
# instance_id groups traces by emitting process, and instance_source
# labels how the identity was obtained, so a local or configured
# emitter can never present as a platform one. The fields are
# attestation against accidental foreign emitters (a local run sharing
# the Langfuse project), not authentication of origin.


@pytest.fixture
def fresh_instance_identity(monkeypatch):
    """Reset the identity resolver's per-process cache for one test."""
    monkeypatch.setattr(langfuse_tracing, "_instance_identity", None, raising=False)
    monkeypatch.setattr(
        langfuse_tracing, "_instance_identity_resolved", False, raising=False
    )


def test_payload_carries_instance_metadata():
    identity = langfuse_tracing.InstanceIdentity(
        instance_id="boot-uuid-1",
        deployment_id="deployment-123",
        instance_source="railway",
    )
    payload = build_invoke_payload(
        **_payload_kwargs(receipt_id=None, identity=identity)
    )
    root_attributes = _attributes(_spans(payload)[0])
    assert root_attributes["langfuse.trace.metadata.instance_id"] == "boot-uuid-1"
    assert root_attributes["langfuse.trace.metadata.deployment_id"] == "deployment-123"
    assert root_attributes["langfuse.trace.metadata.instance_source"] == "railway"
    # The existing linkage metadata is unchanged alongside the identity.
    assert root_attributes["langfuse.trace.metadata.permit_id"] == "permit-1"
    assert root_attributes["langfuse.trace.metadata.outcome"] == "succeeded"

    # A local identity has no deployment to anchor to: the deployment
    # key is omitted, not emitted empty.
    local = langfuse_tracing.InstanceIdentity(
        instance_id="boot-uuid-2",
        deployment_id=None,
        instance_source="local",
    )
    payload = build_invoke_payload(**_payload_kwargs(receipt_id=None, identity=local))
    root_attributes = _attributes(_spans(payload)[0])
    assert root_attributes["langfuse.trace.metadata.instance_id"] == "boot-uuid-2"
    assert root_attributes["langfuse.trace.metadata.instance_source"] == "local"
    assert "langfuse.trace.metadata.deployment_id" not in root_attributes


def test_payload_omits_instance_metadata_when_identity_absent():
    # Byte-compat pin: with no identity supplied, the root span's
    # metadata attribute set is exactly the pre-identity set.
    payload = build_invoke_payload(**_payload_kwargs(receipt_id=None))
    root_attributes = _attributes(_spans(payload)[0])
    metadata_attributes = {
        key: value
        for key, value in root_attributes.items()
        if key.startswith("langfuse.trace.metadata.")
    }
    assert metadata_attributes == {
        "langfuse.trace.metadata.permit_id": "permit-1",
        "langfuse.trace.metadata.outcome": "succeeded",
        "langfuse.trace.metadata.latency_ms": "1250",
    }


def test_instance_identity_prefers_railway_deployment(
    monkeypatch, fresh_instance_identity
):
    monkeypatch.setenv("RAILWAY_DEPLOYMENT_ID", "deployment-abc")
    monkeypatch.setenv("RAILWAY_REPLICA_ID", "replica-7")
    # A configured id never wins over a platform identity.
    monkeypatch.setenv("AMW_INSTANCE_ID", "configured-must-not-win")
    identity = langfuse_tracing.gateway_instance_identity()
    assert identity is not None
    assert identity.deployment_id == "deployment-abc"
    assert identity.instance_source == "railway"
    assert identity.replica_id == "replica-7"
    # The per-process component is a boot UUID in canonical hex form.
    assert uuid.UUID(identity.instance_id).hex == identity.instance_id
    # Resolved once per process: a second call returns the same identity.
    assert langfuse_tracing.gateway_instance_identity() is identity


def test_instance_identity_local_fallback(monkeypatch, fresh_instance_identity):
    monkeypatch.delenv("RAILWAY_DEPLOYMENT_ID", raising=False)
    monkeypatch.delenv("RAILWAY_REPLICA_ID", raising=False)
    monkeypatch.delenv("AMW_INSTANCE_ID", raising=False)
    identity = langfuse_tracing.gateway_instance_identity()
    assert identity is not None
    assert identity.instance_source == "local"
    assert identity.deployment_id is None
    assert uuid.UUID(identity.instance_id).hex == identity.instance_id
    # Two simulated process starts (fresh resolutions) mint distinct
    # boot ids: the id separates processes, it does not name a host.
    first = langfuse_tracing._resolve_instance_identity({})
    second = langfuse_tracing._resolve_instance_identity({})
    assert first.instance_source == second.instance_source == "local"
    assert first.instance_id != second.instance_id


def test_instance_identity_configured_override_is_labeled():
    identity = langfuse_tracing._resolve_instance_identity(
        {"AMW_INSTANCE_ID": "staging-gateway-1"}
    )
    assert identity.instance_source == "configured"
    assert identity.instance_id == "staging-gateway-1"
    assert identity.deployment_id is None


def test_instance_identity_resolver_never_raises(monkeypatch, fresh_instance_identity):
    # Blank or whitespace platform values count as absent and degrade
    # to the labeled local fallback rather than failing.
    identity = langfuse_tracing._resolve_instance_identity(
        {
            "RAILWAY_DEPLOYMENT_ID": "   ",
            "RAILWAY_REPLICA_ID": "",
            "AMW_INSTANCE_ID": " ",
        }
    )
    assert identity.instance_source == "local"
    assert identity.deployment_id is None
    assert identity.replica_id is None

    # A resolver failure degrades to no identity at all; it must never
    # raise into the invoke path.
    def broken(env):
        raise RuntimeError("resolver boom")

    monkeypatch.setattr(langfuse_tracing, "_resolve_instance_identity", broken)
    assert langfuse_tracing.gateway_instance_identity() is None


@pytest.mark.anyio
async def test_emit_carries_instance_metadata():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"successes": [], "errors": []})

    identity = langfuse_tracing.InstanceIdentity(
        instance_id="boot-uuid-3",
        deployment_id="deployment-456",
        instance_source="railway",
    )
    await emit_invoke_trace(
        _CONFIG,
        tool_name="finance.abc123",
        permit_id="permit-1",
        receipt_id=None,
        outcome="succeeded",
        latency_ms=1250,
        started_at=_STARTED,
        ended_at=_ENDED,
        identity=identity,
        transport=httpx.MockTransport(handler),
    )
    root_attributes = _attributes(_spans(captured["body"])[0])
    assert root_attributes["langfuse.trace.metadata.instance_id"] == "boot-uuid-3"
    assert root_attributes["langfuse.trace.metadata.deployment_id"] == "deployment-456"
    assert root_attributes["langfuse.trace.metadata.instance_source"] == "railway"


@pytest.mark.anyio
async def test_adapter_emits_instance_identity_on_all_outcome_paths(
    client, clean_database, monkeypatch, fresh_instance_identity, local_collector
):
    # A Railway-shaped environment: the resolver anchors to the
    # deployment id, and every outcome path's trace must carry the
    # identity the resolver resolved for this process.
    monkeypatch.setenv("RAILWAY_DEPLOYMENT_ID", "deployment-adapter-test")
    monkeypatch.delenv("AMW_INSTANCE_ID", raising=False)
    expected = langfuse_tracing.gateway_instance_identity()
    assert expected is not None
    assert expected.instance_source == "railway"

    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    auth = await get_auth_context(provisioned["agent_headers"]["X-API-Key"])
    money = get_agent_money()
    adapter = McpGovernedAdapter()
    registry = get_service_registry()

    entered = asyncio.Event()
    never = asyncio.Event()

    async def hung_tool(message="ok"):
        entered.set()
        await never.wait()
        return {"message": message}

    registry.register_local(
        service_id="langfuse-identity-echo",
        name="Langfuse Identity Echo",
        description="Governed tool for instance identity tests",
        category=ServiceCategory.AGENT_COMMS,
        func=lambda message="ok": {"message": message},
        credits_per_unit=2.0,
        unit_name="call",
    )
    registry.register_local(
        service_id="langfuse-identity-other",
        name="Langfuse Identity Other",
        description="Second governed tool, outside the echo permit's scope",
        category=ServiceCategory.AGENT_COMMS,
        func=lambda message="ok": {"message": message},
        credits_per_unit=2.0,
        unit_name="call",
    )
    registry.register_local(
        service_id="langfuse-identity-hung",
        name="Langfuse Identity Hung",
        description="Hung governed tool for the cancellation path",
        category=ServiceCategory.AGENT_COMMS,
        func=hung_tool,
        credits_per_unit=2.0,
        unit_name="call",
    )
    try:
        permit = await create_tool_permit(
            client,
            wallet_id=wallet_id,
            key_id=provisioned["key_id"],
            tool_name="langfuse-identity-echo",
        )

        def raw_for(tool_name, permit_id, key):
            return {
                "params": {
                    "name": tool_name,
                    "arguments": {"message": "hi"},
                    "mcpContext": {
                        "wallet_id": wallet_id,
                        "permit_id": permit_id,
                        "idempotency_key": key,
                    },
                }
            }

        # Success: the returned-result path through _trace_attempt.
        request = await adapter.normalize_request(
            raw_for("langfuse-identity-echo", permit["permit_id"], "identity-ok-1"),
            auth=auth,
            money=money,
        )
        result = await adapter.invoke(request)
        assert result.receipt is not None

        # Denial: the governance-exception path through _trace_attempt.
        denied_request = await adapter.normalize_request(
            raw_for("langfuse-identity-other", permit["permit_id"], "identity-deny-1"),
            auth=auth,
            money=money,
        )
        with pytest.raises(ToolPermissionDenied):
            await adapter.invoke(denied_request)

        # Cancellation: the CancelledError path through _trace_attempt —
        # the receipt-less shape whose attestation needs the identity
        # most, because no receipt exists to attest from. A second
        # wallet is provisioned for this leg, mirroring _cancel_scenario:
        # one permit per wallet in these fixtures.
        hung_provisioned = await provision_agent_wallet(client)
        hung_wallet_id = hung_provisioned["agent_wallet_id"]
        hung_auth = await get_auth_context(
            hung_provisioned["agent_headers"]["X-API-Key"]
        )
        hung_permit = await create_tool_permit(
            client,
            wallet_id=hung_wallet_id,
            key_id=hung_provisioned["key_id"],
            tool_name="langfuse-identity-hung",
        )
        hung_raw = {
            "params": {
                "name": "langfuse-identity-hung",
                "arguments": {"message": "hi"},
                "mcpContext": {
                    "wallet_id": hung_wallet_id,
                    "permit_id": hung_permit["permit_id"],
                    "idempotency_key": "identity-cancel-1",
                },
            }
        }
        hung_request = await adapter.normalize_request(
            hung_raw,
            auth=hung_auth,
            money=money,
        )
        task = asyncio.create_task(adapter.invoke(hung_request))
        await asyncio.wait_for(entered.wait(), timeout=10)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        await langfuse_tracing.drain_pending()
    finally:
        registry.unregister_local("langfuse-identity-echo")
        registry.unregister_local("langfuse-identity-other")
        registry.unregister_local("langfuse-identity-hung")
        # Leave the resolver cache unresolved so later tests in the
        # process resolve against their own environment.
        langfuse_tracing._instance_identity = None
        langfuse_tracing._instance_identity_resolved = False

    assert len(local_collector) == 3
    by_outcome = {}
    for payload in local_collector:
        root_attributes = _attributes(_spans(payload)[0])
        by_outcome[root_attributes["langfuse.trace.metadata.outcome"]] = root_attributes
    assert set(by_outcome) == {"success", "denied", "cancelled"}
    for root_attributes in by_outcome.values():
        assert (
            root_attributes["langfuse.trace.metadata.instance_id"]
            == expected.instance_id
        )
        assert (
            root_attributes["langfuse.trace.metadata.deployment_id"]
            == "deployment-adapter-test"
        )
        assert root_attributes["langfuse.trace.metadata.instance_source"] == "railway"


# --- trace id in the invoke response -----------------------------------------
#
# The Self-Improving Loop harness captures the scope-minted trace id from
# the invoke response at invoke time and compares it with the id the trace
# was emitted under (dataset assertion (d)). The scope tests above pin the
# in-process half of that link; these tests pin the response half: the
# adapter result carries the id out of the scope, _handle_tools_call puts
# it on the response dict beside permit_id, and the legacy HTTP route's
# response model keeps it. When tracing is unconfigured the id is absent,
# so those responses stay byte-identical.


async def _trace_id_scenario(client, *, service_id, idempotency_key):
    """Provision a wallet + permit and build the invoke inputs for a tool."""
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    registry = get_service_registry()
    registry.register_local(
        service_id=service_id,
        name=service_id,
        description="Governed tool for trace id response tests",
        category=ServiceCategory.AGENT_COMMS,
        func=lambda message="ok": {"message": message},
        credits_per_unit=2.0,
        unit_name="call",
    )
    permit = await create_tool_permit(
        client,
        wallet_id=wallet_id,
        key_id=provisioned["key_id"],
        tool_name=service_id,
    )
    auth = await get_auth_context(provisioned["agent_headers"]["X-API-Key"])
    money = get_agent_money()
    params = {
        "name": service_id,
        "arguments": {"message": "hi"},
        "mcpContext": {
            "wallet_id": wallet_id,
            "permit_id": permit["permit_id"],
            "idempotency_key": idempotency_key,
        },
    }
    adapter = McpGovernedAdapter()
    request = await adapter.normalize_request(
        {"params": params}, auth=auth, money=money
    )
    return adapter, request, params, auth, money


@pytest.mark.anyio
async def test_invoke_result_carries_scope_minted_trace_id(
    client, clean_database, local_collector
):
    adapter, request, _params, _auth, _money = await _trace_id_scenario(
        client, service_id="langfuse-trace-id", idempotency_key="trace-id-1"
    )
    try:
        result = await adapter.invoke(request)
        await langfuse_tracing.drain_pending()
        assert result.receipt is not None
        assert result.trace_id is not None
        assert len(result.trace_id) == 32
        assert all(char in "0123456789abcdef" for char in result.trace_id)
        # The returned id is the id the trace was actually emitted under:
        # the root span of the captured OTLP payload carries it unchanged.
        assert len(local_collector) == 1
        root_span, _child_span = _spans(local_collector[0])
        assert root_span["traceId"] == result.trace_id
    finally:
        get_service_registry().unregister_local("langfuse-trace-id")


@pytest.mark.anyio
async def test_handle_tools_call_surfaces_trace_id(
    client, clean_database, local_collector
):
    _adapter, _request, params, auth, money = await _trace_id_scenario(
        client, service_id="langfuse-trace-id-rpc", idempotency_key="trace-id-2"
    )
    try:
        response = await _handle_tools_call(
            params,
            auth=auth,
            money=money,
            transport="jsonrpc",
            endpoint="/mcp/messages",
            request_id=None,
        )
        await langfuse_tracing.drain_pending()
        assert len(local_collector) == 1
        root_span, _child_span = _spans(local_collector[0])
        assert response["trace_id"] == root_span["traceId"]
    finally:
        get_service_registry().unregister_local("langfuse-trace-id-rpc")


@pytest.mark.anyio
async def test_trace_id_absent_when_tracing_unconfigured(
    client, clean_database, monkeypatch
):
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_HOST", raising=False)
    assert load_config() is None
    adapter, request, params, auth, money = await _trace_id_scenario(
        client, service_id="langfuse-trace-id-off", idempotency_key="trace-id-3"
    )
    try:
        result = await adapter.invoke(request)
        assert result.receipt is not None
        assert result.trace_id is None
        # The second call carries a distinct payload: under the cross-key
        # duplicate guard, an identical payload on the same permit under a
        # fresh key is a duplicate of the invoke above and is denied by
        # design. This test asserts trace behaviour, not dedup, so it varies
        # the payload to stay off the guard's path.
        response = await _handle_tools_call(
            {**params, "arguments": {"message": "hi again"}},
            auth=auth,
            money=money,
            transport="jsonrpc",
            endpoint="/mcp/messages",
            request_id=None,
            idempotency_key="trace-id-4",
        )
        assert "trace_id" not in response
    finally:
        get_service_registry().unregister_local("langfuse-trace-id-off")


@pytest.mark.anyio
async def test_legacy_http_invoke_surfaces_trace_id(
    client, clean_database, local_collector
):
    _adapter, _request, params, auth, money = await _trace_id_scenario(
        client, service_id="langfuse-trace-id-legacy", idempotency_key="trace-id-5"
    )
    try:
        context = params["mcpContext"]
        response = await _invoke_tool_response(
            "langfuse-trace-id-legacy",
            ToolCallRequest(
                name="langfuse-trace-id-legacy",
                arguments=params["arguments"],
                mcp_context=McpContext(
                    wallet_id=context["wallet_id"],
                    permit_id=context["permit_id"],
                    idempotency_key=context["idempotency_key"],
                ),
            ),
            Request({"type": "http", "headers": []}),
            Response(),
            auth,
            money,
        )
        await langfuse_tracing.drain_pending()
        assert len(local_collector) == 1
        root_span, _child_span = _spans(local_collector[0])
        assert response.trace_id == root_span["traceId"]
        assert response.model_dump()["trace_id"] == root_span["traceId"]
    finally:
        get_service_registry().unregister_local("langfuse-trace-id-legacy")


def test_tool_call_response_omits_trace_id_when_none():
    unconfigured = ToolCallResponse(content=[], trace_id=None)
    assert "trace_id" not in unconfigured.model_dump()
    traced = ToolCallResponse(content=[], trace_id=_TRACE_ID)
    assert traced.model_dump()["trace_id"] == _TRACE_ID
