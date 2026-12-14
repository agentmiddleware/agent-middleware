"""Freeze the action identity that must bypass the new fwd1 construction."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace

import pytest
from hypothesis import given, strategies as st

from app.db.database import get_session_factory
from app.db.models import PermitModel
from app.services.action_permits import ActionToolBinding, action_execution_identity
from app.services.receipts import get_receipt_service
from tests.idempotency_key_adapter import receipt_key_hash
from tests.test_action_invocation import (
    action_permit,
    action_rows,
    action_runtime as _action_runtime,
    invoke_action,
)
from tests.test_action_permits import BINDING

action_runtime = _action_runtime


def _legacy_native_key(permit: PermitModel, binding: ActionToolBinding) -> str:
    """Independent, frozen pre-fwd1 native-key construction."""
    owner = {
        "action_contract_version": 1,
        "permit_id": permit.permit_id,
        "subject_wallet_id": permit.subject_wallet_id,
        "public_tool_id": binding.public_tool_id,
        "upstream_binding_hash": binding.upstream_binding_hash,
        "deployment_authority": binding.deployment_authority,
        "owner_namespace": "/mcp/action/v1",
    }
    encoded = json.dumps(
        owner,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return "act1-" + hashlib.sha256(encoded).hexdigest()


def test_act1_stored_and_native_key_snapshots() -> None:
    # Reuse the existing action/permit golden inputs; no new recorded IDs or
    # signing material are invented for this compatibility snapshot.
    permit = action_permit()
    identity = action_execution_identity(permit, BINDING)
    assert identity.endpoint == "/mcp/action/v1"
    assert identity.idempotency_key == (
        "act1-d037a60be2177f5c919c349e76b3a4fd330e9c1522e0478e1345fb2c38741b97"
    )
    assert identity.native_idempotency_key == (
        "act1-5aa7de4bfff43a5e356df5cae1303f2522f9e6901ef9ba3a2f2aacc3dcd04b1e"
    )
    assert identity.native_idempotency_key == _legacy_native_key(permit, BINDING)


@given(authority=st.text(min_size=1, max_size=80))
def test_act1_native_key_still_matches_legacy_model(authority: str) -> None:
    permit = action_permit()
    binding = replace(BINDING, deployment_authority=authority)
    identity = action_execution_identity(permit, binding)
    assert identity.native_idempotency_key == _legacy_native_key(permit, binding)
    # Deployment scoping belongs to the upstream key, not the stored owner key.
    assert (
        identity.idempotency_key
        == action_execution_identity(permit, BINDING).idempotency_key
    )


@pytest.mark.anyio
@pytest.mark.parametrize("surface", ["standard", "legacy", "rest"])
async def test_action_dispatch_forwards_legacy_key_and_signs_its_hash(
    clean_database, action_runtime, surface: str
) -> None:
    caller_key = "act1-forwarding-compatibility-caller"
    response = await invoke_action(action_runtime, surface, caller_key)
    assert response.status_code == 200, response.text
    assert "error" not in response.json(), response.text

    # The shared fixture creates the wallet and action permit through the API.
    async with get_session_factory()() as session:
        permit = await session.get(PermitModel, action_runtime[2])
    assert permit is not None
    expected = _legacy_native_key(permit, BINDING)
    executor = action_runtime[3]
    assert len(executor.calls) == 1
    assert executor.calls[0]["idempotency_key"] == expected
    assert expected == action_execution_identity(permit, BINDING).native_idempotency_key

    owners = await action_rows()
    assert len(owners) == 1
    receipt = json.loads(owners[0].response_json)["receipt"]
    expected_hash = hashlib.sha256(expected.encode("utf-8")).hexdigest()
    assert receipt_key_hash(receipt) == expected_hash
    service = get_receipt_service()
    signing_input = await service.signing_input(receipt["receipt_id"])
    assert json.loads(signing_input)["forwarded_idempotency_key_hash"] == expected_hash
    assert (await service.verify_receipt(receipt["receipt_id"]))[0] is True
    for serialized in (json.dumps(receipt), signing_input):
        assert caller_key not in serialized
        assert expected not in serialized
