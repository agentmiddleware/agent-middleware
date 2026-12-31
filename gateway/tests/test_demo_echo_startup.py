"""Session-bearing optional MCP discovery must bound teardown as well as listing."""

import asyncio
import json

import httpx
import pytest

from app.services import upstream_mcp
from app.services.service_registry import ServiceRegistry
from tests.test_demo_echo_upstream import PRIMARY, TOOL, endpoint, settings


@pytest.mark.parametrize("phase", ["startup", "probe"])
@pytest.mark.parametrize("stall", ["none", "delete", "list_and_delete", "cancel"])
async def test_optional_echo_deadline_includes_session_cleanup(
    monkeypatch, phase, stall
):
    registry = ServiceRegistry()
    config = settings()
    monkeypatch.setattr(upstream_mcp, "get_service_registry", lambda: registry)
    # Only shorten the deadline under test. The successful startup before
    # each probe and explicit cancellation must not race the stall timer.
    if stall in {"delete", "list_and_delete"}:
        deadline = (
            "_DEMO_STARTUP_TIMEOUT_SECONDS"
            if phase == "startup"
            else "_DEMO_PROBE_TIMEOUT_SECONDS"
        )
        monkeypatch.setattr(upstream_mcp, deadline, 1.0)
    mode = "none" if phase == "probe" else stall
    listed = asyncio.Event()
    delete_finished = asyncio.Event()
    list_exited = asyncio.Event()
    delete_sessions = []

    async def serve(request):
        if request.method == "GET":
            return httpx.Response(405)
        if request.method == "DELETE":
            delete_sessions.append(request.headers.get("mcp-session-id"))
            if mode != "none":
                await asyncio.Event().wait()
            delete_finished.set()
            return httpx.Response(204)
        payload = json.loads(await request.aread())
        if "id" not in payload:
            return httpx.Response(202)
        if payload["method"] == "initialize":
            result = {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "serverInfo": {"name": "test", "version": "1.0"},
            }
        else:
            assert payload["method"] == "tools/list"
            assert request.headers["mcp-session-id"] == "echo-session"
            listed.set()
            try:
                if mode in {"list_and_delete", "cancel"}:
                    await asyncio.Event().wait()
                result = {"tools": [{"name": TOOL, "inputSchema": {"type": "object"}}]}
            finally:
                list_exited.set()
        return httpx.Response(
            200,
            headers={"mcp-session-id": "echo-session"},
            json={"jsonrpc": "2.0", "id": payload["id"], "result": result},
        )

    async with (
        endpoint(PRIMARY, "primary-credential", ["lookup"], []) as primary,
        httpx.AsyncClient(
            transport=httpx.MockTransport(serve),
            headers={"Authorization": "Bearer secondary-credential"},
        ) as echo,
        asyncio.timeout(2),
    ):
        startup = upstream_mcp.register_configured_upstream_mcp(
            settings=config,
            registry=registry,
            http_client=primary,
            echo_http_client=echo,
        )
        if phase == "probe":
            await startup
            assert registry.get_executor(TOOL) is not None
            assert delete_finished.is_set()
            listed.clear()
            list_exited.clear()
            delete_finished.clear()
            delete_sessions.clear()
            mode = stall
            task = asyncio.create_task(
                upstream_mcp.is_demo_echo_available(settings=config)
            )
        else:
            task = asyncio.create_task(startup)

        if stall == "cancel":
            await listed.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            result = await task
            if phase == "probe":
                assert result is (stall == "none")

    assert listed.is_set() and list_exited.is_set()
    assert registry.get_executor("finance.lookup") is not None
    assert (registry.get_executor(TOOL) is not None) == (
        phase == "probe" or stall == "none"
    )
    assert delete_finished.is_set() == (stall == "none")
    # A DELETE already in flight is cancelled. A cancelled listing never
    # opens a second request after its deadline.
    assert delete_sessions == (["echo-session"] if stall in {"none", "delete"} else [])
