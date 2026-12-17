"""Single-use origin and cross-authorization tests with gateway-issued permits."""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
import hashlib
import json
import time
import uuid

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import event, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.ext.asyncio import AsyncSessionTransaction

from app.core.config import get_settings
from app.core.time import utc_now
from app.db.database import get_session_factory
from app.db.intent_models import IntentBindingModel
from app.db.models import LedgerEntryModel, McpDispatchAttemptModel, PermitModel
from app.main import app
from app.schemas.billing import ServiceCategory
from app.services import mcp_dispatch_attempts
from app.services.action_permits import ActionToolBinding, upstream_action_binding_hash
from app.services.agent_money import get_agent_money
from app.services.idempotency import get_idempotency_service
from app.services.intents import (
    IntentError,
    execution_reference,
    intent_in_use,
    logical_intent_hash,
    verify_intent,
)
from app.services.jcs import dumps
from app.services.mcp_dispatch_attempts import (
    DispatchClaimUnavailableError,
    DispatchIntentRejectedError,
    get_mcp_dispatch_attempt_service,
)
from app.services.ownership import CallerIdentity
from app.services.service_registry import get_service_registry
from tests.support.db_gate import collection_mark, require_live_postgres
from tests.test_mcp_idempotency_key_validation import MCP_HEADERS
from tests.test_mcp_upstream_governed import (
    FakeUpstreamExecutor,
    _assert_linked_terminal_state,
    _call_body,
    _load_persisted_invocation,
    _register_upstream,
    _rest_call_body,
)
from tests.test_trust_helpers import BOOTSTRAP_HEADERS, provision_agent_wallet

_TOOL = "test.intent"
_ARGS = {"message": "hello"}


def _b64(data):
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


@dataclass
class _Pilot:
    issuer: Ed25519PrivateKey
    executor: Ed25519PrivateKey
    policy: dict[str, str]
    operation: str
    upstream: FakeUpstreamExecutor

    def sign(self, agent, *, forged_origin=False, forged_authorizer=False, **changes):
        now = int(time.time())
        grant = {
            **{
                k: v
                for k, v in self.policy.items()
                if k not in ("public_key", "executor_public_key")
            },
            "version": "amw-intent-v1",
            "alg": "Ed25519",
            "wallet_id": agent["agent_wallet_id"],
            "key_id": agent["key_id"],
            "permit_id": agent["permit_id"],
            "tool": _TOOL,
            "effect_hash": hashlib.sha256(dumps(_ARGS)).hexdigest(),
            "business_operation_id": self.operation,
            "intent_hash": logical_intent_hash(
                self.policy["principal"], self.policy["provider_target"], self.operation
            ),
            "nbf": now - 60,
            "exp": now + 120,
            "maxUses": 1,
            "nonce": uuid.uuid4().hex,
            **changes,
        }
        authorizer = self.executor if forged_authorizer else self.issuer
        signature = _b64(authorizer.sign(dumps(grant)))
        signer = self.issuer if forged_origin else self.executor
        proof = _b64(signer.sign(dumps(["amw-origin-v1", grant, signature])))
        return _b64(
            dumps({"grant": grant, "signature": signature, "origin_signature": proof})
        )

    async def issue(self, client, *, outcome_contract=None):
        agent = await provision_agent_wallet(client)
        wallet_id = agent["agent_wallet_id"]
        wallet = await client.get(
            f"/v1/billing/wallets/{wallet_id}", headers=BOOTSTRAP_HEADERS
        )
        permit = await client.post(
            "/v1/permits",
            headers={**BOOTSTRAP_HEADERS, "Idempotency-Key": uuid.uuid4().hex},
            json={
                "issuer_wallet_id": wallet_id,
                "subject_wallet_id": wallet_id,
                "subject_key_id": agent["key_id"],
                "allowed_tools": [_TOOL],
                "scopes": [f"tool:{_TOOL}:invoke", "billing:charge"],
                "max_credits": wallet.json()["balance"],
                "business_operation_id": self.operation,
                "outcome_contract": outcome_contract,
                "expires_at": (utc_now() + timedelta(minutes=30)).isoformat(),
            },
        )
        assert permit.status_code == 201, permit.text
        agent["permit_id"] = permit.json()["permit_id"]
        agent["header"] = self.sign(agent)
        return agent

    async def issue_action(self, client, *, implicit_default=False):
        registry = get_service_registry()
        schema = registry.get_local(_TOOL)["input_schema"]
        if implicit_default:
            schema["properties"]["language"] = {"type": "string", "default": "en"}
        route = {
            "upstream_origin": self.policy["upstream_origin"],
            "upstream_tool_name": self.policy["upstream_tool_name"],
        }
        binding = {
            "deployment_authority": self.policy["audience"],
            "public_tool_id": _TOOL,
            "schema_id": "message",
            "schema_version": "1",
            "input_schema": schema,
        }
        registry.register_upstream(
            service_id=_TOOL,
            name="Signed action",
            description="Action contract for the intent pilot",
            category=ServiceCategory.AGENT_COMMS,
            executor=self.upstream,
            input_schema=schema,
            output_schema=None,
            credits_per_unit=2,
            action_binding=ActionToolBinding(
                **binding,
                upstream_binding_hash=upstream_action_binding_hash(**binding, **route),
            ),
            **route,
        )
        agent = await provision_agent_wallet(client)
        permit = await client.post(
            "/v1/action-permits",
            headers={**BOOTSTRAP_HEADERS, "Idempotency-Key": uuid.uuid4().hex},
            json={
                "issuer_wallet_id": agent["sponsor_wallet_id"],
                "subject_wallet_id": agent["agent_wallet_id"],
                "subject_key_id": agent["key_id"],
                "tool_name": _TOOL,
                "arguments": _ARGS,
                "max_credits": 2,
                "business_operation_id": self.operation,
                "expires_at": (utc_now() + timedelta(minutes=30)).isoformat(),
            },
        )
        assert permit.status_code == 201, permit.text
        agent["permit_id"] = permit.json()["permit_id"]
        agent["header"] = self.sign(agent)
        return agent


class _Upstream(FakeUpstreamExecutor):
    async def call_tool(
        self, arguments, *, invocation_id, idempotency_key, before_dispatch, **context
    ):
        self.context = context
        return await super().call_tool(
            arguments,
            invocation_id=invocation_id,
            idempotency_key=idempotency_key,
            before_dispatch=before_dispatch,
        )


@pytest.fixture
def pilot(monkeypatch):
    issuer = Ed25519PrivateKey.generate()
    executor = Ed25519PrivateKey.generate()
    policy = {
        **{
            k: uuid.uuid4().hex
            for k in (
                "principal",
                "authorizer",
                "executor",
                "audience",
                "provider_target",
                "kid",
                "executor_kid",
            )
        },
        "upstream_origin": "https://partner.example",
        "upstream_tool_name": "partner.echo",
        "policy_hash": hashlib.sha256(uuid.uuid4().bytes).hexdigest(),
        "public_key": _b64(issuer.public_key().public_bytes_raw()),
        "executor_public_key": _b64(executor.public_key().public_bytes_raw()),
    }
    monkeypatch.setattr(get_settings(), "MCP_INTENT_POLICIES", {_TOOL: policy})
    monkeypatch.setattr(get_settings(), "ENABLE_STANDARD_MCP_ENDPOINT", True)
    upstream = _Upstream("success")
    _register_upstream(_TOOL, upstream)
    try:
        yield _Pilot(issuer, executor, policy, uuid.uuid4().hex, upstream)
    finally:
        get_service_registry().unregister_local(_TOOL)


@pytest.fixture
async def client(clean_database):
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client


def _verify(agent, **changes):
    kwargs = dict(
        header=agent["header"],
        tool_name=_TOOL,
        wallet_id=agent["agent_wallet_id"],
        permit_id=agent["permit_id"],
        key_id=agent["key_id"],
        arguments=_ARGS,
    )
    return verify_intent(**{**kwargs, **changes})


async def _prepare(agent):
    verified = _verify(agent)
    request = await get_idempotency_service().begin_with_record(
        wallet_id=agent["agent_wallet_id"],
        endpoint="/mcp/invoke",
        idempotency_key=uuid.uuid4().hex,
        request_payload={"tool": _TOOL, "arguments": _ARGS},
        operation_kind="upstream_mcp",
    )
    return await get_mcp_dispatch_attempt_service().authorize_reserve_and_prepare(
        idempotency_record_id=request.record_id,
        wallet_id=agent["agent_wallet_id"],
        key_id=agent["key_id"],
        permit_id=agent["permit_id"],
        public_tool_id=_TOOL,
        upstream_tool_name="partner.echo",
        upstream_origin="https://partner.example",
        request_hash=request.request_hash,
        credits_authorized=Decimal("1.5"),
        arguments=_ARGS,
        verified_intent=verified,
    )


@pytest.mark.asyncio(loop_scope="session")
async def test_intent_signed_origin_and_exact_binding(pilot, client):
    agent = await pilot.issue(client)
    assert not await intent_in_use(_verify(agent))
    with pytest.raises(IntentError, match="agent_origin_unverified"):
        _verify(agent, header=pilot.sign(agent, forged_origin=True))
    for override, reason in (
        ({"maxUses": True}, "intent_invalid"),
        ({"maxUses": 2}, "intent_invalid"),
        ({"exp": int(time.time()) - 1}, "intent_expired"),
        ({"audience": uuid.uuid4().hex}, "intent_binding_mismatch"),
        ({"intent_hash": uuid.uuid4().hex}, "intent_binding_mismatch"),
    ):
        with pytest.raises(IntentError, match=reason):
            _verify(agent, header=pilot.sign(agent, **override))
    for key in ("arguments", "wallet_id", "permit_id", "key_id"):
        with pytest.raises(IntentError, match="intent_binding_mismatch"):
            _verify(agent, **{key: {} if key == "arguments" else uuid.uuid4().hex})
    with pytest.raises(IntentError, match="intent_policy_invalid"):
        _verify(agent, tool_name=uuid.uuid4().hex)
    with pytest.raises(IntentError, match="intent_invalid"):
        _verify(agent, header=_b64(b'{"grant":{},"grant":{}}'))
    with pytest.raises(IntentError, match="intent_required"):
        _verify(agent, header=None)
    assert not await intent_in_use(_verify(agent))


@pytest.mark.asyncio(loop_scope="session")
async def test_executor_proof_cannot_replace_authorizer_signature(pilot, client):
    agent = await pilot.issue(client)
    valid = _verify(agent)
    bad = dict(agent, header=pilot.sign(agent, forged_authorizer=True))
    envelope = json.loads(base64.urlsafe_b64decode(bad["header"] + "=="))
    pilot.executor.public_key().verify(
        base64.urlsafe_b64decode(envelope["origin_signature"] + "=="),
        dumps(["amw-origin-v1", envelope["grant"], envelope["signature"]]),
    )
    denied = await _invoke(client, bad)
    assert denied["error"]["message"] == "intent_invalid"
    assert not await intent_in_use(valid)
    assert not pilot.upstream.calls and pilot.upstream.dispatch_count == 0
    accepted = await _invoke(client, agent)
    assert accepted["result"]["receipt"]["outcome"] == "success"
    assert pilot.upstream.dispatch_count == 1 and await intent_in_use(valid)


@pytest.mark.asyncio(loop_scope="session")
async def test_intent_release_only_before_debit_or_claim(pilot, client, monkeypatch):
    a = await pilot.issue(client)
    b = await pilot.issue(client)
    service = get_mcp_dispatch_attempt_service()
    accepted, first = await _prepare(a)
    assert accepted.allowed and first.intent_ref == _verify(a).intent_hash
    refused, second = await _prepare(b)
    assert not refused.allowed and refused.reason == "intent_already_used"
    assert second is None and refused.permit.spent_credits == 0
    await service.abandon_effect_free_prepared_attempt(
        attempt_id=first.attempt_id, expected_updated_at=first.updated_at
    )
    assert not await intent_in_use(_verify(a))
    accepted, second = await _prepare(b)
    assert accepted.allowed
    debit = await get_agent_money().charge(
        wallet_id=b["agent_wallet_id"],
        service_category=ServiceCategory.AGENT_COMMS,
        units=Decimal("1"),
        request_path="/mcp/messages",
        operation_key=second.idempotency_record_id,
        caller=CallerIdentity.admin(),
    )
    attached = await service.attach_charge(
        attempt_id=second.attempt_id,
        ledger_entry_id=debit.entry_id,
        credits_charged=-debit.amount,
    )
    with pytest.raises(DispatchClaimUnavailableError):
        await service.abandon_effect_free_prepared_attempt(
            attempt_id=second.attempt_id,
            expected_updated_at=attached.updated_at,
        )
    current = pilot.policy["kid"]
    pilot.policy["kid"] = uuid.uuid4().hex
    with pytest.raises(DispatchIntentRejectedError, match="intent_policy_invalid"):
        await service.claim_dispatch(second.attempt_id)
    pilot.policy["kid"] = current
    with monkeypatch.context() as clock:
        expiry = _verify(b).expires_at
        clock.setattr("app.services.intents.utc_now", lambda: expiry)
        with pytest.raises(DispatchIntentRejectedError, match="intent_expired"):
            await service.claim_dispatch(second.attempt_id)
    await service.claim_dispatch(second.attempt_id)
    completed = await service.complete(
        attempt_id=second.attempt_id,
        state="delivery_uncertain",
        result_payload={"error": "delivery_uncertain"},
        error_code="delivery_uncertain",
        max_result_bytes=1024,
    )
    assert completed.state == "delivery_uncertain" and await intent_in_use(_verify(a))
    refused, _ = await _prepare(a)
    assert refused.reason == "intent_already_used"


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.usefixtures("action_permit_route")
@pytest.mark.parametrize("action", [False, True], ids=["tool", "action"])
async def test_uncertain_intent_survives_new_caller_and_grant_expiry(
    client, pilot, monkeypatch, action
):
    """The operation survives credential turnover without blocking a new intent."""
    issue = pilot.issue_action if action else pilot.issue
    first = await issue(client)
    pilot.upstream.mode = "delivery_uncertain"
    original = (await _invoke(client, first))["error"]["data"]["receipt"]
    assert original["outcome"] == "delivery_uncertain"
    assert pilot.upstream.dispatch_count == 1

    # A restarted caller presents a fresh signed authorization and request key
    # under a different wallet and permit after the original grant expired.
    expiry = _verify(first).expires_at
    monkeypatch.setattr("app.services.intents.utc_now", lambda: expiry)
    pilot.upstream.mode = "success"
    fresh = await issue(client)
    fresh["header"] = pilot.sign(fresh, exp=int(time.time()) + 600)
    assert fresh["permit_id"] != first["permit_id"]
    assert fresh["agent_wallet_id"] != first["agent_wallet_id"]
    assert (await _preflight(client, fresh))["reason_code"] == "intent_already_used"
    denied = (await _invoke(client, fresh))["error"]
    assert denied["message"] == "intent_already_used"
    assert pilot.upstream.dispatch_count == 1
    async with get_session_factory()() as session:
        assert not await session.scalar(
            select(LedgerEntryModel).where(
                LedgerEntryModel.wallet_id == fresh["agent_wallet_id"],
                LedgerEntryModel.action == "debit",
            )
        )
        permit = await session.get(PermitModel, fresh["permit_id"])
        assert permit.spent_credits == 0

    # The same arguments may legitimately belong to a distinct operation.
    pilot.operation = uuid.uuid4().hex
    independent = await issue(client)
    independent["header"] = pilot.sign(independent, exp=int(time.time()) + 600)
    assert (await _invoke(client, independent))["result"]["receipt"][
        "outcome"
    ] == "success"
    assert pilot.upstream.dispatch_count == 2


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("reason", ["intent_expired", "intent_policy_invalid"])
async def test_post_debit_rejection_refunds_once_without_dispatch(
    pilot, client, monkeypatch, reason
):
    agent = await pilot.issue(client)
    intent = _verify(agent)
    service = get_mcp_dispatch_attempt_service()
    claim = service.claim_dispatch

    async def reject_at_claim(attempt_id):
        with monkeypatch.context() as changed:
            if reason == "intent_expired":
                changed.setattr(
                    "app.services.intents.utc_now", lambda: intent.expires_at
                )
            else:
                changed.setitem(pilot.policy, "kid", uuid.uuid4().hex)
            return await claim(attempt_id)

    monkeypatch.setattr(service, "claim_dispatch", reject_at_claim)
    first = await _invoke(client, agent)
    error = first["error"]
    assert error["message"] == "upstream_pre_dispatch_failed"
    assert error["data"]["upstream_result"]["error_code"] == reason
    receipt = error["data"]["receipt"]
    assert receipt["outcome"] == "failed_refunded"
    replay = await _invoke(client, agent)
    assert replay["error"]["data"]["receipt"] == receipt
    assert len(pilot.upstream.calls) == 1 and pilot.upstream.dispatch_count == 0
    persisted = await _load_persisted_invocation(
        wallet_id=agent["agent_wallet_id"],
        permit_id=agent["permit_id"],
        idempotency_key=agent["permit_id"],
    )
    _assert_linked_terminal_state(
        persisted,
        state="returned_error",
        outcome="failed_refunded",
        charged=Decimal("0"),
        refunded=True,
    )
    assert persisted.attempt.error_code == reason
    assert persisted.attempt.dispatch_claim_hash is None
    assert persisted.attempt.dispatched_at is None
    async with get_session_factory()() as session:
        binding = await session.get(IntentBindingModel, intent.intent_hash)
        assert binding.attempt_id == persisted.attempt.attempt_id
        assert binding.consumed_at is None


@pytest.mark.asyncio(loop_scope="session")
async def test_racing_claim_after_intent_rejection_prevents_refund(
    pilot, client, monkeypatch
):
    agent = await pilot.issue(client)
    intent = _verify(agent)
    service = get_mcp_dispatch_attempt_service()
    claim = service.claim_dispatch
    complete = service.complete_pre_dispatch_failure

    async def reject_at_claim(attempt_id):
        with monkeypatch.context() as changed:
            changed.setitem(pilot.policy, "kid", uuid.uuid4().hex)
            return await claim(attempt_id)

    async def claim_before_refund(**kwargs):
        # A different activation with the pinned policy wins the write fence.
        await claim(kwargs["attempt_id"])
        return await complete(**kwargs)

    monkeypatch.setattr(service, "claim_dispatch", reject_at_claim)
    monkeypatch.setattr(service, "complete_pre_dispatch_failure", claim_before_refund)
    loser = await _invoke(client, agent)
    assert loser["error"]["message"] == "idempotency_in_progress"
    assert pilot.upstream.dispatch_count == 0
    async with get_session_factory()() as session:
        binding = await session.get(IntentBindingModel, intent.intent_hash)
        assert binding.consumed_at is not None
        attempt = await session.get(McpDispatchAttemptModel, binding.attempt_id)
        assert attempt.state == "dispatch_claimed" and attempt.dispatch_claim_hash
        refunds = await session.execute(
            select(LedgerEntryModel).where(
                LedgerEntryModel.action == "refund",
                LedgerEntryModel.correlation_id == attempt.ledger_entry_id,
            )
        )
        assert refunds.scalar_one_or_none() is None


async def _invoke(client, agent, *, duplicate=False, arguments=None):
    headers = [*agent["agent_headers"].items(), ("X-AMW-Intent", agent["header"])]
    if duplicate:
        headers.append(("x-amw-intent", agent["header"]))
    body = _call_body(
        tool_name=_TOOL,
        wallet_id=agent["agent_wallet_id"],
        permit_id=agent["permit_id"],
        idempotency_key=agent["permit_id"],
    )
    if arguments is not None:
        body["params"]["arguments"] = arguments
    response = await client.post("/mcp/messages", headers=headers, json=body)
    assert response.status_code == 200, response.text
    return response.json()


async def _preflight(client, agent, *, arguments=None):
    response = await client.post(
        "/v1/tools/preflight",
        headers={**agent["agent_headers"], "X-AMW-Intent": agent["header"]},
        json={
            "tool": _TOOL,
            "wallet_id": agent["agent_wallet_id"],
            "permit_id": agent["permit_id"],
            "arguments": _ARGS if arguments is None else arguments,
            "idempotency_key": agent["permit_id"],
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def permit_reads():
    reads = []

    def detect_permit_lookup(conn, cursor, statement, parameters, context, executemany):
        if "from permits" in statement.lower():
            reads.append(True)

    event.listen(Engine, "before_cursor_execute", detect_permit_lookup)
    try:
        yield reads
    finally:
        event.remove(Engine, "before_cursor_execute", detect_permit_lookup)


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("upstream_origin", "https://different.example"),
        ("upstream_tool_name", "other.echo"),
    ],
)
async def test_route_mismatch_precedes_permit_lookup(
    client, pilot, permit_reads, field, value
):
    agent = await pilot.issue(client)
    permit_reads.clear()
    pilot.policy[field] = value
    agent["header"] = pilot.sign(agent)
    assert _verify(agent) is not None
    agent["agent_headers"]["X-AMW-Diagnostics"] = "1"
    denied = await _invoke(client, agent)
    assert denied["error"]["message"] == "intent_binding_mismatch"
    assert permit_reads == []
    preflight = await _preflight(client, agent)
    assert preflight["reason_code"] == "intent_binding_mismatch"
    assert permit_reads == []
    assert pilot.upstream.dispatch_count == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_changed_signed_operation_cannot_replay_same_key(client, pilot):
    agent = await pilot.issue(client)
    original = await _invoke(client, agent)
    receipt = original["result"]["receipt"]
    pilot.operation = uuid.uuid4().hex
    changed = dict(agent, header=pilot.sign(agent))
    assert (
        _verify(changed).business_operation_id != _verify(agent).business_operation_id
    )
    denied = await _invoke(client, changed)
    assert denied["error"]["message"] == "intent_binding_mismatch"
    assert receipt["receipt_id"] not in json.dumps(denied)
    assert (await _preflight(client, changed))[
        "reason_code"
    ] == "intent_binding_mismatch"
    assert not await intent_in_use(_verify(changed))
    repeated = await _invoke(client, agent)
    assert repeated["result"]["receipt"] == receipt
    assert pilot.upstream.dispatch_count == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_calendar_intent_covers_exact_marker(client, pilot, monkeypatch):
    from app.services.outcome_adapters import CALENDAR_CONTRACT, calendar_arguments
    from tests.test_outcome_adapters import EVENT

    monkeypatch.setattr(get_settings(), "OUTCOMES_ENABLED", True)
    monkeypatch.setattr(get_settings(), "OUTCOME_TOOLS", {_TOOL: CALENDAR_CONTRACT})
    agent = await pilot.issue(client, outcome_contract=CALENDAR_CONTRACT)
    agent["header"] = pilot.sign(
        agent, effect_hash=hashlib.sha256(dumps(EVENT)).hexdigest()
    )
    assert (await _preflight(client, agent, arguments=EVENT))[
        "reason_code"
    ] == "intent_binding_mismatch"
    denied = await _invoke(client, agent, arguments=EVENT)
    assert denied["error"]["message"] == "intent_binding_mismatch"
    assert not await intent_in_use(_verify(agent, arguments=EVENT))
    assert not pilot.upstream.calls

    args = calendar_arguments(EVENT, pilot.operation)
    agent["header"] = pilot.sign(
        agent, effect_hash=hashlib.sha256(dumps(args)).hexdigest()
    )
    monkeypatch.setattr(get_settings(), "MCP_RELEASE_EFFECT_FREE_DENIALS", True)
    assert (await _preflight(client, agent, arguments=args))[
        "decision"
    ] == "would_dispatch"
    accepted = await _invoke(client, agent, arguments=args)
    assert "result" in accepted, accepted
    assert pilot.upstream.calls[0]["arguments"] == args


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.usefixtures("action_permit_route")
async def test_signed_action_requires_explicit_defaults(client, pilot):
    agent = await pilot.issue_action(client, implicit_default=True)
    preflight = await _preflight(client, agent)
    assert preflight["reason_code"] == "intent_binding_mismatch"
    denied = await _invoke(client, agent)
    assert denied["error"]["message"] == "intent_binding_mismatch"
    assert not await intent_in_use(_verify(agent))
    assert pilot.upstream.dispatch_count == 0
    arguments = {**_ARGS, "language": "en"}
    signed = pilot.sign(agent, effect_hash=hashlib.sha256(dumps(arguments)).hexdigest())
    accepted = await _invoke(client, dict(agent, header=signed), arguments=arguments)
    assert "result" in accepted, accepted
    assert pilot.upstream.calls[0]["arguments"] == arguments
    replay = await _invoke(client, agent)
    assert replay["error"]["message"] == "intent_binding_mismatch"
    assert accepted["result"]["receipt"]["receipt_id"] not in json.dumps(replay)
    assert pilot.upstream.dispatch_count == 1


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.usefixtures("action_permit_route")
@pytest.mark.parametrize("action", [False, True])
@pytest.mark.parametrize("field", ["principal", "provider_target"])
async def test_policy_rotation_cannot_replay_another_intent(
    client, pilot, monkeypatch, field, action
):
    agent = await pilot.issue_action(client) if action else await pilot.issue(client)
    original = _verify(agent)
    first = await _invoke(client, agent)
    assert "result" in first, first
    receipt = first["result"]["receipt"]
    with monkeypatch.context() as rotated:
        rotated.setitem(pilot.policy, field, uuid.uuid4().hex)
        changed = dict(agent, header=pilot.sign(agent))
        current = _verify(changed)
        assert current.business_operation_id == original.business_operation_id
        assert current.intent_hash != original.intent_hash
        denied = await _invoke(client, changed)
        assert denied["error"]["message"] == "idempotency_key_reused"
        assert receipt["receipt_id"] not in json.dumps(denied)
        assert (await _preflight(client, changed))[
            "reason_code"
        ] == "idempotency_key_reused"
        assert not await intent_in_use(current)
    # Fresh credentials for the original logical intent still replay.
    renewed = dict(agent, header=pilot.sign(agent))
    assert renewed["header"] != agent["header"]
    assert (await _preflight(client, renewed))["decision"] == "replay"
    assert (await _invoke(client, renewed))["result"]["receipt"] == receipt
    assert pilot.upstream.dispatch_count == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_origin_precedes_permit_and_same_key_replays(client, pilot, permit_reads):
    agent = await pilot.issue(client)
    permit_reads.clear()
    unknown = dict(agent, permit_id=uuid.uuid4().hex)
    unknown["header"] = pilot.sign(unknown, forged_origin=True)
    invalid = await _invoke(client, unknown)
    assert invalid["error"]["message"] == "agent_origin_unverified"
    duplicate = await _invoke(client, agent, duplicate=True)
    assert duplicate["error"]["message"] == "intent_invalid"
    assert permit_reads == []
    assert pilot.upstream.dispatch_count == 0
    execution_ref = uuid.uuid4().hex
    pilot.upstream.result_payload = {
        "content": [],
        "_meta": {"io.agentmiddleware/execution_ref": execution_ref},
    }
    first = await _invoke(client, agent)
    assert "result" in first, first
    assert permit_reads
    receipt = first["result"]["receipt"]
    assert receipt["constraints_evaluated"]["execution_ref"] == execution_ref
    assert receipt["constraints_evaluated"]["intent_ref"] == _verify(agent).intent_hash
    repeated = await _invoke(client, agent)
    assert repeated["result"]["receipt"] == receipt
    assert pilot.upstream.dispatch_count == 1
    assert pilot.upstream.context["intent_ref"] == _verify(agent).intent_hash


@pytest.mark.asyncio(loop_scope="session")
async def test_lost_prepare_commit_ack_recovers_exact_binding(
    client, pilot, monkeypatch
):
    agent = await pilot.issue(client)
    original = AsyncSessionTransaction.__aexit__
    lost = False

    async def lose_ack(self, exc_type, exc, tb):
        nonlocal lost
        result = await original(self, exc_type, exc, tb)
        if not lost and exc_type is None:
            lost = True
            raise RuntimeError("prepare_commit_ack_lost")
        return result

    monkeypatch.setattr(AsyncSessionTransaction, "__aexit__", lose_ack)
    validation, attempt = await _prepare(agent)
    assert lost and validation.allowed
    assert validation.permit.spent_credits == attempt.credits_authorized
    async with get_session_factory()() as session:
        row = await session.get(IntentBindingModel, _verify(agent).intent_hash)
        assert row.attempt_id == attempt.attempt_id and row.consumed_at is None


@pytest.mark.asyncio(loop_scope="session")
async def test_standard_and_rest_apply_same_origin_gate_and_replay(client, pilot):
    agent = await pilot.issue(client)
    headers = {
        **agent["agent_headers"],
        "Idempotency-Key": agent["permit_id"],
        "X-AMW-Intent": pilot.sign(agent, forged_origin=True),
    }
    rest = _rest_call_body(
        tool_name=_TOOL,
        wallet_id=agent["agent_wallet_id"],
        permit_id=agent["permit_id"],
        idempotency_key=agent["permit_id"],
    )
    standard = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": _TOOL,
            "arguments": _ARGS,
            "_meta": {"io.agentmiddleware/permit_id": agent["permit_id"]},
        },
    }
    url = f"/mcp/tools/{_TOOL}/invoke"
    refused = await client.post(url, headers=headers, json=rest)
    assert refused.status_code == 403 and "agent_origin_unverified" in refused.text
    denied = await client.post(
        "/mcp", headers={**MCP_HEADERS, **headers}, json=standard
    )
    assert denied.json()["error"]["message"] == "agent_origin_unverified"
    assert pilot.upstream.dispatch_count == 0
    headers["X-AMW-Intent"] = agent["header"]
    first = await client.post("/mcp", headers={**MCP_HEADERS, **headers}, json=standard)
    assert first.status_code == 200 and "result" in first.json(), first.text
    repeated = await client.post(url, headers=headers, json=rest)
    assert repeated.status_code == 200, repeated.text
    assert first.json()["result"]["receipt"]["receipt_id"] in repeated.text
    assert pilot.upstream.dispatch_count == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_intent_race_across_authorizations(client, pilot):
    await _assert_single_operation_winner(client, pilot)


_POSTGRES_REASON = (
    "requires a disposable PostgreSQL database for concurrent reservations"
)


@pytest.mark.asyncio(loop_scope="session")
@collection_mark(flag="RUN_POSTGRES_CONCURRENCY_TESTS", reason=_POSTGRES_REASON)
async def test_postgres_competing_intents_serialize_independent_grants(
    pilot, monkeypatch
):
    """Force both callers past preflight and into distinct open transactions."""
    require_live_postgres(
        flag="RUN_POSTGRES_CONCURRENCY_TESTS", reason=_POSTGRES_REASON
    )
    ready = asyncio.Barrier(2)
    backends = set()
    reserve = mcp_dispatch_attempts.reserve_intent

    async def reserve_together(session, attempt_id, intent):
        backends.add(await session.scalar(text("select pg_backend_pid()")))
        # Both attempts have already reserved their separate permit budgets.
        # Only the database uniqueness constraint can select the winner here.
        await asyncio.wait_for(ready.wait(), timeout=10)
        await reserve(session, attempt_id, intent)

    monkeypatch.setattr(mcp_dispatch_attempts, "reserve_intent", reserve_together)
    # Keep asyncpg on the session loop. The ordinary client fixture clears
    # unrelated rows on a function loop. Here both wallets and intent are fresh.
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        await _assert_single_operation_winner(client, pilot)
    assert len(backends) == 2


async def _assert_single_operation_winner(client, pilot):
    a, b = await pilot.issue(client), await pilot.issue(client)
    async with asyncio.TaskGroup() as group:
        calls = [group.create_task(_invoke(client, agent)) for agent in (a, b)]
    responses = [call.result() for call in calls]
    successes = [r["result"] for r in responses if "result" in r]
    assert len(successes) == 1, responses
    denial = next(r["error"] for r in responses if "error" in r)
    assert denial["message"] == "intent_already_used"
    assert pilot.upstream.dispatch_count == 1
    async with get_session_factory()() as session:
        binding = await session.get(IntentBindingModel, _verify(a).intent_hash)
        assert binding.consumed_at is not None
        dispatch = await session.get(McpDispatchAttemptModel, binding.attempt_id)
        assert dispatch.intent_ref == binding.intent_hash
        assert dispatch.dispatched_at is not None
        loser = b if dispatch.wallet_id == a["agent_wallet_id"] else a
        permit = await session.get(PermitModel, loser["permit_id"])
        assert permit.spent_credits == 0 and not permit.tool_call_counts_json
        losing_attempt = await session.scalar(
            select(McpDispatchAttemptModel).where(
                McpDispatchAttemptModel.permit_id == loser["permit_id"]
            )
        )
        assert losing_attempt is None
        debits = (
            (
                await session.execute(
                    select(LedgerEntryModel).where(
                        LedgerEntryModel.wallet_id.in_(
                            [a["agent_wallet_id"], b["agent_wallet_id"]]
                        ),
                        LedgerEntryModel.action == "debit",
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(debits) == 1 and debits[0].entry_id == dispatch.ledger_entry_id


def test_execution_reference_does_not_capture_urls_or_token_values():
    def read(ref):
        return execution_reference({"_meta": {"io.agentmiddleware/execution_ref": ref}})

    ref = hashlib.sha256(uuid.uuid4().bytes).hexdigest()
    assert read(ref) == ref
    for bad in (
        "https://partner.example/?query=" + ref,
        "Bearer " + ref,
        "sk_test_" + ref,
        ref * 3,
    ):
        assert read(bad) is None
