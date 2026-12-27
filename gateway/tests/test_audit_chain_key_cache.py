"""A chain walk reads each signing key row once, not once per event."""

from __future__ import annotations

import pytest
from sqlalchemy import update

from app.db.database import get_session_factory
from app.db.models import SigningKeyModel
from app.services.audit_chain import verify_audit_chain
from app.services.audit_log import record_audit_event
from app.services.signing_keys import SigningKeyService, get_signing_key_service


async def _seed(wallet_id: str, count: int) -> None:
    for n in range(count):
        await record_audit_event(
            event="trust.key_cache", wallet_id=wallet_id, metadata={"n": n}
        )


@pytest.fixture
def count_key_reads(monkeypatch):
    calls: list[str] = []
    real = SigningKeyService.get_public_key

    async def counting(self, key_id, *args, **kwargs):
        calls.append(key_id)
        return await real(self, key_id, *args, **kwargs)

    monkeypatch.setattr(SigningKeyService, "get_public_key", counting)
    return calls


@pytest.mark.anyio
async def test_walk_reads_each_key_once(clean_database, count_key_reads):
    await _seed("wallet-key-cache", 40)
    count_key_reads.clear()
    verdict = await verify_audit_chain(wallet_id="wallet-key-cache")
    assert verdict.valid, verdict
    assert verdict.checked_events == 40
    assert len(count_key_reads) == 1


@pytest.mark.anyio
async def test_each_walk_reads_the_key_again(clean_database, count_key_reads):
    await _seed("wallet-key-cache", 5)
    count_key_reads.clear()
    await verify_audit_chain(wallet_id="wallet-key-cache")
    await verify_audit_chain(wallet_id="wallet-key-cache")
    assert len(count_key_reads) == 2


@pytest.mark.anyio
async def test_disabled_key_still_fails_closed(clean_database):
    await _seed("wallet-key-cache", 5)
    key = await get_signing_key_service().get_active_key()
    async with get_session_factory()() as session:
        await session.execute(
            update(SigningKeyModel)
            .where(SigningKeyModel.key_id == key.key_id)
            .values(status="disabled")
        )
        await session.commit()
    verdict = await verify_audit_chain(wallet_id="wallet-key-cache")
    assert not verdict.valid
    assert verdict.reason == "audit_signature_invalid"
