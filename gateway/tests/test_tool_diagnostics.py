"""Caller-visible admission estimates must never reserve, dispatch or charge."""

from __future__ import annotations

import json
from decimal import Decimal
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient, ReadTimeout
from sqlalchemy import func, select

from app.core.config import DuplicateGuardMode, get_settings
from app.db.database import get_session_factory
from app.db.models import (
    HumanApprovalModel,
    IdempotencyRecordModel,
    LedgerEntryModel,
    McpDispatchAttemptModel,
    PermitModel,
    ReceiptModel,
    WalletModel,
)
from app.main import app
from app.services import human_approval
from app.services.service_registry import get_service_registry
from app.services.upstream_mcp import UpstreamMcpDeliveryUncertainError
from b2a_sdk import AgentMiddlewareClient
from tests.test_action_invocation import (
    action_runtime as _action_runtime,
    action_rows,
    invoke_action,
)
from tests.test_human_approval_gate import FakeSentinel, _sentinel_env
from tests.test_trust_helpers import (
    BOOTSTRAP_HEADERS,
    create_tool_permit,
    provision_agent_wallet,
)
from tests.test_upstream_retry_cap_enforcement import (
    FakeUpstreamExecutor,
    _call_body,
    _register_upstream,
)

pytestmark = pytest.mark.anyio
action_runtime = _action_runtime


@pytest.fixture
async def pilot(clean_database, monkeypatch):
    tool = uuid4().hex
    settings = get_settings()
    monkeypatch.setattr(
        settings, "MCP_UPSTREAM_DUPLICATE_GUARD", DuplicateGuardMode.ENFORCE
    )
    monkeypatch.setattr(settings, "ENABLE_STANDARD_MCP_ENDPOINT", True)
    executor = FakeUpstreamExecutor()
    _register_upstream(tool, executor)
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            agent = await provision_agent_wallet(client)
            permit = await create_tool_permit(
                client,
                wallet_id=agent["agent_wallet_id"],
                key_id=agent["key_id"],
                tool_name=tool,
            )
            body = _call_body(
                tool_name=tool,
                wallet_id=agent["agent_wallet_id"],
                permit_id=permit["permit_id"],
                idempotency_key=uuid4().hex,
            )
            yield client, agent, executor, body
    finally:
        get_service_registry().unregister_local(tool)


async def _snapshot(params):
    context = params["mcpContext"]
    async with get_session_factory()() as session:
        wallet = await session.get(WalletModel, context["wallet_id"])
        permit = await session.get(PermitModel, context["permit_id"])
        counts = [
            await session.scalar(select(func.count()).select_from(table))
            for table in (
                IdempotencyRecordModel,
                McpDispatchAttemptModel,
                LedgerEntryModel,
                ReceiptModel,
                HumanApprovalModel,
            )
        ]
        return wallet.balance, permit.spent_credits, counts


@pytest.mark.parametrize(
    ("configured", "read_only", "override", "honors", "effective"),
    [
        ("auto", False, None, None, "enforce"),
        ("auto", True, None, None, "log"),
        ("auto", False, "log", None, "log"),
        ("auto", True, "enforce", None, "enforce"),
        ("protect_pending", False, None, None, "protect_pending"),
        ("protect_pending", False, "enforce", None, "enforce"),
        ("protect_pending", False, "log", None, "log"),
        ("off", False, "enforce", None, "enforce"),
        ("off", False, None, False, "enforce"),
        ("log", False, None, False, "enforce"),
        ("log", False, "log", False, "log"),
        ("auto", True, None, False, "log"),
    ],
)
async def test_preflight_and_invocation_use_effective_guard(
    pilot, monkeypatch, configured, read_only, override, honors, effective
):
    client, agent, executor, body = pilot
    params = body["params"]
    name, args, ctx = params["name"], params["arguments"], params["mcpContext"]
    settings = get_settings()
    service = get_service_registry().get_local(name)
    assert service is not None
    monkeypatch.setitem(service, "read_only", read_only)
    monkeypatch.setitem(service, "honors_idempotency_key", honors)
    monkeypatch.setattr(
        settings, "MCP_UPSTREAM_DUPLICATE_GUARD", DuplicateGuardMode(configured)
    )
    monkeypatch.setattr(
        settings,
        "MCP_UPSTREAM_DUPLICATE_GUARD_OVERRIDES",
        json.dumps({name: override}) if override else "",
    )
    async with AgentMiddlewareClient(
        api_key=agent["agent_headers"]["X-API-Key"],
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as sdk:
        tools = await sdk.discover_tools()
        annotations = next(t.annotations for t in tools if t.name == name)["replay"]
        assert annotations["duplicateGuard"] == effective
        first = await sdk.invoke_tool(name, args, **ctx)
        retry = {**ctx, "idempotency_key": uuid4().hex}
        before = await _snapshot(params)
        preview = await sdk.preflight_tool(name, args, **retry)
        assert await _snapshot(params) == before
        for guard in (first.diagnostics["duplicate_guard"], preview["duplicate_guard"]):
            assert guard["configured"] == configured
            assert guard["effective"] == effective
        # A completed success matches full enforcement and logging, but
        # protect_pending filters it out before selecting a prior attempt.
        assert preview["duplicate_guard"]["prior_match"] is (
            effective != "protect_pending"
        )
        response = await client.post(
            "/mcp/messages",
            json={**body, "params": {**params, "mcpContext": retry}},
            headers=agent["agent_headers"],
        )
        assert response.status_code == 200
        if effective == "enforce":
            assert preview["decision"] == "deny"
            assert preview["reason_code"] == "duplicate_request_new_key"
            assert response.json()["error"]["message"] == "duplicate_request_new_key"
            assert executor.dispatch_count == 1
            assert (await _snapshot(params))[:2] == before[:2]
        else:
            assert preview["decision"] == "would_dispatch"
            assert response.json()["result"]["receipt"]["outcome"] == "success"
            assert executor.dispatch_count == 2


async def test_unicode_key_binds_preflight_dispatch_and_replay(pilot):
    _, agent, executor, body = pilot
    params = body["params"]
    name, args = params["name"], params["arguments"]
    ctx = {**params["mcpContext"], "idempotency_key": "café-返金"}
    async with AgentMiddlewareClient(
        api_key=agent["agent_headers"]["X-API-Key"],
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as sdk:
        preview = await sdk.preflight_tool(name, args, **ctx)
        assert preview["decision"] == "would_dispatch"
        assert not executor.calls
        first = await sdk.invoke_tool(name, args, **ctx)
        after = await _snapshot(params)
        assert (await sdk.preflight_tool(name, args, **ctx))["decision"] == "replay"
        replay = await sdk.invoke_tool(name, args, **ctx)
        assert first.receipt.receipt_id == replay.receipt.receipt_id
        assert first.receipt.ledger_entry_id == replay.receipt.ledger_entry_id
        assert executor.dispatch_count == 1
        assert await _snapshot(params) == after


async def test_preflight_replay_diagnostics_and_caller_scoped_audit(pilot):
    client, agent, executor, body = pilot
    params = body["params"]
    name, args, ctx = params["name"], params["arguments"], params["mcpContext"]
    async with AgentMiddlewareClient(
        api_key=agent["agent_headers"]["X-API-Key"],
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as sdk:
        tools = await sdk.discover_tools()
        annotations = next(t.annotations for t in tools if t.name == name)["replay"]
        assert annotations["duplicateGuard"] == "enforce"
        assert annotations["releaseEffectFreeDenials"] is False
        assert annotations["upstreamHonorsKey"] is None
        before = await _snapshot(params)
        preview = await sdk.preflight_tool(name, args, **ctx)
        assert preview["decision"] == "would_dispatch", preview
        assert preview["advisory"]
        assert preview["duplicate_guard"]["prior_match"] is False
        assert await _snapshot(params) == before
        assert not executor.calls
        first = await sdk.invoke_tool(name, args, **ctx)
        assert Decimal(preview["estimated_credits"]) == first.receipt.credits_charged
        diagnostics = first.diagnostics
        assert diagnostics["dispatch_count"] == 1
        assert (
            diagnostics["acknowledgement"]["attempt_id"]
            == first.receipt.raw["dispatch_attempt_id"]
        )
        assert (
            Decimal(diagnostics["wallet"]["balance"])
            == before[0] - first.receipt.credits_charged
        )
        assert diagnostics["permit"]["status"] == "active"
        assert diagnostics["duplicate_guard"]["effective"] == "enforce"
        after = await _snapshot(params)
        assert (await sdk.preflight_tool(name, args, **ctx))["decision"] == "replay"
        conflict = await sdk.preflight_tool(name, {"message": uuid4().hex}, **ctx)
        assert conflict["reason_code"] == "idempotency_key_reused"
        duplicate = await sdk.preflight_tool(
            name, args, **{**ctx, "idempotency_key": uuid4().hex}
        )
        assert duplicate["reason_code"] == "duplicate_request_new_key"
        assert after == await _snapshot(params)
        replay = await sdk.invoke_tool(name, args, **ctx)
        assert first.receipt.receipt_id == replay.receipt.receipt_id
        assert first.diagnostics == replay.diagnostics
        assert executor.dispatch_count == 1
        audit = await sdk.get_invocation_audit(first.receipt.receipt_id)
        assert audit["valid"] and audit["verification"]["ledger_linkage"] == "passed"
        assert audit["ledger_entry"]["entry_id"] == first.receipt.ledger_entry_id
        assert audit["diagnostics"] == diagnostics
        assert ctx["idempotency_key"] not in json.dumps(audit)
        assert "upstream_origin" not in json.dumps(audit)

    alternate = await client.post(
        "/v1/api-keys", headers=BOOTSTRAP_HEADERS, json={"wallet_id": ctx["wallet_id"]}
    )
    intruder = await provision_agent_wallet(client)
    for headers in [
        {"X-API-Key": alternate.json()["api_key"]},
        intruder["agent_headers"],
    ]:
        response = await client.get(
            "/v1/audit/invocations/" + audit["receipt_id"], headers=headers
        )
        assert response.status_code == 404
        assert audit["ledger_entry"]["entry_id"] not in response.text
    denied = await client.post(
        "/v1/tools/preflight",
        headers=intruder["agent_headers"],
        json={"tool": name, "arguments": args, **ctx},
    )
    assert denied.status_code == 403
    assert "balance" not in denied.text


@pytest.mark.parametrize("surface", ["standard", "legacy", "rest"])
async def test_refusal_and_correction_across_transports(pilot, surface):
    client, agent, executor, body = pilot
    headers = {
        **agent["agent_headers"],
        "X-AMW-Diagnostics": "1",
        "Accept": "application/json, text/event-stream",
    }
    params, ctx = body["params"], body["params"]["mcpContext"]
    if surface == "rest":
        url, data = "/mcp/tools/" + params["name"] + "/invoke", params
    else:
        url, data = ("/mcp" if surface == "standard" else "/mcp/messages"), body
    original = ctx["permit_id"]
    ctx["permit_id"] = uuid4().hex
    refusal = (await client.post(url, headers=headers, json=data)).json()
    error = refusal["detail"] if surface == "rest" else refusal["error"]["data"]
    assert error["diagnostics"]["reason_code"] == "permit_not_found"
    assert error["diagnostics"]["dispatch_count"] == 0
    assert error["diagnostics"]["permit"] is None
    assert "receipt" not in error and not executor.calls
    ctx["permit_id"] = original
    response = (await client.post(url, headers=headers, json=data)).json()
    result = response if surface == "rest" else response["result"]
    diagnostics = (
        result["_meta"]["io.agentmiddleware/diagnostics"]
        if surface == "standard"
        else result["diagnostics"]
    )
    assert diagnostics["dispatch_count"] == 1
    assert diagnostics["acknowledgement"]["state"] == "succeeded"
    assert executor.dispatch_count == 1


async def test_upstream_http_failure_distinct_from_scope_and_non_delivery(
    pilot, monkeypatch
):
    client, agent, executor, body = pilot
    headers = {**agent["agent_headers"], "X-AMW-Diagnostics": "1"}
    params = body["params"]
    forbidden = {
        **body,
        "params": {
            **params,
            "name": uuid4().hex,
            "mcpContext": {**params["mcpContext"], "idempotency_key": uuid4().hex},
        },
    }
    response = await client.post("/mcp/messages", headers=headers, json=forbidden)
    denial = response.json()["error"]["data"]["diagnostics"]
    assert denial["reason_code"] == "permit_tool_not_allowed"
    assert denial["upstream_http_status"] is None
    assert denial["dispatch_count"] == 0

    async def dropped(*args, before_dispatch, **kwargs):
        await before_dispatch()
        executor.dispatch_count += 1
        raise UpstreamMcpDeliveryUncertainError("upstream_http_404")

    monkeypatch.setattr(executor, "call_tool", dropped)
    for _ in range(2):
        response = await client.post("/mcp/messages", headers=headers, json=body)
        diagnostics = response.json()["error"]["data"]["diagnostics"]
        assert diagnostics["reason_code"] == "delivery_uncertain"
        assert diagnostics["upstream_http_status"] == 404
        assert diagnostics["dispatch_count"] == 1
    assert executor.dispatch_count == 1


async def test_no_permit_disclosure_when_intent_required(pilot, monkeypatch):
    client, agent, executor, body = pilot
    params = body["params"]
    headers = {**agent["agent_headers"], "X-AMW-Diagnostics": "1"}
    monkeypatch.setattr(get_settings(), "MCP_INTENT_POLICIES", {params["name"]: {}})
    before = await _snapshot(params)
    response = await client.post(
        "/v1/tools/preflight",
        headers=headers,
        json={
            "tool": params["name"],
            "arguments": params["arguments"],
            **params["mcpContext"],
        },
    )
    assert response.json()["reason_code"] == "intent_required"
    assert response.json()["permit"] is None
    response = await client.post("/mcp/messages", headers=headers, json=body)
    diagnostics = response.json()["error"]["data"]["diagnostics"]
    assert diagnostics["reason_code"] == "intent_required"
    assert diagnostics["permit"] is None
    assert not executor.calls
    assert await _snapshot(params) == before


async def test_preflight_limits_are_read_only_and_non_public(pilot):
    client, agent, executor, body = pilot
    params = body["params"]
    ctx = params["mcpContext"]
    preview = {"tool": params["name"], "arguments": params["arguments"], **ctx}
    headers = agent["agent_headers"]
    route = "/v1/tools/preflight"
    assert (await client.post(route, json=preview)).status_code in {401, 403}
    bootstrap = await client.post(route, headers=BOOTSTRAP_HEADERS, json=preview)
    assert bootstrap.status_code == 403
    assert bootstrap.json()["detail"] == "wallet_scoped_key_required"
    conflict = await client.post(
        route,
        headers={**headers, "Idempotency-Key": uuid4().hex},
        json=preview,
    )
    assert conflict.json()["reason_code"] == "idempotency_key_conflict"
    constrained = await create_tool_permit(
        client,
        wallet_id=ctx["wallet_id"],
        key_id=agent["key_id"],
        tool_name=params["name"],
        max_credits=1,
        idem_key=uuid4().hex,
    )
    approval = await create_tool_permit(
        client,
        wallet_id=ctx["wallet_id"],
        key_id=agent["key_id"],
        tool_name=params["name"],
        requires_human_approval=True,
        idem_key=uuid4().hex,
    )
    before = await _snapshot(params)
    insufficient = await client.post(
        route,
        headers=headers,
        json={**preview, "permit_id": constrained["permit_id"]},
    )
    assert insufficient.json()["reason_code"] == "permit_budget_exceeded"
    human = await client.post(
        route,
        headers=headers,
        json={**preview, "permit_id": approval["permit_id"]},
    )
    assert human.json()["decision"] == "approval_required"
    assert before == await _snapshot(params)
    assert not executor.calls


async def test_preflight_reads_only_matching_approval_without_spending(
    pilot, monkeypatch
):
    client, agent, executor, body = pilot
    _sentinel_env(monkeypatch, simulated=False)
    reviewer = FakeSentinel()
    service = human_approval.HumanApprovalService()
    monkeypatch.setattr(human_approval, "_service", service)
    monkeypatch.setattr(service, "_sentinel", lambda: reviewer)
    params = body["params"]
    ctx = params["mcpContext"]
    headers = agent["agent_headers"]
    permit = await create_tool_permit(
        client,
        wallet_id=ctx["wallet_id"],
        key_id=agent["key_id"],
        tool_name=params["name"],
        requires_human_approval=True,
        idem_key=uuid4().hex,
    )
    ctx["permit_id"] = permit["permit_id"]

    async def preview(**changes):
        response = await client.post(
            "/v1/tools/preflight",
            headers=headers,
            json={
                "tool": params["name"],
                "arguments": params["arguments"],
                **ctx,
                **changes,
            },
        )
        assert response.status_code == 200
        return response.json()

    assert (await preview())["reason_code"] == "human_approval_required"
    assert not reviewer.created
    first = await client.post("/mcp/messages", headers=headers, json=body)
    approval_id = first.json()["error"]["data"]["approval_id"]
    before = await _snapshot(params)
    assert (await preview())["reason_code"] == "human_approval_pending"
    assert reviewer.polls == 1
    reviewer.status = "approved"
    assert (await preview(idempotency_key=uuid4().hex))[
        "decision"
    ] == "approval_required"
    changed = await preview(arguments={"message": uuid4().hex})
    assert changed["reason_code"] == "human_approval_request_mismatch"
    assert reviewer.polls == 1
    reviewer.fail_with = ReadTimeout("private approval context")
    outage = await preview()
    assert outage["reason_code"] == "human_approval_unavailable"
    assert "private approval context" not in json.dumps(outage)
    reviewer.fail_with = None
    reviewer.status = "rejected"
    assert (await preview())["reason_code"] == "human_approval_rejected"
    reviewer.status = "approved"
    assert (await preview())["decision"] == "would_dispatch"
    assert await _snapshot(params) == before
    assert not executor.calls and len(reviewer.created) == 1
    async with get_session_factory()() as session:
        row = await session.get(HumanApprovalModel, approval_id)
        assert row.status == "pending"
    with monkeypatch.context() as expired:
        expired.setattr(human_approval, "utc_now", lambda: row.expires_at)
        assert (await preview())["reason_code"] == "human_approval_expired"
    final = await client.post("/mcp/messages", headers=headers, json=body)
    assert final.json()["result"]["receipt"]["approval_id"] == approval_id
    assert executor.dispatch_count == 1
    assert (await preview())["decision"] == "replay"


async def test_frozen_wallet_and_stored_denial_replay_policy(pilot, monkeypatch):
    from tests.test_wallet_status_enforcement import _set_status

    client, agent, executor, body = pilot
    params = body["params"]
    ctx = params["mcpContext"]
    headers = {**agent["agent_headers"], "X-AMW-Diagnostics": "1"}
    await _set_status(ctx["wallet_id"], "frozen")
    preview = {"tool": params["name"], "arguments": params["arguments"], **ctx}
    response = await client.post("/v1/tools/preflight", headers=headers, json=preview)
    assert response.json()["wallet"]["freeze_reason"] == "wallet_frozen"
    assert response.json()["reason_code"] == "wallet_frozen"
    rejected = await client.post("/mcp/messages", headers=headers, json=body)
    assert rejected.json()["error"]["data"]["diagnostics"]["wallet"]["frozen"] is True
    await _set_status(ctx["wallet_id"], "active")
    before = await _snapshot(params)
    stored = await client.post("/v1/tools/preflight", headers=headers, json=preview)
    assert stored.json()["decision"] == "replay"
    monkeypatch.setattr(get_settings(), "MCP_RELEASE_EFFECT_FREE_DENIALS", True)
    released = await client.post("/v1/tools/preflight", headers=headers, json=preview)
    assert released.json()["decision"] == "would_dispatch"
    assert before == await _snapshot(params)
    assert not executor.calls
    corrected = await client.post("/mcp/messages", headers=headers, json=body)
    assert corrected.json()["result"]["receipt"]["outcome"] == "success"
    assert executor.dispatch_count == 1


async def test_local_execution_is_distinct_from_upstream_dispatch_claim(pilot):
    client, agent, _, body = pilot
    params = body["params"]
    registry = get_service_registry()
    registry.unregister_local(params["name"])
    from app.schemas.billing import ServiceCategory

    def echo(message: str):
        return {"message": message}

    registry.register_local(
        service_id=params["name"],
        name=params["name"],
        description=echo.__name__,
        category=ServiceCategory.AGENT_COMMS,
        func=echo,
        credits_per_unit=2,
        unit_name="call",
    )
    headers = {**agent["agent_headers"], "X-AMW-Diagnostics": "1"}
    resp = await client.post("/mcp/messages", headers=headers, json=body)
    result = resp.json()["result"]
    assert result["diagnostics"]["duplicate_guard"]["effective"] == "off"
    assert result["diagnostics"]["acknowledgement"] == {
        "kind": "local_execution",
        "receipt_id": result["receipt"]["receipt_id"],
    }
    assert result["diagnostics"]["dispatch_count"] == 1


async def test_preflight_obeys_action_authority_across_transport_keys(action_runtime):
    client, agent, permit_id, executor = action_runtime
    args = {"recipient": "alice", "amount_minor": 1}

    async def preview(arguments):
        response = await client.post(
            "/v1/tools/preflight",
            headers={**agent["agent_headers"], "Idempotency-Key": uuid4().hex},
            json={
                "tool": "partner.pay",
                "arguments": arguments,
                "permit_id": permit_id,
            },
        )
        assert response.status_code == 200
        return response.json()

    first = await preview(args)
    assert first["decision"] == "would_dispatch", first
    changed = await preview({**args, "amount_minor": 2})
    assert changed["reason_code"] == "action_payload_mismatch"
    assert not await action_rows()
    assert executor.dispatch_count == 0
    assert (await invoke_action(action_runtime, "rest", uuid4().hex)).status_code == 200
    replay = await preview({**args, "currency": "USD"})
    assert replay["decision"] == "replay", replay
    assert Decimal(replay["estimated_credits"]) == 0
    assert len(await action_rows()) == 1
    assert executor.dispatch_count == 1
