"""Failed scrypt verifications per key row are budgeted."""

from __future__ import annotations

import secrets

import pytest

from app.core.config import get_settings
from app.services import api_key_service as svc

PEPPER = secrets.token_bytes(32)
KEY = "b2a_" + secrets.token_urlsafe(32)


def _hash(key: str) -> str:
    salt = secrets.token_bytes(svc._SALT_BYTES)
    return svc._encode_hash(
        salt,
        svc._scrypt(PEPPER, salt, key, svc._SCRYPT_N, svc._SCRYPT_R, svc._SCRYPT_P),
    )


@pytest.fixture
def budget(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "API_KEY_VERIFY_FAILURES_PER_WINDOW", 3)
    monkeypatch.setattr(settings, "API_KEY_VERIFY_FAILURE_WINDOW_SECONDS", 60.0)


@pytest.fixture
def count_scrypt(monkeypatch):
    calls: list[int] = []
    real = svc._verify_hash

    def counting(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(svc, "_verify_hash", counting)
    return calls


def _mutated(n: int) -> str:
    return KEY[:-4] + f"{n:04d}"


@pytest.mark.anyio
async def test_mutated_tails_stop_running_scrypt(budget, count_scrypt):
    stored = _hash(KEY)
    for n in range(10):
        assert not await svc._verify_presented_key(PEPPER, stored, _mutated(n))
    assert len(count_scrypt) == 3


@pytest.mark.anyio
async def test_cached_real_key_passes_while_budget_is_spent(budget, count_scrypt):
    stored = _hash(KEY)
    assert await svc._verify_presented_key(PEPPER, stored, KEY)
    for n in range(5):
        await svc._verify_presented_key(PEPPER, stored, _mutated(n))
    assert await svc._verify_presented_key(PEPPER, stored, KEY)


@pytest.mark.anyio
async def test_budget_is_per_row(budget, count_scrypt):
    a, b = _hash(KEY), _hash(KEY)
    for n in range(5):
        await svc._verify_presented_key(PEPPER, a, _mutated(n))
    count_scrypt.clear()
    assert await svc._verify_presented_key(PEPPER, b, KEY)
    assert len(count_scrypt) == 1


@pytest.mark.anyio
async def test_window_expiry_restores_scrypt(budget, count_scrypt, monkeypatch):
    stored = _hash(KEY)
    now = [1000.0]
    monkeypatch.setattr(svc.time, "monotonic", lambda: now[0])
    for n in range(3):
        await svc._verify_presented_key(PEPPER, stored, _mutated(n))
    assert not await svc._verify_presented_key(PEPPER, stored, KEY)
    now[0] += 61
    assert await svc._verify_presented_key(PEPPER, stored, KEY)


@pytest.mark.anyio
async def test_zero_turns_budget_off(monkeypatch, count_scrypt):
    monkeypatch.setattr(get_settings(), "API_KEY_VERIFY_FAILURES_PER_WINDOW", 0)
    stored = _hash(KEY)
    for n in range(6):
        await svc._verify_presented_key(PEPPER, stored, _mutated(n))
    assert len(count_scrypt) == 6


@pytest.mark.anyio
async def test_disabled_budget_stores_no_failures(monkeypatch):
    monkeypatch.setattr(get_settings(), "API_KEY_VERIFY_FAILURES_PER_WINDOW", 0)
    svc.clear_verified_key_cache()
    stored = _hash(KEY)
    for n in range(3):
        await svc._verify_presented_key(PEPPER, stored, _mutated(n))
    assert not svc._failed_verifies._failures


@pytest.mark.anyio
async def test_key_in_use_survives_its_cache_ttl_while_budget_is_spent(
    budget, count_scrypt, monkeypatch
):
    stored = _hash(KEY)
    now = [1000.0]
    monkeypatch.setattr(svc.time, "monotonic", lambda: now[0])
    assert await svc._verify_presented_key(PEPPER, stored, KEY)
    now[0] += svc._verified_keys._ttl - 1
    for n in range(3):
        await svc._verify_presented_key(PEPPER, stored, _mutated(n))
    now[0] += 2  # the cache entry has expired, the failures have not
    ran = len(count_scrypt)
    assert await svc._verify_presented_key(PEPPER, stored, KEY)
    assert not await svc._verify_presented_key(PEPPER, stored, _mutated(99))
    other_pepper = secrets.token_bytes(32)
    assert not await svc._verify_presented_key(other_pepper, stored, KEY)
    assert len(count_scrypt) == ran


@pytest.mark.anyio
async def test_expired_entry_runs_scrypt_again_while_budget_remains(
    budget, count_scrypt, monkeypatch
):
    stored = _hash(KEY)
    now = [1000.0]
    monkeypatch.setattr(svc.time, "monotonic", lambda: now[0])
    assert await svc._verify_presented_key(PEPPER, stored, KEY)
    now[0] += svc._verified_keys._ttl + 1
    assert await svc._verify_presented_key(PEPPER, stored, KEY)
    assert len(count_scrypt) == 2


@pytest.mark.anyio
async def test_repeating_one_wrong_key_spends_one_failure(budget, count_scrypt):
    stored = _hash(KEY)
    for _ in range(10):
        assert not await svc._verify_presented_key(PEPPER, stored, KEY[:-1])
    assert len(count_scrypt) == 1
    assert await svc._verify_presented_key(PEPPER, stored, KEY)


@pytest.mark.anyio
async def test_key_in_use_is_not_evicted_while_budget_is_spent(
    budget, count_scrypt, monkeypatch
):
    monkeypatch.setattr(svc, "_verified_keys", svc._VerifiedKeyCache(max_entries=2))
    now = [1000.0]
    monkeypatch.setattr(svc.time, "monotonic", lambda: now[0])
    stored = _hash(KEY)
    assert await svc._verify_presented_key(PEPPER, stored, KEY)
    now[0] += svc._verified_keys._ttl + 1
    for n in range(3):
        await svc._verify_presented_key(PEPPER, stored, _mutated(n))
    for other in ("h1", "h2", "h3"):
        assert await svc._verify_presented_key(PEPPER, stored, KEY)
        svc._verified_keys.remember(other, PEPPER, other)


@pytest.mark.anyio
async def test_verified_key_recovers_from_a_failed_scrypt_run(budget, monkeypatch):
    stored = _hash(KEY)
    now = [1000.0]
    monkeypatch.setattr(svc.time, "monotonic", lambda: now[0])
    assert await svc._verify_presented_key(PEPPER, stored, KEY)
    now[0] += svc._verified_keys._ttl + 1
    with monkeypatch.context() as broken:
        # _verify_hash reports a scrypt error, such as malloc failure, as False.
        broken.setattr(svc, "_verify_hash", lambda *args: False)
        assert not await svc._verify_presented_key(PEPPER, stored, KEY)
    assert await svc._verify_presented_key(PEPPER, stored, KEY)


@pytest.mark.anyio
async def test_exhausted_warning_names_the_key_row(budget, caplog):
    stored = _hash(KEY)
    for n in range(4):
        await svc._verify_presented_key(PEPPER, stored, _mutated(n), key_id="key-1")
    assert "api_key_verify_failure_budget_exhausted key_id=key-1" in caplog.text
    assert _mutated(3) not in caplog.text
