"""The MCP nesting pre-scan matches a byte-by-byte scan, and MCP bodies are capped."""

from __future__ import annotations

import random

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import get_settings
from app.main import app
from app.routers.mcp import _json_nesting_depth_exceeds
from tests.test_trust_helpers import BOOTSTRAP_HEADERS, provision_agent_wallet

JSON_HEADERS = {**BOOTSTRAP_HEADERS, "Content-Type": "application/json"}
MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}


def _reference(body: bytes, limit: int) -> bool:
    """The byte-by-byte scan this module replaced, kept as the oracle."""
    depth = 0
    in_string = False
    escaped = False
    for byte in body:
        if in_string:
            if escaped:
                escaped = False
            elif byte == 0x5C:
                escaped = True
            elif byte == 0x22:
                in_string = False
        elif byte == 0x22:
            in_string = True
        elif byte in (0x7B, 0x5B):
            depth += 1
            if depth > limit:
                return True
        elif byte in (0x7D, 0x5D):
            depth = max(0, depth - 1)
    return False


CASES = [
    b"",
    b"{}",
    b"[" * 4 + b"]" * 4,
    b"[" * 5 + b"]" * 5,
    b'{"a":"[[[[[[[[[["}',
    b'{"a":"\\"[[[[[[[[[["}',
    b'{"a":"\\\\"[[[[[[}',
    b'"unterminated [[[[[[[[',
    b"]]]]]][[[[[[",
    b'[[["x\\\\",[["\\"]"]]]]]',
    b"[{[{[{",
]


@pytest.mark.parametrize("body", CASES)
@pytest.mark.parametrize("limit", [0, 1, 3, 4, 5])
def test_matches_byte_scan_on_edge_cases(body, limit):
    assert _json_nesting_depth_exceeds(body, limit) == _reference(body, limit)


def test_matches_byte_scan_on_random_bodies():
    rng = random.Random(20261225)
    alphabet = b'[]{}"\\ax,:1'
    for _ in range(3000):
        body = bytes(rng.choice(alphabet) for _ in range(rng.randint(0, 60)))
        for limit in (0, 2, 5):
            assert _json_nesting_depth_exceeds(body, limit) == _reference(
                body, limit
            ), body


def test_deep_and_flat_large_bodies():
    assert _json_nesting_depth_exceeds(b"[" * 101 + b"]" * 101, 100)
    assert not _json_nesting_depth_exceeds(b"[" * 100 + b"]" * 100, 100)
    flat = b'{"a":"' + b"[" * 200_000 + b'"}'
    assert not _json_nesting_depth_exceeds(flat, 100)


@pytest.fixture
async def client():
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture
def small_cap(monkeypatch):
    monkeypatch.setattr(get_settings(), "MCP_MAX_REQUEST_BODY_BYTES", 2048)


def _padded(size: int) -> bytes:
    head = b'{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{"pad":"'
    tail = b'"}}'
    return head + b"x" * (size - len(head) - len(tail)) + tail


@pytest.mark.anyio
async def test_legacy_body_over_cap_is_413(client, small_cap):
    response = await client.post(
        "/mcp/messages", content=_padded(4096), headers=JSON_HEADERS
    )
    assert response.status_code == 413, response.text


@pytest.fixture
def standard_mcp_enabled(monkeypatch):
    monkeypatch.setenv("ENABLE_STANDARD_MCP_ENDPOINT", "true")
    get_settings.cache_clear()
    yield
    monkeypatch.setenv("ENABLE_STANDARD_MCP_ENDPOINT", "false")
    get_settings.cache_clear()


@pytest.mark.anyio
async def test_standard_body_over_cap_is_413(
    client, standard_mcp_enabled, clean_database, monkeypatch
):
    provisioned = await provision_agent_wallet(client)
    monkeypatch.setattr(get_settings(), "MCP_MAX_REQUEST_BODY_BYTES", 2048)
    headers = {**provisioned["agent_headers"], **MCP_HEADERS}
    response = await client.post("/mcp", content=_padded(4096), headers=headers)
    assert response.status_code == 413, response.text
    assert response.json()["error"]["code"] == -32600
    under = await client.post("/mcp", content=_padded(1500), headers=headers)
    assert under.status_code != 413
