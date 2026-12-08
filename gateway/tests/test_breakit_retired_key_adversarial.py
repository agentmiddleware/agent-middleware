"""Adversarial tests for PR #331: retired signing keys must refuse to sign.

Break-it gate: try to prove the change is wrong or incomplete by finding any
code path where a retired key successfully signs, or where the refusal can be
bypassed.

Test scenarios:
1. Direct signing attempts with retired keys
2. Rotation edge cases and re-activation paths
3. Fallback and default key selection
4. Cached key scenarios
5. Clock edge cases at retirement moment
6. Concurrent rotation scenarios
7. Verification that active keys still work
8. Existing receipt/verification still works
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any
from unittest.mock import patch

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from httpx import ASGITransport, AsyncClient
from sqlalchemy import cast, select
from sqlalchemy.sql.elements import ColumnElement

from app.core.time import utc_now
from app.db.database import get_session_factory
from app.db.models import SigningKeyModel
from app.main import app
from app.services.signing_keys import (
    SigningKeyError,
    SigningKeyService,
    get_signing_key_service,
)
from tests.test_trust_helpers import BOOTSTRAP_HEADERS


@pytest.fixture
async def client() -> AsyncClient:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as value:
        yield value


def _same_identity(service: SigningKeyService) -> SigningKeyService:
    """Create a second service instance with same key id and material."""
    service._public_key_b64()
    other = SigningKeyService()
    other._private_key = service._private_key
    other._key_id = service._key_id
    return other


def _fresh_service_with_key_id(key_id: str, private_key: Ed25519PrivateKey) -> SigningKeyService:
    """Create a service with specific key id and material."""
    service = SigningKeyService()
    service._private_key = private_key
    service._key_id = key_id
    return service


async def _key_row(key_id: str) -> SigningKeyModel | None:
    async with get_session_factory()() as session:
        return await session.get(SigningKeyModel, key_id)


# 1. Direct signing attempts with retired keys

@pytest.mark.anyio
async def test_retired_key_refuses_via_ensure_active_key(clean_database):
    """Retired key refuses through ensure_active_key path."""
    service = _same_identity(get_signing_key_service())
    await service.sign_payload({"test": "before"})
    key_id = service._key_id
    await service.retire_key_metadata(key_id)
    
    with pytest.raises(SigningKeyError, match="signing_key_retired"):
        await service.ensure_active_key()


@pytest.mark.anyio
async def test_retired_key_refuses_via_sign_payload(clean_database):
    """Retired key refuses through sign_payload path."""
    service = _same_identity(get_signing_key_service())
    await service.sign_payload({"test": "before"})
    key_id = service._key_id
    await service.retire_key_metadata(key_id)
    
    with pytest.raises(SigningKeyError, match="signing_key_retired"):
        await service.sign_payload({"test": "must-not-sign"})


@pytest.mark.anyio
async def test_retired_key_refuses_via_get_active_key(clean_database):
    """Retired key refuses through get_active_key path."""
    service = _same_identity(get_signing_key_service())
    await service.sign_payload({"test": "before"})
    key_id = service._key_id
    await service.retire_key_metadata(key_id)
    
    with pytest.raises(SigningKeyError, match="signing_key_retired"):
        await service.get_active_key()


@pytest.mark.anyio
async def test_retired_key_refuses_via_assert_ready_to_sign(clean_database):
    """Retired key refuses through assert_ready_to_sign path."""
    service = _same_identity(get_signing_key_service())
    await service.sign_payload({"test": "before"})
    key_id = service._key_id
    await service.retire_key_metadata(key_id)
    
    from app.services.signing_keys import SigningKeyUnavailableError
    with pytest.raises(SigningKeyUnavailableError):
        await service.assert_ready_to_sign()


@pytest.mark.anyio
async def test_retired_key_refuses_via_validate_prepared_signing_key(clean_database):
    """Retired key refuses through validate_prepared_signing_key path."""
    service = _same_identity(get_signing_key_service())
    await service.sign_payload({"test": "before"})
    key_id = service._key_id
    await service.retire_key_metadata(key_id)
    
    async with get_session_factory()() as session:
        with pytest.raises(SigningKeyError, match="signing_key_not_active"):
            await service.validate_prepared_signing_key(key_id, session=session)


# 2. Rotation edge cases and re-activation paths

@pytest.mark.anyio
async def test_retired_key_cannot_be_directly_set_active_via_db(clean_database):
    """Direct database update to set retired key active still refuses signing."""
    service = _same_identity(get_signing_key_service())
    await service.sign_payload({"test": "before"})
    key_id = service._key_id
    await service.retire_key_metadata(key_id)
    
    # Attacker tries to directly set status to active
    async with get_session_factory()() as session:
        row = await session.get(SigningKeyModel, key_id)
        assert row is not None
        row.status = "active"
        # But leave retired_at set
        session.add(row)
        await session.commit()
    
    # Should still refuse because retired_at is set
    with pytest.raises(SigningKeyError, match="signing_key_retired"):
        await service.sign_payload({"test": "must-not-sign"})


@pytest.mark.anyio
async def test_retired_key_refuses_even_after_activated_at_update(clean_database):
    """Updating activated_at alone does not allow retired key to sign."""
    service = _same_identity(get_signing_key_service())
    await service.sign_payload({"test": "before"})
    key_id = service._key_id
    await service.retire_key_metadata(key_id)
    
    # Try to trick by updating activated_at
    async with get_session_factory()() as session:
        row = await session.get(SigningKeyModel, key_id)
        assert row is not None
        row.activated_at = utc_now()
        session.add(row)
        await session.commit()
    
    with pytest.raises(SigningKeyError, match="signing_key_retired"):
        await service.sign_payload({"test": "must-not-sign"})


@pytest.mark.anyio
async def test_only_rotate_active_key_metadata_can_reactivate(clean_database):
    """Verify that ONLY rotate_active_key_metadata can reactivate a retired key."""
    service = _same_identity(get_signing_key_service())
    key_id = (await service.ensure_active_key()).key_id
    
    # Rotate to new key (service now points to new key)
    new_key_id = f"{key_id}-next"
    await service.rotate_active_key_metadata(new_key_id)
    assert (await _key_row(key_id)).status == "retired"
    
    # Create instance still pointing to retired key
    retired_service = _same_identity(service)
    retired_service._key_id = key_id
    
    # Try all other methods - none should reactivate the retired key
    with pytest.raises(SigningKeyError, match="signing_key_retired"):
        await retired_service.ensure_active_key()
    
    with pytest.raises(SigningKeyError, match="signing_key_retired"):
        await retired_service.get_active_key()
    
    # Only rotate_active_key_metadata should work (rotating back to old key)
    await service.rotate_active_key_metadata(key_id)
    assert (await _key_row(key_id)).status == "active"


@pytest.mark.anyio
async def test_concurrent_retirement_and_signing_attempts(clean_database):
    """Multiple instances trying to sign while one retires the key."""
    service = _same_identity(get_signing_key_service())
    key_id = (await service.ensure_active_key()).key_id
    
    # Create multiple instances
    services = [_same_identity(service) for _ in range(5)]
    
    async def retire_key():
        await asyncio.sleep(0.01)
        await service.retire_key_metadata(key_id)
    
    async def try_sign(svc, idx):
        for attempt in range(3):
            try:
                await asyncio.sleep(0.01 * idx)
                await svc.sign_payload({"attempt": attempt, "instance": idx})
            except SigningKeyError as e:
                if "signing_key_retired" in str(e):
                    return "refused"
        return "signed"
    
    # Run retirement and signing attempts concurrently
    results = await asyncio.gather(
        retire_key(),
        *[try_sign(svc, i) for i, svc in enumerate(services)],
        return_exceptions=True
    )
    
    # At least some should have been refused
    refused_count = sum(1 for r in results[1:] if r == "refused")
    assert refused_count > 0, "Expected at least some signing attempts to be refused"


# 3. Fallback and default key selection

@pytest.mark.anyio
async def test_no_fallback_to_other_keys_when_configured_key_retired(clean_database):
    """System does not fall back to another active key when configured key is retired."""
    service = _same_identity(get_signing_key_service())
    key_id = (await service.ensure_active_key()).key_id
    
    # Create and activate a second key
    new_key_id = f"{key_id}-fallback"
    await service.rotate_active_key_metadata(new_key_id)
    
    # Now configure service with the OLD (retired) key
    old_service = _same_identity(service)
    old_service._key_id = key_id
    
    # Should not fall back to the new active key
    with pytest.raises(SigningKeyError, match="signing_key_retired"):
        await old_service.sign_payload({"test": "must-not-fallback"})


@pytest.mark.anyio
async def test_retired_key_not_selected_as_default(clean_database):
    """Verifying that newly initialized service does not pick a retired key."""
    # Create and retire a key
    service = _same_identity(get_signing_key_service())
    key_id = (await service.ensure_active_key()).key_id
    new_key_id = f"{key_id}-active"
    await service.rotate_active_key_metadata(new_key_id)
    
    # Fresh service should use the active key
    fresh = SigningKeyService()
    active_key = await fresh.ensure_active_key()
    
    # Should not be the retired key
    assert active_key.status == "active"
    assert active_key.retired_at is None


# 4. Cached key scenarios

@pytest.mark.anyio
async def test_cached_private_key_still_checks_db_row_status(clean_database):
    """Even with cached private key, DB row status is checked."""
    service = _same_identity(get_signing_key_service())
    
    # Cache the private key by signing once
    await service.sign_payload({"test": "before"})
    key_id = service._key_id
    
    # Verify private key is cached
    assert service._private_key is not None
    
    # Retire the key
    await service.retire_key_metadata(key_id)
    
    # Even with cached private key, should refuse
    with pytest.raises(SigningKeyError, match="signing_key_retired"):
        await service.sign_payload({"test": "must-not-sign"})


@pytest.mark.anyio
async def test_multiple_service_instances_see_retirement(clean_database):
    """All service instances see the retirement, not just the one that did it."""
    service1 = _same_identity(get_signing_key_service())
    service2 = _same_identity(service1)
    service3 = _same_identity(service1)
    
    await service1.sign_payload({"test": "before"})
    key_id = service1._key_id
    
    # Service2 retires the key
    await service2.retire_key_metadata(key_id)
    
    # All instances should refuse
    with pytest.raises(SigningKeyError, match="signing_key_retired"):
        await service1.sign_payload({"test": "must-not-sign"})
    
    with pytest.raises(SigningKeyError, match="signing_key_retired"):
        await service3.sign_payload({"test": "must-not-sign"})


# 5. Clock edge cases at retirement moment

@pytest.mark.anyio
async def test_key_retired_at_exact_moment_refuses(clean_database):
    """Key retired at the exact moment of signing attempt refuses."""
    service = _same_identity(get_signing_key_service())
    await service.sign_payload({"test": "before"})
    key_id = service._key_id
    
    # Mock time to be exactly at retirement
    retirement_time = utc_now()
    async with get_session_factory()() as session:
        row = await session.get(SigningKeyModel, key_id)
        assert row is not None
        row.status = "retired"
        row.retired_at = retirement_time
        session.add(row)
        await session.commit()
    
    with patch('app.services.signing_keys.utc_now', return_value=retirement_time):
        with pytest.raises(SigningKeyError, match="signing_key_retired"):
            await service.sign_payload({"test": "must-not-sign"})


@pytest.mark.anyio
async def test_key_retired_one_microsecond_ago_refuses(clean_database):
    """Key retired one microsecond ago refuses."""
    service = _same_identity(get_signing_key_service())
    await service.sign_payload({"test": "before"})
    key_id = service._key_id
    
    retirement_time = datetime.now(timezone.utc)
    async with get_session_factory()() as session:
        row = await session.get(SigningKeyModel, key_id)
        assert row is not None
        row.status = "retired"
        row.retired_at = retirement_time
        session.add(row)
        await session.commit()
    
    # Try to sign immediately after
    with pytest.raises(SigningKeyError, match="signing_key_retired"):
        await service.sign_payload({"test": "must-not-sign"})


# 6. Verification that active keys still work

@pytest.mark.anyio
async def test_active_key_still_signs_after_other_key_retired(clean_database):
    """Active keys continue to work when another key is retired."""
    service = _same_identity(get_signing_key_service())
    old_key_id = (await service.ensure_active_key()).key_id
    
    # Rotate to new key
    new_key_id = f"{old_key_id}-active"
    await service.rotate_active_key_metadata(new_key_id)
    
    # New key should still sign
    signature, signed_key_id, payload_hash = await service.sign_payload(
        {"test": "active-key-works"}
    )
    assert signed_key_id == new_key_id
    
    # Verify signature works
    assert await service.verify_payload(
        {
            "test": "active-key-works",
            "alg": "Ed25519",
            "kid": signed_key_id,
            "payload_hash": payload_hash,
        },
        signature=signature,
        key_id=signed_key_id,
    )


@pytest.mark.anyio
async def test_multiple_rotations_keep_new_key_working(clean_database):
    """After multiple rotations, the latest key still works."""
    service = _same_identity(get_signing_key_service())
    key_id = (await service.ensure_active_key()).key_id
    
    # Do multiple rotations
    for i in range(3):
        new_key_id = f"{key_id}-gen{i+1}"
        await service.rotate_active_key_metadata(new_key_id)
        key_id = new_key_id
    
    # Latest key should work
    signature, signed_key_id, _ = await service.sign_payload({"gen": 3})
    assert signed_key_id == key_id


# 7. Existing receipt/verification still works

@pytest.mark.anyio
async def test_retired_key_signatures_still_verify(clean_database):
    """Signatures made before retirement still verify after retirement."""
    service = _same_identity(get_signing_key_service())
    
    # Sign before retirement
    signature, key_id, payload_hash = await service.sign_payload(
        {"test": "before-retirement"}
    )
    
    # Retire the key
    new_key_id = f"{key_id}-next"
    await service.rotate_active_key_metadata(new_key_id)
    
    # Old signature should still verify
    assert await service.verify_payload(
        {
            "test": "before-retirement",
            "alg": "Ed25519",
            "kid": key_id,
            "payload_hash": payload_hash,
        },
        signature=signature,
        key_id=key_id,
    )


@pytest.mark.anyio
async def test_retired_key_public_key_still_readable(clean_database):
    """Retired key public metadata remains readable."""
    service = _same_identity(get_signing_key_service())
    key_id = (await service.ensure_active_key()).key_id
    public_key_before = (await _key_row(key_id)).public_key_b64
    
    # Retire the key
    new_key_id = f"{key_id}-next"
    await service.rotate_active_key_metadata(new_key_id)
    
    # Public key should still be readable
    retired_key = await service.get_public_key(key_id)
    assert retired_key is not None
    assert retired_key.public_key_b64 == public_key_before
    assert retired_key.status == "retired"


@pytest.mark.anyio
async def test_retired_key_appears_in_key_list(clean_database):
    """Retired keys appear in public key list for verification."""
    service = _same_identity(get_signing_key_service())
    key_id = (await service.ensure_active_key()).key_id
    
    # Rotate to retire old key
    new_key_id = f"{key_id}-next"
    await service.rotate_active_key_metadata(new_key_id)
    
    # Both keys should be in list
    keys = await service.list_public_keys()
    key_ids = [k.key_id for k in keys]
    assert key_id in key_ids
    assert new_key_id in key_ids
    
    # Old key should be marked as retired
    old_key_in_list = next(k for k in keys if k.key_id == key_id)
    assert old_key_in_list.status == "retired"


# 8. Additional edge cases

@pytest.mark.anyio
async def test_status_check_via_configured_key_problem(clean_database):
    """configured_key_problem returns correct reason for retired key."""
    service = _same_identity(get_signing_key_service())
    key_id = (await service.ensure_active_key()).key_id
    
    # Should return None when active
    assert await service.configured_key_problem() is None
    
    # Retire the key
    await service.retire_key_metadata(key_id)
    
    # Should return the retirement reason
    problem = await service.configured_key_problem()
    assert problem == "signing_key_retired"


@pytest.mark.anyio
async def test_retired_key_via_http_active_endpoint(client, clean_database):
    """GET /v1/signing-keys/active returns 503 for retired key."""
    service = get_signing_key_service()
    key_id = (await service.ensure_active_key()).key_id
    
    # Retire the key
    async with get_session_factory()() as session:
        row = await session.get(SigningKeyModel, key_id)
        assert row is not None
        row.status = "retired"
        session.add(row)
        await session.commit()
    
    # Endpoint should return 503
    resp = await client.get("/v1/signing-keys/active", headers=BOOTSTRAP_HEADERS)
    assert resp.status_code == 503


@pytest.mark.anyio
async def test_retired_key_refused_in_concurrent_signature_attempts(clean_database):
    """Multiple concurrent signing attempts with retired key all refuse."""
    service = _same_identity(get_signing_key_service())
    await service.sign_payload({"test": "before"})
    key_id = service._key_id
    await service.retire_key_metadata(key_id)
    
    async def attempt_sign(idx: int):
        try:
            await service.sign_payload({"attempt": idx})
            return False  # Should not succeed
        except SigningKeyError as e:
            return "signing_key_retired" in str(e)
    
    # Try 10 concurrent signing attempts
    results = await asyncio.gather(*[attempt_sign(i) for i in range(10)])
    
    # All should have been refused
    assert all(results), "All concurrent attempts should have been refused"


@pytest.mark.anyio
async def test_row_unchanged_after_refusal(clean_database):
    """Retired key row is not modified by signing refusal."""
    service = _same_identity(get_signing_key_service())
    await service.sign_payload({"test": "before"})
    key_id = service._key_id
    retired = await service.retire_key_metadata(key_id)
    
    # Capture row state
    before = await _key_row(key_id)
    assert before is not None
    
    # Attempt to sign (will be refused)
    try:
        await service.sign_payload({"test": "must-not-sign"})
    except SigningKeyError:
        pass
    
    # Row should be unchanged
    after = await _key_row(key_id)
    assert after is not None
    assert after.status == before.status == "retired"
    assert after.retired_at == before.retired_at
    assert after.activated_at == before.activated_at
    assert after.public_key_b64 == before.public_key_b64


async def test_ensure_active_key_never_rewrites_retired_row():
    """ensure_active_key never rewrites a retired key's row.
    
    This test specifically catches the mutation that changes:
        if key:
    to:
        if key and key.status != "retired":
    
    That mutation would allow the code to fall through to the INSERT
    logic, which could rewrite the retired row or create a duplicate.
    """
    # Create and retire a key
    service = SigningKeyService()
    await service.ensure_active_key()
    key_id = service._key_id
    await service.retire_key_metadata(key_id)
    
    # Capture retired row
    before = await _key_row(key_id)
    assert before is not None
    assert before.status == "retired"
    
    # Call ensure_active_key (should refuse, not rewrite)
    with pytest.raises(SigningKeyError) as exc:
        await service.ensure_active_key()
    assert "signing_key_retired" in str(exc.value)
    
    # Verify row was not rewritten or duplicated
    after = await _key_row(key_id)
    assert after is not None
    
    # Row must be completely unchanged
    assert after.status == before.status == "retired"
    assert after.retired_at == before.retired_at
    assert after.activated_at == before.activated_at
    assert after.public_key_b64 == before.public_key_b64
    
    # Verify no duplicate rows were created
    factory = get_session_factory()
    async with factory() as session:
        result = await session.execute(
            select(SigningKeyModel).where(
                SigningKeyModel.key_id == key_id
            )
        )
        all_rows = result.scalars().all()
        assert len(all_rows) == 1, "Retired key row must not be duplicated"
