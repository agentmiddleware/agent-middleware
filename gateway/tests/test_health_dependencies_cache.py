"""The public /health/dependencies report is reused for a short TTL.

The route is unauthenticated and each build probes Postgres, Redis, the
signing key and the dispatch-attempt summary, so the probe rate must not
follow the anonymous request rate.
"""

from __future__ import annotations

import asyncio

import pytest
from httpx import ASGITransport, AsyncClient

from app.core import health as health_module
from app.core.config import get_settings
from app import main as main_module
from app.main import app


@pytest.fixture
async def client(clean_database):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture
def count_builds(monkeypatch):
    calls = {"n": 0}
    real = health_module.gather_dependency_report

    async def counting(only=None):
        calls["n"] += 1
        return await real(only=only)

    monkeypatch.setattr(health_module, "gather_dependency_report", counting)
    # The proof-surface branch of the route calls the name main imported.
    monkeypatch.setattr(main_module, "gather_dependency_report", counting)
    return calls


@pytest.fixture
def cache_seconds(monkeypatch):
    def set_ttl(value: float) -> None:
        monkeypatch.setattr(get_settings(), "HEALTH_DEPENDENCIES_CACHE_SECONDS", value)

    return set_ttl


@pytest.mark.anyio
async def test_repeat_requests_within_ttl_probe_once(
    client, count_builds, cache_seconds
):
    cache_seconds(60)
    first = await client.get("/health/dependencies")
    for _ in range(5):
        again = await client.get("/health/dependencies")
        assert again.status_code == 200
        assert again.json() == first.json()
    assert count_builds["n"] == 1


@pytest.mark.anyio
async def test_concurrent_requests_share_one_build(client, count_builds, cache_seconds):
    cache_seconds(60)
    responses = await asyncio.gather(
        *(client.get("/health/dependencies") for _ in range(20))
    )
    assert all(r.status_code == 200 for r in responses)
    assert count_builds["n"] == 1


@pytest.mark.anyio
async def test_expired_cache_probes_again(
    client, count_builds, cache_seconds, monkeypatch
):
    cache_seconds(10)
    now = {"t": 1000.0}
    monkeypatch.setattr(health_module.time, "monotonic", lambda: now["t"])
    await client.get("/health/dependencies")
    now["t"] += 9.9
    await client.get("/health/dependencies")
    assert count_builds["n"] == 1
    now["t"] += 0.2
    await client.get("/health/dependencies")
    assert count_builds["n"] == 2


@pytest.mark.anyio
async def test_zero_ttl_probes_every_request(client, count_builds, cache_seconds):
    cache_seconds(0)
    for _ in range(3):
        await client.get("/health/dependencies")
    assert count_builds["n"] == 3


@pytest.mark.anyio
async def test_proof_surface_report_is_not_cached(
    client, count_builds, cache_seconds, monkeypatch
):
    cache_seconds(60)
    monkeypatch.setattr(get_settings(), "ENABLE_PROOF_SURFACES", True)
    for _ in range(2):
        await client.get("/health/dependencies")
    assert count_builds["n"] == 2
