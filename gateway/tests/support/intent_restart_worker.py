"""Only run via test_intent_restart.py, once per interpreter."""

import base64
import os
import secrets
from uuid import UUID, uuid4, uuid5

from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.db.database import get_session_factory
from app.db.intent_models import IntentBindingModel
from app.db.models import LedgerEntryModel, McpDispatchAttemptModel, PermitModel
from app.main import app
from tests import test_intent_binding as intents
from tests.support.db_gate import require_live_postgres

pilot = intents.pilot


@pytest.fixture(scope="session", autouse=True)
def gateway_signer():
    # Strict trust mode needs a signing key. Create one inside this worker
    # and rotate the key ID too, so earlier public keys stay verifiable.
    settings = get_settings()
    assert settings.TRUST_MODE_ENABLED and not settings.ALLOW_LEGACY_UNPERMITTED_MCP
    settings.TRUST_SIGNING_KEY_ID = uuid4().hex
    settings.TRUST_SIGNING_PRIVATE_KEY_B64 = base64.b64encode(
        secrets.token_bytes(32)
    ).decode()


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.usefixtures("action_permit_route")
@pytest.mark.parametrize("kind", ["tool", "action"])
async def test_operation_after_lost_response(pilot, kind):
    require_live_postgres(
        flag="RUN_POSTGRES_CONCURRENCY_TESTS", reason="requires disposable PostgreSQL"
    )
    phase = os.environ["AMW_RESTART_PHASE"]
    assert phase in {"initial", "restarted"}
    # Only these three identifiers survive. The pilot fixture generates a
    # different key pair for each signer on each run.
    namespace = uuid5(UUID(os.environ["AMW_RESTART_NAMESPACE"]), kind)
    pilot.policy["principal"] = uuid5(namespace, "principal").hex
    pilot.policy["provider_target"] = uuid5(namespace, "provider_target").hex
    pilot.operation = uuid5(namespace, "operation").hex
    issue = pilot.issue_action if kind == "action" else pilot.issue

    # The ordinary client fixture clears tables. Both workers need the first
    # worker's rows, with the session-scoped engine on its original loop.
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        agent = await issue(client)
        intent = intents._verify(agent)
        if phase == "initial":
            pilot.upstream.mode = "delivery_uncertain"
            receipt = (await intents._invoke(client, agent))["error"]["data"]["receipt"]
            assert receipt["outcome"] == "delivery_uncertain"
            assert pilot.upstream.dispatch_count == 1
        else:
            preflight = await intents._preflight(client, agent)
            assert preflight["reason_code"] == "intent_already_used"
            denial = (await intents._invoke(client, agent))["error"]
            assert denial["message"] == "intent_already_used"
            assert pilot.upstream.dispatch_count == 0

        async with get_session_factory()() as session:
            binding = await session.get(IntentBindingModel, intent.intent_hash)
            assert binding is not None and binding.consumed_at is not None
            first = (
                await session.scalars(
                    select(McpDispatchAttemptModel).where(
                        McpDispatchAttemptModel.intent_ref == intent.intent_hash
                    )
                )
            ).one()
            assert first.attempt_id == binding.attempt_id
            assert first.state == "delivery_uncertain"
            debit = (
                await session.scalars(
                    select(LedgerEntryModel).where(
                        LedgerEntryModel.wallet_id.in_(
                            [first.wallet_id, agent["agent_wallet_id"]]
                        ),
                        LedgerEntryModel.action == "debit",
                    )
                )
            ).one()
            assert debit.entry_id == first.ledger_entry_id
            if phase == "restarted":
                assert binding.authorization_hash != intent.authorization_hash
                assert binding.policy_fingerprint != intent.policy_fingerprint
                assert first.wallet_id != agent["agent_wallet_id"]
                assert first.permit_id != agent["permit_id"]
                assert first.key_id != agent["key_id"]
                second = await session.get(PermitModel, agent["permit_id"])
                assert second.spent_credits == 0 and not second.tool_call_counts_json

        if phase == "restarted":
            # The replacement signers can authorize a deliberate repeat.
            pilot.operation = uuid4().hex
            different = await issue(client)
            result = (await intents._invoke(client, different))["result"]
            assert result["receipt"]["outcome"] == "success"
            assert pilot.upstream.dispatch_count == 1
