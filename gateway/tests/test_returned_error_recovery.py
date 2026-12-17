"""Refunding AMW credits cannot determine or reverse a provider effect."""

from uuid import uuid4

import pytest

from app.core.config import DuplicateGuardMode, get_settings
from app.services.upstream_mcp import UpstreamMcpReturnedError
from tests.test_tool_diagnostics import pilot as pilot
from tests.test_upstream_retry_cap_enforcement import _upstream_result

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest.mark.parametrize("surface", ["legacy", "rest", "standard"])
async def test_returned_error_advice_on_first_response_and_replay(pilot, surface):
    client, agent, executor, body = pilot
    executor.mode = "returned_error"
    headers = {
        **agent["agent_headers"],
        "Accept": "application/json, text/event-stream",
    }
    if surface == "rest":
        data = body["params"]
        route = f"/mcp/tools/{data['name']}/invoke"
    else:
        data = body
        route = "/mcp" if surface == "standard" else "/mcp/messages"

    async def invoke(**extra):
        response = (
            await client.post(route, headers={**headers, **extra}, json=data)
        ).json()
        return response["detail"] if surface == "rest" else response["error"]["data"]

    first = await invoke(**{"X-AMW-Diagnostics": "1"})
    replay = await invoke(**{"X-AMW-Diagnostics": "1"})
    plain = await invoke()
    assert first["receipt"] == replay["receipt"] == plain["receipt"]
    assert "diagnostics" not in plain
    assert "remediation" not in plain["receipt"]
    for result in (first, replay):
        if surface == "rest":
            assert "upstream_result" not in result
        diagnostics = result["diagnostics"]
        assert diagnostics["reason_code"] == "upstream_returned_error"
        assert diagnostics["dispatch_count"] == 1
        assert diagnostics["remediation"]["type"] == "reconcile_before_retry"
    assert executor.dispatch_count == 1


async def test_pre_dispatch_failure_has_no_post_dispatch_advice(pilot):
    client, agent, executor, body = pilot
    executor.mode = "pre_dispatch_failure"
    headers = {**agent["agent_headers"], "X-AMW-Diagnostics": "1"}
    response = await client.post("/mcp/messages", headers=headers, json=body)
    diagnostics = response.json()["error"]["data"]["diagnostics"]
    assert diagnostics["reason_code"] == "upstream_pre_dispatch_failed"
    assert diagnostics["dispatch_count"] == executor.dispatch_count == 0
    assert "remediation" not in diagnostics


@pytest.mark.parametrize(
    "policy",
    [
        DuplicateGuardMode.AUTO,
        DuplicateGuardMode.OFF,
        DuplicateGuardMode.LOG,
        DuplicateGuardMode.PROTECT_PENDING,
        DuplicateGuardMode.ENFORCE,
    ],
)
async def test_credit_refund_does_not_reverse_a_completed_tool_action(
    pilot, monkeypatch, policy
):
    client, agent, executor, body = pilot
    monkeypatch.setattr(get_settings(), "MCP_UPSTREAM_DUPLICATE_GUARD", policy)
    effects = []

    async def apply_then_fail(arguments, *, before_dispatch, **kwargs):
        await before_dispatch()
        effects.append(dict(arguments))
        if len(effects) == 1:
            raise UpstreamMcpReturnedError(
                _upstream_result(
                    {
                        "content": [{"type": "text", "text": "confirmation failed"}],
                        "isError": True,
                    }
                )
            )
        return _upstream_result({"content": [], "isError": False})

    monkeypatch.setattr(executor, "call_tool", apply_then_fail)
    headers = {**agent["agent_headers"], "X-AMW-Diagnostics": "1"}

    async def invoke():
        return (await client.post("/mcp/messages", headers=headers, json=body)).json()

    first = (await invoke())["error"]["data"]
    assert first["receipt"]["outcome"] == "failed_refunded"
    assert first["receipt"]["credits_charged"] == "0"
    assert first["diagnostics"]["remediation"]["type"] == "reconcile_before_retry"
    assert (await invoke())["error"]["data"]["receipt"] == first["receipt"]
    assert effects == [body["params"]["arguments"]]

    # Deliberately ignore the advice to show why a fresh key is unsafe.
    body["params"]["mcpContext"]["idempotency_key"] = uuid4().hex
    fresh = await invoke()
    if policy in (DuplicateGuardMode.AUTO, DuplicateGuardMode.ENFORCE):
        assert fresh["error"]["message"] == "duplicate_request_new_key"
        assert len(effects) == 1
    else:
        assert fresh["result"]["receipt"]["outcome"] == "success"
        assert effects == [body["params"]["arguments"]] * 2
