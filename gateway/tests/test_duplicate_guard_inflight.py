"""Preflight and atomic admission must agree while a paid attempt is in flight."""

import asyncio
from uuid import uuid4

import pytest

from app.core.config import DuplicateGuardMode, get_settings
from tests.test_tool_diagnostics import _snapshot, pilot as _pilot

pilot = _pilot


@pytest.mark.anyio
@pytest.mark.parametrize("phase", ["prepared", "dispatch_claimed"])
async def test_protect_pending_during_dispatch(pilot, monkeypatch, phase):
    client, agent, executor, body = pilot
    monkeypatch.setattr(
        get_settings(),
        "MCP_UPSTREAM_DUPLICATE_GUARD",
        DuplicateGuardMode.PROTECT_PENDING,
    )
    paused, resume = asyncio.Event(), asyncio.Event()
    call_tool = executor.call_tool

    async def pause_at_claim(*args, before_dispatch, **kwargs):
        async def boundary():
            # A regression must let the second call finish and fail the assertion.
            if paused.is_set():
                await before_dispatch()
                return
            if phase == "dispatch_claimed":
                await before_dispatch()
            paused.set()
            await resume.wait()
            if phase == "prepared":
                await before_dispatch()

        return await call_tool(*args, before_dispatch=boundary, **kwargs)

    monkeypatch.setattr(executor, "call_tool", pause_at_claim)
    headers = agent["agent_headers"]
    params = body["params"]

    async def invoke(context):
        request = {**body, "params": {**params, "mcpContext": context}}
        reply = await client.post("/mcp/messages", headers=headers, json=request)
        assert reply.status_code == 200
        return reply.json()

    first = asyncio.create_task(invoke(params["mcpContext"]))
    try:
        await asyncio.wait_for(paused.wait(), timeout=10)
        before = await _snapshot(params)
        retry = {**params["mcpContext"], "idempotency_key": uuid4().hex}
        preview = await client.post(
            "/v1/tools/preflight",
            headers=headers,
            json={"tool": params["name"], "arguments": params["arguments"], **retry},
        )
        assert preview.json()["decision"] == "deny"
        assert preview.json()["reason_code"] == "duplicate_request_new_key"
        assert await _snapshot(params) == before

        denied = (await invoke(retry))["error"]
        assert denied["message"] == "duplicate_request_new_key"
        prior = denied["data"]["details"]
        assert prior["prior_state"] == phase
        # A denial creates a receipt but cannot spend wallet or permit credits.
        assert (await _snapshot(params))[:2] == before[:2]
    finally:
        resume.set()
        original = await first

    receipt = original["result"]["receipt"]
    assert receipt["outcome"] == "success"
    assert receipt["dispatch_attempt_id"] == prior["prior_attempt_id"]
    assert executor.dispatch_count == 1

    # A fresh, intentional repeat is allowed after a confirmed success.
    another = await invoke({**retry, "idempotency_key": uuid4().hex})
    assert another["result"]["receipt"]["outcome"] == "success"
    assert executor.dispatch_count == 2
