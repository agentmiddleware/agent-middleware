"""SSRF guard for the behavioral sandbox HTTP proxy (SEL-825).

``_execute_http_proxy`` must refuse loopback, link-local metadata, RFC1918,
IPv6 loopback, hostnames that resolve to those addresses, and any path where
``pin_outbound_url`` returns no pinned address. A request must not leave the
process when those targets are supplied.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import httpx
import pytest

from app.core import url_guard
from app.core.config import get_settings
from app.services.behavioral_sandbox import BehavioralSandboxEngine

_PUBLIC = "93.184.216.34"


def _addrinfo(address: str):
    return [(None, None, None, None, (address, 0))]


@pytest.fixture
def engine():
    return BehavioralSandboxEngine(redis_url="redis://localhost:6379")


@pytest.fixture(autouse=True)
def _deny_private_network_targets(monkeypatch):
    """Production posture: private targets are never an intentional allowlist."""
    monkeypatch.setattr(get_settings(), "ALLOW_PRIVATE_NETWORK_TARGETS", False)


class TestSandboxHttpProxySsrf:
    """Every SSRF-shaped target is blocked before httpx opens a connection."""

    @pytest.mark.anyio
    @pytest.mark.parametrize(
        "url",
        [
            "http://127.0.0.1/",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.8/internal",
            "http://[::1]/",
            "http://[fd00::1]/",
        ],
    )
    async def test_literal_private_targets_are_blocked_before_connect(
        self, engine, url
    ):
        def handler(_request: httpx.Request) -> httpx.Response:
            raise AssertionError(f"blocked fetch must not connect: {url}")

        result = await engine._execute_http_proxy(
            "http_get",
            {"url": url, "method": "GET"},
            False,
            5,
            network_access=True,
            transport=httpx.MockTransport(handler),
        )

        assert result["success"] is False
        assert "request blocked" in result["error"]

    @pytest.mark.anyio
    async def test_hostname_resolving_to_private_is_blocked_before_connect(
        self, engine, monkeypatch
    ):
        async def resolve(_host):
            return _addrinfo("10.1.2.3")

        monkeypatch.setattr(url_guard, "_resolve_host", resolve)

        def handler(_request: httpx.Request) -> httpx.Response:
            raise AssertionError("blocked fetch must not connect")

        result = await engine._execute_http_proxy(
            "http_get",
            {"url": "https://evil.example/data", "method": "GET"},
            False,
            5,
            network_access=True,
            transport=httpx.MockTransport(handler),
        )

        assert result["success"] is False
        assert "private_address_blocked" in result["error"]

    @pytest.mark.anyio
    async def test_missing_pinned_address_is_blocked_before_connect(
        self, engine, monkeypatch
    ):
        """Fail closed when validation returns no pin (SEL-825 gap).

        ``pin_outbound_url`` can return ``(None, None)`` when private targets
        are allowed for local mocks. The proxy must not call ``stream`` without
        a pinned address: that path is an SSRF sink (and skips the injected
        transport, so a MockTransport alone cannot observe it).
        """
        monkeypatch.setattr(
            "app.services.behavioral_sandbox.pin_outbound_url",
            AsyncMock(return_value=(None, None)),
        )

        stream_calls: list[tuple] = []
        real_client = httpx.AsyncClient

        class GuardedClient(real_client):
            def stream(self, *args, **kwargs):
                stream_calls.append((args, kwargs))
                raise AssertionError("unpinned fetch must not call stream")

        monkeypatch.setattr(
            "app.services.behavioral_sandbox.httpx.AsyncClient",
            GuardedClient,
        )

        result = await engine._execute_http_proxy(
            "http_get",
            {"url": f"https://{_PUBLIC}/data", "method": "GET"},
            False,
            5,
            network_access=True,
        )

        assert stream_calls == []
        assert result["success"] is False
        assert "request blocked" in result["error"]
