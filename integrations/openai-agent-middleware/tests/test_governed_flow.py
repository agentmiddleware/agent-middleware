"""Test transcript retries and application-approved operations on a mock transport.

The transcript path uses the model's tool call ID. An approved operation
keeps its own identity when a new plan assigns a different tool call ID.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from b2a_sdk import request_key
from b2a_sdk.errors import APIError, TransportError

from openai_b2a import (
    ApprovedOperation,
    B2AClient,
    GovernedToolResult,
    GovernedToolRunner,
    InMemoryOperationKeyStore,
    JsonFileOperationKeyStore,
    OperationRecord,
    PermitRecord,
    RecoveryRequired,
    normalize_tool_call,
)
from openai_b2a.runner import function_name_for

TOOL = "partner.notes.write"
WALLET = "wallet-1"


def _permit_payload(permit_id: str = "permit-1") -> dict:
    now = datetime.now(UTC)
    return {
        "permit_id": permit_id,
        "issuer_wallet_id": WALLET,
        "subject_wallet_id": WALLET,
        "subject_key_id": "key-1",
        "scopes": [f"tool:{TOOL}:invoke", "billing:charge"],
        "allowed_tools": [TOOL],
        "max_credits": "100",
        "spent_credits": "0",
        "expires_at": (now + timedelta(minutes=30)).isoformat(),
        "nonce": "nonce-1",
        "status": "active",
        "signature": "sig-permit-1",
        "key_id": "signing-key-1",
        "issued_at": now.isoformat(),
        "revoked_at": None,
    }


def _receipt_payload(idempotency_key: str, receipt_id: str = "rcpt-1", tool: str = TOOL) -> dict:
    return {
        "receipt_id": receipt_id,
        "idempotency_record_id": "idem-1",
        "permit_id": "permit-1",
        "wallet_id": WALLET,
        "key_id": "key-1",
        "tool": tool,
        "request_hash": "a" * 64,
        "response_hash": "b" * 64,
        "ledger_entry_id": "ledger-1",
        "dispatch_attempt_id": None,
        "credits_authorized": "2",
        "credits_charged": "2",
        "outcome": "success",
        "audit_event_id": "audit-1",
        "created_at": datetime.now(UTC).isoformat(),
        "signature": "sig-receipt-1",
        "signature_key_id": "signing-key-1",
        "idempotency_key": idempotency_key,
    }


class FakeTrustPlane:
    """A minimal server: permits replay by key, invokes replay by key."""

    def __init__(self) -> None:
        self.permit_requests: list[httpx.Request] = []
        self.invoke_requests: list[httpx.Request] = []
        self._receipts: dict[str, str] = {}  # idempotency key -> receipt id

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/permits":
            self.permit_requests.append(request)
            body = json.loads(request.content)
            permit = _permit_payload()
            for field in ("business_operation_id", "outcome_contract"):
                if field in body:
                    permit[field] = body[field]
            return httpx.Response(201, json=permit)
        if request.url.path == "/mcp/messages":
            self.invoke_requests.append(request)
            body = json.loads(request.content)
            key = body["params"]["mcpContext"]["idempotency_key"]
            assert request.headers["idempotency-key"] == key
            receipt_id = self._receipts.setdefault(key, f"rcpt-{len(self._receipts) + 1}")
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {
                        "content": [{"type": "text", "text": "ok"}],
                        "structuredContent": {"ok": True},
                        "isError": False,
                        # Echo the invoked tool: the SDK refuses a receipt that
                        # names a different call than the one just made.
                        "receipt": _receipt_payload(key, receipt_id, body["params"]["name"]),
                    },
                },
            )
        return httpx.Response(404, json={"detail": "unexpected path"})


def _client(plane: FakeTrustPlane) -> B2AClient:
    return B2AClient(api_key="test-key", base_url="http://trust.test", transport=plane.transport())


def _chat_tool_call(call_id: str = "call_abc123", arguments: str = '{"text": "hi"}'):
    """The Chat Completions shape: attribute objects with a JSON-string arguments."""
    return SimpleNamespace(
        id=call_id,
        type="function",
        function=SimpleNamespace(name=function_name_for(TOOL), arguments=arguments),
    )


# ── operation identity ───────────────────────────────────────────────────────


async def test_tool_call_id_is_the_operation_key_on_the_wire():
    plane = FakeTrustPlane()
    runner = GovernedToolRunner(_client(plane), wallet_id=WALLET, run_id="run-1")
    runner.register_tool(TOOL, description="Append a note")

    result = await runner.run(_chat_tool_call("call_abc123"))

    assert result.idempotency_key == "oai-call_abc123"
    invoke = json.loads(plane.invoke_requests[0].content)
    assert invoke["params"]["name"] == TOOL
    assert invoke["params"]["arguments"] == {"text": "hi"}
    assert invoke["params"]["mcpContext"]["idempotency_key"] == "oai-call_abc123"
    assert plane.invoke_requests[0].headers["idempotency-key"] == "oai-call_abc123"
    # The permit is scoped to the run and the tool, and its key is stable.
    assert plane.permit_requests[0].headers["idempotency-key"] == f"oai-permit-run-1-{TOOL}"
    permit_body = json.loads(plane.permit_requests[0].content)
    assert permit_body["allowed_tools"] == [TOOL]
    assert permit_body["max_credits"] == "100"


async def test_retrying_the_same_tool_call_is_one_action():
    plane = FakeTrustPlane()
    runner = GovernedToolRunner(_client(plane), wallet_id=WALLET, run_id="run-1")
    runner.register_tool(TOOL, description="Append a note")

    first = await runner.run(_chat_tool_call("call_abc123"))
    second = await runner.run(_chat_tool_call("call_abc123"))

    assert first.receipt.receipt_id == second.receipt.receipt_id
    keys = {
        json.loads(r.content)["params"]["mcpContext"]["idempotency_key"]
        for r in plane.invoke_requests
    }
    assert keys == {"oai-call_abc123"}, "a retry must never carry a fresh key"
    assert len(plane.permit_requests) == 1, "the recorded permit is reused, not re-minted"


async def test_distinct_tool_calls_are_distinct_actions_under_one_permit():
    plane = FakeTrustPlane()
    runner = GovernedToolRunner(_client(plane), wallet_id=WALLET, run_id="run-1")
    runner.register_tool(TOOL, description="Append a note")

    results = await runner.run_all([_chat_tool_call("call_1"), _chat_tool_call("call_2")])

    assert [r.idempotency_key for r in results] == ["oai-call_1", "oai-call_2"]
    assert results[0].receipt.receipt_id != results[1].receipt.receipt_id
    assert len(plane.permit_requests) == 1


async def test_a_resumed_process_reuses_the_persisted_key_and_permit(tmp_path):
    """Simulates a crash after the first attempt: a brand-new runner on the same
    store sends the same key and never asks for a second permit."""
    plane = FakeTrustPlane()
    store_path = tmp_path / "operations.json"

    first_process = GovernedToolRunner(
        _client(plane),
        wallet_id=WALLET,
        run_id="run-1",
        key_store=JsonFileOperationKeyStore(store_path),
    )
    first_process.register_tool(TOOL, description="Append a note")
    first = await first_process.run(_chat_tool_call("call_abc123"))

    resumed = GovernedToolRunner(
        _client(plane),
        wallet_id=WALLET,
        run_id="run-1",
        key_store=JsonFileOperationKeyStore(store_path),
    )
    resumed.register_tool(TOOL, description="Append a note")
    second = await resumed.run(_chat_tool_call("call_abc123"))

    assert second.receipt.receipt_id == first.receipt.receipt_id
    assert len(plane.permit_requests) == 1
    assert len(plane.invoke_requests) == 2
    persisted = json.loads(store_path.read_text())
    operation = persisted["operations"]["call_abc123"]
    assert operation["idempotency_key"] == "oai-call_abc123"
    assert operation["permit_id"] == "permit-1"
    assert operation["receipt_id"] == first.receipt.receipt_id

    # The next tool call in the resumed process reuses the recorded permit:
    # no new permit request, so no fresh expires_at under the same key.
    third = await resumed.run(_chat_tool_call("call_def456"))
    assert third.receipt.receipt_id != first.receipt.receipt_id
    assert len(plane.permit_requests) == 1
    assert persisted["permits"][f"oai-permit-run-1-{TOOL}"]["permit_id"] == "permit-1"


async def test_record_is_durable_before_the_first_network_call():
    """A crash between "the model asked" and the permit request must leave a
    record behind so the retry reuses the key. The permit request fails here;
    the record already exists."""

    def failing(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    store = InMemoryOperationKeyStore()
    client = B2AClient(
        api_key="test-key", base_url="http://trust.test", transport=httpx.MockTransport(failing)
    )
    runner = GovernedToolRunner(client, wallet_id=WALLET, run_id="run-1", key_store=store)
    runner.register_tool(TOOL, description="Append a note")

    with pytest.raises(TransportError):
        await runner.run(_chat_tool_call("call_abc123"))

    record = store.get_operation("call_abc123")
    assert record is not None
    assert record.idempotency_key == "oai-call_abc123"
    assert record.permit_idempotency_key == f"oai-permit-run-1-{TOOL}"
    assert record.permit_id is None and record.receipt_id is None
    permit = store.get_permit(record.permit_idempotency_key)
    assert permit is not None, "the permit request is fixed before it is sent"
    assert permit.expires_at and permit.permit_id is None


async def test_permit_retry_after_crash_resends_the_identical_body(tmp_path):
    """The server hashes the whole permit body. Re-sending a new expires_at
    under the same key would be refused, so the recorded timestamp is reused."""
    calls: list[bytes] = []
    store_path = tmp_path / "operations.json"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/permits":
            calls.append(request.content)
            persisted = json.loads(store_path.read_text())
            assert persisted["permits"][f"oai-permit-run-1-{TOOL}"][
                "request_payload"
            ] == json.loads(request.content)
            if len(calls) == 1:
                raise httpx.ConnectError("boom", request=request)
            return httpx.Response(201, json=_permit_payload())
        body = json.loads(request.content)
        key = body["params"]["mcpContext"]["idempotency_key"]
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": body["id"],
                "result": {
                    "content": [],
                    "structuredContent": None,
                    "isError": False,
                    "receipt": _receipt_payload(key),
                },
            },
        )

    store = JsonFileOperationKeyStore(store_path)
    client = B2AClient(
        api_key="test-key", base_url="http://trust.test", transport=httpx.MockTransport(handler)
    )
    runner = GovernedToolRunner(client, wallet_id=WALLET, run_id="run-1", key_store=store)
    runner.register_tool(TOOL, description="Append a note")
    with pytest.raises(TransportError):
        await runner.run(_chat_tool_call("call_abc123"))
    resumed = GovernedToolRunner(
        client,
        wallet_id=WALLET,
        run_id="run-1",
        key_store=JsonFileOperationKeyStore(store_path),
        permit_budget=Decimal(900),
        permit_ttl_minutes=120,
    )
    resumed.register_tool(TOOL, description="Append a note")
    await resumed.run(_chat_tool_call("call_abc123"))

    assert len(calls) == 2
    assert calls[0] == calls[1], "the retried permit request must be byte-for-byte the same"
    assert json.loads(calls[1])["max_credits"] == "100"


# Application-owned operation identity


_REFUND = {"payment_intent": "pi_" + uuid4().hex, "amount": 1, "currency": "usd"}


def _approval():
    return ApprovedOperation(
        principal="owner",
        provider_target="target",
        business_operation_id="installment.1",
        wallet_id=WALLET,
        tool_name=TOOL,
        arguments=dict(_REFUND),
        intent_id="caller-op",
        outcome_contract="stripe:test-refund@1",
    )


def _approved_runner(plane, store, *, wallet=WALLET, run_id="run-1"):
    runner = GovernedToolRunner(_client(plane), wallet_id=wallet, run_id=run_id, key_store=store)
    runner.register_tool(TOOL, description="Record refund")
    runner.register_tool("partner.notes.count", description="Count notes")
    return runner


def _approved_call(operation, call_id="call_original"):
    call = _chat_tool_call(call_id, json.dumps(operation.arguments))
    call.function.name = function_name_for(operation.tool_name)
    return call


async def _get_intent(record):
    assert record.permit_id
    # Same opaque transport input as the SDK wire test. No signing in this fixture.
    return "separate-grant"


async def test_approved_replan_preserves_original_request_and_transcript_records(tmp_path):
    plane = FakeTrustPlane()
    path = tmp_path / "operations.json"
    operation = _approval()
    runner = _approved_runner(plane, JsonFileOperationKeyStore(path))
    legacy = await runner.run(_chat_tool_call())
    get_intent = AsyncMock(side_effect=_get_intent)
    first = await runner.run_approved(
        _approved_call(operation), operation=operation, get_intent=get_intent
    )
    resumed = _approved_runner(plane, JsonFileOperationKeyStore(path), run_id="run-2")
    replay = await resumed.run_approved(
        _approved_call(operation, "call_replanned"), operation=operation, get_intent=get_intent
    )
    key = request_key.for_operation(
        principal=operation.principal,
        provider_target=operation.provider_target,
        business_operation_id=operation.business_operation_id,
    )
    assert first.idempotency_key == replay.idempotency_key == key
    assert first.receipt.receipt_id == replay.receipt.receipt_id
    assert replay.tool_call_id == "call_replanned"
    assert get_intent.await_count == 2
    assert len(plane.permit_requests) == 2  # One legacy, one approved.
    permit = json.loads(plane.permit_requests[-1].content)
    assert permit["business_operation_id"] == operation.business_operation_id
    assert permit["outcome_contract"] == operation.outcome_contract
    assert len(plane.invoke_requests) == 3
    original, retried = plane.invoke_requests[1:]
    assert original.content == retried.content
    assert retried.headers["X-AMW-Intent"] == "separate-grant"
    assert json.loads(retried.content)["params"]["mcpContext"]["intent_id"] == operation.intent_id
    assert "separate-grant" not in path.read_text() and "test-key" not in path.read_text()
    restored = _approved_runner(plane, JsonFileOperationKeyStore(path))
    assert (await restored.run(_chat_tool_call())).receipt.receipt_id == legacy.receipt.receipt_id


async def test_equal_partial_refunds_get_distinct_issuance_and_invocation_keys(tmp_path):
    plane = FakeTrustPlane()
    runner = _approved_runner(plane, JsonFileOperationKeyStore(tmp_path / "operations.json"))
    first = _approval()
    second = replace(first, business_operation_id="installment.2", intent_id=None)
    for approved in (first, second):
        result = await runner.run_approved(
            _approved_call(approved), operation=approved, get_intent=_get_intent
        )
        assert isinstance(result, GovernedToolResult)
    for requests in (plane.permit_requests, plane.invoke_requests):
        assert len({r.headers["idempotency-key"] for r in requests}) == 2


@pytest.mark.parametrize("reason", ["human_approval_pending", "human_approval_unavailable"])
async def test_paused_approval_can_resume_but_a_later_timeout_stays_held(tmp_path, reason):
    operation = _approval()
    path = tmp_path / "operations.json"

    class PausedPlane(FakeTrustPlane):
        def __call__(self, request):
            if request.url.path == "/mcp/messages" and not self.invoke_requests:
                self.invoke_requests.append(request)
                return httpx.Response(
                    200,
                    json={
                        "jsonrpc": "2.0",
                        "id": json.loads(request.content)["id"],
                        "error": {"code": -32005, "message": reason},
                    },
                )
            response = super().__call__(request)
            if request.url.path == "/mcp/messages" and reason == "human_approval_unavailable":
                raise httpx.ReadTimeout("lost acknowledgement", request=request)
            return response

    plane = PausedPlane()

    async def attempt(call_id):
        runner = _approved_runner(plane, JsonFileOperationKeyStore(path))
        return await runner.run_approved(
            _approved_call(operation, call_id), operation=operation, get_intent=_get_intent
        )

    paused = await attempt("call_original")
    assert paused.reason == paused.record.retry_reason == reason
    resumed = await attempt("call_resumed")
    if reason == "human_approval_pending":
        assert resumed.receipt.outcome == "success"
    else:
        assert resumed.reason == "dispatch_unresolved"
        assert (await attempt("call_held")).reason == "dispatch_unresolved"
    assert len(plane.permit_requests) == 1
    original, retried = plane.invoke_requests
    assert original.content == retried.content


@pytest.mark.parametrize("stage", ["before_permit", "lost_permit", "lost_reply", "uncertain"])
async def test_approved_restart_uses_saved_request_and_holds_ambiguous_dispatch(tmp_path, stage):
    path = tmp_path / "operations.json"
    operation = _approval()
    observed = []

    class InterruptedPlane(FakeTrustPlane):
        def __call__(self, request):
            saved = JsonFileOperationKeyStore(path).get_approved(operation.business_operation_id)
            assert json.loads(saved.arguments_json) == operation.arguments
            if request.url.path == "/v1/permits":
                observed.append(request)
                assert json.loads(saved.permit_request_json) == json.loads(request.content)
                assert request.headers["idempotency-key"] == saved.permit_idempotency_key
                if stage == "before_permit" and len(observed) == 1:
                    raise httpx.ConnectError("before send", request=request)
            else:
                assert saved.dispatch_started and saved.permit_id
                assert request.headers["idempotency-key"] == saved.idempotency_key
                if stage == "uncertain":
                    return _response_with_receipt_field(
                        super().__call__, "outcome", "delivery_uncertain"
                    )(request)
            response = super().__call__(request)
            if (stage == "lost_permit" and len(observed) == 1) or (
                stage == "lost_reply" and request.url.path == "/mcp/messages"
            ):
                raise httpx.ReadTimeout("lost response", request=request)
            return response

    plane = InterruptedPlane()
    runner = _approved_runner(plane, JsonFileOperationKeyStore(path))
    interrupted = await runner.run_approved(
        _approved_call(operation), operation=operation, get_intent=_get_intent
    )
    assert isinstance(interrupted, RecoveryRequired)
    saved = JsonFileOperationKeyStore(path).get_approved(operation.business_operation_id)
    if stage == "uncertain":
        assert saved.receipt_id and saved.outcome == "delivery_uncertain"
    else:
        assert saved.receipt_id is None
    resumed = _approved_runner(plane, JsonFileOperationKeyStore(path), run_id="run-2")
    result = await resumed.run_approved(
        _approved_call(operation, "call_next"), operation=operation, get_intent=_get_intent
    )
    if stage in {"lost_reply", "uncertain"}:
        assert isinstance(result, RecoveryRequired)
        assert result.record == saved and saved.dispatch_started
        assert len(observed) == 1
    else:
        assert isinstance(result, GovernedToolResult)
        assert result.idempotency_key == saved.idempotency_key
        assert len(observed) == 2
        assert observed[0].content == observed[1].content
        assert observed[0].headers["idempotency-key"] == observed[1].headers["idempotency-key"]
    assert len(plane.invoke_requests) == 1


@pytest.mark.parametrize(
    "change",
    [
        {"principal": "another"},
        {"provider_target": "another"},
        {"wallet_id": "wallet-other"},
        {"tool_name": "partner.notes.count"},
        {"intent_id": "different"},
        {"outcome_contract": None},
        {"arguments": {**_REFUND, "payment_intent": "pi_" + uuid4().hex}},
        {"arguments": {**_REFUND, "amount": True}},
    ],
)
async def test_approved_restart_refuses_changed_binding_before_network(tmp_path, change):
    plane = FakeTrustPlane()
    path = tmp_path / "operations.json"
    runner = _approved_runner(plane, JsonFileOperationKeyStore(path))
    original = _approval()
    result = await runner.run_approved(
        _approved_call(original), operation=original, get_intent=_get_intent
    )
    assert isinstance(result, GovernedToolResult)
    before = path.read_bytes()
    changed = replace(original, **change)
    resumed = _approved_runner(plane, JsonFileOperationKeyStore(path), wallet=changed.wallet_id)
    decision = await resumed.run_approved(
        _approved_call(changed, "call_new"), operation=changed, get_intent=_get_intent
    )
    assert isinstance(decision, RecoveryRequired)
    assert path.read_bytes() == before
    assert len(plane.permit_requests) == len(plane.invoke_requests) == 1


async def test_approval_requires_durable_identity_matching_arguments_and_a_grant(tmp_path):
    plane = FakeTrustPlane()
    operation = _approval()
    path = tmp_path / "operations.json"
    runner = _approved_runner(plane, JsonFileOperationKeyStore(path))
    memory = _approved_runner(plane, InMemoryOperationKeyStore())
    call = _approved_call(operation)
    for candidate, message, approval in (
        (runner, call, None),
        (runner, call, replace(operation, business_operation_id="")),
        (runner, call, replace(operation, principal=" ")),
        (runner, call, replace(operation, intent_id="\t")),
        (memory, call, operation),
        (runner, _chat_tool_call(), operation),
    ):
        decision = await candidate.run_approved(message, operation=approval, get_intent=_get_intent)
        assert isinstance(decision, RecoveryRequired)
    assert not plane.permit_requests
    decision = await runner.run_approved(
        call, operation=operation, get_intent=AsyncMock(return_value=None)
    )
    assert isinstance(decision, RecoveryRequired)
    assert not plane.invoke_requests
    malformed = await runner.run_approved(
        call, operation=operation, get_intent=AsyncMock(return_value="malformed grant")
    )
    assert isinstance(malformed, RecoveryRequired) and not malformed.record.dispatch_started
    # The permit ID was saved before asking the application for the grant.
    resumed = _approved_runner(plane, JsonFileOperationKeyStore(path), run_id="run-2")
    unavailable = await resumed.run_approved(
        call, operation=operation, get_intent=AsyncMock(side_effect=TimeoutError)
    )
    assert isinstance(unavailable, RecoveryRequired)
    replay = await resumed.run_approved(call, operation=operation, get_intent=_get_intent)
    assert replay.idempotency_key == decision.record.idempotency_key
    assert len(plane.permit_requests) == len(plane.invoke_requests) == 1


@pytest.mark.parametrize("name", ["Authorization", "X-AMW-Intent", "api_key", "private_key"])
async def test_credentials_in_approved_arguments_never_reach_the_store(tmp_path, name):
    path = tmp_path / "operations.json"
    plane = FakeTrustPlane()
    operation = replace(_approval(), arguments={"metadata": [{name: "forbidden"}]})
    runner = _approved_runner(plane, JsonFileOperationKeyStore(path))
    decision = await runner.run_approved(
        _approved_call(operation), operation=operation, get_intent=_get_intent
    )
    assert isinstance(decision, RecoveryRequired)
    assert not path.exists() and not plane.permit_requests and not plane.invoke_requests


async def test_unfinished_approval_without_retry_reason_can_advance(tmp_path):
    path = tmp_path / "operations.json"
    plane = FakeTrustPlane()
    operation = _approval()
    runner = _approved_runner(plane, JsonFileOperationKeyStore(path))
    pending = await runner.run_approved(
        _approved_call(operation), operation=operation, get_intent=AsyncMock(return_value=None)
    )
    assert pending.reason == "grant_required"
    saved = json.loads(path.read_text())
    del saved["approved_operations"][operation.business_operation_id]["retry_reason"]
    path.write_text(json.dumps(saved))

    store = JsonFileOperationKeyStore(path)
    resumed = _approved_runner(plane, store)
    result = await resumed.run_approved(
        _approved_call(operation, "call_resumed"), operation=operation, get_intent=_get_intent
    )
    assert isinstance(result, GovernedToolResult)
    assert result.idempotency_key == pending.record.idempotency_key
    assert result.receipt.permit_id == pending.record.permit_id
    assert (
        store.get_approved(operation.business_operation_id).receipt_id == result.receipt.receipt_id
    )
    assert len(plane.permit_requests) == len(plane.invoke_requests) == 1


async def test_inconsistent_progress_cannot_reopen_a_completed_approval(tmp_path):
    path = tmp_path / "operations.json"
    plane = FakeTrustPlane()
    operation = _approval()
    runner = _approved_runner(plane, JsonFileOperationKeyStore(path))
    call = _approved_call(operation)
    await runner.run_approved(call, operation=operation, get_intent=_get_intent)
    saved = json.loads(path.read_text())
    saved["approved_operations"][operation.business_operation_id]["permit_id"] = None
    path.write_text(json.dumps(saved))
    decision = await runner.run_approved(call, operation=operation, get_intent=_get_intent)
    assert isinstance(decision, RecoveryRequired)
    assert len(plane.permit_requests) == len(plane.invoke_requests) == 1


def test_two_approved_writers_cannot_commit_conflicting_first_snapshots(tmp_path):
    path = tmp_path / "operations.json"
    plane = FakeTrustPlane()
    barrier = Barrier(2, timeout=10)

    class RacingStore(JsonFileOperationKeyStore):
        def reserve_approved(self, record):
            barrier.wait()
            return super().reserve_approved(record)

    def submit(amount):
        operation = replace(_approval(), arguments={**_REFUND, "amount": amount})
        runner = _approved_runner(plane, RacingStore(path))
        return asyncio.run(
            runner.run_approved(
                _approved_call(operation), operation=operation, get_intent=_get_intent
            )
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, (1, 2)))
    assert sum(isinstance(r, GovernedToolResult) for r in results) == 1
    assert sum(isinstance(r, RecoveryRequired) for r in results) == 1
    assert len(plane.permit_requests) == len(plane.invoke_requests) == 1
    saved = JsonFileOperationKeyStore(path).get_approved(_approval().business_operation_id)
    sent = json.loads(plane.invoke_requests[0].content)["params"]["arguments"]
    assert json.loads(saved.arguments_json) == sent


# ── refusals ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("bad_id", [None, "", "   ", " call_1", "call_1 ", "call\n1", "call_é"])
async def test_tool_call_without_a_usable_id_is_refused_before_any_network_call(bad_id):
    plane = FakeTrustPlane()
    runner = GovernedToolRunner(_client(plane), wallet_id=WALLET, run_id="run-1")

    with pytest.raises(ValueError):
        await runner.run(_chat_tool_call(bad_id))  # type: ignore[arg-type]

    assert plane.permit_requests == [] and plane.invoke_requests == []


async def test_over_long_tool_call_id_is_refused_before_any_network_call():
    plane = FakeTrustPlane()
    runner = GovernedToolRunner(_client(plane), wallet_id=WALLET, run_id="run-1")
    with pytest.raises(ValueError, match="too long"):
        await runner.run(_chat_tool_call("c" * 125))
    assert plane.invoke_requests == []


def test_responses_api_item_id_is_not_mistaken_for_the_call_id():
    item = {
        "type": "function_call",
        "id": "fc_item_999",  # the item id, not the operation identity
        "call_id": "call_xyz",
        "name": function_name_for(TOOL),
        "arguments": '{"text": "hi"}',
    }
    call = normalize_tool_call(item)
    assert call.id == "call_xyz"
    assert call.arguments == {"text": "hi"}


def test_chat_completions_dict_shape_is_accepted():
    call = normalize_tool_call(
        {"id": "call_1", "type": "function", "function": {"name": "f", "arguments": "{}"}}
    )
    assert call == normalize_tool_call(
        SimpleNamespace(id="call_1", function=SimpleNamespace(name="f", arguments=None))
    )


def test_arguments_must_be_a_json_object():
    with pytest.raises(TypeError):
        normalize_tool_call({"id": "call_1", "function": {"name": "f", "arguments": "[1, 2]"}})


async def test_a_recorded_tool_call_cannot_be_replayed_as_a_different_tool():
    plane = FakeTrustPlane()
    runner = GovernedToolRunner(_client(plane), wallet_id=WALLET, run_id="run-1")
    runner.register_tool(TOOL, description="Append a note")
    runner.register_tool("partner.notes.count", description="Count notes")
    await runner.run(_chat_tool_call("call_abc123"))

    other = SimpleNamespace(
        id="call_abc123",
        function=SimpleNamespace(name=function_name_for("partner.notes.count"), arguments="{}"),
    )
    with pytest.raises(ValueError, match="first recorded"):
        await runner.run(other)


@pytest.mark.parametrize("run_id", ["", "  ", " run-1", "run-1 ", "run\n1", "run-é"])
def test_run_id_must_be_a_stable_printable_identifier(run_id):
    with pytest.raises(ValueError):
        GovernedToolRunner(_client(FakeTrustPlane()), wallet_id=WALLET, run_id=run_id)


# ── OpenAI plumbing ──────────────────────────────────────────────────────────


def test_register_tool_returns_an_openai_function_definition_and_maps_back():
    runner = GovernedToolRunner(_client(FakeTrustPlane()), wallet_id=WALLET, run_id="run-1")
    definition = runner.register_tool(
        TOOL,
        description="Append a note",
        parameters={"type": "object", "properties": {"text": {"type": "string"}}},
    )
    assert definition["type"] == "function"
    assert definition["function"]["name"] == "partner_notes_write"
    assert definition["function"]["parameters"]["properties"]["text"] == {"type": "string"}
    assert runner.tool_name_for("partner_notes_write") == TOOL


def test_register_tool_refuses_two_tools_that_collapse_to_one_function_name():
    runner = GovernedToolRunner(_client(FakeTrustPlane()), wallet_id=WALLET, run_id="run-1")
    runner.register_tool("a.b", description="x")
    with pytest.raises(ValueError, match="already maps"):
        runner.register_tool("a_b", description="y")


async def test_results_render_as_chat_and_responses_outputs():
    plane = FakeTrustPlane()
    runner = GovernedToolRunner(_client(plane), wallet_id=WALLET, run_id="run-1")
    runner.register_tool(TOOL, description="Append a note")
    result = await runner.run(_chat_tool_call("call_abc123"))

    message = result.as_tool_message()
    assert message["role"] == "tool" and message["tool_call_id"] == "call_abc123"
    payload = json.loads(message["content"])
    assert payload["receipt"]["receipt_id"] == result.receipt.receipt_id
    assert payload["receipt"]["credits_charged"] == "2"
    assert payload["idempotency_key"] == "oai-call_abc123"

    item = result.as_function_call_output()
    assert item["type"] == "function_call_output" and item["call_id"] == "call_abc123"
    assert json.loads(item["output"]) == payload


def test_permit_budget_is_passed_through():
    plane = FakeTrustPlane()
    runner = GovernedToolRunner(
        _client(plane), wallet_id=WALLET, run_id="run-1", permit_budget=Decimal(7)
    )
    assert runner.permit_key_for(TOOL) == f"oai-permit-run-1-{TOOL}"


@pytest.mark.parametrize("name", ["unadvertised_tool", "partner_notes_count", TOOL])
async def test_unregistered_function_is_refused_without_persistence_or_network(tmp_path, name):
    plane = FakeTrustPlane()
    store_path = tmp_path / "operations.json"
    runner = GovernedToolRunner(
        _client(plane),
        wallet_id=WALLET,
        run_id="run-1",
        key_store=JsonFileOperationKeyStore(store_path),
    )
    runner.register_tool(TOOL, description="Append a note")
    call = _chat_tool_call()
    call.function.name = name
    with pytest.raises(ValueError, match="not registered"):
        await runner.run(call)
    assert not store_path.exists()
    assert plane.permit_requests == [] and plane.invoke_requests == []


@pytest.mark.parametrize(
    "part,value",
    [
        ("call", "call_é"),
        ("call", " call_1"),
        ("call", "call_1 "),
        ("call", "c" * 125),
        ("run", "run-é"),
        ("run", " run-1"),
        ("run", "run-1 "),
        ("run", "r" * 110),
        ("tool", "notes.é"),
        ("tool", " notes.write"),
        ("tool", "notes.write "),
        ("tool", ""),
        ("tool", "   "),
        ("tool", "notes\twrite"),
        ("tool", "t" * 114),
    ],
)
async def test_invalid_key_component_is_refused_before_persistence(tmp_path, part, value):
    plane = FakeTrustPlane()
    store_path = tmp_path / "operations.json"
    with pytest.raises(ValueError):
        runner = GovernedToolRunner(
            _client(plane),
            wallet_id=WALLET,
            run_id=value if part == "run" else "run-1",
            key_store=JsonFileOperationKeyStore(store_path),
        )
        definition = runner.register_tool(value if part == "tool" else TOOL, description="Note")
        call = _chat_tool_call(value if part == "call" else "call_1")
        call.function.name = definition["function"]["name"]
        await runner.run(call)
    assert not store_path.exists()
    assert plane.permit_requests == [] and plane.invoke_requests == []


@pytest.mark.parametrize("stage", ["permit_pending", "invoke_pending", "completed"])
@pytest.mark.parametrize("call_id", ["call_original", "call_next"])
async def test_resume_cannot_change_wallet_at_any_persisted_stage(tmp_path, stage, call_id):
    plane = FakeTrustPlane()
    store_path = tmp_path / "operations.json"

    def handler(request):
        if stage == "permit_pending" or (
            stage == "invoke_pending" and request.url.path == "/mcp/messages"
        ):
            raise httpx.ConnectError("interrupted", request=request)
        return plane(request)

    first = GovernedToolRunner(
        B2AClient(
            api_key="test-key", base_url="http://trust.test", transport=httpx.MockTransport(handler)
        ),
        wallet_id=WALLET,
        run_id="run-1",
        key_store=JsonFileOperationKeyStore(store_path),
    )
    first.register_tool(TOOL, description="Note")
    if stage == "completed":
        await first.run(_chat_tool_call("call_original"))
    else:
        with pytest.raises(TransportError):
            await first.run(_chat_tool_call("call_original"))

    before = store_path.read_bytes()
    resumed_plane = FakeTrustPlane()
    resumed = GovernedToolRunner(
        _client(resumed_plane),
        wallet_id="wallet-other",
        run_id="run-1",
        key_store=JsonFileOperationKeyStore(store_path),
    )
    resumed.register_tool(TOOL, description="Note")
    with pytest.raises(ValueError, match="wallet"):
        await resumed.run(_chat_tool_call(call_id))
    assert store_path.read_bytes() == before
    assert resumed_plane.permit_requests == [] and resumed_plane.invoke_requests == []


@pytest.mark.parametrize("issued", [False, True])
async def test_legacy_permit_without_snapshot_can_only_reuse_an_issued_permit(issued):
    plane = FakeTrustPlane()
    store = InMemoryOperationKeyStore()
    permit_key = f"oai-permit-run-1-{TOOL}"
    # from_dict exercises records written before snapshot/wallet fields existed.
    store.put_permit(
        PermitRecord.from_dict(
            {
                "permit_idempotency_key": permit_key,
                "tool_name": TOOL,
                "expires_at": (datetime.now(UTC) + timedelta(minutes=30)).isoformat(),
                "permit_id": "permit-1" if issued else None,
            }
        )
    )
    store.put_operation(
        OperationRecord.from_dict(
            {
                "tool_call_id": "call_legacy",
                "tool_name": TOOL,
                "idempotency_key": "oai-call_legacy",
                "permit_idempotency_key": permit_key,
                "permit_id": "permit-1" if issued else None,
                "receipt_id": None,
            }
        )
    )
    runner = GovernedToolRunner(_client(plane), wallet_id=WALLET, run_id="run-1", key_store=store)
    runner.register_tool(TOOL, description="Note")
    if issued:
        result = await runner.run(_chat_tool_call("call_legacy"))
        assert result.receipt.permit_id == "permit-1"
        assert len(plane.invoke_requests) == 1
    else:
        with pytest.raises(ValueError, match="snapshot"):
            await runner.run(_chat_tool_call("call_legacy"))
        assert plane.invoke_requests == []
    assert plane.permit_requests == []


@pytest.mark.parametrize("wallet_field", ["issuer_wallet_id", "subject_wallet_id"])
async def test_legacy_operation_checks_each_wallet_in_its_permit_snapshot(wallet_field):
    plane = FakeTrustPlane()
    store = InMemoryOperationKeyStore()
    runner = GovernedToolRunner(_client(plane), wallet_id=WALLET, run_id="run-1", key_store=store)
    runner.register_tool(TOOL, description="Note")
    await runner.run(_chat_tool_call("call_1"))
    operation = store.get_operation("call_1")
    operation.wallet_id = None  # Legacy operation, with a wallet-bound permit available.
    store.put_operation(operation)
    permit = store.get_permit(operation.permit_idempotency_key)
    permit.request_payload[wallet_field] = "wallet-other"
    store.put_permit(permit)
    before = (len(plane.permit_requests), len(plane.invoke_requests))
    with pytest.raises(ValueError, match="wallet"):
        await runner.run(_chat_tool_call("call_1"))
    assert (len(plane.permit_requests), len(plane.invoke_requests)) == before


async def test_maximum_length_printable_ascii_keys_are_accepted():
    plane = FakeTrustPlane()
    runner = GovernedToolRunner(_client(plane), wallet_id=WALLET, run_id="run-1")
    tool_name = "t" * (128 - len("oai-permit-run-1-"))
    definition = runner.register_tool(tool_name, description="Boundary tool")
    call = _chat_tool_call("c" * 124)
    call.function.name = definition["function"]["name"]
    await runner.run(call)
    assert len(plane.permit_requests[0].headers["idempotency-key"]) == 128
    assert len(plane.invoke_requests[0].headers["idempotency-key"]) == 128


@pytest.mark.parametrize(
    "field,value",
    [
        ("idempotency_key", "oai-call_alternate"),
        ("permit_idempotency_key", f"oai-permit-other-run-{TOOL}"),
        ("tool_call_id", "call_alternate"),
    ],
)
async def test_persisted_operation_identity_must_match_requested_call(tmp_path, field, value):
    plane = FakeTrustPlane()
    store_path = tmp_path / "operations.json"
    runner = GovernedToolRunner(
        _client(plane),
        wallet_id=WALLET,
        run_id="run-1",
        key_store=JsonFileOperationKeyStore(store_path),
    )
    runner.register_tool(TOOL, description="Note")
    await runner.run(_chat_tool_call("call_1"))
    persisted = json.loads(store_path.read_text())
    persisted["operations"]["call_1"][field] = value
    store_path.write_text(json.dumps(persisted))
    before = store_path.read_bytes()
    plane.permit_requests.clear()
    plane.invoke_requests.clear()

    with pytest.raises(ValueError, match="identity"):
        await runner.run(_chat_tool_call("call_1"))

    assert store_path.read_bytes() == before
    assert plane.permit_requests == [] and plane.invoke_requests == []


async def test_resumed_call_cannot_silently_use_a_different_run_id(tmp_path):
    plane = FakeTrustPlane()
    store_path = tmp_path / "operations.json"
    original = GovernedToolRunner(
        _client(plane),
        wallet_id=WALLET,
        run_id="run-1",
        key_store=JsonFileOperationKeyStore(store_path),
    )
    original.register_tool(TOOL, description="Note")
    await original.run(_chat_tool_call("call_1"))
    before = store_path.read_bytes()
    plane.permit_requests.clear()
    plane.invoke_requests.clear()
    resumed = GovernedToolRunner(
        _client(plane),
        wallet_id=WALLET,
        run_id="run-2",
        key_store=JsonFileOperationKeyStore(store_path),
    )
    resumed.register_tool(TOOL, description="Note")

    with pytest.raises(ValueError, match="identity"):
        await resumed.run(_chat_tool_call("call_1"))

    assert store_path.read_bytes() == before
    assert plane.permit_requests == [] and plane.invoke_requests == []


@pytest.mark.parametrize(
    "field,value",
    [
        ("permit_idempotency_key", "oai-permit-other-run-other_tool"),
        ("tool_name", "other_tool"),
    ],
)
@pytest.mark.parametrize("issued", [False, True])
async def test_loaded_permit_identity_must_match_its_lookup_key_and_tool(
    tmp_path, field, value, issued
):
    plane = FakeTrustPlane()
    store_path = tmp_path / "operations.json"
    runner = GovernedToolRunner(
        _client(plane),
        wallet_id=WALLET,
        run_id="run-1",
        key_store=JsonFileOperationKeyStore(store_path),
    )
    runner.register_tool(TOOL, description="Note")
    await runner.run(_chat_tool_call("call_1"))
    persisted = json.loads(store_path.read_text())
    permit = persisted["permits"][f"oai-permit-run-1-{TOOL}"]
    permit[field] = value
    if not issued:
        permit["permit_id"] = None
    store_path.write_text(json.dumps(persisted))
    before = store_path.read_bytes()
    plane.permit_requests.clear()
    plane.invoke_requests.clear()

    # A new call exercises permit acquisition rather than a completed operation's fast path.
    with pytest.raises(ValueError, match="identity"):
        await runner.run(_chat_tool_call("call_2"))

    assert store_path.read_bytes() == before
    assert plane.permit_requests == [] and plane.invoke_requests == []


# ── argument binding, receipts, and local config ────────────────────────────


@pytest.mark.parametrize("raw", ["null", "1", '"hi"', "true"])
def test_non_object_argument_json_is_refused(raw):
    with pytest.raises(TypeError):
        normalize_tool_call({"id": "call_1", "function": {"name": "f", "arguments": raw}})


def test_invalid_argument_json_is_refused():
    with pytest.raises(ValueError):
        normalize_tool_call({"id": "call_1", "function": {"name": "f", "arguments": "{"}})


def test_tool_names_that_collapse_after_truncation_cannot_share_a_function():
    runner = GovernedToolRunner(_client(FakeTrustPlane()), wallet_id=WALLET, run_id="run-1")
    stem = "n" * 64
    runner.register_tool(stem + ".one", description="first")
    with pytest.raises(ValueError, match="already maps"):
        runner.register_tool(stem + ".two", description="second")


async def test_different_arguments_are_refused_before_any_new_network_call(tmp_path):
    plane = FakeTrustPlane()
    store_path = tmp_path / "operations.json"
    runner = GovernedToolRunner(
        _client(plane),
        wallet_id=WALLET,
        run_id="run-1",
        key_store=JsonFileOperationKeyStore(store_path),
    )
    runner.register_tool(TOOL, description="Append a note")
    await runner.run(_chat_tool_call("call_1", '{"text": "hi"}'))
    before = store_path.read_bytes()
    invokes = len(plane.invoke_requests)

    changed = _chat_tool_call("call_1", '{"text": "bye"}')
    with pytest.raises(ValueError, match="arguments"):
        await runner.run(changed)

    assert len(plane.invoke_requests) == invokes
    assert store_path.read_bytes() == before
    # A different call id is still its own action.
    other = await runner.run(_chat_tool_call("call_2", '{"text": "bye"}'))
    assert other.idempotency_key == "oai-call_2"


async def test_json_distinct_arguments_that_python_treats_as_equal_are_refused():
    """``True == 1`` in Python, but they are different JSON and a different action."""
    plane = FakeTrustPlane()
    runner = GovernedToolRunner(_client(plane), wallet_id=WALLET, run_id="run-1")
    runner.register_tool(TOOL, description="Append a note")
    await runner.run(_chat_tool_call("call_1", '{"n": 1}'))
    invokes = len(plane.invoke_requests)
    changed = SimpleNamespace(
        id="call_1",
        function=SimpleNamespace(name=function_name_for(TOOL), arguments={"n": True}),
    )
    with pytest.raises(ValueError, match="arguments"):
        await runner.run(changed)
    assert len(plane.invoke_requests) == invokes


async def test_argument_snapshot_is_fixed_before_the_permit_request(tmp_path):
    """The body is saved before the permit call. A crash there must not let a
    resume commit different arguments under the same tool call id."""
    store_path = tmp_path / "operations.json"
    seen: list[str] = []

    def failing(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        raise httpx.ConnectError("boom", request=request)

    runner = GovernedToolRunner(
        B2AClient(
            api_key="test-key",
            base_url="http://trust.test",
            transport=httpx.MockTransport(failing),
        ),
        wallet_id=WALLET,
        run_id="run-1",
        key_store=JsonFileOperationKeyStore(store_path),
    )
    runner.register_tool(TOOL, description="Append a note")
    with pytest.raises(TransportError):
        await runner.run(_chat_tool_call("call_1", '{"b": 1, "a": 2}'))

    saved = json.loads(store_path.read_text())
    assert saved["operations"]["call_1"]["arguments_json"] == '{"a":2,"b":1}'
    assert seen == ["/v1/permits"]

    seen.clear()
    refused = GovernedToolRunner(
        B2AClient(
            api_key="test-key",
            base_url="http://trust.test",
            transport=httpx.MockTransport(failing),
        ),
        wallet_id=WALLET,
        run_id="run-1",
        key_store=JsonFileOperationKeyStore(store_path),
    )
    refused.register_tool(TOOL, description="Append a note")
    with pytest.raises(ValueError, match="arguments"):
        await refused.run(_chat_tool_call("call_1", '{"a": 9}'))
    assert seen == []

    plane = FakeTrustPlane()
    resumed = GovernedToolRunner(
        _client(plane),
        wallet_id=WALLET,
        run_id="run-1",
        key_store=JsonFileOperationKeyStore(store_path),
    )
    resumed.register_tool(TOOL, description="Append a note")
    result = await resumed.run(_chat_tool_call("call_1", '{"a": 2, "b": 1}'))
    assert result.idempotency_key == "oai-call_1"
    invoke = json.loads(plane.invoke_requests[0].content)
    assert invoke["params"]["arguments"] == {"a": 2, "b": 1}
    assert len(plane.permit_requests) == 1


@pytest.mark.parametrize(
    "arguments",
    [{"bad": {1}}, {"n": float("nan")}],
    ids=["set", "nan"],
)
async def test_unserializable_arguments_are_refused_before_persistence(tmp_path, arguments):
    plane = FakeTrustPlane()
    store_path = tmp_path / "operations.json"
    runner = GovernedToolRunner(
        _client(plane),
        wallet_id=WALLET,
        run_id="run-1",
        key_store=JsonFileOperationKeyStore(store_path),
    )
    runner.register_tool(TOOL, description="Append a note")
    call = SimpleNamespace(
        id="call_1",
        function=SimpleNamespace(name=function_name_for(TOOL), arguments=arguments),
    )
    with pytest.raises(TypeError):
        await runner.run(call)
    assert not store_path.exists()
    assert plane.permit_requests == [] and plane.invoke_requests == []


def _response_with_receipt_field(
    plane: Callable[[httpx.Request], httpx.Response], field: str, value: str
):
    def handler(request: httpx.Request) -> httpx.Response:
        response = plane(request)
        if request.url.path != "/mcp/messages":
            return response
        payload = json.loads(response.content)
        payload["result"]["receipt"][field] = value
        return httpx.Response(200, json=payload)

    return handler


@pytest.mark.parametrize(
    "field,value",
    [
        ("wallet_id", "wallet-other"),
        ("tool", "partner.notes.count"),
        ("permit_id", "permit-other"),
    ],
)
async def test_receipt_for_a_different_action_is_not_stored(tmp_path, field, value):
    plane = FakeTrustPlane()
    store_path = tmp_path / "operations.json"
    runner = GovernedToolRunner(
        B2AClient(
            api_key="test-key",
            base_url="http://trust.test",
            transport=httpx.MockTransport(_response_with_receipt_field(plane, field, value)),
        ),
        wallet_id=WALLET,
        run_id="run-1",
        key_store=JsonFileOperationKeyStore(store_path),
    )
    runner.register_tool(TOOL, description="Append a note")
    with pytest.raises(APIError, match="mcp_receipt_does_not_match_request"):
        await runner.run(_chat_tool_call("call_1"))
    saved = json.loads(store_path.read_text())
    assert saved["operations"]["call_1"]["receipt_id"] is None


@pytest.mark.parametrize(
    "field,value",
    [
        ("wallet_id", "wallet-other"),
        ("tool", "partner.notes.count"),
        ("permit_id", "permit-other"),
    ],
)
async def test_runner_rejects_mismatched_receipt_after_client_validation(
    tmp_path, monkeypatch, field, value
):
    plane = FakeTrustPlane()
    client = _client(plane)
    real_invoke = client.invoke_tool

    async def mismatched_invoke(*args, **kwargs):
        result = await real_invoke(*args, **kwargs)
        setattr(result.receipt, field, value)
        return result

    monkeypatch.setattr(client, "invoke_tool", mismatched_invoke)
    store_path = tmp_path / "operations.json"
    runner = GovernedToolRunner(
        client,
        wallet_id=WALLET,
        run_id="run-1",
        key_store=JsonFileOperationKeyStore(store_path),
    )
    runner.register_tool(TOOL, description="Append a note")
    with pytest.raises(ValueError, match="receipt does not match this wallet, tool, and permit"):
        await runner.run(_chat_tool_call("call_1"))
    saved = json.loads(store_path.read_text())
    assert saved["operations"]["call_1"]["receipt_id"] is None


async def test_replayed_receipt_id_must_match_the_recorded_action(tmp_path):
    plane = FakeTrustPlane()
    store_path = tmp_path / "operations.json"
    runner = GovernedToolRunner(
        _client(plane),
        wallet_id=WALLET,
        run_id="run-1",
        key_store=JsonFileOperationKeyStore(store_path),
    )
    runner.register_tool(TOOL, description="Append a note")
    first = await runner.run(_chat_tool_call("call_1"))
    assert first.receipt.receipt_id == "rcpt-1"

    def different_receipt(request: httpx.Request) -> httpx.Response:
        response = plane(request)
        if request.url.path != "/mcp/messages":
            return response
        payload = json.loads(response.content)
        payload["result"]["receipt"]["receipt_id"] = "rcpt-other"
        return httpx.Response(200, json=payload)

    resumed = GovernedToolRunner(
        B2AClient(
            api_key="test-key",
            base_url="http://trust.test",
            transport=httpx.MockTransport(different_receipt),
        ),
        wallet_id=WALLET,
        run_id="run-1",
        key_store=JsonFileOperationKeyStore(store_path),
    )
    resumed.register_tool(TOOL, description="Append a note")
    with pytest.raises(ValueError, match="receipt"):
        await resumed.run(_chat_tool_call("call_1"))
    saved = json.loads(store_path.read_text())
    assert saved["operations"]["call_1"]["receipt_id"] == "rcpt-1"


async def test_operation_permit_id_must_match_the_permit_record(tmp_path):
    plane = FakeTrustPlane()
    store_path = tmp_path / "operations.json"
    runner = GovernedToolRunner(
        _client(plane),
        wallet_id=WALLET,
        run_id="run-1",
        key_store=JsonFileOperationKeyStore(store_path),
    )
    runner.register_tool(TOOL, description="Append a note")
    await runner.run(_chat_tool_call("call_1"))
    persisted = json.loads(store_path.read_text())
    persisted["operations"]["call_1"]["permit_id"] = "permit-other"
    store_path.write_text(json.dumps(persisted))
    before = store_path.read_bytes()
    plane.invoke_requests.clear()
    plane.permit_requests.clear()

    with pytest.raises(ValueError, match="permit"):
        await runner.run(_chat_tool_call("call_1"))

    assert store_path.read_bytes() == before
    assert plane.permit_requests == [] and plane.invoke_requests == []


@pytest.mark.parametrize("wallet_id", ["", "   "])
def test_blank_wallet_is_refused(wallet_id):
    with pytest.raises(ValueError, match="wallet"):
        GovernedToolRunner(_client(FakeTrustPlane()), wallet_id=wallet_id, run_id="run-1")


def test_wallet_id_must_be_a_string():
    with pytest.raises(TypeError, match="wallet"):
        GovernedToolRunner(_client(FakeTrustPlane()), wallet_id=None, run_id="run-1")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "budget",
    [
        Decimal(0),
        Decimal(-1),
        Decimal("0.000000001"),
        Decimal("100000000000.12345678"),
        Decimal("999999999999.99999999"),
        Decimal("NaN"),
        True,
    ],
)
def test_permit_budget_must_be_an_issuable_amount(budget):
    with pytest.raises((TypeError, ValueError)):
        GovernedToolRunner(
            _client(FakeTrustPlane()),
            wallet_id=WALLET,
            run_id="run-1",
            permit_budget=budget,  # type: ignore[arg-type]
        )


def test_permit_budget_accepts_storable_amount_with_reduced_decimal_precision():
    with localcontext() as context:
        context.prec = 10
        GovernedToolRunner(
            _client(FakeTrustPlane()),
            wallet_id=WALLET,
            run_id="run-1",
            permit_budget=Decimal(999_999_999_999),
        )


@pytest.mark.parametrize("ttl", [0, -1, True])
def test_permit_ttl_must_be_a_positive_integer(ttl):
    with pytest.raises(ValueError, match="permit_ttl"):
        GovernedToolRunner(
            _client(FakeTrustPlane()),
            wallet_id=WALLET,
            run_id="run-1",
            permit_ttl_minutes=ttl,  # type: ignore[arg-type]
        )
