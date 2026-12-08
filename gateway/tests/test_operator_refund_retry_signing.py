"""Operator refund retry must admit a committed refund when signing fails.

The retry commits the ledger credit before it signs
``mcp.refund_reconciliation.resolved``. A replica that cannot sign used to
raise out of that post-commit audit write, and the unhandled error became
HTTP 500. The refund was already durable, so a client retry looked like a
failure and could be mistaken for an uncommitted refund.
"""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.db.database import get_session_factory
from app.db.models import ControlPlaneAuditEventModel, LedgerEntryModel
from app.main import app
from app.services.audit_chain import (
    is_pending_unsigned_audit_event,
    sign_pending_audit_events,
    verify_audit_chain,
    verify_audit_event_link,
)
from app.services.signing_keys import SigningKeyError, SigningKeyService
from tests.test_refund_reconciliation import _create_unrefunded_failure
from tests.test_trust_helpers import BOOTSTRAP_HEADERS


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as instance:
        yield instance


def _refuse_to_sign(
    self: SigningKeyService,
    payload: object,
    key_id: str,
) -> None:
    raise SigningKeyError("trust_signing_private_key_required")


async def _refund_rows(wallet_id: str) -> list[LedgerEntryModel]:
    factory = get_session_factory()
    async with factory() as session:
        return list(
            (
                await session.execute(
                    select(LedgerEntryModel).where(
                        LedgerEntryModel.wallet_id == wallet_id,
                        LedgerEntryModel.action == "refund",
                    )
                )
            )
            .scalars()
            .all()
        )


async def _resolved_audit_rows(wallet_id: str) -> list[ControlPlaneAuditEventModel]:
    factory = get_session_factory()
    async with factory() as session:
        return list(
            (
                await session.execute(
                    select(ControlPlaneAuditEventModel).where(
                        ControlPlaneAuditEventModel.wallet_id == wallet_id,
                        ControlPlaneAuditEventModel.event
                        == "mcp.refund_reconciliation.resolved",
                    )
                )
            )
            .scalars()
            .all()
        )


@pytest.mark.anyio
async def test_signing_unavailable_after_commit_returns_the_committed_refund(
    client: AsyncClient,
    clean_database,
) -> None:
    case = await _create_unrefunded_failure(client)
    receipt_id = case["receipt"]["receipt_id"]
    wallet_id = case["provisioned"]["agent_wallet_id"]
    retry_url = f"/v1/receipts/reconciliation/refunds/{receipt_id}/retry"

    with patch.object(SigningKeyService, "sign_payload_with_key_id", _refuse_to_sign):
        response = await client.post(retry_url, headers=BOOTSTRAP_HEADERS)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["replayed"] is False
    item = body["item"]
    assert item["status"] == "resolved"
    assert item["receipt_id"] == receipt_id
    assert item["ledger_entry_id"] == case["receipt"]["ledger_entry_id"]
    assert item["refund_entry_id"]
    assert Decimal(str(item["credits"])) == Decimal("2")

    refunds = await _refund_rows(wallet_id)
    assert len(refunds) == 1
    assert refunds[0].entry_id == item["refund_entry_id"]
    assert refunds[0].amount == Decimal("2")

    wallet = await client.get(
        f"/v1/billing/wallets/{wallet_id}",
        headers=case["provisioned"]["agent_headers"],
    )
    assert wallet.status_code == 200
    assert Decimal(wallet.json()["balance_exact"]) == Decimal("1000")

    unsigned = await _resolved_audit_rows(wallet_id)
    assert len(unsigned) == 1
    assert is_pending_unsigned_audit_event(unsigned[0])
    assert unsigned[0].metadata_json is not None
    assert receipt_id in unsigned[0].metadata_json
    assert item["refund_entry_id"] in unsigned[0].metadata_json
    pending_link = await verify_audit_event_link(unsigned[0])
    assert pending_link.reason == "audit_signature_pending"
    chain = await verify_audit_chain(wallet_id=wallet_id)
    assert chain.valid is True

    signed_count = await sign_pending_audit_events(wallet_id=wallet_id)
    assert signed_count == 1
    signed = await _resolved_audit_rows(wallet_id)
    assert len(signed) == 1
    assert signed[0].event_id == unsigned[0].event_id
    assert signed[0].signature
    assert signed[0].signature_key_id
    assert signed[0].chain_hash
    assert is_pending_unsigned_audit_event(signed[0]) is False
    signed_chain = await verify_audit_chain(wallet_id=wallet_id)
    assert signed_chain.valid is True

    replay = await client.post(retry_url, headers=BOOTSTRAP_HEADERS)
    assert replay.status_code == 200, replay.text
    replay_body = replay.json()
    assert replay_body["replayed"] is True
    assert replay_body["item"]["status"] == "resolved"
    assert replay_body["item"]["refund_entry_id"] == item["refund_entry_id"]
    assert replay_body["item"]["receipt_id"] == receipt_id

    refunds_after_replay = await _refund_rows(wallet_id)
    assert len(refunds_after_replay) == 1
    assert refunds_after_replay[0].entry_id == item["refund_entry_id"]
    replay_wallet = await client.get(
        f"/v1/billing/wallets/{wallet_id}",
        headers=case["provisioned"]["agent_headers"],
    )
    assert Decimal(replay_wallet.json()["balance_exact"]) == Decimal("1000")
