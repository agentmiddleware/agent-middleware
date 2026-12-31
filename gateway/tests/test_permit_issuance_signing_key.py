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
sign. They also pin that the check runs before the idempotency record is begun
and before a completed issuance is replayed, and that a key lost between the
check and signing gets the same typed answer and releases its record.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.db.database import get_session_factory
from app.db.models import IdempotencyRecordModel, PermitModel, SigningKeyModel
from app.main import app
from app.services.idempotency import get_idempotency_service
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


@asynccontextmanager
async def _action_permit_payload(
    client: AsyncClient,
) -> AsyncIterator[tuple[dict[str, Any], dict[str, Any]]]:
    """Register the action tool fixture; yield the wallets and a request body."""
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
        yield wallets, payload
    finally:
        registry.unregister_local(BINDING.public_tool_id)


def _retire_key_after_the_ready_check(
    monkeypatch: pytest.MonkeyPatch, key_id: str
) -> None:
    """Fault injection: the key is retired after the check passes, before signing.

    Stands in for an operator retiring the key while the request is between
    the readiness check and the signing inside permit creation.
    """
    service = get_signing_key_service()
    real_check = service.assert_ready_to_sign

    async def check_then_retire() -> None:
        await real_check()
        await _set_key_status(key_id, "retired")

    monkeypatch.setattr(service, "assert_ready_to_sign", check_then_retire)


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
    async with _action_permit_payload(client) as (wallets, payload):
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


@pytest.mark.anyio
async def test_permit_issuance_refuses_before_the_idempotency_record_is_begun(
    client: AsyncClient, clean_database: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refusal never begins a record, so no retry can find one in progress.

    Counting records after the answer cannot tell this apart from a record
    that was begun and then released, so the begin itself is watched.
    """
    ctx = await provision_agent_wallet(client)
    signing_key = await get_signing_key_service().ensure_active_key()
    await _set_key_status(signing_key.key_id, "disabled")
    idem = get_idempotency_service()
    begun: list[str] = []
    real_begin = idem.begin_with_compatible_record

    async def watched_begin(*args: Any, **kwargs: Any) -> Any:
        begun.append(kwargs["idempotency_key"])
        return await real_begin(*args, **kwargs)

    monkeypatch.setattr(idem, "begin_with_compatible_record", watched_begin)
    idem_key = "permit-signing-key-order"
    headers = {**BOOTSTRAP_HEADERS, "Idempotency-Key": idem_key}
    body = _permit_body(ctx["agent_wallet_id"], ctx["key_id"])

    response = await client.post("/v1/permits", json=body, headers=headers)

    assert response.status_code == 503, response.text
    assert begun == []

    # The watch is live: once the key can sign, the same request begins a record.
    await _set_key_status(signing_key.key_id, "active")
    retry = await client.post("/v1/permits", json=body, headers=headers)
    assert retry.status_code == 201, retry.text
    assert begun == [idem_key]


@pytest.mark.anyio
async def test_completed_permit_issuance_is_not_replayed_while_the_key_cannot_sign(
    client: AsyncClient, clean_database: None
) -> None:
    ctx = await provision_agent_wallet(client)
    wallet_id = ctx["agent_wallet_id"]
    signing_key = await get_signing_key_service().ensure_active_key()
    headers = {**BOOTSTRAP_HEADERS, "Idempotency-Key": "permit-signing-key-replay"}
    body = _permit_body(wallet_id, ctx["key_id"])
    first = await client.post("/v1/permits", json=body, headers=headers)
    assert first.status_code == 201, first.text

    await _set_key_status(signing_key.key_id, "disabled")
    refused = await client.post("/v1/permits", json=body, headers=headers)

    assert refused.status_code == 503, refused.text
    assert refused.json()["detail"] == {"error": "signing_key_unavailable"}

    # The stored answer is kept, and is replayed once the key can sign.
    await _set_key_status(signing_key.key_id, "active")
    replay = await client.post("/v1/permits", json=body, headers=headers)
    assert replay.status_code == 201, replay.text
    assert replay.json()["permit_id"] == first.json()["permit_id"]
    assert await _count(PermitModel, PermitModel.subject_wallet_id == wallet_id) == 1


@pytest.mark.anyio
async def test_permit_issuance_answers_typed_503_when_the_key_is_lost_before_signing(
    client: AsyncClient, clean_database: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = await provision_agent_wallet(client)
    wallet_id = ctx["agent_wallet_id"]
    signing_key = await get_signing_key_service().ensure_active_key()
    _retire_key_after_the_ready_check(monkeypatch, signing_key.key_id)
    idem_key = "permit-signing-key-lost"
    headers = {**BOOTSTRAP_HEADERS, "Idempotency-Key": idem_key}
    body = _permit_body(wallet_id, ctx["key_id"])

    response = await client.post("/v1/permits", json=body, headers=headers)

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

    # The record was released, so the same key mints once the key can sign.
    monkeypatch.undo()
    await _set_key_status(signing_key.key_id, "active")
    retry = await client.post("/v1/permits", json=body, headers=headers)
    assert retry.status_code == 201, retry.text


@pytest.mark.anyio
async def test_action_permit_answers_typed_503_when_the_key_is_lost_before_signing(
    client: AsyncClient,
    action_permit_route: None,
    clean_database: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _action_permit_payload(client) as (wallets, payload):
        signing_key = await get_signing_key_service().ensure_active_key()
        _retire_key_after_the_ready_check(monkeypatch, signing_key.key_id)
        idem_key = "action-permit-signing-key-lost"
        headers = {**BOOTSTRAP_HEADERS, "Idempotency-Key": idem_key}

        response = await client.post(
            "/v1/action-permits", json=payload, headers=headers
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

        monkeypatch.undo()
        await _set_key_status(signing_key.key_id, "active")
        retry = await client.post("/v1/action-permits", json=payload, headers=headers)
        assert retry.status_code == 201, retry.text
