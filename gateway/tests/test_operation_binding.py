"""Exercise the opt-in boundary through the public SDK and actual signed permits."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
import json
from uuid import uuid4

from httpx import ASGITransport
from pydantic import SecretStr
import pytest

from amw import (
    APIError,
    AgentMiddlewareClient,
    IdempotencyConflictError,
    LocalPermitValidator,
    PermitDeniedError,
    PermitRequest,
    key_set_from_document,
)
from app.core.config import DuplicateGuardMode, get_settings
from app.core.time import utc_now
from app.main import app
from app.services import outcomes, transparency
from app.services.outcome_adapters import (
    CALENDAR_CONTRACT,
    STRIPE_CONTRACT,
    get_read_back_contract,
    intended_effect,
)
from app.services.pilot_runtime import pilot_workers
from app.services.service_registry import get_service_registry
from tests.test_mcp_upstream_governed import (
    FakeUpstreamExecutor,
    _load_persisted_invocation,
    _register_upstream,
    client as client,
)
from tests.test_trust_helpers import BOOTSTRAP_HEADERS, provision_agent_wallet


@pytest.fixture
async def pilot(client, clean_database, monkeypatch):
    tenant = await provision_agent_wallet(client)
    wallet = tenant["agent_wallet_id"]
    tool = "refund-" + uuid4().hex
    operation = uuid4().hex
    request = PermitRequest(
        issuer_wallet_id=wallet,
        subject_wallet_id=wallet,
        subject_key_id=tenant["key_id"],
        scopes=[f"tool:{tool}:invoke", "billing:charge"],
        allowed_tools=[tool],
        max_credits=Decimal("20"),
        expires_at=utc_now() + timedelta(minutes=30),
        business_operation_id=operation,
        outcome_contract=STRIPE_CONTRACT,
    )

    class PilotExecutor(FakeUpstreamExecutor):
        async def call_tool(self, arguments, *, business_operation_id=None, **kwargs):
            assert business_operation_id == operation
            return await super().call_tool(arguments, **kwargs)

    executor = PilotExecutor("success")
    settings = get_settings()
    monkeypatch.setattr(settings, "OUTCOMES_ENABLED", True)
    monkeypatch.setattr(settings, "OUTCOME_TOOLS", {tool: STRIPE_CONTRACT})
    _register_upstream(tool, executor)
    try:
        async with AgentMiddlewareClient(
            api_key=tenant["agent_headers"]["X-API-Key"],
            base_url="http://test",
            transport=ASGITransport(app=app),
        ) as sdk:
            yield sdk, request, executor
    finally:
        get_service_registry().unregister_local(tool)


@pytest.mark.anyio
async def test_sdk_binds_operation_and_mirrors_single_use_cap(pilot, client):
    sdk, request, executor = pilot
    (tool,) = request.allowed_tools
    issuance_key = uuid4().hex
    permit = await sdk.create_permit(request, idempotency_key=issuance_key)
    assert permit.business_operation_id == request.business_operation_id
    assert permit.outcome_contract == STRIPE_CONTRACT
    assert permit.raw["max_calls_per_tool"] == {tool: 1}
    same = await sdk.create_permit(request, idempotency_key=issuance_key)
    assert same.permit_id == permit.permit_id
    with pytest.raises(IdempotencyConflictError, match="idempotency_key_reused"):
        await sdk.create_permit(
            replace(request, business_operation_id=uuid4().hex),
            idempotency_key=issuance_key,
        )

    keys = key_set_from_document(
        (await client.get("/.well-known/trust-keys.json")).json()
    )
    local = LocalPermitValidator(permit.raw, keys)
    assert local.verify_permit()
    assert local.check(tool, Decimal(2)).allowed
    for tamper in (
        {"business_operation_id": uuid4().hex},
        {"outcome_contract": CALENDAR_CONTRACT},
        {"business_operation_id": None, "outcome_contract": None},
        {"max_calls_per_tool": {tool: 2}},
    ):
        assert not LocalPermitValidator({**permit.raw, **tamper}, keys).verify_permit()

    args = {"payment_intent": "pi_" + uuid4().hex, "amount": 100, "currency": "usd"}
    call = dict(
        wallet_id=request.subject_wallet_id,
        permit_id=permit.permit_id,
        idempotency_key=uuid4().hex,
    )
    preview = await sdk.preflight_tool(tool, args, **call)
    assert preview["decision"] == "would_dispatch"
    assert not executor.calls
    first = await sdk.invoke_tool(tool, args, **call)
    local.record_use(tool, Decimal(2))
    assert local.check(tool, Decimal(2)).reason == "permit_max_calls_exceeded"

    assert (await sdk.preflight_tool(tool, args, **call))["decision"] == "replay"
    replay = await sdk.invoke_tool(tool, args, **call)
    assert replay.receipt.receipt_id == first.receipt.receipt_id
    with pytest.raises(IdempotencyConflictError, match="idempotency_key_reused"):
        await sdk.invoke_tool(tool, {**args, "amount": 101}, **call)

    second = {**call, "idempotency_key": uuid4().hex}
    assert (await sdk.preflight_tool(tool, args, **second))[
        "reason_code"
    ] == "permit_max_calls_exceeded"
    with pytest.raises(PermitDeniedError, match="permit_max_calls_exceeded"):
        await sdk.invoke_tool(tool, args, **second)
    assert executor.dispatch_count == 1
    saved = await _load_persisted_invocation(**call)
    assert saved.attempt.business_operation_id == permit.business_operation_id
    assert saved.attempt.outcome_contract == STRIPE_CONTRACT
    assert json.loads(saved.attempt.intended_effect_json) == intended_effect(
        STRIPE_CONTRACT, args, permit.business_operation_id
    )
    assert saved.permit.spent_credits == Decimal(2)
    assert not saved.refunds


@pytest.mark.anyio
@pytest.mark.parametrize("marker", [None, "another-invocation"])
async def test_stripe_invocation_marker_is_reserved_for_the_upstream_tool(
    pilot, monkeypatch, marker
):
    sdk, request, executor = pilot
    (tool,) = request.allowed_tools
    permit = await sdk.create_permit(request, idempotency_key=uuid4().hex)
    args = {
        "payment_intent": "pi_" + uuid4().hex,
        "amount": 100,
        "currency": "usd",
        "metadata": {"business_operation_id": request.business_operation_id},
    }
    supplied = {
        **args,
        "metadata": {**args["metadata"], "amw_invocation_id": marker},
    }
    call = dict(
        wallet_id=request.subject_wallet_id,
        permit_id=permit.permit_id,
        idempotency_key=uuid4().hex,
    )
    monkeypatch.setattr(get_settings(), "MCP_RELEASE_EFFECT_FREE_DENIALS", True)
    preview = await sdk.preflight_tool(tool, supplied, **call)
    assert preview["decision"] == "deny"
    assert preview["reason_code"] == "operation_binding_invalid"
    with pytest.raises(APIError, match="operation_binding_invalid"):
        await sdk.invoke_tool(tool, supplied, **call)
    assert not executor.calls

    # A corrected request can still use the single-use permit and request key.
    await sdk.invoke_tool(tool, args, **call)
    assert executor.dispatch_count == 1
    assert executor.calls[0]["arguments"] == args
    saved = await _load_persisted_invocation(**call)
    assert saved.permit.spent_credits == Decimal(2)
    assert not saved.refunds


@pytest.mark.anyio
async def test_bad_effect_and_disabled_pilot_fail_closed_before_dispatch(
    pilot, monkeypatch
):
    sdk, request, executor = pilot
    (tool,) = request.allowed_tools
    permit = await sdk.create_permit(request, idempotency_key=uuid4().hex)
    args = {"payment_intent": "pi_" + uuid4().hex, "amount": 100, "currency": "usd"}
    call = dict(
        wallet_id=request.subject_wallet_id,
        permit_id=permit.permit_id,
        idempotency_key=uuid4().hex,
    )

    monkeypatch.setattr(get_settings(), "MCP_RELEASE_EFFECT_FREE_DENIALS", True)

    async def denied(arguments):
        preview = await sdk.preflight_tool(tool, arguments, **call)
        assert preview["decision"] == "deny"
        assert preview["reason_code"] == "operation_binding_invalid"
        with pytest.raises(APIError, match="operation_binding_invalid"):
            await sdk.invoke_tool(tool, arguments, **call)
        assert not executor.calls

    await denied({**args, "metadata": {"business_operation_id": uuid4().hex}})
    monkeypatch.setattr(get_settings(), "OUTCOMES_ENABLED", False)
    await denied(args)
    with pytest.raises(APIError, match="outcome_contract_invalid"):
        await sdk.create_permit(request, idempotency_key=uuid4().hex)
    legacy = await sdk.create_permit(
        replace(request, business_operation_id=None, outcome_contract=None),
        idempotency_key=uuid4().hex,
    )
    assert legacy.business_operation_id is legacy.outcome_contract is None
    assert not legacy.raw["max_calls_per_tool"]

    # Once re-enabled, the signed zero-effect denials leave the same key available.
    monkeypatch.setattr(get_settings(), "OUTCOMES_ENABLED", True)
    assert (await sdk.preflight_tool(tool, args, **call))[
        "decision"
    ] == "would_dispatch"
    await sdk.invoke_tool(tool, args, **call)
    assert executor.dispatch_count == 1


@pytest.mark.anyio
async def test_unbound_or_malformed_contract_is_rejected(pilot, client):
    sdk, request, executor = pilot
    (tool,) = request.allowed_tools
    for changes in (
        {"business_operation_id": None},
        {"outcome_contract": None},
        {"outcome_contract": "unknown"},
        {"outcome_contract": CALENDAR_CONTRACT},
        {"allowed_tools": [tool, uuid4().hex]},
        {"max_calls_per_tool": {tool: 2}},
        {"allow_identical_repeats": True},
    ):
        response = await client.post(
            "/v1/permits",
            headers={**BOOTSTRAP_HEADERS, "Idempotency-Key": uuid4().hex},
            json={**request.to_payload(), **changes},
        )
        assert response.status_code == 400
        assert response.json()["detail"] == "outcome_contract_invalid"
    with pytest.raises(APIError) as exc:
        await sdk.create_permit(
            replace(request, business_operation_id="bad id"),
            idempotency_key=uuid4().hex,
        )
    assert exc.value.status_code == 422
    assert not executor.calls


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("field", "jev"),
    [
        ("extendedProperties", False),
        ("private", False),
        ("business_operation_id", False),
        (None, False),
        (None, True),
    ],
)
async def test_calendar_cannot_enrich_past_permit_authority(
    pilot, client, monkeypatch, field, jev
):
    from tests.test_outcome_adapters import EVENT

    sdk, request, executor = pilot
    (tool,) = request.allowed_tools
    monkeypatch.setattr(get_settings(), "OUTCOME_TOOLS", {tool: CALENDAR_CONTRACT})
    if jev:
        monkeypatch.setattr(
            get_settings(), "JEV_RISK_GUARD", DuplicateGuardMode.ENFORCE
        )
    issue = await client.post(
        "/v1/permits",
        headers={**BOOTSTRAP_HEADERS, "Idempotency-Key": uuid4().hex},
        json={
            **replace(request, outcome_contract=CALENDAR_CONTRACT).to_payload(),
            "forbidden_fields": [field] if field else [],
            "requires_human_approval": field is None and not jev,
        },
    )
    assert issue.status_code == 201, issue.text
    call = dict(
        wallet_id=request.subject_wallet_id,
        permit_id=issue.json()["permit_id"],
        idempotency_key=uuid4().hex,
    )
    reason = "permit_forbidden_field" if field else "operation_binding_invalid"
    preview = await sdk.preflight_tool(tool, EVENT, **call)
    assert preview["decision"] == "deny" and preview["reason_code"] == reason
    with pytest.raises((PermitDeniedError, APIError), match=reason):
        await sdk.invoke_tool(tool, EVENT, **call)
    assert not executor.calls


@pytest.mark.anyio
async def test_calendar_draft_cannot_be_issued_in_staging(pilot, monkeypatch):
    sdk, request, _ = pilot
    (tool,) = request.allowed_tools
    settings = get_settings()
    monkeypatch.setattr(settings, "OUTCOME_TOOLS", {tool: CALENDAR_CONTRACT})
    monkeypatch.setattr(settings, "ENVIRONMENT", "staging")
    with pytest.raises(APIError, match="outcome_contract_invalid"):
        await sdk.create_permit(
            replace(request, outcome_contract=CALENDAR_CONTRACT),
            idempotency_key=uuid4().hex,
        )


@pytest.mark.anyio
async def test_pilot_workers_only_register_test_readers_during_enabled_lifespan(
    monkeypatch,
):
    settings = get_settings()
    tool = "refund-" + uuid4().hex
    calendar = "calendar-" + uuid4().hex
    wallet = uuid4().hex
    monkeypatch.setattr(
        settings, "OUTCOME_TOOLS", {tool: STRIPE_CONTRACT, calendar: CALENDAR_CONTRACT}
    )
    monkeypatch.setattr(settings, "OUTCOME_STRIPE_TEST_WALLET_ID", wallet)
    monkeypatch.setattr(
        settings, "OUTCOME_STRIPE_TEST_KEY", SecretStr("rk_test_" + uuid4().hex)
    )
    started = [asyncio.Event(), asyncio.Event()]
    stopped = [asyncio.Event(), asyncio.Event()]

    def sweep(index):
        async def run():
            started[index].set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped[index].set()

        return run

    monkeypatch.setattr(outcomes, "reconcile_outcomes", sweep(0))
    monkeypatch.setattr(transparency, "seal_due_batches", sweep(1))
    monkeypatch.setattr(settings, "OUTCOMES_ENABLED", False)
    monkeypatch.setattr(settings, "TRANSPARENCY_ENABLED", False)
    async with pilot_workers(settings):
        await asyncio.sleep(0)
        assert get_read_back_contract(wallet, tool) is None
        assert not any(event.is_set() for event in started)

    monkeypatch.setattr(settings, "OUTCOMES_ENABLED", True)
    monkeypatch.setattr(settings, "TRANSPARENCY_ENABLED", True)
    async with pilot_workers(settings):
        await asyncio.wait_for(
            asyncio.gather(*(event.wait() for event in started)), timeout=2
        )
        assert get_read_back_contract(wallet, tool) == STRIPE_CONTRACT
        assert get_read_back_contract(wallet, calendar) is None
        assert get_read_back_contract(uuid4().hex, tool) is None
    assert all(event.is_set() for event in stopped)
    assert get_read_back_contract(wallet, tool) is None

    monkeypatch.setattr(settings, "OUTCOME_STRIPE_TEST_KEY", SecretStr("wrong_mode"))
    with pytest.raises(ValueError, match="stripe_test_key_required"):
        async with pilot_workers(settings):
            pytest.fail("A misconfigured pilot must fail at startup")
    assert get_read_back_contract(wallet, tool) is None
