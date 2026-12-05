"""Properties of the signed forwarded-key hash, using product-created receipts."""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from httpx import ASGITransport, AsyncClient
from hypothesis import HealthCheck, given, settings

from app.db.database import get_session_factory
from app.db.models import ReceiptModel, SigningKeyModel
from app.main import app
from app.services.forwarded_idempotency_key import FORWARDED_KEY_PREFIX
from app.services.idempotency import MAX_CLIENT_IDEMPOTENCY_KEY_LENGTH
from app.services.receipts import ReceiptService, get_receipt_service
from app.services.service_registry import get_service_registry
from app.services.signing_keys import canonical_json
from b2a_sdk.receipt_verifier import (
    VerificationStatus,
    key_set_from_document,
    verify_bundle,
)
from tests.idempotency_key_adapter import (
    derive_forwarded_key,
    hash_forwarded_key,
    receipt_key_hash,
)
from tests.idempotency_key_strategies import CALLER_RAW_KEYS, JSON_PAYLOADS, JSON_TEXT
from tests.test_mcp_upstream_governed import (
    FakeUpstreamExecutor,
    _call_body,
    _register_upstream,
)
from tests.test_receipt_signing_input_snapshot import _TEST_SEED
from tests.test_trust_helpers import create_tool_permit, provision_agent_wallet

BACKCOMPAT = (
    Path(__file__).resolve().parents[2]
    / "spec"
    / "forwarded-key-v1"
    / "backcompat-37618e04.json"
)
_TOOL = "forwarded-receipt-property"


@pytest.fixture
async def receipt_context(clean_database):
    """Share authority only; each generated example creates its own receipt."""
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        provisioned = await provision_agent_wallet(client)
        permit = await create_tool_permit(
            client,
            wallet_id=provisioned["agent_wallet_id"],
            key_id=provisioned["key_id"],
            tool_name=_TOOL,
            idem_key="forwarded-receipt-property-permit",
        )
        yield client, provisioned, permit


@pytest.fixture
async def dispatch_context(receipt_context):
    """Register the permitted tool so generated keys take the dispatch path."""
    client, provisioned, permit = receipt_context
    executor = FakeUpstreamExecutor("success")
    # One credit per example stays inside the live wallet at the default
    # profile of 200. A larger AMW_HYPOTHESIS_MAX_EXAMPLES can exhaust it.
    _register_upstream(_TOOL, executor, credits_per_call=1.0)
    issued = {"n": 0}
    try:
        yield client, provisioned, permit, executor, issued
    finally:
        get_service_registry().unregister_local(_TOOL)


async def _create_receipt(context, payload, forwarded_hash):
    _, provisioned, permit = context
    return await get_receipt_service().create_receipt(
        permit_id=permit["permit_id"],
        wallet_id=provisioned["agent_wallet_id"],
        key_id=provisioned["key_id"],
        tool=_TOOL,
        request_payload=payload,
        response_payload=None,
        ledger_entry_id=None,
        credits_authorized=Decimal(str(permit["max_credits"])),
        credits_charged=Decimal("0"),
        outcome="denied",
        reason_code="permit_denied",
        audit_event_id=None,
        forwarded_idempotency_key_hash=forwarded_hash,
    )


@pytest.mark.asyncio
# The fixture is immutable authority. Each example writes a fresh receipt,
# without sequence or idempotency linkage, and never mutates that authority.
@settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(payload=JSON_PAYLOADS, caller_raw_key=CALLER_RAW_KEYS)
async def test_receipt_signs_exact_forwarded_key_hash(
    receipt_context, payload: dict[str, Any], caller_raw_key: str
) -> None:
    client, provisioned, _ = receipt_context
    forwarded = derive_forwarded_key(
        provisioned["agent_wallet_id"], _TOOL, payload, caller_raw_key
    )
    expected_hash = hashlib.sha256(forwarded.encode("utf-8")).hexdigest()
    assert hash_forwarded_key(forwarded) == expected_hash
    receipt = await _create_receipt(receipt_context, payload, expected_hash)
    assert receipt_key_hash(receipt.model_dump(mode="json")) == expected_hash

    service = get_receipt_service()
    valid, reason, _ = await service.verify_receipt(receipt.receipt_id)
    assert (valid, reason) == (True, None)
    signing_input = await service.signing_input(receipt.receipt_id)
    assert signing_input is not None
    assert receipt_key_hash(json.loads(signing_input)) == expected_hash

    bundle_response = await client.get(
        f"/v1/receipts/{receipt.receipt_id}/portable",
        headers=provisioned["agent_headers"],
    )
    assert bundle_response.status_code == 200, bundle_response.text
    bundle = bundle_response.json()
    assert bundle["signing_input"] == signing_input
    public_keys = await client.get("/.well-known/trust-keys.json")
    assert public_keys.status_code == 200, public_keys.text
    key_set = key_set_from_document(public_keys.json())
    assert verify_bundle(bundle, key_set).status is VerificationStatus.VERIFIED

    # Change only the hash to that of another real derived key, leaving the
    # original signature intact. Re-hash the signing payload as a forger could.
    other_key = derive_forwarded_key(
        provisioned["agent_wallet_id"], _TOOL, payload, caller_raw_key + "-changed"
    )
    other_hash = hash_forwarded_key(other_key)
    assert other_hash != expected_hash
    factory = get_session_factory()
    async with factory() as session:
        model = await session.get(ReceiptModel, receipt.receipt_id)
        assert model is not None
        for include_linkage in (False, True):
            signed_payload = ReceiptService._verification_payload(
                model, include_linkage=include_linkage
            )
            assert receipt_key_hash(signed_payload) == expected_hash
        model.forwarded_idempotency_key_hash = other_hash
        assert not await service.verify_model(model, session=session)
        assert await service.signing_input_for_model(model, session=session) is None
        forged = {
            **bundle,
            "signing_input": canonical_json(
                ReceiptService._verification_payload(model, include_linkage=True)
            ),
        }
        assert verify_bundle(forged, key_set).status is VerificationStatus.INVALID
        # The corruption is test-local; do not persist it into later examples.
        await session.rollback()


@pytest.mark.asyncio
@settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(caller_raw_key=CALLER_RAW_KEYS, message=JSON_TEXT)
async def test_dispatched_receipt_omits_raw_and_forwarded_keys(
    dispatch_context, caller_raw_key: str, message: str
) -> None:
    """The receipt from a real call binds the sent key and keeps both secrets out."""
    client, provisioned, permit, executor, issued = dispatch_context
    issued["n"] += 1
    raw_key = f"{caller_raw_key}-{issued['n']}"
    assert len(raw_key) <= MAX_CLIENT_IDEMPOTENCY_KEY_LENGTH
    before = len(executor.calls)
    response = await client.post(
        "/mcp/messages",
        json=_call_body(
            tool_name=_TOOL,
            wallet_id=provisioned["agent_wallet_id"],
            permit_id=permit["permit_id"],
            idempotency_key=raw_key,
            message=message,
        ),
        headers=provisioned["agent_headers"],
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert "error" not in payload, payload
    assert len(executor.calls) == before + 1
    forwarded = executor.calls[-1]["idempotency_key"]
    assert forwarded.startswith(FORWARDED_KEY_PREFIX)
    assert forwarded != raw_key
    expected_hash = hash_forwarded_key(forwarded)
    receipt = payload["result"]["receipt"]
    assert receipt["forwarded_idempotency_key_hash"] == expected_hash

    signing_input = await get_receipt_service().signing_input(receipt["receipt_id"])
    assert signing_input is not None
    bundle_response = await client.get(
        f"/v1/receipts/{receipt['receipt_id']}/portable",
        headers=provisioned["agent_headers"],
    )
    assert bundle_response.status_code == 200, bundle_response.text
    for serialized in (
        json.dumps(receipt),
        signing_input,
        json.dumps(bundle_response.json()),
    ):
        assert raw_key not in serialized
        assert json.dumps(raw_key)[1:-1] not in serialized
        assert forwarded not in serialized
    assert expected_hash in signing_input


@pytest.mark.asyncio
async def test_none_forwarded_hash_is_omitted_from_both_signed_payloads(
    receipt_context,
) -> None:
    receipt = await _create_receipt(receipt_context, {}, None)
    # Public ReceiptResponse always carries the field. Unset is JSON null.
    # The signed payloads below omit the member.
    public = receipt.model_dump(mode="json")
    assert "forwarded_idempotency_key_hash" in public
    assert public["forwarded_idempotency_key_hash"] is None
    service = get_receipt_service()
    valid, reason, _ = await service.verify_receipt(receipt.receipt_id)
    assert (valid, reason) == (True, None)
    signing_input = await service.signing_input(receipt.receipt_id)
    assert signing_input is not None
    assert "forwarded_idempotency_key_hash" not in json.loads(signing_input)
    factory = get_session_factory()
    async with factory() as session:
        model = await session.get(ReceiptModel, receipt.receipt_id)
        assert model is not None
        for include_linkage in (False, True):
            payload = ReceiptService._verification_payload(
                model, include_linkage=include_linkage
            )
            assert "forwarded_idempotency_key_hash" not in payload


@pytest.mark.asyncio
async def test_original_37618e0_receipt_signature_still_verifies(
    clean_database,
) -> None:
    """Verify the old bytes and signature, without issuing or re-signing them."""
    document = json.loads(BACKCOMPAT.read_text())
    bundle = document["bundle"]
    assert document["base_sha"].startswith("37618e0")
    assert bundle["signing_input"] == document["golden"]["signing_input"]
    assert bundle["signature"] == document["golden"]["signature_b64_over_test_seed"]
    assert (
        hashlib.sha256(bundle["signing_input"].encode()).hexdigest()
        == document["golden"]["signing_input_sha256"]
    )
    payload = json.loads(bundle["signing_input"])
    assert "forwarded_idempotency_key_hash" not in payload

    # Reuse the existing golden's public test key; no private key is written.
    public_key = (
        Ed25519PrivateKey.from_private_bytes(_TEST_SEED)
        .public_key()
        .public_bytes(Encoding.Raw, PublicFormat.Raw)
    )
    key_set = {bundle["kid"]: public_key}
    assert verify_bundle(bundle, key_set).status is VerificationStatus.VERIFIED

    # Rehydrate only values from the historical fixture. The receipt need not
    # be inserted (its old wallet/permit are not live in this isolated DB).
    fields = {
        k: v for k, v in payload.items() if k not in {"alg", "kid", "payload_hash"}
    }
    fields["created_at"] = datetime.fromisoformat(fields["created_at"])
    for name in ("credits_authorized", "credits_charged"):
        fields[name] = Decimal(fields[name])
    model = ReceiptModel(
        **fields,
        signature=bundle["signature"],
        signature_key_id=bundle["kid"],
    )
    factory = get_session_factory()
    async with factory() as session:
        session.add(
            SigningKeyModel(
                key_id=bundle["kid"],
                public_key_b64=base64.b64encode(public_key).decode("ascii"),
            )
        )
        await session.commit()
        service = get_receipt_service()
        assert await service.verify_model(model, session=session)
        assert (
            await service.signing_input_for_model(model, session=session)
            == bundle["signing_input"]
        )
