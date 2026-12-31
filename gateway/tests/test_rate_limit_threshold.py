"""Documented rate-limit threshold: 120/min, 429 on the 121st request.

A 40-request burst drawing zero 429s is the intended posture, not a missing
limiter. Auth-gated paths are counted. Discovery/docs/health are exempt.
"""

from __future__ import annotations

import asyncio
import time

import pytest
from fastapi import Depends, FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.routing import Route

from app.core.auth import CREDENTIAL_REJECTED_HEADER, AuthContext, get_auth_context
from app.core.config import get_settings
from app.core.rate_limiter import (
    _MEMORY_BUCKET_SWEEP_THRESHOLD,
    RateLimitMiddleware,
    _preauth_global_bucket,
    rate_limit_discovery,
)


@pytest.fixture
def accepted_keys(monkeypatch):
    """Env keys the real auth dependency accepts, one per simulated caller."""
    keys = [f"accepted-key-{index:03d}" for index in range(64)]
    monkeypatch.setenv("VALID_API_KEYS", ",".join(keys))
    get_settings.cache_clear()
    try:
        yield keys
    finally:
        get_settings.cache_clear()


def _governed_app() -> FastAPI:
    """Routes behind the real auth dependency, and routes with none at all."""
    api = FastAPI()

    @api.get("/v1/wallets")
    async def _wallets(auth: AuthContext = Depends(get_auth_context)):
        return {"source": auth.source}

    @api.get("/v1/wallets/denied")
    async def _denied(auth: AuthContext = Depends(get_auth_context)):
        # Authenticated, then refused on scope — the governed-loop denial.
        raise HTTPException(status_code=403, detail={"error": "insufficient_scope"})

    @api.get("/v1/discover")
    async def _discover():
        return {"public": True}

    return api


def test_discovery_payload_matches_the_documented_120_default(monkeypatch) -> None:
    from app.core import rate_limiter as rate_limiter_module

    fake = type(
        "Settings",
        (),
        {
            "RATE_LIMIT_PER_MINUTE": 120,
            "RATE_LIMIT_ANONYMOUS_GLOBAL_MULTIPLIER": 20,
            "RATE_LIMIT_REJECTED_GLOBAL_MULTIPLIER": 10,
            "REDIS_URL": "",
        },
    )()
    monkeypatch.setattr(rate_limiter_module, "get_settings", lambda: fake)

    payload = rate_limit_discovery()
    assert payload["requests_per_minute"] == 120
    assert payload["window_seconds"] == 60
    assert payload["burst_allowance"] == 0
    assert payload["unauthenticated_scope"] == "per_client_anonymous_bucket"
    assert payload["unauthenticated_global_multiplier"] == 20
    assert payload["rejected_credentials_global_multiplier"] == 10


@pytest.mark.anyio
async def test_forty_requests_do_not_429_at_the_documented_120_limit() -> None:
    """Reviewer burst of 40 against an auth-gated path: remaining drops, no 429."""

    async def ok(_request):
        return PlainTextResponse("ok")

    starlette_app = Starlette(routes=[Route("/v1/wallets", ok)])
    limited = RateLimitMiddleware(starlette_app, requests_per_minute=120)
    transport = ASGITransport(app=limited)
    async with AsyncClient(transport=transport, base_url="http://test") as http:
        responses = [
            await http.get("/v1/wallets", headers={"X-API-Key": "reviewer-key"})
            for _ in range(40)
        ]

    assert all(response.status_code == 200 for response in responses)
    assert responses[0].headers["X-RateLimit-Limit"] == "120"
    assert responses[0].headers["X-RateLimit-Remaining"] == "119"
    assert responses[-1].headers["X-RateLimit-Remaining"] == "80"


@pytest.mark.anyio
async def test_one_hundred_twenty_first_request_returns_429() -> None:
    async def ok(_request):
        return PlainTextResponse("ok")

    starlette_app = Starlette(routes=[Route("/v1/wallets", ok)])
    limited = RateLimitMiddleware(starlette_app, requests_per_minute=120)
    transport = ASGITransport(app=limited)
    async with AsyncClient(transport=transport, base_url="http://test") as http:
        statuses = [
            (
                await http.get("/v1/wallets", headers={"X-API-Key": "reviewer-key"})
            ).status_code
            for _ in range(121)
        ]

    assert statuses[:120] == [200] * 120
    assert statuses[120] == 429


@pytest.mark.anyio
async def test_auth_gated_401_is_still_counted() -> None:
    """Failing auth does not skip the limiter; the bucket is the key value."""

    async def deny(_request):
        return PlainTextResponse("no", status_code=401)

    starlette_app = Starlette(routes=[Route("/v1/wallets", deny)])
    limited = RateLimitMiddleware(starlette_app, requests_per_minute=2)
    transport = ASGITransport(app=limited)
    async with AsyncClient(transport=transport, base_url="http://test") as http:
        first = await http.get("/v1/wallets", headers={"X-API-Key": "reviewer-key"})
        second = await http.get("/v1/wallets", headers={"X-API-Key": "reviewer-key"})
        third = await http.get("/v1/wallets", headers={"X-API-Key": "reviewer-key"})

    assert first.status_code == 401
    assert second.status_code == 401
    assert third.status_code == 429
    assert first.headers["X-RateLimit-Limit"] == "2"


def test_root_and_discover_publish_the_same_rate_limits() -> None:
    from fastapi.testclient import TestClient as FastAPITestClient

    from app.main import app

    client = FastAPITestClient(app)
    published = client.get("/").json()["rate_limits"]
    assert published == client.get("/v1/discover").json()["rate_limits"]
    assert published == rate_limit_discovery()


@pytest.mark.anyio
async def test_rotating_invalid_keys_share_one_bounded_budget() -> None:
    """A fresh invalid X-API-Key per request must not mint a fresh budget.

    The per-key bucket is chosen from a caller-supplied header before the key
    is verified, so rejected credentials are charged to one shared per-client
    bucket at ten times the per-key limit. Every request below carries a
    distinct key value and would otherwise get its own budget forever.
    """

    async def deny(_request):
        return PlainTextResponse("no", status_code=401)

    starlette_app = Starlette(routes=[Route("/v1/wallets", deny)])
    limited = RateLimitMiddleware(starlette_app, requests_per_minute=2)
    ceiling = limited.preauth_limit
    assert ceiling == 20

    transport = ASGITransport(app=limited)
    async with AsyncClient(transport=transport, base_url="http://test") as http:
        statuses = [
            (
                await http.get(
                    "/v1/wallets",
                    headers={"X-API-Key": f"invalid-key-{index}"},
                )
            ).status_code
            for index in range(ceiling + 1)
        ]

    assert statuses[:ceiling] == [401] * ceiling
    assert statuses[ceiling] == 429


@pytest.mark.anyio
async def test_accepted_credentials_never_touch_the_shared_bucket(
    accepted_keys,
) -> None:
    """The shared bucket bounds unaccepted credentials only, not real traffic.

    Acceptance is what the auth dependency says, not what the status code
    implies: these keys go through the real ``get_auth_context``.
    """

    limited = RateLimitMiddleware(_governed_app(), requests_per_minute=2)
    assert limited.preauth_limit + 5 <= len(accepted_keys)

    transport = ASGITransport(app=limited)
    async with AsyncClient(transport=transport, base_url="http://test") as http:
        statuses = [
            (
                await http.get(
                    "/v1/wallets",
                    headers={"X-API-Key": accepted_keys[index]},
                )
            ).status_code
            for index in range(limited.preauth_limit + 5)
        ]

    assert statuses == [200] * len(statuses)


@pytest.mark.anyio
async def test_accepted_credentials_hand_their_reservation_back() -> None:
    """A reservation is taken before the request and returned unless refused."""

    limited = RateLimitMiddleware(Starlette(routes=[]), requests_per_minute=2)
    bucket = "probe-bucket"
    now = time.time()

    for _ in range(limited.preauth_limit + 5):
        exhausted, _reset, in_memory = await limited._reserve_counted(
            bucket, now, limited.preauth_limit
        )
        assert exhausted is False
        await limited._release(bucket, now, force_memory=in_memory)

    assert limited._requests.get(bucket) in (None, [])

    for _ in range(limited.preauth_limit):
        exhausted, _reset, _ = await limited._reserve_counted(
            bucket, now, limited.preauth_limit
        )
        assert exhausted is False
    exhausted, reset_in, _ = await limited._reserve_counted(
        bucket, now, limited.preauth_limit
    )
    assert exhausted is True
    assert reset_in >= 1


@pytest.mark.anyio
async def test_rejected_credential_403_is_charged() -> None:
    """An unknown API key is refused with 403, not 401 — count it either way.

    ``get_auth_context`` answers a well-formed but unknown key with 403, which
    is exactly what a key-rotating caller sends. The app marks those as
    authentication failures; the limiter charges them and strips the marker.
    """

    async def deny(_request):
        return PlainTextResponse(
            "no",
            status_code=403,
            headers={CREDENTIAL_REJECTED_HEADER: "1"},
        )

    starlette_app = Starlette(routes=[Route("/v1/wallets", deny)])
    limited = RateLimitMiddleware(starlette_app, requests_per_minute=2)
    ceiling = limited.preauth_limit

    transport = ASGITransport(app=limited)
    async with AsyncClient(transport=transport, base_url="http://test") as http:
        responses = [
            await http.get(
                "/v1/wallets",
                headers={"X-API-Key": f"unknown-key-{index}"},
            )
            for index in range(ceiling + 1)
        ]

    assert [r.status_code for r in responses[:ceiling]] == [403] * ceiling
    assert responses[ceiling].status_code == 429
    # The marker is internal: it must not reach the caller.
    assert CREDENTIAL_REJECTED_HEADER.lower() not in responses[0].headers


@pytest.mark.anyio
async def test_authorization_403_is_not_charged(accepted_keys) -> None:
    """A denial is ordinary governed traffic, not a credential rejection.

    An authenticated caller refused on scope (``wallet_access_denied``,
    ``insufficient_scope``) carries no marker, so its denials must not spend
    the shared abuse budget that co-located callers depend on.
    """

    limited = RateLimitMiddleware(_governed_app(), requests_per_minute=2)

    transport = ASGITransport(app=limited)
    async with AsyncClient(transport=transport, base_url="http://test") as http:
        responses = [
            await http.get(
                "/v1/wallets/denied",
                headers={"X-API-Key": accepted_keys[index]},
            )
            for index in range(limited.preauth_limit + 5)
        ]

    assert [r.status_code for r in responses] == [403] * len(responses)
    assert responses[0].json()["detail"]["error"] == "insufficient_scope"


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("path", "answered"),
    [
        # A public route that never authenticates.
        ("/v1/discover", 200),
        # No route at all: nothing runs that could look at the key.
        ("/v1/no-such-route", 404),
    ],
)
async def test_rotating_keys_where_nothing_authenticates_is_bounded(
    path, answered
) -> None:
    """Inventing an X-API-Key per request must not mint a budget per request.

    The per-key bucket is picked from the header before anything verifies it.
    On a route that never authenticates nothing ever refuses the key either,
    so a ceiling that only charged refused credentials let a single client
    send ``limit`` requests per invented value, without bound. Only an
    accepted credential hands its shared reservation back.
    """

    limited = RateLimitMiddleware(_governed_app(), requests_per_minute=2)
    ceiling = limited.preauth_limit

    transport = ASGITransport(app=limited)
    async with AsyncClient(transport=transport, base_url="http://test") as http:
        responses = [
            await http.get(path, headers={"X-API-Key": f"invented-key-{index}"})
            for index in range(ceiling + 1)
        ]

    assert [r.status_code for r in responses[:ceiling]] == [answered] * ceiling
    assert responses[ceiling].status_code == 429
    assert "does not reset it" in responses[ceiling].json()["detail"]["message"]


@pytest.mark.anyio
async def test_accepted_key_is_not_charged_for_unauthenticated_neighbours(
    accepted_keys,
) -> None:
    """Accepted traffic interleaved with invented keys keeps its own budget.

    The invented keys spend the client's shared bucket; the accepted key's
    requests hand theirs back, so they are only ever bounded by its own
    per-key limit.
    """

    limited = RateLimitMiddleware(_governed_app(), requests_per_minute=3)
    ceiling = limited.preauth_limit

    transport = ASGITransport(app=limited)
    async with AsyncClient(transport=transport, base_url="http://test") as http:
        accepted = []
        for index in range(ceiling - 1):
            invented = await http.get(
                "/v1/discover", headers={"X-API-Key": f"invented-key-{index}"}
            )
            assert invented.status_code == 200
            if index < 3:
                accepted.append(
                    await http.get(
                        "/v1/wallets", headers={"X-API-Key": accepted_keys[0]}
                    )
                )
        last_invented = await http.get(
            "/v1/discover", headers={"X-API-Key": "invented-key-last"}
        )
        over_budget = await http.get(
            "/v1/discover", headers={"X-API-Key": "invented-key-over"}
        )

    assert [r.status_code for r in accepted] == [200, 200, 200]
    assert last_invented.status_code == 200
    assert over_budget.status_code == 429


class _HandlerBug(Exception):
    """An unhandled error raised by the app after the limiter let it in."""


@pytest.mark.anyio
async def test_a_request_that_raises_is_held_to_the_same_rule(accepted_keys) -> None:
    """An unhandled error must not hand an unaccepted request's budget back.

    In the real stack nothing between the routes and the limiter turns an
    unhandled exception into a response, so it propagates out of
    ``call_next``. Releasing the reservation on that exit would give a caller
    who can make a public route fail one free request per invented key.
    Accepted credentials still hand theirs back, error or not.
    """

    async def app(scope, receive, send):
        presented = Request(scope).headers.get("X-API-Key", "")
        if presented in accepted_keys:
            await get_auth_context(api_key=presented)
        raise _HandlerBug("unhandled")

    limited = RateLimitMiddleware(app, requests_per_minute=2)
    ceiling = limited.preauth_limit
    assert ceiling + 5 <= len(accepted_keys)

    transport = ASGITransport(app=limited)
    async with AsyncClient(transport=transport, base_url="http://test") as http:
        for index in range(ceiling + 5):
            with pytest.raises(_HandlerBug):
                await http.get(
                    "/v1/wallets", headers={"X-API-Key": accepted_keys[index]}
                )
        for index in range(ceiling):
            with pytest.raises(_HandlerBug):
                await http.get(
                    "/v1/discover", headers={"X-API-Key": f"invented-key-{index}"}
                )
        over_budget = await http.get(
            "/v1/discover", headers={"X-API-Key": "invented-key-over"}
        )

    assert over_budget.status_code == 429


@pytest.mark.anyio
async def test_raw_api_key_never_names_a_limiter_bucket() -> None:
    """Bucket names become Redis key names, so a live key must not be one.

    Anyone who can list the limiter's Redis keys (``KEYS rate_limit:*``)
    would otherwise read every API key that called in the last minute. A
    digest still gives each distinct value its own bucket.
    """

    secret = "b2a_live-secret-that-must-never-reach-redis"
    seen: list[str] = []

    class _RecordingRedis:
        def __init__(self) -> None:
            self.counts: dict[str, int] = {}

        async def incr(self, key: str) -> int:
            seen.append(key)
            self.counts[key] = self.counts.get(key, 0) + 1
            return self.counts[key]

        async def expire(self, key: str, _seconds: int) -> bool:
            return True

        async def decr(self, key: str) -> int:
            self.counts[key] = self.counts.get(key, 0) - 1
            return self.counts[key]

        async def delete(self, key: str) -> int:
            self.counts.pop(key, None)
            return 1

    fake = _RecordingRedis()

    async def _fake_redis():
        return fake

    async def ok(_request):
        return PlainTextResponse("ok")

    app = Starlette(routes=[Route("/v1/wallets", ok)])
    shared = RateLimitMiddleware(app, requests_per_minute=2)
    shared._get_redis = _fake_redis
    in_memory = RateLimitMiddleware(app, requests_per_minute=2)
    in_memory._redis_url = ""

    for limited in (shared, in_memory):
        transport = ASGITransport(app=limited)
        async with AsyncClient(transport=transport, base_url="http://test") as http:
            statuses = [
                (
                    await http.get("/v1/wallets", headers={"X-API-Key": secret})
                ).status_code
                for _ in range(3)
            ]
            other = await http.get(
                "/v1/wallets", headers={"X-API-Key": f"{secret}-other"}
            )
        # Still one bucket per distinct key value.
        assert statuses == [200, 200, 429]
        assert other.status_code == 200

    assert seen
    assert not any(secret in key for key in seen)
    assert not any(secret in key for key in in_memory._requests)
    # Stored key hashes are salted per row, so they cannot appear here; the
    # non-secret lookup id of the key must not leak into bucket names either.
    from app.services.api_key_service import api_key_lookup_id

    assert not any(api_key_lookup_id(secret) in key for key in seen)


@pytest.mark.anyio
async def test_the_real_unknown_key_path_is_bounded() -> None:
    """End to end through the actual dependency, not a stub that returns 401."""

    from fastapi import Depends, FastAPI

    from app.core.auth import get_auth_context

    api = FastAPI()

    @api.get("/v1/wallets")
    async def _wallets(auth=Depends(get_auth_context)):  # pragma: no cover - denied
        return {"ok": True}

    limited = RateLimitMiddleware(api, requests_per_minute=2)
    ceiling = limited.preauth_limit

    transport = ASGITransport(app=limited)
    async with AsyncClient(transport=transport, base_url="http://test") as http:
        responses = [
            await http.get(
                "/v1/wallets",
                headers={"X-API-Key": f"unknown-but-well-formed-{index}"},
            )
            for index in range(ceiling + 1)
        ]

    assert responses[0].status_code == 403
    assert responses[0].json()["detail"]["error"] == "invalid_api_key"
    assert CREDENTIAL_REJECTED_HEADER.lower() not in responses[0].headers
    assert responses[ceiling].status_code == 429


@pytest.mark.anyio
async def test_concurrent_rejections_cannot_exceed_the_ceiling() -> None:
    """The budget is reserved before the request, not charged after it.

    Reading the bucket and charging it after the response would let every
    request already in flight pass the same read, so a caller with enough
    concurrency would walk straight past the ceiling.
    """

    entered = 0
    gate = asyncio.Event()

    async def slow_deny(_request):
        nonlocal entered
        entered += 1
        await gate.wait()
        return PlainTextResponse("no", status_code=401)

    starlette_app = Starlette(routes=[Route("/v1/wallets", slow_deny)])
    limited = RateLimitMiddleware(starlette_app, requests_per_minute=1)
    ceiling = limited.preauth_limit
    attempts = ceiling + 5

    transport = ASGITransport(app=limited)
    async with AsyncClient(transport=transport, base_url="http://test") as http:
        tasks = [
            asyncio.create_task(
                http.get("/v1/wallets", headers={"X-API-Key": f"distinct-key-{index}"})
            )
            for index in range(attempts)
        ]
        for _ in range(500):
            await asyncio.sleep(0)
            if entered + sum(task.done() for task in tasks) >= attempts:
                break
        gate.set()
        responses = await asyncio.gather(*tasks)

    assert entered == ceiling
    assert sum(r.status_code == 429 for r in responses) == attempts - ceiling


@pytest.mark.anyio
async def test_expired_in_memory_buckets_are_swept() -> None:
    """Rotating key values must not leave a list behind per value forever."""

    async def ok(_request):
        return PlainTextResponse("ok")

    limited = RateLimitMiddleware(Starlette(routes=[Route("/v1/w", ok)]))
    stale = time.time() - 3600
    for index in range(_MEMORY_BUCKET_SWEEP_THRESHOLD + 1):
        limited._requests[f"rotated-key-{index}"] = [stale]

    await limited._check_limit_in_memory("live-key", time.time())

    assert list(limited._requests) == ["live-key"]


def test_published_window_does_not_claim_one_backend_s_algorithm() -> None:
    """Redis counts a fixed window; the in-memory fallback counts a rolling one."""

    payload = rate_limit_discovery()
    assert payload["window_seconds"] == 60
    assert payload["window_accounting"] == (
        "fixed_window_shared_rolling_window_in_memory"
    )
    assert payload["rejected_credentials_scope"] == "shared_per_client_bucket"


@pytest.mark.anyio
async def test_bucket_key_is_canonicalized_like_auth() -> None:
    """``"key"`` and ``"key "`` are one credential to auth, so one bucket here.

    The limiter used the raw header as the bucket key while auth strips it, so
    a caller could sidestep the per-key limit by varying trailing whitespace.
    """

    async def ok(_request):
        return PlainTextResponse("ok")

    starlette_app = Starlette(routes=[Route("/v1/wallets", ok)])
    limited = RateLimitMiddleware(starlette_app, requests_per_minute=2)

    transport = ASGITransport(app=limited)
    async with AsyncClient(transport=transport, base_url="http://test") as http:
        first = await http.get("/v1/wallets", headers={"X-API-Key": "same-key"})
        second = await http.get("/v1/wallets", headers={"X-API-Key": "same-key "})
        third = await http.get("/v1/wallets", headers={"X-API-Key": " same-key"})

    assert first.status_code == 200
    assert second.status_code == 200
    assert third.status_code == 429


async def _status_for(
    app, path: str, *, api_key: str | None = None, client: str = "127.0.0.1"
) -> int:
    """Drive one raw ASGI request with an already decoded routing path."""
    seen: list[int] = []
    headers = [(b"host", b"test")]
    if api_key is not None:
        headers.append((b"x-api-key", api_key.encode("ascii")))
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.replace("?", "%3F").replace("#", "%23").encode("ascii"),
        "query_string": b"",
        "headers": headers,
        "client": (client, 5000),
        "server": ("test", 80),
    }

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        if message["type"] == "http.response.start":
            seen.append(message["status"])

    await app(scope, receive, send)
    return seen[0]


@pytest.mark.anyio
@pytest.mark.parametrize(
    "path",
    [
        "/health?other",
        "/health#other",
        "/docs?other",
        "/docs#other",
        "/docs/concepts/request-keys?other",
    ],
)
async def test_encoded_delimiter_in_path_does_not_skip_limit(path: str) -> None:
    """The decoded router path is different from the exempt route."""

    async def ok(scope, receive, send):
        await PlainTextResponse("ok")(scope, receive, send)

    limited = RateLimitMiddleware(ok, requests_per_minute=1)
    # Stay on the in-memory counter. This probe must not open a Redis client.
    limited._redis_url = ""

    assert await _status_for(limited, path) == 200
    assert await _status_for(limited, path) == 429


@pytest.mark.anyio
@pytest.mark.parametrize("path", ["/health", "/docs", "/docs/concepts/request-keys"])
async def test_actual_health_and_docs_paths_stay_exempt(path: str) -> None:
    async def ok(scope, receive, send):
        await PlainTextResponse("ok")(scope, receive, send)

    exempt = RateLimitMiddleware(ok, requests_per_minute=1)
    exempt._redis_url = ""
    assert await _status_for(exempt, path) == 200
    assert await _status_for(exempt, path) == 200


@pytest.mark.anyio
@pytest.mark.parametrize("path", ["/mcp/public?other", "/mcp/public#other"])
async def test_encoded_delimiter_does_not_use_public_mcp_bucket(path: str) -> None:
    async def ok(scope, receive, send):
        await PlainTextResponse("ok")(scope, receive, send)

    limited = RateLimitMiddleware(ok, requests_per_minute=1)
    limited._redis_url = ""
    assert await _status_for(limited, path, api_key="first-key") == 200
    assert await _status_for(limited, path, api_key="second-key") == 200
    assert not any("route:mcp-public" in key for key in limited._requests)

    public = RateLimitMiddleware(ok, requests_per_minute=1)
    public._redis_url = ""
    assert await _status_for(public, "/mcp/public", api_key="first-key") == 200
    assert await _status_for(public, "/mcp/public", api_key="second-key") == 429


# --- Anonymous bucket isolation (PLAT-1) ------------------------------------

_PUBLIC_PATHS = (
    "/v1/discover",
    "/.well-known/trust-keys.json",
    "/health/ready",
    "/health/dependencies",
)


async def _public_asgi(scope, receive, send):
    await PlainTextResponse("ok")(scope, receive, send)


def _anonymous_limiter(limit: int = 3) -> RateLimitMiddleware:
    limiter = RateLimitMiddleware(_public_asgi, requests_per_minute=limit)
    limiter._redis_url = ""  # in-memory counter; no Redis client is opened
    return limiter


@pytest.mark.anyio
async def test_one_anonymous_client_cannot_starve_other_clients() -> None:
    limiter = _anonymous_limiter(3)
    seq_a = [
        await _status_for(limiter, "/v1/discover", client="203.0.113.1")
        for _ in range(4)
    ]
    assert seq_a == [200, 200, 200, 429]
    for path in ("/v1/discover", "/.well-known/trust-keys.json", "/health/ready"):
        assert await _status_for(limiter, path, client="203.0.113.2") == 200
    # The first client stays limited on the paths it exhausted.
    assert (
        await _status_for(limiter, "/.well-known/trust-keys.json", client="203.0.113.1")
        == 429
    )
    # /health stays exempt.
    assert await _status_for(limiter, "/health", client="203.0.113.1") == 200


@pytest.mark.anyio
async def test_anonymous_global_backstop_limits_a_distributed_flood() -> None:
    limiter = _anonymous_limiter(2)  # backstop = 2 * 20 = 40
    statuses = [
        await _status_for(limiter, "/v1/discover", client=f"198.51.100.{index}")
        for index in range(1, 61)
    ]
    assert statuses[:40] == [200] * 40
    assert statuses[40:] == [429] * 20
    # A caller with a key is not charged to the anonymous backstop.
    assert await _status_for(limiter, "/v1/wallets", api_key="paid-key") == 200


@pytest.mark.anyio
async def test_anonymous_backstop_multiplier_is_configurable(monkeypatch) -> None:
    from app.core import rate_limiter as rate_limiter_module

    monkeypatch.setattr(
        rate_limiter_module.settings, "RATE_LIMIT_ANONYMOUS_GLOBAL_MULTIPLIER", 2
    )
    limiter = _anonymous_limiter(2)  # backstop = 4
    statuses = [
        await _status_for(limiter, "/v1/discover", client=f"198.51.100.{index}")
        for index in range(1, 7)
    ]
    assert statuses == [200, 200, 200, 200, 429, 429]


@pytest.mark.anyio
async def test_readiness_has_its_own_budget() -> None:
    limiter = _anonymous_limiter(3)
    client = "203.0.113.9"
    for _ in range(3):
        assert await _status_for(limiter, "/v1/discover", client=client) == 200
    assert await _status_for(limiter, "/v1/discover", client=client) == 429
    # The same address still gets readiness, from its own bucket.
    assert await _status_for(limiter, "/health/ready", client=client) == 200
    # Readiness is limited, not exempt, and a key header does not buy more.
    assert await _status_for(limiter, "/health/ready", client=client) == 200
    assert await _status_for(limiter, "/health/ready", client=client) == 200
    assert await _status_for(limiter, "/health/ready", client=client) == 429
    assert (
        await _status_for(limiter, "/health/ready", api_key="k", client=client) == 429
    )
    # Readiness traffic did not spend the anonymous discovery budget of others.
    assert await _status_for(limiter, "/v1/discover", client="203.0.113.10") == 200


@pytest.mark.anyio
async def test_health_dependencies_remains_rate_limited() -> None:
    limiter = _anonymous_limiter(2)
    client = "203.0.113.20"
    statuses = [
        await _status_for(limiter, "/health/dependencies", client=client)
        for _ in range(3)
    ]
    assert statuses == [200, 200, 429]
    # Another client keeps its own budget.
    assert (
        await _status_for(limiter, "/health/dependencies", client="203.0.113.21") == 200
    )


@pytest.mark.anyio
async def test_keyed_callers_are_unaffected_by_an_anonymous_flood(
    accepted_keys,
) -> None:
    """Accepted keys go through the real auth dependency, not a stub."""
    limiter = RateLimitMiddleware(_governed_app(), requests_per_minute=2)
    limiter._redis_url = ""
    transport = ASGITransport(app=limiter)
    async with AsyncClient(transport=transport, base_url="http://test") as http:
        # Spread over many addresses until the anonymous backstop (2 * 20) trips.
        statuses = []
        for index in range(45):
            scope_client = f"198.51.100.{index + 1}"
            statuses.append(
                await _status_for(limiter, "/v1/discover", client=scope_client)
            )
        assert statuses[:40] == [200] * 40
        assert statuses[40:] == [429] * 5
        # A new anonymous client is refused by the backstop...
        assert (
            await _status_for(limiter, "/v1/discover", client="198.51.100.200") == 429
        )
        # ...while accepted keys still authenticate and are served.
        for key in accepted_keys[:3]:
            response = await http.get("/v1/wallets", headers={"X-API-Key": key})
            assert response.status_code == 200
            assert response.json() == {"source": "env"}


@pytest.mark.anyio
async def test_backends_share_bucket_names_and_redis_keys_are_namespaced(
    monkeypatch,
) -> None:
    from app.core import rate_limiter as rate_limiter_module

    monkeypatch.setattr(rate_limiter_module.settings, "STATE_NAMESPACE", "ns_a")
    monkeypatch.setattr(rate_limiter_module.settings, "PUBLIC_URL", "https://a.test")

    seen: list[str] = []

    class _RecordingRedis:
        def __init__(self) -> None:
            self.counts: dict[str, int] = {}

        async def incr(self, key: str) -> int:
            seen.append(key)
            self.counts[key] = self.counts.get(key, 0) + 1
            return self.counts[key]

        async def expire(self, key: str, _seconds: int) -> bool:
            return True

        async def decr(self, key: str) -> int:
            self.counts[key] = self.counts.get(key, 0) - 1
            return self.counts[key]

        async def delete(self, key: str) -> int:
            self.counts.pop(key, None)
            return 1

    fake = _RecordingRedis()

    async def _fake_redis():
        return fake

    shared = RateLimitMiddleware(_public_asgi, requests_per_minute=5)
    shared._get_redis = _fake_redis
    in_memory = _anonymous_limiter(5)

    requests = [
        ("/v1/discover", None),
        ("/health/ready", None),
        ("/v1/wallets", "namespaced-key"),
    ]
    for limiter in (shared, in_memory):
        for path, key in requests:
            assert (
                await _status_for(limiter, path, api_key=key, client="192.0.2.5") == 200
            )

    prefix = "ns_a:https://a.test:"
    redis_buckets = {
        key.removeprefix("rate_limit:").rsplit(":", 1)[0]
        for key in seen
        if not key.startswith(f"rate_limit:{prefix}preauth")
    }
    memory_buckets = {
        key for key in in_memory._requests if not key.startswith(f"{prefix}preauth")
    }
    assert redis_buckets == memory_buckets
    assert redis_buckets
    assert all(bucket.startswith(prefix) for bucket in redis_buckets)
    assert any(":anonymous:client:192.0.2.5" in bucket for bucket in redis_buckets)
    assert any(bucket.endswith(":anonymous:global") for bucket in redis_buckets)
    assert any(":api_key_sha256:" in bucket for bucket in redis_buckets)
    assert any(":route:health-ready:client:" in bucket for bucket in redis_buckets)
    assert not any("namespaced-key" in key for key in seen)

    # A second deployment on the same Redis does not share the budget.
    monkeypatch.setattr(rate_limiter_module.settings, "STATE_NAMESPACE", "ns_b")
    seen.clear()
    await _status_for(shared, "/v1/discover", client="192.0.2.5")
    assert seen
    assert all(key.startswith("rate_limit:ns_b:") for key in seen)


def test_anonymous_global_multiplier_must_be_positive() -> None:
    from pydantic import ValidationError

    from app.core.config import Settings

    for bad in (0, -1):
        with pytest.raises(ValidationError):
            Settings(RATE_LIMIT_ANONYMOUS_GLOBAL_MULTIPLIER=bad)
    assert Settings(RATE_LIMIT_ANONYMOUS_GLOBAL_MULTIPLIER=1)


def test_discovery_counter_scope_is_per_process_without_redis_url(monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "REDIS_URL", "")

    assert rate_limit_discovery()["counter_scope"] == "per_process"


def test_discovery_counter_scope_is_shared_redis_with_redis_url(monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "REDIS_URL", "redis://cache:6379/0")

    assert rate_limit_discovery()["counter_scope"] == "shared_redis"


def test_discovery_counter_scope_treats_a_blank_redis_url_as_unset(
    monkeypatch,
) -> None:
    monkeypatch.setattr(get_settings(), "REDIS_URL", "   ")

    assert rate_limit_discovery()["counter_scope"] == "per_process"


@pytest.mark.anyio
async def test_readiness_route_wide_budget_limits_a_distributed_flood() -> None:
    """Many clients together exhaust the readiness route-wide bucket (10x)."""
    limiter = _anonymous_limiter(3)  # route-wide readiness limit = 30
    statuses = [
        await _status_for(limiter, "/health/ready", client=f"198.51.100.{index}")
        for index in range(1, 32)
    ]

    assert statuses[:30] == [200] * 30
    assert statuses[30:] == [429]
    # Another route is not charged to the readiness route-wide bucket.
    assert await _status_for(limiter, "/v1/discover", client="198.51.100.200") == 200


# --- Deployment-wide ceiling on unaccepted credentials (issue 276, part c) ---
#
# Limiter at 1 per minute: the per-client pre-auth ceiling is 10 and, with a
# multiplier of 2, the deployment-wide ceiling is 20. Two addresses each send
# ten unknown keys (every one is answered 403 and kept), which spends the
# deployment-wide ceiling without touching a third address's own budget.

_PER_CLIENT_CEILING = 10
_DEPLOYMENT_CEILING = 20


def _deployment_limiter(monkeypatch) -> RateLimitMiddleware:
    from app.core import rate_limiter as rate_limiter_module

    monkeypatch.setattr(
        rate_limiter_module.settings, "RATE_LIMIT_REJECTED_GLOBAL_MULTIPLIER", 2
    )
    limiter = RateLimitMiddleware(_governed_app(), requests_per_minute=1)
    limiter._redis_url = ""  # in-memory counters; no Redis client is opened
    assert limiter.preauth_limit == _PER_CLIENT_CEILING
    assert limiter.preauth_global_limit == _DEPLOYMENT_CEILING
    return limiter


async def _send(limiter, path: str, *, key: str | None = None, client: str):
    transport = ASGITransport(app=limiter, client=(client, 5000))
    headers = {"X-API-Key": key} if key is not None else {}
    async with AsyncClient(transport=transport, base_url="http://test") as http:
        return await http.get(path, headers=headers)


async def _spend_deployment_ceiling(limiter) -> None:
    for address in ("192.0.2.1", "192.0.2.2"):
        for index in range(_PER_CLIENT_CEILING):
            response = await _send(
                limiter,
                "/v1/wallets",
                key=f"unknown-key-{address}-{index}",
                client=address,
            )
            assert response.status_code == 403
            assert response.json()["detail"]["error"] == "invalid_api_key"


def _held(limiter, bucket: str) -> int:
    window_start = time.time() - limiter.window
    return len([ts for ts in limiter._requests.get(bucket, ()) if ts > window_start])


@pytest.mark.anyio
async def test_a_flood_across_many_addresses_meets_a_deployment_wide_ceiling(
    monkeypatch,
) -> None:
    """Invalid keys spread over many addresses were bounded per address only."""
    limiter = _deployment_limiter(monkeypatch)
    await _spend_deployment_ceiling(limiter)

    # Fresh addresses have spent nothing of their own, so the refusal below can
    # only come from the deployment-wide ceiling. Before it existed each of
    # these was answered 403 forever.
    for index in range(5):
        response = await _send(
            limiter,
            "/v1/wallets",
            key=f"another-unknown-key-{index}",
            client=f"198.51.100.{index + 1}",
        )
        assert response.status_code == 429
        assert response.json()["detail"]["error"] == "rate_limited"
        assert response.headers["X-RateLimit-Limit"] == str(_DEPLOYMENT_CEILING)
        assert int(response.headers["Retry-After"]) >= 1
        assert CREDENTIAL_REJECTED_HEADER.lower() not in response.headers


@pytest.mark.anyio
async def test_valid_credentials_are_served_when_the_deployment_ceiling_is_spent(
    monkeypatch, accepted_keys
) -> None:
    """Deferred rejection: over the ceiling, a request still reaches auth."""
    limiter = _deployment_limiter(monkeypatch)
    await _spend_deployment_ceiling(limiter)
    bucket = _preauth_global_bucket()
    assert _held(limiter, bucket) == _DEPLOYMENT_CEILING

    for index, address in enumerate(("198.51.100.20", "198.51.100.21")):
        response = await _send(
            limiter, "/v1/wallets", key=accepted_keys[index], client=address
        )
        assert response.status_code == 200
        assert response.json() == {"source": "env"}

    # Served requests neither spend nor change the ceiling.
    assert _held(limiter, bucket) == _DEPLOYMENT_CEILING


@pytest.mark.anyio
async def test_over_the_ceiling_only_a_refused_credential_is_answered_429(
    monkeypatch, accepted_keys
) -> None:
    """A route that never authenticates, and a scope denial, are left alone."""
    limiter = _deployment_limiter(monkeypatch)
    await _spend_deployment_ceiling(limiter)

    public = await _send(limiter, "/v1/discover", client="198.51.100.30")
    assert public.status_code == 200
    assert public.json() == {"public": True}

    # Authenticated, then denied on scope: ordinary governed traffic.
    denied = await _send(
        limiter, "/v1/wallets/denied", key=accepted_keys[2], client="198.51.100.31"
    )
    assert denied.status_code == 403
    assert denied.json()["detail"] == {"error": "insufficient_scope"}

    # No credential at all on a route that requires one is a refused credential.
    missing = await _send(limiter, "/v1/wallets", client="198.51.100.32")
    assert missing.status_code == 429


@pytest.mark.anyio
async def test_requests_over_the_ceiling_do_not_inflate_the_counter(
    monkeypatch,
) -> None:
    """The counter keeps meaning reservations held, however hard it is hit."""
    limiter = _deployment_limiter(monkeypatch)
    await _spend_deployment_ceiling(limiter)
    bucket = _preauth_global_bucket()

    for index in range(40):
        response = await _send(
            limiter,
            "/v1/wallets",
            key=f"flood-key-{index}",
            client=f"203.0.113.{index + 1}",
        )
        assert response.status_code == 429

    assert _held(limiter, bucket) == _DEPLOYMENT_CEILING


@pytest.mark.anyio
async def test_accepted_credentials_hand_back_the_deployment_reservation(
    monkeypatch, accepted_keys
) -> None:
    limiter = _deployment_limiter(monkeypatch)
    bucket = _preauth_global_bucket()

    for index in range(5):
        response = await _send(
            limiter,
            "/v1/wallets",
            key=accepted_keys[index],
            client=f"198.51.100.{index + 1}",
        )
        assert response.status_code == 200

    assert _held(limiter, bucket) == 0

    refused = await _send(limiter, "/v1/wallets", key="unknown-key", client="192.0.2.9")
    assert refused.status_code == 403
    assert _held(limiter, bucket) == 1


@pytest.mark.anyio
async def test_a_request_the_per_key_bucket_refuses_gives_the_reservation_back(
    monkeypatch, accepted_keys
) -> None:
    """Refused before it ran, so it owes neither reservation."""
    limiter = _deployment_limiter(monkeypatch)
    bucket = _preauth_global_bucket()

    first = await _send(
        limiter, "/v1/wallets", key=accepted_keys[0], client="198.51.100.40"
    )
    second = await _send(
        limiter, "/v1/wallets", key=accepted_keys[0], client="198.51.100.40"
    )

    assert (first.status_code, second.status_code) == (200, 429)
    assert _held(limiter, bucket) == 0


@pytest.mark.anyio
async def test_the_per_client_ceiling_still_refuses_before_authentication(
    monkeypatch, accepted_keys
) -> None:
    """Part (a)/(b) behavior is unchanged: an exhausted address is refused."""
    limiter = _deployment_limiter(monkeypatch)
    for index in range(_PER_CLIENT_CEILING):
        await _send(
            limiter, "/v1/wallets", key=f"unknown-key-{index}", client="192.0.2.50"
        )

    response = await _send(
        limiter, "/v1/wallets", key=accepted_keys[0], client="192.0.2.50"
    )

    assert response.status_code == 429
    assert "per client" in response.json()["detail"]["message"]


@pytest.mark.anyio
async def test_keyless_routes_are_not_charged_to_the_deployment_ceiling(
    monkeypatch,
) -> None:
    from app.core import rate_limiter as rate_limiter_module

    monkeypatch.setattr(
        rate_limiter_module.settings, "RATE_LIMIT_REJECTED_GLOBAL_MULTIPLIER", 2
    )
    limiter = _anonymous_limiter(1)  # answers 200 on every path, no auth at all
    bucket = _preauth_global_bucket()

    for index in range(5):
        assert (
            await _status_for(limiter, "/health/ready", client=f"192.0.2.{index + 1}")
            == 200
        )

    assert _held(limiter, bucket) == 0


class _SharedRedis:
    """Counters two workers share, as one Redis would hold them."""

    def __init__(self, *, fail_on: str | None = None) -> None:
        self.counts: dict[str, int] = {}
        self.decr_calls: list[str] = []
        self.race_after_decr: str | None = None
        self.fail_on = fail_on
        self.failed = False

    async def incr(self, key: str) -> int:
        if self.fail_on and self.fail_on in key and not self.failed:
            self.failed = True
            raise ConnectionError("simulated command failure")
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]

    async def expire(self, key: str, _seconds: int) -> bool:
        return True

    async def decr(self, key: str) -> int:
        self.decr_calls.append(key)
        self.counts[key] = self.counts.get(key, 0) - 1
        value = self.counts[key]
        if key == self.race_after_decr:
            # Another request reserves before this caller's next command.
            self.counts[key] += 1
        return value

    async def delete(self, key: str) -> int:
        self.counts.pop(key, None)
        return 1

    async def aclose(self) -> None:
        return None


def _worker(monkeypatch, shared: _SharedRedis) -> RateLimitMiddleware:
    limiter = _deployment_limiter(monkeypatch)
    limiter._redis_url = "redis://shared.test:6379/0"

    async def _get_redis():
        return shared

    limiter._get_redis = _get_redis
    return limiter


@pytest.mark.anyio
async def test_the_ceiling_is_deployment_wide_across_workers_with_shared_counters(
    monkeypatch,
) -> None:
    from types import SimpleNamespace

    from app.core import rate_limiter

    # Redis counters use fixed windows. Keep the burst in one window even
    # if the test crosses a real minute boundary. Only the limiter sees this clock.
    now = 59.5
    monkeypatch.setattr(rate_limiter, "time", SimpleNamespace(time=lambda: now))
    shared = _SharedRedis()
    worker_a = _worker(monkeypatch, shared)
    worker_b = _worker(monkeypatch, shared)

    for limiter, address in ((worker_a, "192.0.2.1"), (worker_b, "192.0.2.2")):
        for index in range(_PER_CLIENT_CEILING):
            response = await _send(
                limiter, "/v1/wallets", key=f"unknown-{address}-{index}", client=address
            )
            assert response.status_code == 403

    # Neither worker has seen more than half of the ceiling on its own.
    response = await _send(
        worker_a, "/v1/wallets", key="one-more-unknown-key", client="198.51.100.77"
    )
    assert response.status_code == 429
    assert response.headers["X-RateLimit-Limit"] == str(_DEPLOYMENT_CEILING)
    assert response.headers["Retry-After"] == "1"

    # At the boundary, the other worker should reach authentication again.
    now = 60.0
    response = await _send(
        worker_b, "/v1/wallets", key="one-more-unknown-key", client="198.51.100.77"
    )
    assert response.status_code == 403
    assert response.json()["detail"]["error"] == "invalid_api_key"


@pytest.mark.anyio
async def test_a_redis_command_failure_keeps_the_ceiling_in_force_from_memory(
    monkeypatch, accepted_keys
) -> None:
    """The deployment reservation is taken from memory, and given back from it."""
    shared = _SharedRedis(fail_on=":preauth:rejected-credentials:global")
    worker = _worker(monkeypatch, shared)
    bucket = _preauth_global_bucket()

    refused = await _send(worker, "/v1/wallets", key="unknown-key", client="192.0.2.60")
    assert refused.status_code == 403
    assert shared.failed
    assert _held(worker, bucket) == 1

    accepted = await _send(
        worker, "/v1/wallets", key=accepted_keys[0], client="192.0.2.61"
    )
    assert accepted.status_code == 200
    assert _held(worker, bucket) == 1


def test_the_deployment_ceiling_multiplier_has_a_default_and_must_be_positive() -> None:
    from pydantic import ValidationError

    from app.core.config import Settings

    assert Settings().RATE_LIMIT_REJECTED_GLOBAL_MULTIPLIER == 10
    for bad in (0, -1):
        with pytest.raises(ValidationError):
            Settings(RATE_LIMIT_REJECTED_GLOBAL_MULTIPLIER=bad)
    assert Settings(RATE_LIMIT_REJECTED_GLOBAL_MULTIPLIER=1)


@pytest.mark.anyio
async def test_a_reservation_taken_from_memory_is_not_handed_back_to_redis(
    monkeypatch,
) -> None:
    """Redis has no client at reserve time and is back before release.

    The unit was counted in memory, so giving it back must not decrement a
    shared Redis counter that never held it (a decrement can also delete the
    key, and with it other workers' counts).
    """
    from app.core.auth import CREDENTIAL_ACCEPTANCE

    shared = _SharedRedis()
    redis_up = False
    limiter = _deployment_limiter(monkeypatch)
    limiter._redis_url = "redis://shared.test:6379/0"

    async def _get_redis():
        return shared if redis_up else None

    limiter._get_redis = _get_redis

    client_buckets = []

    async def accepted(request: Request):
        nonlocal redis_up
        CREDENTIAL_ACCEPTANCE.get().accepted = True
        client_buckets.append(limiter._preauth_bucket(request))
        redis_up = True  # Redis is back by the time the response is built
        return PlainTextResponse("ok")

    limiter.app = Starlette(routes=[Route("/v1/ok", accepted)])

    response = await _send(limiter, "/v1/ok", key="accepted-key", client="192.0.2.70")

    assert response.status_code == 200
    (client_bucket,) = client_buckets
    assert not [key for key in shared.decr_calls if client_bucket in key]
    assert _held(limiter, client_bucket) == 0
    global_name = ":preauth:rejected-credentials:global"
    assert not [key for key in shared.decr_calls if global_name in key]
    assert not [key for key in shared.counts if global_name in key]
    assert _held(limiter, _preauth_global_bucket()) == 0


@pytest.mark.anyio
async def test_giving_back_keeps_a_reservation_that_lands_after_the_decrement() -> None:
    """A counter that reaches zero is not deleted out from under a new unit."""
    shared = _SharedRedis()
    key = "rate_limit:probe-bucket:1"
    shared.counts[key] = 1
    shared.race_after_decr = key

    await RateLimitMiddleware._give_back(shared, key)

    assert shared.counts[key] == 1


@pytest.mark.anyio
async def test_giving_back_drops_a_counter_the_decrement_created() -> None:
    """A window that expired before release must not leave a -1 with no expiry."""
    shared = _SharedRedis()
    key = "rate_limit:probe-bucket:2"

    await RateLimitMiddleware._give_back(shared, key)

    assert key not in shared.counts
