"""Burst test for /slack/events acknowledgement latency.

Fires N concurrent correctly signed app_mention events with unique event_ids
at uvicorn on localhost (1 worker), recording per-request latency.
"""

import asyncio
import hashlib
import hmac
import json
import os
import statistics
import sys
import time
from typing import Any

import httpx

SIGNING_SECRET = os.environ["SLACK_SIGNING_SECRET"]


def sign_request(body: bytes, timestamp: str, secret: str) -> str:
    """Sign a Slack request."""
    sig_basestring = f"v0:{timestamp}:{body.decode('utf-8')}"
    signature = hmac.new(
        secret.encode("utf-8"), sig_basestring.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return f"v0={signature}"


def make_event(event_id: str, team_id: str = "T123456") -> tuple[bytes, dict[str, str]]:
    """Create a signed app_mention event."""
    payload = {
        "token": "test_token",
        "team_id": team_id,
        "event_id": event_id,
        "type": "event_callback",
        "event": {
            "type": "app_mention",
            "user": "U123456",
            "text": "task @test-bot do something",
            "channel": "C123456",
            "ts": "1234567890.123456",
        },
    }
    body = json.dumps(payload).encode("utf-8")
    timestamp = str(int(time.time()))
    signature = sign_request(body, timestamp, SIGNING_SECRET)
    headers = {
        "X-Slack-Request-Timestamp": timestamp,
        "X-Slack-Signature": signature,
        "Content-Type": "application/json",
    }
    return body, headers


async def single_request(
    client: httpx.AsyncClient, event_id: str, url: str, barrier: asyncio.Event
) -> tuple[float, int, str]:
    """Fire one request and return (latency_seconds, status_code, error_msg)."""
    body, headers = make_event(event_id)
    await barrier.wait()
    start = time.perf_counter()
    try:
        resp = await client.post(url, content=body, headers=headers, timeout=10.0)
        latency = time.perf_counter() - start
        return (latency, resp.status_code, "")
    except Exception as e:
        latency = time.perf_counter() - start
        return (latency, 0, str(e))


async def burst_test(n: int, url: str) -> dict[str, Any]:
    """Fire N concurrent requests and collect latency stats."""
    limits = httpx.Limits(max_connections=n, max_keepalive_connections=n)
    barrier = asyncio.Event()
    async with httpx.AsyncClient(limits=limits) as client:
        tasks = [single_request(client, f"evt_{i:08d}", url, barrier) for i in range(n)]
        barrier.set()
        results = await asyncio.gather(*tasks)

    latencies = [r[0] for r in results]
    statuses = [r[1] for r in results]
    errors = [r[2] for r in results if r[2]]

    non_200 = sum(1 for s in statuses if s != 200)
    error_count = len(errors)

    latencies_sorted = sorted(latencies)
    p50_idx = int(len(latencies_sorted) * 0.50)
    p95_idx = int(len(latencies_sorted) * 0.95)
    p99_idx = int(len(latencies_sorted) * 0.99)

    return {
        "n": n,
        "p50": latencies_sorted[p50_idx] if latencies_sorted else 0.0,
        "p95": latencies_sorted[p95_idx] if latencies_sorted else 0.0,
        "p99": latencies_sorted[p99_idx] if latencies_sorted else 0.0,
        "max": max(latencies) if latencies else 0.0,
        "mean": statistics.mean(latencies) if latencies else 0.0,
        "non_200": non_200,
        "errors": error_count,
        "sample_errors": errors[:5],
    }


async def main() -> None:
    if len(sys.argv) < 2:
        print("Usage: python burst.py N [url]")
        print("  N: number of concurrent requests")
        print("  url: target URL (default: http://localhost:8000/slack/events)")
        sys.exit(1)

    n = int(sys.argv[1])
    url = sys.argv[2] if len(sys.argv) > 2 else "http://localhost:8000/slack/events"

    print(f"Running burst test: {n} concurrent requests to {url}")
    result = await burst_test(n, url)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
