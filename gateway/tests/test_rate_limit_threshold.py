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
            "RATE_LIMIT_REJECTED_CREDENTIALS_CEILING": 100,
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
    assert payload["rejected_credentials_ceiling"] == 100
    assert payload["rejected_credentials_ceiling_scope"] == "deployment_wide"
    assert payload["rejected_credentials_over_ceiling_status"] == 429
    assert payload["rejected_credentials_counter_scope"] == "per_process"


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
        exhausted, _reset = await limited._reserve(bucket, now, limited.preauth_limit)
        assert exhausted is False
        await limited._release(bucket, now)

    assert limited._requests.get(bucket) in (None, [])

    for _ in range(limited.preauth_limit):
        exhausted, _reset = await limited._reserve(bucket, now, limited.preauth_limit)
        assert exhausted is False
    exhausted, reset_in = await limited._reserve(bucket, now, limited.preauth_limit)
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
    shared._get_redis = _fake_redis  # type: ignore[method-assign]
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
    """Over-ceiling rejections are deferred to 429 after authentication.

    Deferred rejection (issue #276, option i) lets every request reach
    authentication so an accepted credential is never locked out by a
    shared address. Only rejected credentials over the ceiling get 429,
    so concurrency does not increase the number of non-429 rejections.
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

    assert entered == attempts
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
    shared._get_redis = _fake_redis  # type: ignore[method-assign]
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


# --- Deployment-wide rejected credentials ceiling (issue #276 part c) -------


@pytest.mark.anyio
async def test_under_ceiling_rejections_keep_original_status(monkeypatch) -> None:
    """Rejected credentials under the ceiling keep their 401."""
    monkeypatch.setenv("RATE_LIMIT_REJECTED_CREDENTIALS_CEILING", "10")
    get_settings.cache_clear()
    try:

        async def deny(_request):
            return PlainTextResponse("no", status_code=401)

        limited = RateLimitMiddleware(Starlette(routes=[Route("/v1/w", deny)]))
        limited._redis_url = ""
        transport = ASGITransport(app=limited)
        async with AsyncClient(transport=transport, base_url="http://test") as http:
            responses = [
                await http.get("/v1/w", headers={"X-API-Key": f"invalid-{i}"})
                for i in range(10)
            ]
        assert all(r.status_code == 401 for r in responses)
        assert limited._rejected_credentials_count is not None
        assert limited._rejected_credentials_count[0] == 10
    finally:
        get_settings.cache_clear()


@pytest.mark.anyio
async def test_over_ceiling_rejections_become_429(monkeypatch) -> None:
    """Once the deployment-wide ceiling is exceeded, rejections become 429."""
    monkeypatch.setenv("RATE_LIMIT_REJECTED_CREDENTIALS_CEILING", "2")
    get_settings.cache_clear()
    try:

        async def deny(_request):
            return PlainTextResponse("no", status_code=401)

        limited = RateLimitMiddleware(Starlette(routes=[Route("/v1/w", deny)]))
        limited._redis_url = ""
        transport = ASGITransport(app=limited)
        async with AsyncClient(transport=transport, base_url="http://test") as http:
            first = await http.get("/v1/w", headers={"X-API-Key": "invalid-1"})
            second = await http.get("/v1/w", headers={"X-API-Key": "invalid-2"})
            over = await http.get("/v1/w", headers={"X-API-Key": "invalid-3"})
        assert (first.status_code, second.status_code) == (401, 401)
        assert over.status_code == 429
        assert over.headers.get("retry-after")
    finally:
        get_settings.cache_clear()


@pytest.mark.anyio
async def test_distributed_invalid_key_flood_meets_global_ceiling(
    monkeypatch,
) -> None:
    """Invalid keys from many addresses share one deployment-wide ceiling."""
    monkeypatch.setenv("RATE_LIMIT_REJECTED_CREDENTIALS_CEILING", "5")
    get_settings.cache_clear()
    try:

        async def deny(_request):
            return PlainTextResponse("no", status_code=401)

        limited = RateLimitMiddleware(Starlette(routes=[Route("/v1/w", deny)]))
        limited._redis_url = ""
        statuses = [
            await _status_for(
                limited,
                "/v1/w",
                api_key=f"invalid-{index}",
                client=f"198.51.100.{index + 1}",
            )
            for index in range(7)
        ]
        assert statuses[:5] == [401] * 5
        assert statuses[5:] == [429, 429]
    finally:
        get_settings.cache_clear()


@pytest.mark.anyio
async def test_valid_key_behind_shared_address_after_invalid_flood(
    accepted_keys, monkeypatch
) -> None:
    """Issue reproduction: limit 2, pre-auth ceiling 20, 25 invalid keys.

    The invalid flood answers 429 once the per-client pre-auth bucket is
    spent, but a valid key from the same peer is still served.
    """
    monkeypatch.setenv("RATE_LIMIT_REJECTED_CREDENTIALS_CEILING", "100")
    get_settings.cache_clear()
    try:
        limited = RateLimitMiddleware(_governed_app(), requests_per_minute=2)
        limited._redis_url = ""
        transport = ASGITransport(app=limited)
        async with AsyncClient(transport=transport, base_url="http://test") as http:
            statuses = [
                (
                    await http.get("/v1/wallets", headers={"X-API-Key": f"invalid-{i}"})
                ).status_code
                for i in range(25)
            ]
            valid = await http.get(
                "/v1/wallets", headers={"X-API-Key": accepted_keys[0]}
            )
        assert statuses[:20] == [403] * 20
        assert statuses[20:] == [429] * 5
        assert valid.status_code == 200
    finally:
        get_settings.cache_clear()


@pytest.mark.anyio
async def test_valid_key_served_when_global_ceiling_is_spent(
    accepted_keys, monkeypatch
) -> None:
    """Accepted credentials are served and not counted when the ceiling is spent."""
    monkeypatch.setenv("RATE_LIMIT_REJECTED_CREDENTIALS_CEILING", "2")
    get_settings.cache_clear()
    try:
        limited = RateLimitMiddleware(_governed_app(), requests_per_minute=20)
        limited._redis_url = ""
        transport = ASGITransport(app=limited)
        async with AsyncClient(transport=transport, base_url="http://test") as http:
            assert (
                await http.get(
                    "/v1/wallets", headers={"X-API-Key": "unknown-but-well-formed-1"}
                )
            ).status_code == 403
            valid_1 = await http.get(
                "/v1/wallets", headers={"X-API-Key": accepted_keys[0]}
            )
            assert (
                await http.get(
                    "/v1/wallets", headers={"X-API-Key": "unknown-but-well-formed-2"}
                )
            ).status_code == 403
            valid_2 = await http.get(
                "/v1/wallets", headers={"X-API-Key": accepted_keys[1]}
            )
            over = await http.get(
                "/v1/wallets", headers={"X-API-Key": "unknown-but-well-formed-3"}
            )
            valid_3 = await http.get(
                "/v1/wallets", headers={"X-API-Key": accepted_keys[2]}
            )
        assert (valid_1.status_code, valid_2.status_code, valid_3.status_code) == (
            200,
            200,
            200,
        )
        assert over.status_code == 429
        # Refund rule: only the three rejected requests were counted.
        assert limited._rejected_credentials_count is not None
        assert limited._rejected_credentials_count[0] == 3
    finally:
        get_settings.cache_clear()


@pytest.mark.anyio
async def test_accepted_credentials_are_never_counted(
    accepted_keys, monkeypatch
) -> None:
    monkeypatch.setenv("RATE_LIMIT_REJECTED_CREDENTIALS_CEILING", "1")
    get_settings.cache_clear()
    try:
        limited = RateLimitMiddleware(_governed_app(), requests_per_minute=20)
        limited._redis_url = ""
        transport = ASGITransport(app=limited)
        async with AsyncClient(transport=transport, base_url="http://test") as http:
            for key in accepted_keys[:3]:
                response = await http.get("/v1/wallets", headers={"X-API-Key": key})
                assert response.status_code == 200
        assert limited._rejected_credentials_count is None
    finally:
        get_settings.cache_clear()


@pytest.mark.anyio
async def test_403_unknown_key_is_counted_and_becomes_429(monkeypatch) -> None:
    monkeypatch.setenv("RATE_LIMIT_REJECTED_CREDENTIALS_CEILING", "1")
    get_settings.cache_clear()
    try:

        async def deny(_request):
            return PlainTextResponse(
                "no",
                status_code=403,
                headers={CREDENTIAL_REJECTED_HEADER: "1"},
            )

        limited = RateLimitMiddleware(Starlette(routes=[Route("/v1/w", deny)]))
        limited._redis_url = ""
        transport = ASGITransport(app=limited)
        async with AsyncClient(transport=transport, base_url="http://test") as http:
            await http.get("/v1/w", headers={"X-API-Key": "unknown-1"})
            over = await http.get("/v1/w", headers={"X-API-Key": "unknown-2"})
        assert over.status_code == 429
        assert CREDENTIAL_REJECTED_HEADER.lower() not in over.headers
    finally:
        get_settings.cache_clear()


@pytest.mark.anyio
async def test_rejected_credentials_counter_is_global_in_redis(
    monkeypatch,
) -> None:
    """All addresses increment one global Redis key, not a key per address."""
    monkeypatch.setenv("RATE_LIMIT_REJECTED_CREDENTIALS_CEILING", "5")
    get_settings.cache_clear()
    try:
        seen_keys: list[str] = []

        class _RecordingRedis:
            def __init__(self) -> None:
                self.counts: dict[str, int] = {}
                self.expiries: dict[str, float] = {}

            async def incr(self, key: str) -> int:
                seen_keys.append(key)
                now = time.time()
                if key in self.expiries and self.expiries[key] <= now:
                    del self.counts[key]
                    del self.expiries[key]
                self.counts[key] = self.counts.get(key, 0) + 1
                return self.counts[key]

            async def expire(self, key: str, seconds: int) -> bool:
                self.expiries[key] = time.time() + seconds
                return True

        fake = _RecordingRedis()

        async def _fake_redis():
            return fake

        async def deny(_request):
            return PlainTextResponse("no", status_code=401)

        shared = RateLimitMiddleware(Starlette(routes=[Route("/v1/w", deny)]))
        shared._get_redis = _fake_redis  # type: ignore[method-assign]
        for index in range(3):
            await _status_for(
                shared,
                "/v1/w",
                api_key=f"invalid-{index}",
                client=f"198.51.100.{index + 1}",
            )
        counter_keys = [k for k in seen_keys if "rejected-credentials-counter" in k]
        assert counter_keys
        assert all(
            k.endswith("rejected-credentials-counter:global") for k in counter_keys
        )
        assert len(set(counter_keys)) == 1
    finally:
        get_settings.cache_clear()


@pytest.mark.anyio
async def test_rejected_credentials_counter_sharing_between_instances(
    monkeypatch,
) -> None:
    """Two instances sharing Redis meet the same global ceiling."""
    monkeypatch.setenv("RATE_LIMIT_REJECTED_CREDENTIALS_CEILING", "2")
    get_settings.cache_clear()
    try:

        class _SharedRedis:
            def __init__(self) -> None:
                self.counts: dict[str, int] = {}

            async def incr(self, key: str) -> int:
                self.counts[key] = self.counts.get(key, 0) + 1
                return self.counts[key]

            async def expire(self, key: str, _seconds: int) -> bool:
                return True

        fake = _SharedRedis()

        async def _fake_redis():
            return fake

        async def deny(_request):
            return PlainTextResponse("no", status_code=401)

        instance_a = RateLimitMiddleware(Starlette(routes=[Route("/v1/w", deny)]))
        instance_a._get_redis = _fake_redis  # type: ignore[method-assign]
        instance_b = RateLimitMiddleware(Starlette(routes=[Route("/v1/w", deny)]))
        instance_b._get_redis = _fake_redis  # type: ignore[method-assign]

        assert (
            await _status_for(instance_a, "/v1/w", api_key="bad-1", client="10.0.0.1")
            == 401
        )
        assert (
            await _status_for(instance_b, "/v1/w", api_key="bad-2", client="10.0.0.2")
            == 401
        )
        assert (
            await _status_for(instance_a, "/v1/w", api_key="bad-3", client="10.0.0.3")
            == 429
        )
    finally:
        get_settings.cache_clear()


@pytest.mark.anyio
async def test_redis_fallback_marks_runtime_degradation(monkeypatch) -> None:
    """Redis failure falls back to memory and marks runtime_degradation."""
    monkeypatch.setenv("RATE_LIMIT_REJECTED_CREDENTIALS_CEILING", "2")
    get_settings.cache_clear()
    try:
        from app.core.runtime_degradation import (
            get_runtime_degradation,
            reset_runtime_degradation,
        )

        reset_runtime_degradation()

        class _FailingRedis:
            async def incr(self, _key: str) -> int:
                raise RuntimeError("Redis down")

            async def expire(self, _key: str, _seconds: int) -> bool:
                raise RuntimeError("Redis down")

        async def _fake_redis():
            return _FailingRedis()

        async def deny(_request):
            return PlainTextResponse("no", status_code=401)

        limited = RateLimitMiddleware(Starlette(routes=[Route("/v1/w", deny)]))
        limited._get_redis = _fake_redis  # type: ignore[method-assign]
        transport = ASGITransport(app=limited)
        async with AsyncClient(transport=transport, base_url="http://test") as http:
            response = await http.get("/v1/w", headers={"X-API-Key": "invalid-1"})
            assert response.status_code == 401

        degradation = get_runtime_degradation()
        assert degradation["degraded"]
        assert "rejected_credentials_counter_memory_fallback" in degradation["reasons"]
        assert degradation["rate_limiter"]["rejected_credentials_counter_fallback"]
        reset_runtime_degradation()
    finally:
        get_settings.cache_clear()


@pytest.mark.anyio
async def test_rejected_credentials_window_expiry(monkeypatch) -> None:
    """The per-process global counter resets after its fixed window."""
    monkeypatch.setenv("RATE_LIMIT_REJECTED_CREDENTIALS_CEILING", "5")
    get_settings.cache_clear()
    try:

        async def deny(_request):
            return PlainTextResponse("no", status_code=401)

        limited = RateLimitMiddleware(Starlette(routes=[Route("/v1/w", deny)]))
        limited._redis_url = ""
        transport = ASGITransport(app=limited)
        mock_time = [time.time()]
        monkeypatch.setattr("time.time", lambda: mock_time[0])
        async with AsyncClient(transport=transport, base_url="http://test") as http:
            await http.get("/v1/w", headers={"X-API-Key": "invalid-1"})
            assert limited._rejected_credentials_count is not None
            count, window_start = limited._rejected_credentials_count
            assert count == 1
            mock_time[0] = window_start + limited.window + 1.9
            await http.get("/v1/w", headers={"X-API-Key": "invalid-2"})
            assert limited._rejected_credentials_count == (2, window_start)
            mock_time[0] = window_start + limited.window + 2.1
            await http.get("/v1/w", headers={"X-API-Key": "invalid-3"})
            assert limited._rejected_credentials_count is not None
            count3, window_start3 = limited._rejected_credentials_count
            assert count3 == 1
            assert window_start3 > window_start
    finally:
        get_settings.cache_clear()
