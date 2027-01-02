"""R06: qualify one typed refund action in an isolated staging fixture.

Acceptance coverage (issue #694):

1. Only the explicitly mounted fixture can issue the refund action. Fresh
   startup (proof surfaces / upstream on or off) exposes no issuance route.
2. One valid request plus an identical retry yields one recorded effect, one
   debit, and one receipt identity. A fresh key cannot spend the one-shot
   permit again.
3. Changed payment, amount, currency, subject, or registered destination
   cannot dispatch or debit. Self-issuance, unsupported constraints, and
   generic tool authority are refused. SDK and gateway check independently.
4. The original signed receipt remains verifiable after fixture teardown. No
   production credentials, real refund, generic issuance switch, or migration
   is introduced.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import func, select

from app.db.database import get_session_factory
from app.db.models import LedgerEntryModel, ReceiptModel
from app.main import app
from app.services.action_permits import action_payload_hash as gateway_payload_hash
from b2a_sdk.receipt_verifier import (
    VerificationStatus,
    key_set_from_document,
    verify_bundle,
)
from tests.support.refund_action_fixture import (
    APPROVED_ARGUMENTS,
    CREDITS_PER_CALL,
    DEPLOYMENT_AUTHORITY,
    PUBLIC_TOOL_ID,
    REFUND_INPUT_SCHEMA,
    UPSTREAM_ORIGIN,
    UPSTREAM_TOOL_NAME,
    mount_refund_action_fixture,
    refund_action_binding,
)
from tests.test_trust_helpers import (
    BOOTSTRAP_HEADERS,
    create_tool_permit,
    provision_agent_wallet,
)

pytestmark = pytest.mark.anyio


async def _ledger_debit_count(wallet_id: str) -> int:
    async with get_session_factory()() as session:
        result = await session.execute(
            select(func.count())
            .select_from(LedgerEntryModel)
            .where(
                LedgerEntryModel.wallet_id == wallet_id,
                LedgerEntryModel.amount < 0,
            )
        )
        return int(result.scalar_one())


async def _success_receipt_count(permit_id: str) -> int:
    """Count success receipts only; denial probes mint separate signed rows."""
    async with get_session_factory()() as session:
        result = await session.execute(
            select(func.count())
            .select_from(ReceiptModel)
            .where(
                ReceiptModel.permit_id == permit_id,
                ReceiptModel.outcome == "success",
            )
        )
        return int(result.scalar_one())


def test_reviewed_binding_digest_is_stable_and_rejects_drift():
    """Pin and drift checks happen before registration or issuance."""
    binding = refund_action_binding()
    assert binding.deployment_authority == DEPLOYMENT_AUTHORITY
    assert binding.public_tool_id == PUBLIC_TOOL_ID
    assert (
        binding.upstream_binding_hash == refund_action_binding().upstream_binding_hash
    )
    drifted_origin = refund_action_binding(upstream_origin="https://198.51.100.10")
    assert drifted_origin.upstream_binding_hash != binding.upstream_binding_hash
    drifted_tool = refund_action_binding(upstream_tool_name="other_refund")
    assert drifted_tool.upstream_binding_hash != binding.upstream_binding_hash
    schema = deepcopy(REFUND_INPUT_SCHEMA)
    schema["properties"]["note"] = {"type": "string"}
    drifted_schema = refund_action_binding(input_schema=schema)
    assert drifted_schema.upstream_binding_hash != binding.upstream_binding_hash


async def test_registration_rejects_destination_drift_before_issuance(clean_database):
    from app.schemas.billing import ServiceCategory
    from app.services.service_registry import get_service_registry

    binding = refund_action_binding()
    registry = get_service_registry()
    with pytest.raises(ValueError, match="action_binding_registry_mismatch"):
        registry.register_upstream(
            service_id=PUBLIC_TOOL_ID,
            name=PUBLIC_TOOL_ID,
            description="drifted destination",
            category=ServiceCategory.AGENT_COMMS,
            executor=object(),
            input_schema=binding.input_schema,
            output_schema=None,
            credits_per_unit=CREDITS_PER_CALL,
            upstream_tool_name=UPSTREAM_TOOL_NAME,
            upstream_origin="https://198.51.100.10",
            action_binding=binding,
        )


async def test_post_issuance_destination_drift_is_refused(clean_database):
    """A self-consistent re-registration at another origin cannot spend the permit."""
    from amw import (
        ActionPermitRequest,
        ActionToolBinding,
        APIError,
        AgentMiddlewareClient,
    )
    from app.schemas.billing import ServiceCategory
    from app.services.service_registry import get_service_registry

    drifted_origin = "https://198.51.100.10"
    async with mount_refund_action_fixture() as fixture:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            wallets = await provision_agent_wallet(client)
            subject_wallet = wallets["agent_wallet_id"]
            arguments = dict(APPROVED_ARGUMENTS)
            sdk_binding = ActionToolBinding(**asdict(fixture.binding))

            async with AgentMiddlewareClient(
                BOOTSTRAP_HEADERS["X-API-Key"],
                base_url="http://test",
                transport=httpx.ASGITransport(app=app),
            ) as issuer:
                permit = await issuer.create_action_permit(
                    ActionPermitRequest(
                        issuer_wallet_id=wallets["sponsor_wallet_id"],
                        subject_wallet_id=subject_wallet,
                        subject_key_id=wallets["key_id"],
                        tool_name=PUBLIC_TOOL_ID,
                        arguments=arguments,
                        max_credits=Decimal(str(CREDITS_PER_CALL)),
                        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
                    ),
                    idempotency_key="refund-dest-drift-issue",
                )

            # Self-consistent binding for a different origin is allowed to
            # register (fixture pins only the public tool ID). Admission against
            # the already-issued permit must still refuse it.
            drifted_binding = refund_action_binding(upstream_origin=drifted_origin)
            assert (
                drifted_binding.upstream_binding_hash
                != fixture.binding.upstream_binding_hash
            )
            get_service_registry().register_upstream(
                service_id=PUBLIC_TOOL_ID,
                name=PUBLIC_TOOL_ID,
                description="post-issuance destination drift probe",
                category=ServiceCategory.AGENT_COMMS,
                executor=fixture.executor,
                input_schema=drifted_binding.input_schema,
                output_schema=None,
                credits_per_unit=CREDITS_PER_CALL,
                upstream_tool_name=UPSTREAM_TOOL_NAME,
                upstream_origin=drifted_origin,
                action_binding=drifted_binding,
            )

            async with AgentMiddlewareClient(
                wallets["agent_headers"]["X-API-Key"],
                base_url="http://test",
                transport=httpx.ASGITransport(app=app),
            ) as agent:
                with pytest.raises(APIError, match="action_binding_mismatch"):
                    await agent.invoke_action(
                        sdk_binding,
                        arguments,
                        wallet_id=subject_wallet,
                        permit=permit,
                        idempotency_key="refund-dest-drift-call",
                    )
            assert fixture.executor.dispatch_count == 0
            assert await _ledger_debit_count(subject_wallet) == 0


async def test_fixture_issuance_admission_replay_and_offline_verification(
    clean_database,
):
    """Happy path, replay, new-key refusal, and post-teardown verification."""
    from amw import (
        ActionPermitRequest,
        ActionToolBinding,
        APIError,
        action_payload_hash,
    )

    async with mount_refund_action_fixture() as fixture:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            wallets = await provision_agent_wallet(client)
            subject_wallet = wallets["agent_wallet_id"]
            arguments = dict(APPROVED_ARGUMENTS)
            sdk_binding = ActionToolBinding(**asdict(fixture.binding))
            digest = action_payload_hash(sdk_binding, subject_wallet, arguments)
            assert digest == gateway_payload_hash(
                fixture.binding, subject_wallet, arguments
            )

            from amw import AgentMiddlewareClient

            # Independent sponsor (bootstrap) issues for the wallet-bound key.
            async with AgentMiddlewareClient(
                BOOTSTRAP_HEADERS["X-API-Key"],
                base_url="http://test",
                transport=httpx.ASGITransport(app=app),
            ) as issuer:
                permit = await issuer.create_action_permit(
                    ActionPermitRequest(
                        issuer_wallet_id=wallets["sponsor_wallet_id"],
                        subject_wallet_id=subject_wallet,
                        subject_key_id=wallets["key_id"],
                        tool_name=PUBLIC_TOOL_ID,
                        arguments=arguments,
                        max_credits=Decimal(str(CREDITS_PER_CALL)),
                        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
                    ),
                    idempotency_key="refund-qualify-issue",
                )
            assert permit.action_payload_hash == digest
            for field in (
                "action_contract_version",
                "action_payload_hash",
                "action_schema_id",
                "action_schema_version",
                "action_public_tool_id",
                "action_upstream_binding_hash",
            ):
                assert getattr(permit, field) is not None
            assert permit.action_public_tool_id == PUBLIC_TOOL_ID
            assert (
                permit.action_upstream_binding_hash
                == fixture.binding.upstream_binding_hash
            )
            assert permit.raw["action_payload_hash"] == digest

            # Self-issuance by the subject key is refused.
            denied = await client.post(
                "/v1/action-permits",
                json={
                    "issuer_wallet_id": subject_wallet,
                    "subject_wallet_id": subject_wallet,
                    "subject_key_id": wallets["key_id"],
                    "tool_name": PUBLIC_TOOL_ID,
                    "arguments": arguments,
                    "max_credits": CREDITS_PER_CALL,
                    "expires_at": (
                        datetime.now(timezone.utc) + timedelta(minutes=5)
                    ).isoformat(),
                },
                headers={
                    **wallets["agent_headers"],
                    "Idempotency-Key": "refund-self-issue",
                },
            )
            assert denied.status_code == 403

            async with AgentMiddlewareClient(
                wallets["agent_headers"]["X-API-Key"],
                base_url="http://test",
                transport=httpx.ASGITransport(app=app),
            ) as agent:
                # SDK preflight refuses a changed valid payload with no transport.
                for changed in (
                    {**arguments, "payment_reference": "pay_other"},
                    {**arguments, "amount_minor": 2},
                    {**arguments, "currency": "EUR"},
                ):
                    with pytest.raises(ValueError, match="^action_payload_mismatch$"):
                        await agent.invoke_action(
                            sdk_binding,
                            changed,
                            wallet_id=subject_wallet,
                            permit=permit,
                            idempotency_key="refund-qualify-call",
                        )
                assert fixture.executor.dispatch_count == 0
                assert await _ledger_debit_count(subject_wallet) == 0

                # Gateway independently refuses when preflight is bypassed.
                for changed, key in (
                    ({**arguments, "payment_reference": "pay_other"}, "gw-pay"),
                    ({**arguments, "amount_minor": 2}, "gw-amt"),
                    ({**arguments, "currency": "EUR"}, "gw-ccy"),
                ):
                    with pytest.raises(APIError, match="action_payload_mismatch"):
                        await agent.invoke_tool(
                            PUBLIC_TOOL_ID,
                            changed,
                            wallet_id=subject_wallet,
                            permit_id=permit.permit_id,
                            idempotency_key=key,
                        )
                assert fixture.executor.dispatch_count == 0
                assert await _ledger_debit_count(subject_wallet) == 0

                first = await agent.invoke_action(
                    sdk_binding,
                    arguments,
                    wallet_id=subject_wallet,
                    permit=permit,
                    idempotency_key="refund-qualify-call",
                )
                assert first.receipt.outcome == "success"
                assert first.receipt.raw["action_payload_hash"] == digest
                assert first.receipt.credits_charged == Decimal(str(CREDITS_PER_CALL))
                assert fixture.executor.dispatch_count == 1
                assert fixture.executor.calls[0]["arguments"] == arguments
                assert await _ledger_debit_count(subject_wallet) == 1
                assert await _success_receipt_count(permit.permit_id) == 1

                replay = await agent.invoke_action(
                    sdk_binding,
                    arguments,
                    wallet_id=subject_wallet,
                    permit=permit,
                    idempotency_key="refund-qualify-call",
                )
                assert replay.receipt.receipt_id == first.receipt.receipt_id
                assert replay.receipt.raw == first.receipt.raw
                assert fixture.executor.dispatch_count == 1
                assert await _ledger_debit_count(subject_wallet) == 1
                assert await _success_receipt_count(permit.permit_id) == 1

                # A new caller key still maps to the action identity: one
                # receipt, one debit, one recorded effect. It cannot spend the
                # one-shot permit for a second execution.
                second_key = await agent.invoke_action(
                    sdk_binding,
                    arguments,
                    wallet_id=subject_wallet,
                    permit=permit,
                    idempotency_key="refund-qualify-second-key",
                )
                assert second_key.receipt.receipt_id == first.receipt.receipt_id
                assert second_key.receipt.raw == first.receipt.raw
                assert fixture.executor.dispatch_count == 1
                assert await _ledger_debit_count(subject_wallet) == 1
                assert await _success_receipt_count(permit.permit_id) == 1

                # Generic tool authority cannot authorize the protected binding.
                envelope = await create_tool_permit(
                    client,
                    wallet_id=subject_wallet,
                    key_id=wallets["key_id"],
                    tool_name=PUBLIC_TOOL_ID,
                    max_credits=float(CREDITS_PER_CALL),
                    idem_key="refund-generic-envelope",
                )
                with pytest.raises(APIError, match="action_permit_required"):
                    await agent.invoke_tool(
                        PUBLIC_TOOL_ID,
                        arguments,
                        wallet_id=subject_wallet,
                        permit_id=envelope["permit_id"],
                        idempotency_key="refund-generic-call",
                    )
                assert fixture.executor.dispatch_count == 1

                # Capture portable evidence before teardown.
                bundle_resp = await client.get(
                    f"/v1/receipts/{first.receipt.receipt_id}/portable",
                    headers=wallets["agent_headers"],
                )
                assert bundle_resp.status_code == 200, bundle_resp.text
                keys_resp = await client.get("/.well-known/trust-keys.json")
                assert keys_resp.status_code == 200, keys_resp.text
                portable_bundle = bundle_resp.json()
                trust_keys = keys_resp.json()
                receipt_id = first.receipt.receipt_id
                six_fields = {
                    field: first.receipt.raw[field]
                    for field in (
                        "action_contract_version",
                        "action_payload_hash",
                        "action_schema_id",
                        "action_schema_version",
                        "action_public_tool_id",
                        "action_upstream_binding_hash",
                    )
                }
                assert six_fields["action_payload_hash"] == digest
                assert six_fields["action_public_tool_id"] == PUBLIC_TOOL_ID
                assert (
                    six_fields["action_upstream_binding_hash"]
                    == fixture.binding.upstream_binding_hash
                )

    # After fixture teardown: issuance unmounted, tool unregistered, binding
    # dropped. The original signed receipt still verifies offline.
    assert "/v1/action-permits" not in app.openapi().get("paths", {})
    offline = verify_bundle(portable_bundle, key_set_from_document(trust_keys))
    assert offline.ok, offline.reason
    assert offline.status is VerificationStatus.VERIFIED
    assert offline.receipt_id == receipt_id
    for field, value in six_fields.items():
        assert offline.claims[field] == value


async def test_unsupported_constraints_and_subject_mismatch_are_refused(
    clean_database,
):
    """Unsupported options and a foreign subject key cannot admit the refund."""
    from amw import (
        ActionPermitRequest,
        ActionToolBinding,
        APIError,
        AgentMiddlewareClient,
    )

    async with mount_refund_action_fixture() as fixture:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            wallets = await provision_agent_wallet(client)
            foreign = await provision_agent_wallet(client)
            arguments = dict(APPROVED_ARGUMENTS)
            sdk_binding = ActionToolBinding(**asdict(fixture.binding))

            # Unsupported constraints on the action issuance request.
            unsupported = await client.post(
                "/v1/action-permits",
                json={
                    "issuer_wallet_id": wallets["sponsor_wallet_id"],
                    "subject_wallet_id": wallets["agent_wallet_id"],
                    "subject_key_id": wallets["key_id"],
                    "tool_name": PUBLIC_TOOL_ID,
                    "arguments": arguments,
                    "max_credits": CREDITS_PER_CALL,
                    "expires_at": (
                        datetime.now(timezone.utc) + timedelta(minutes=5)
                    ).isoformat(),
                    "requires_human_approval": True,
                },
                headers={**BOOTSTRAP_HEADERS, "Idempotency-Key": "refund-unsupported"},
            )
            assert unsupported.status_code == 422

            async with AgentMiddlewareClient(
                BOOTSTRAP_HEADERS["X-API-Key"],
                base_url="http://test",
                transport=httpx.ASGITransport(app=app),
            ) as issuer:
                permit = await issuer.create_action_permit(
                    ActionPermitRequest(
                        issuer_wallet_id=wallets["sponsor_wallet_id"],
                        subject_wallet_id=wallets["agent_wallet_id"],
                        subject_key_id=wallets["key_id"],
                        tool_name=PUBLIC_TOOL_ID,
                        arguments=arguments,
                        max_credits=Decimal(str(CREDITS_PER_CALL)),
                        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
                    ),
                    idempotency_key="refund-subject-issue",
                )

            # Foreign subject key cannot spend the wallet-bound permit.
            async with AgentMiddlewareClient(
                foreign["agent_headers"]["X-API-Key"],
                base_url="http://test",
                transport=httpx.ASGITransport(app=app),
            ) as stranger:
                with pytest.raises(APIError) as denied:
                    await stranger.invoke_action(
                        sdk_binding,
                        arguments,
                        wallet_id=wallets["agent_wallet_id"],
                        permit=permit,
                        idempotency_key="refund-foreign-key",
                    )
                assert denied.value.status_code in {401, 403}
            assert fixture.executor.dispatch_count == 0
            assert await _ledger_debit_count(wallets["agent_wallet_id"]) == 0


async def test_stopping_issuance_blocks_new_permits_while_receipt_verifies(
    clean_database,
):
    """Rehearse stop: unmount issuance, keep verification material."""
    from amw import (
        ActionPermitRequest,
        ActionToolBinding,
        AgentMiddlewareClient,
        action_payload_hash,
    )

    async with mount_refund_action_fixture() as fixture:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            wallets = await provision_agent_wallet(client)
            arguments = dict(APPROVED_ARGUMENTS)
            sdk_binding = ActionToolBinding(**asdict(fixture.binding))
            async with AgentMiddlewareClient(
                BOOTSTRAP_HEADERS["X-API-Key"],
                base_url="http://test",
                transport=httpx.ASGITransport(app=app),
            ) as issuer:
                permit = await issuer.create_action_permit(
                    ActionPermitRequest(
                        issuer_wallet_id=wallets["sponsor_wallet_id"],
                        subject_wallet_id=wallets["agent_wallet_id"],
                        subject_key_id=wallets["key_id"],
                        tool_name=PUBLIC_TOOL_ID,
                        arguments=arguments,
                        max_credits=Decimal(str(CREDITS_PER_CALL)),
                        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
                    ),
                    idempotency_key="refund-stop-issue",
                )
            async with AgentMiddlewareClient(
                wallets["agent_headers"]["X-API-Key"],
                base_url="http://test",
                transport=httpx.ASGITransport(app=app),
            ) as agent:
                result = await agent.invoke_action(
                    sdk_binding,
                    arguments,
                    wallet_id=wallets["agent_wallet_id"],
                    permit=permit,
                    idempotency_key="refund-stop-call",
                )
            bundle_resp = await client.get(
                f"/v1/receipts/{result.receipt.receipt_id}/portable",
                headers=wallets["agent_headers"],
            )
            keys_resp = await client.get("/.well-known/trust-keys.json")
            portable = bundle_resp.json()
            keys = keys_resp.json()
            digest = action_payload_hash(
                sdk_binding, wallets["agent_wallet_id"], arguments
            )
            assert result.receipt.raw["action_payload_hash"] == digest

    # Issuance is stopped after teardown; a fresh process would also stay frozen.
    assert "/v1/action-permits" not in app.openapi().get("paths", {})
    offline = verify_bundle(portable, key_set_from_document(keys))
    assert offline.ok
    assert offline.claims["action_payload_hash"] == digest
    assert offline.claims["action_public_tool_id"] == PUBLIC_TOOL_ID
    assert UPSTREAM_ORIGIN.startswith("https://192.0.2.")
