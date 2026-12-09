"""HTTPS client for fallback delivery.

Retries connect failures, timeouts, and 429/502/503/504. Each attempt uses the
same idempotency key and a fresh nonce and timestamp. Other 4xx responses are
not retried. HTTPS is required unless ``allow_insecure_for_tests`` is set.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

import httpx

from slack_hub.clock import Clock, SystemClock
from slack_hub.fallback.signing import new_nonce, sign_fallback
from slack_hub.hub_errors import HubError

_RETRY_STATUSES = {429, 502, 503, 504}
_MAX_ATTEMPTS = 5
_BASE_DELAY = 0.5
_CAP_DELAY = 8.0


class FallbackDispatchClient:
    def __init__(
        self,
        base_url: str,
        key_id: str,
        secret: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Clock | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
        allow_insecure_for_tests: bool = False,
        path: str = "/v1/fallback/dispatch",
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.key_id = key_id
        self.secret = secret
        self.transport = transport
        self.clock = clock or SystemClock()
        self.sleep = sleep or asyncio.sleep
        self.path = path
        if self.base_url.lower().startswith("https://"):
            pass
        elif allow_insecure_for_tests and self.base_url.lower().startswith("http://"):
            pass
        else:
            raise HubError(
                "validation_error",
                detail="fallback base URL must be https",
                details={"base_url_scheme": self.base_url.split(":", 1)[0]},
            )

    async def deliver(self, payload: dict[str, Any], idempotency_key: str) -> httpx.Response:
        body = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        last: httpx.Response | None = None
        async with httpx.AsyncClient(base_url=self.base_url, transport=self.transport) as client:
            for attempt in range(1, _MAX_ATTEMPTS + 1):
                now = self.clock.now()
                timestamp = str(int(now.timestamp()))
                nonce = new_nonce()
                signature = sign_fallback(
                    secret=self.secret,
                    method="POST",
                    path=self.path,
                    timestamp=timestamp,
                    nonce=nonce,
                    idempotency_key=idempotency_key,
                    body=body,
                )
                headers = {
                    "Content-Type": "application/json",
                    "X-AMW-Hub-Key-Id": self.key_id,
                    "X-AMW-Hub-Timestamp": timestamp,
                    "X-AMW-Hub-Nonce": nonce,
                    "Idempotency-Key": idempotency_key,
                    "X-AMW-Hub-Signature": signature,
                }
                try:
                    response = await client.post(self.path, content=body, headers=headers)
                except (httpx.TransportError, httpx.TimeoutException):
                    if attempt == _MAX_ATTEMPTS:
                        raise
                    await self.sleep(_delay(attempt, None))
                    continue
                last = response
                if response.status_code not in _RETRY_STATUSES:
                    return response
                if attempt == _MAX_ATTEMPTS:
                    return response
                await self.sleep(_delay(attempt, response.headers.get("Retry-After")))
        assert last is not None
        return last


def _delay(attempt: int, retry_after: str | None) -> float:
    if retry_after:
        try:
            parsed = float(retry_after)
        except ValueError:
            parsed = _backoff(attempt)
        return parsed
    return _backoff(attempt)


def _backoff(attempt: int) -> float:
    delay = _BASE_DELAY * (2 ** (attempt - 1))
    return min(delay, _CAP_DELAY)


def unix_seconds(moment: datetime) -> int:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return int(moment.timestamp())
