"""Golden snapshot of the exact bytes a receipt signature covers.

Refactor gate. The receipt signing input is the product's audit contract:
any change to the field set, key ordering, Decimal/datetime normalization,
or the payload_hash derivation changes what an offline verifier must
reconstruct, and silently invalidates every receipt already issued.

This test freezes representative receipts to byte-exact canonical
JSON, and freezes the Ed25519 signature over those bytes under a fixed
test seed (Ed25519 is deterministic, so the signature is a second pin on
the same bytes).

If this test fails, the change is either a bug or an intentional receipt
format change. An intentional change requires: (1) a receipt schema version
bump, (2) an entry in CHANGELOG.md, (3) regenerating the golden files with
``GOLDEN_REGEN_ACK=1 UPDATE_RECEIPT_GOLDEN=1 pytest
tests/test_receipt_signing_input_snapshot.py``. The ack flag is the review
gate: setting UPDATE_RECEIPT_GOLDEN=1 without it fails instead of writing.
Never regenerate to make a refactor PR green.
"""

from __future__ import annotations

import base64
import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from httpx import ASGITransport, AsyncClient

from app.db.database import get_session_factory
from app.db.models import IdempotencyRecordModel, ReceiptModel
from app.main import app
from app.services.receipts import ReceiptService, get_receipt_service
from app.services.signing_keys import (
    canonical_json,
    get_signing_key_service,
    sha256_hex,
)
from tests.support.golden_regen import require_golden_regen_ack
from tests.test_trust_helpers import create_tool_permit, provision_agent_wallet

GOLDEN_DIR = Path(__file__).parent / "fixtures" / "receipt_signing_golden"
CAPTURED_FORWARDED_KEY_RECEIPT = (
    Path(__file__).parent / "fixtures" / "captured_forwarded_key_receipt.json"
)
# Fixed 32-byte seed; NOT a production key. Exists only to make the
# signature pin deterministic.
_TEST_SEED = bytes(range(32))
_FIXED_CREATED_AT = datetime(2026, 9, 16, 12, 30, 0, tzinfo=timezone.utc)


def _base_model(**overrides) -> ReceiptModel:
    fields = dict(
        receipt_id="rcpt_golden_0001",
        idempotency_record_id="idem_golden_0001",
        dispatch_attempt_id="disp_golden_0001",
        permit_id="pmt_golden_0001",
        # Subject wallet of pmt_golden_0001 (was agt-golden-0001; that wallet
        # is not on the permit, so the sample could not check against it).
        wallet_id="agt-golden-subject",
        key_id="key_golden_0001",
        tool="golden-path-echo",
        request_hash="a" * 64,
        response_hash="b" * 64,
        ledger_entry_id="led_golden_0001",
        credits_authorized=Decimal("2.50000000"),
        credits_charged=Decimal("2.5"),
        outcome="success",
        reason_code=None,
        audit_event_id="aud_golden_0001",
        approval_id=None,
        # SHA-256 of pmt_golden_0001's golden signing_input (active_minimal).
        permit_digest="d9b3c6d71c4ad21500425f018e7393200cd53bcfb1e9e9b520d549839181d62e",
        # No signed-approval golden exists yet; omit approval_digest even when
        # approval_id is set (see success_approval cases).
        approval_digest=None,
        counterparty="partner.example",
        sequence=0,
        # sequence 0: prev_receipt_digest omitted (None).
        prev_receipt_digest=None,
        constraints_evaluated_json=None,
        created_at=_FIXED_CREATED_AT,
        signature="",
        signature_key_id="sk_golden_0001",
    )
    fields.update(overrides)
    return ReceiptModel(**fields)


def _captured_forwarded_key_model() -> ReceiptModel:
    """Signing snapshot of a receipt issued by a real gateway dispatch.

    Identifiers, hashes, credits, and timestamps come from that product
    receipt. The snapshot re-signs those bytes with the public test seed
    and ``sk_golden_0001``, the same key the published vector suite uses.
    The gateway runtime kid on the captured receipt is environment-local
    and is not a published verifier key.
    """
    captured = json.loads(CAPTURED_FORWARDED_KEY_RECEIPT.read_text())
    return ReceiptModel(
        receipt_id=captured["receipt_id"],
        idempotency_record_id=captured["idempotency_record_id"],
        dispatch_attempt_id=captured["dispatch_attempt_id"],
        permit_id=captured["permit_id"],
        wallet_id=captured["wallet_id"],
        key_id=captured["key_id"],
        tool=captured["tool"],
        request_hash=captured["request_hash"],
        response_hash=captured["response_hash"],
        ledger_entry_id=captured["ledger_entry_id"],
        credits_authorized=Decimal(captured["credits_authorized"]),
        credits_charged=Decimal(captured["credits_charged"]),
        outcome=captured["outcome"],
        reason_code=captured["reason_code"],
        enforcement_mode=captured["enforcement_mode"],
        gateway_build=captured["gateway_build"],
        audit_event_id=captured["audit_event_id"],
        approval_id=captured["approval_id"],
        permit_digest=captured["permit_digest"],
        approval_digest=captured["approval_digest"],
        counterparty=captured["counterparty"],
        sequence=captured["sequence"],
        prev_receipt_digest=captured["prev_receipt_digest"],
        forwarded_idempotency_key_hash=captured["forwarded_idempotency_key_hash"],
        constraints_evaluated_json=captured["constraints_evaluated_json"],
        upstream_honors_idempotency_key=captured["upstream_honors_idempotency_key"],
        upstream_status_check_supported=captured["upstream_status_check_supported"],
        created_at=datetime.fromisoformat(captured["created_at"]),
        signature="",
        signature_key_id="sk_golden_0001",
    )


CASES = {
    # Additive action v1 fields pin new receipt bytes without regenerating any
    # historical fixture. The existing idempotency link signs the owner.
    "success_action_v1": (
        _base_model(
            action_contract_version=1,
            action_payload_hash="c" * 64,
            action_schema_id="fixture-payment",
            action_schema_version="1",
            action_public_tool_id="golden-path-echo",
            action_upstream_binding_hash="d" * 64,
        ),
        True,
    ),
    # Migration 052 signs enforcement_mode and gateway_build only when set.
    # Pin both populated, and enforcement_mode alone, so a refactor cannot
    # drop or reorder either field while the omitted-field goldens stay green.
    "success_enforcement_build": (
        _base_model(
            receipt_id="rcpt_golden_0005",
            enforcement_mode="enforce",
            gateway_build="0123456789abcdef0123456789abcdef01234567",
        ),
        True,
    ),
    "success_permissive": (
        _base_model(
            receipt_id="rcpt_golden_0006",
            enforcement_mode="permissive",
        ),
        True,
    ),
    # Current-format success receipt with full governed-dispatch linkage.
    "success_linked": (_base_model(), True),
    # Legacy-format signature: linkage fields excluded from signing input.
    "success_legacy": (_base_model(), False),
    # Current-format success with a human-approval id. approval_id is signed
    # whenever set, on both current and legacy paths; omitting it from the
    # goldens would let a refactor drop the field while this suite stayed green.
    "success_approval": (
        _base_model(
            receipt_id="rcpt_golden_0003",
            approval_id="apr_golden_0001",
        ),
        True,
    ),
    # Same approval field on a linkage-stripped (legacy) signature. approval_id
    # is not gated on include_linkage; a backfilled 023 receipt that later
    # gained an idempotency row must still export the approval id.
    "success_legacy_approval": (
        _base_model(
            receipt_id="rcpt_golden_0004",
            approval_id="apr_golden_0001",
        ),
        False,
    ),
    # Signed denial with reason_code and permit-v2 constraints_evaluated.
    "denial_constraints": (
        _base_model(
            receipt_id="rcpt_golden_0002",
            response_hash=None,
            ledger_entry_id=None,
            credits_charged=Decimal("0"),
            outcome="denied",
            reason_code="permit_budget_exceeded",
            constraints_evaluated_json=json.dumps(
                {"max_credits": "2.5", "allowed_tools": ["golden-path-echo"]}
            ),
        ),
        True,
    ),
    # Migration 065: forwarded upstream key hash signed only when set.
    # Fields are the receipt issued by the captured product dispatch.
    "success_forwarded_key": (_captured_forwarded_key_model(), True),
}


def _signing_input(name: str) -> str:
    model, include_linkage = CASES[name]
    payload = ReceiptService._verification_payload(
        model, include_linkage=include_linkage
    )
    return canonical_json(payload)


def _signature_b64(signing_input: str) -> str:
    key = Ed25519PrivateKey.from_private_bytes(_TEST_SEED)
    return base64.b64encode(key.sign(signing_input.encode())).decode()


@pytest.mark.parametrize("name", sorted(CASES))
def test_receipt_signing_input_is_byte_stable(name: str) -> None:
    signing_input = _signing_input(name)
    signature = _signature_b64(signing_input)
    golden_path = GOLDEN_DIR / f"{name}.json"
    actual = {
        "signing_input": signing_input,
        "signing_input_sha256": sha256_hex(signing_input),
        "signature_b64_over_test_seed": signature,
    }

    if require_golden_regen_ack("UPDATE_RECEIPT_GOLDEN"):
        GOLDEN_DIR.mkdir(parents=True, exist_ok=True)
        golden_path.write_text(json.dumps(actual, indent=2, sort_keys=True) + "\n")
        pytest.skip(f"golden regenerated: {golden_path}")

    assert golden_path.exists(), (
        f"missing golden {golden_path}; run with UPDATE_RECEIPT_GOLDEN=1 once"
    )
    expected = json.loads(golden_path.read_text())
    assert actual["signing_input"] == expected["signing_input"], (
        "receipt signing input changed — this invalidates offline verification "
        "of every issued receipt. See module docstring before regenerating."
    )
    assert actual == expected


def test_golden_fixtures_match_cases() -> None:
    """Every golden file must have a CASES entry, and every case a file.

    The #443 squash onto main kept the approval JSON files and dropped the
    test cases that read them. This assertion fails that class of merge.
    """
    fixture_names = {path.stem for path in GOLDEN_DIR.glob("*.json")}
    assert fixture_names == set(CASES)


def test_payload_hash_is_over_payload_without_itself() -> None:
    """payload_hash must be the hash of the payload *before* it was added."""
    model, _ = CASES["success_linked"]
    payload = ReceiptService._verification_payload(model, include_linkage=True)
    stripped = {k: v for k, v in payload.items() if k != "payload_hash"}
    assert payload["payload_hash"] == sha256_hex(stripped)


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.mark.anyio
async def test_signing_input_for_model_covers_approval_id(
    client: AsyncClient,
    clean_database,
) -> None:
    """Production export must include approval_id when the model has one."""
    provisioned = await provision_agent_wallet(client)
    permit = await create_tool_permit(
        client,
        wallet_id=provisioned["agent_wallet_id"],
        key_id=provisioned["key_id"],
        tool_name="golden-approval-echo",
        idem_key="permit-golden-approval",
    )
    receipt = await get_receipt_service().create_receipt(
        permit_id=permit["permit_id"],
        wallet_id=provisioned["agent_wallet_id"],
        key_id=provisioned["key_id"],
        tool="golden-approval-echo",
        request_payload={"value": "request"},
        response_payload={"value": "response"},
        ledger_entry_id=None,
        credits_authorized=Decimal("2"),
        credits_charged=Decimal("0"),
        outcome="denied",
        reason_code="human_approval_required",
        audit_event_id=None,
        approval_id="apr_golden_0001",
    )
    factory = get_session_factory()
    async with factory() as session:
        model = await session.get(ReceiptModel, receipt.receipt_id)
        assert model is not None
        signing_input = await ReceiptService().signing_input_for_model(
            model, session=session
        )
        assert signing_input is not None
        expected = canonical_json(
            ReceiptService._verification_payload(model, include_linkage=True)
        )
        assert signing_input == expected
        assert json.loads(signing_input)["approval_id"] == "apr_golden_0001"


@pytest.mark.anyio
async def test_signing_input_for_model_uses_legacy_payload_when_current_fails(
    client: AsyncClient,
    clean_database,
) -> None:
    """A pre-linkage signature must export the bytes that actually verify."""
    provisioned = await provision_agent_wallet(client)
    permit = await create_tool_permit(
        client,
        wallet_id=provisioned["agent_wallet_id"],
        key_id=provisioned["key_id"],
        tool_name="golden-legacy-echo",
        idem_key="permit-golden-legacy",
    )
    request_hash = "a" * 64
    idempotency_record_id = "idm_golden_legacy_0001"
    factory = get_session_factory()
    async with factory() as session:
        session.add(
            IdempotencyRecordModel(
                record_id=idempotency_record_id,
                wallet_id=provisioned["agent_wallet_id"],
                endpoint="/mcp/invoke",
                idempotency_key="golden-legacy-key",
                request_hash=request_hash,
            )
        )
        await session.commit()

    receipt = await get_receipt_service().create_receipt(
        permit_id=permit["permit_id"],
        wallet_id=provisioned["agent_wallet_id"],
        key_id=provisioned["key_id"],
        tool="golden-legacy-echo",
        request_payload=None,
        response_payload={"value": "response"},
        ledger_entry_id=None,
        credits_authorized=Decimal("2"),
        credits_charged=Decimal("0"),
        outcome="denied",
        reason_code="permit_budget_exceeded",
        audit_event_id=None,
        idempotency_record_id=idempotency_record_id,
        dispatch_attempt_id=None,
        request_hash=request_hash,
        approval_id="apr_golden_legacy_0001",
    )

    signing_keys = get_signing_key_service()
    async with factory() as session:
        model = await session.get(ReceiptModel, receipt.receipt_id)
        assert model is not None
        idempotency = await session.get(IdempotencyRecordModel, idempotency_record_id)
        assert idempotency is not None
        idempotency.response_reference = model.receipt_id
        session.add(idempotency)

        unsigned_legacy = {
            k: v
            for k, v in ReceiptService._verification_payload(
                model, include_linkage=False
            ).items()
            if k not in {"alg", "kid", "payload_hash"}
        }
        signature, key_id, _payload_hash = await signing_keys.sign_payload(
            unsigned_legacy
        )
        model.signature = signature
        model.signature_key_id = key_id
        session.add(model)
        await session.commit()
        await session.refresh(model)

        current_payload = ReceiptService._verification_payload(
            model, include_linkage=True
        )
        assert not await signing_keys.verify_payload(
            current_payload,
            signature=model.signature,
            key_id=model.signature_key_id,
            session=session,
        )
        signing_input = await ReceiptService().signing_input_for_model(
            model, session=session
        )
        expected = canonical_json(
            ReceiptService._verification_payload(model, include_linkage=False)
        )
        assert signing_input == expected
        parsed = json.loads(signing_input)
        assert "idempotency_record_id" not in parsed
        assert parsed["approval_id"] == "apr_golden_legacy_0001"
