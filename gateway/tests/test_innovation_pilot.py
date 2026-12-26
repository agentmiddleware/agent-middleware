"""One signed operation across preflight, dispatch, replay, observation and logging."""

import hashlib
from uuid import uuid4

import httpx
from pydantic import SecretStr
import pytest
from sqlalchemy import select

from amw import AgentMiddlewareClient, key_set_from_document, verify_outcome
from app.core.config import DuplicateGuardMode, get_settings
from app.db.database import get_session_factory
from app.db.transparency_models import TransparencyLeaf
from app.main import app
from app.services import outcome_adapters as adapters
from app.services.jcs import dumps
from app.services.outcomes import reconcile_outcomes
from tests.test_intent_binding import _TOOL, client as client, pilot as pilot


@pytest.mark.asyncio(loop_scope="session")
async def test_signed_refund_receipt_and_readback_share_one_operation(
    client, pilot, clean_database, monkeypatch
):
    settings = get_settings()
    monkeypatch.setattr(settings, "OUTCOMES_ENABLED", True)
    monkeypatch.setattr(settings, "OUTCOME_TOOLS", {_TOOL: adapters.STRIPE_CONTRACT})
    monkeypatch.setattr(settings, "TRANSPARENCY_ENABLED", True)
    monkeypatch.setattr(settings, "MCP_RELEASE_EFFECT_FREE_DENIALS", True)
    monkeypatch.setattr(
        settings, "MCP_UPSTREAM_DUPLICATE_GUARD", DuplicateGuardMode.ENFORCE
    )
    agent = await pilot.issue(client, outcome_contract=adapters.STRIPE_CONTRACT)
    wallet = agent["agent_wallet_id"]
    args = {"payment_intent": "pi_" + uuid4().hex, "amount": 100, "currency": "usd"}
    refund = "re_" + uuid4().hex
    pilot.upstream.result_payload = {
        "content": [],
        "_meta": {"io.agentmiddleware/execution_ref": refund},
    }

    def observe(request):
        assert request.method == "GET"
        if request.url.path.endswith(args["payment_intent"]):
            return httpx.Response(
                200, json={"id": args["payment_intent"], "livemode": False}
            )
        assert request.url.path == "/v1/refunds"
        [sent] = pilot.upstream.calls
        return httpx.Response(
            200,
            json={
                "has_more": False,
                "data": [
                    {
                        **sent["arguments"],
                        "id": refund,
                        "status": "succeeded",
                        "metadata": {
                            "business_operation_id": pilot.upstream.context[
                                "business_operation_id"
                            ],
                            "amw_invocation_id": sent["invocation_id"],
                        },
                    }
                ],
            },
        )

    adapters.register_read_back(
        wallet_id=wallet,
        tool=_TOOL,
        effect_contract_ref=adapters.STRIPE_CONTRACT,
        adapter=adapters.StripeTestRefundAdapter(
            SecretStr("rk_test_" + uuid4().hex), transport=httpx.MockTransport(observe)
        ),
    )
    options = dict(
        wallet_id=wallet,
        permit_id=agent["permit_id"],
        idempotency_key=uuid4().hex,
        intent=pilot.sign(agent, effect_hash=hashlib.sha256(dumps(args)).hexdigest()),
    )
    try:
        async with AgentMiddlewareClient(
            api_key=agent["agent_headers"]["X-API-Key"],
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as sdk:
            assert (await sdk.preflight_tool(_TOOL, args, **options))[
                "decision"
            ] == "would_dispatch"
            result = await sdk.invoke_tool(_TOOL, args, **options)
            rid = result.receipt.receipt_id
            assert await reconcile_outcomes() == 1
            observed = await sdk.get_outcome(rid)
            portable = await client.get(
                f"/v1/receipts/{rid}/portable", headers=agent["agent_headers"]
            )
            keys = key_set_from_document(
                (await client.get("/.well-known/trust-keys.json")).json()
            )
            checked = verify_outcome(observed, portable.json(), keys)
            assert checked.ok, checked.reason
            assert checked.claims["intent_ref"] == pilot.upstream.context["intent_ref"]
            assert checked.claims["execution_ref_matches"] is True
            assert (
                checked.claims["execution_ref"]
                == checked.claims["evidence_ref"]
                == refund
            )
            assert checked.claims["outcome"] == "confirmed_success"
            assert (
                await sdk.invoke_tool(_TOOL, args, **options)
            ).receipt.receipt_id == rid
            audit = await sdk.get_invocation_audit(rid)
            assert audit["valid"] and audit["diagnostics"]["dispatch_count"] == 1
            assert pilot.upstream.dispatch_count == 1
            assert await reconcile_outcomes() == 0
            async with get_session_factory()() as session:
                leaves = (
                    await session.scalars(
                        select(TransparencyLeaf).where(
                            TransparencyLeaf.wallet_key == wallet
                        )
                    )
                ).all()
                assert {(leaf.kind, leaf.record_id) for leaf in leaves} == {
                    ("receipt", rid),
                    ("outcome", observed["outcome_id"]),
                }
    finally:
        adapters.unregister_read_back(wallet_id=wallet, tool=_TOOL)


@pytest.mark.asyncio(loop_scope="session")
async def test_restarted_sdk_replays_signed_operation_and_detects_drift(client, pilot):
    from amw import IdempotencyConflictError, request_key

    agent = await pilot.issue(client)
    identity = {
        "principal": pilot.policy["principal"],
        "provider_target": pilot.policy["provider_target"],
        "business_operation_id": pilot.operation,
    }

    async def invoke(args):
        # Rebuild the client, request key and signed grant each time.
        async with AgentMiddlewareClient(
            api_key=agent["agent_headers"]["X-API-Key"],
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as sdk:
            return await sdk.invoke_tool(
                _TOOL,
                args,
                wallet_id=agent["agent_wallet_id"],
                permit_id=agent["permit_id"],
                idempotency_key=request_key.for_operation(**identity),
                intent=pilot.sign(
                    agent, effect_hash=hashlib.sha256(dumps(args)).hexdigest()
                ),
            )

    original = await invoke({"message": "hello"})
    replay = await invoke({"message": "hello"})
    assert original.receipt.receipt_id == replay.receipt.receipt_id
    with pytest.raises(IdempotencyConflictError, match="idempotency_key_reused"):
        await invoke({"message": "different"})
    assert pilot.upstream.dispatch_count == 1
