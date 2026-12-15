"""Permit issuance refuses, typed, when the configured signing key cannot sign.

Issue #486: with the configured key's row ``retired`` or ``disabled``,
``POST /v1/permits`` answered a generic ``500 internal_error`` (the
``SigningKeyError`` from signing escaped the route), while the key route, the
billing charge route and the governed paths answer a typed
``signing_key_unavailable``. The refusal also left the ``Idempotency-Key``
record in progress, so the same key was refused with ``409`` after the key
could sign again.

These tests pin the typed ``503`` on both issuance routes, that nothing is
written, and that the same idempotency key mints normally once the key can
sign.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.db.database import get_session_factory
from app.db.models import IdempotencyRecordModel, PermitModel, SigningKeyModel
from app.main import app
from app.services.signing_keys import get_signing_key_service
from tests.test_trust_helpers import BOOTSTRAP_HEADERS, provision_agent_wallet

TOOL_NAME = "permit-signing-key-echo"


@pytest.fixture
async def client() -> AsyncClient:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as value:
        yield value


async def _set_key_status(key_id: str, status: str) -> None:
    async with get_session_factory()() as session:
        row = await session.get(SigningKeyModel, key_id)
        assert row is not None
        row.status = status
        session.add(row)
        await session.commit()


async def _count(model: Any, *conditions: Any) -> int:
    async with get_session_factory()() as session:
        query = select(func.count()).select_from(model)
        for condition in conditions:
            query = query.where(condition)
        return int(await session.scalar(query) or 0)


def _permit_body(wallet_id: str, key_id: str) -> dict[str, Any]:
    return {
        "issuer_wallet_id": wallet_id,
        "subject_wallet_id": wallet_id,
        "subject_key_id": key_id,
        "allowed_tools": [TOOL_NAME],
        "scopes": [f"tool:{TOOL_NAME}:invoke", "billing:charge"],
        "max_credits": 1.0,
        "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat(),
    }


@pytest.mark.anyio
# "suspended" is a status the gateway does not know: it takes the
# ``signing_key_status_invalid`` refusal, the third reason beside the two named.
@pytest.mark.parametrize("status", ["retired", "disabled", "suspended"])
async def test_permit_issuance_answers_typed_503_and_writes_nothing(
    client: AsyncClient, status: str, clean_database: None
) -> None:
    ctx = await provision_agent_wallet(client)
    wallet_id = ctx["agent_wallet_id"]
    signing_key = await get_signing_key_service().ensure_active_key()
    await _set_key_status(signing_key.key_id, status)
    idem_key = f"permit-signing-key-{status}"

    response = await client.post(
        "/v1/permits",
        json=_permit_body(wallet_id, ctx["key_id"]),
        headers={**BOOTSTRAP_HEADERS, "Idempotency-Key": idem_key},
    )

    assert response.status_code == 503, response.text
    assert response.json()["detail"] == {"error": "signing_key_unavailable"}
    assert await _count(PermitModel, PermitModel.subject_wallet_id == wallet_id) == 0
    assert (
        await _count(
            IdempotencyRecordModel,
            IdempotencyRecordModel.idempotency_key == idem_key,
        )
        == 0
    )

    # Once the key can sign again, the same idempotency key mints normally.
    await _set_key_status(signing_key.key_id, "active")
    retry = await client.post(
        "/v1/permits",
        json=_permit_body(wallet_id, ctx["key_id"]),
        headers={**BOOTSTRAP_HEADERS, "Idempotency-Key": idem_key},
    )
    assert retry.status_code == 201, retry.text
    assert await _count(PermitModel, PermitModel.subject_wallet_id == wallet_id) == 1


@pytest.mark.anyio
async def test_permit_issuance_answers_typed_503_on_key_material_mismatch(
    client: AsyncClient, clean_database: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A replica holding other key material under the stored key id refuses."""
    ctx = await provision_agent_wallet(client)
    wallet_id = ctx["agent_wallet_id"]
    service = get_signing_key_service()
    await service.ensure_active_key()
    # Fault injection: this replica now holds a different private key than the
    # one the stored row for its key id was published with.
    monkeypatch.setattr(service, "_private_key", Ed25519PrivateKey.generate())
    idem_key = "permit-signing-key-mismatch"

    response = await client.post(
        "/v1/permits",
        json=_permit_body(wallet_id, ctx["key_id"]),
        headers={**BOOTSTRAP_HEADERS, "Idempotency-Key": idem_key},
    )

    assert response.status_code == 503, response.text
    assert response.json()["detail"] == {"error": "signing_key_unavailable"}
    assert await _count(PermitModel, PermitModel.subject_wallet_id == wallet_id) == 0
    assert (
        await _count(
            IdempotencyRecordModel,
            IdempotencyRecordModel.idempotency_key == idem_key,
        )
        == 0
    )

    # With the matching key material back, the same idempotency key mints.
    monkeypatch.undo()
    retry = await client.post(
        "/v1/permits",
        json=_permit_body(wallet_id, ctx["key_id"]),
        headers={**BOOTSTRAP_HEADERS, "Idempotency-Key": idem_key},
    )
    assert retry.status_code == 201, retry.text


@pytest.mark.anyio
async def test_action_permit_issuance_answers_typed_503(
    client: AsyncClient, action_permit_route: None, clean_database: None
) -> None:
    from app.schemas.billing import ServiceCategory
    from app.services.service_registry import get_service_registry
    from tests.test_action_permits import BINDING, _action_request
    from tests.test_mcp_upstream_governed import FakeUpstreamExecutor

    registry = get_service_registry()
    registry.register_upstream(
        service_id=BINDING.public_tool_id,
        name="Payment fixture",
        description="Offline",
        category=ServiceCategory.AGENT_COMMS,
        executor=FakeUpstreamExecutor("success"),
        input_schema=BINDING.input_schema,
        output_schema=None,
        credits_per_unit=2,
        upstream_tool_name="pay",
        upstream_origin="https://fixture.invalid",
        action_binding=BINDING,
    )
    try:
        wallets = await provision_agent_wallet(client)
        payload = _action_request(
            issuer_wallet_id=wallets["sponsor_wallet_id"],
            subject_wallet_id=wallets["agent_wallet_id"],
            subject_key_id=wallets["key_id"],
            arguments={"amount_minor": 1, "recipient": "alice"},
            max_credits=2,
        ).model_dump(mode="json")
        signing_key = await get_signing_key_service().ensure_active_key()
        await _set_key_status(signing_key.key_id, "disabled")
        idem_key = "action-permit-signing-key"

        response = await client.post(
            "/v1/action-permits",
            json=payload,
            headers={**BOOTSTRAP_HEADERS, "Idempotency-Key": idem_key},
        )

        assert response.status_code == 503, response.text
        assert response.json()["detail"] == {"error": "signing_key_unavailable"}
        assert (
            await _count(
                PermitModel,
                PermitModel.subject_wallet_id == wallets["agent_wallet_id"],
            )
            == 0
        )
        assert (
            await _count(
                IdempotencyRecordModel,
                IdempotencyRecordModel.idempotency_key == idem_key,
            )
            == 0
        )

        await _set_key_status(signing_key.key_id, "active")
        retry = await client.post(
            "/v1/action-permits",
            json=payload,
            headers={**BOOTSTRAP_HEADERS, "Idempotency-Key": idem_key},
        )
        assert retry.status_code == 201, retry.text
    finally:
        registry.unregister_local(BINDING.public_tool_id)
