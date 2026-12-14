"""Tests for the runnable example scripts.

Import side effects are part of the contract: each script inserts the repo
SDK source on sys.path, and the dry-run and MCP demos report failure with a
non-zero status instead of looking successful.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import subprocess
import sys
from contextlib import asynccontextmanager
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import dry_run_example
import httpx
import mcp_tool_example
import one_tool_call
import pytest

_REPO_ROOT = Path(os.path.abspath(dry_run_example.__file__)).parents[1]
_SDK_SRC = _REPO_ROOT / "sdk" / "python" / "src"
_RETRY_PATH = _REPO_ROOT / "examples" / "mcp-client" / "call_with_retry.py"
_retry_spec = importlib.util.spec_from_file_location("call_with_retry", _RETRY_PATH)
assert _retry_spec is not None and _retry_spec.loader is not None
call_with_retry = importlib.util.module_from_spec(_retry_spec)
sys.modules[_retry_spec.name] = call_with_retry
_retry_spec.loader.exec_module(call_with_retry)


def test_scripts_insert_the_repo_sdk_source() -> None:
    """A clean clone must import b2a_sdk from sdk/python/src, not a missing directory."""
    assert (_SDK_SRC / "b2a_sdk" / "__init__.py").is_file()
    assert str(_SDK_SRC) in sys.path
    missing = _REPO_ROOT / "b2a_sdk" / "src"
    assert str(missing) not in sys.path


def test_register_replays_tools_through_the_callback(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """--register must show the callback output. Decoration already ran at import."""
    asyncio.run(mcp_tool_example.register_tools())
    out = capsys.readouterr().out
    assert "Registered tool: data-processor" in out
    assert "Registered tool: url-summarizer" in out
    assert "Registered tool: image-generator" in out


def test_dry_run_failure_returns_nonzero(monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed demo must not exit as if the simulation completed."""

    async def boom() -> None:
        raise RuntimeError("api down")

    monkeypatch.setattr(dry_run_example, "demo_simulation", boom)
    assert asyncio.run(dry_run_example.main()) == 1


def test_equal_workflow_costs_are_not_called_cheaper() -> None:
    """Equal totals are a tie. The lower total is the one called cheaper."""
    assert "same" in dry_run_example._cheaper_label(5, 5).lower()
    assert dry_run_example._cheaper_label(1, 2).startswith("Workflow A")
    assert dry_run_example._cheaper_label(3, 1).startswith("Workflow B")


def test_receipt_id_reads_meta_or_alias() -> None:
    """The MCP SDK dumps the field as meta. Some callers still send _meta."""
    receipt = {"receipt_id": "rcpt-1", "outcome": "success"}
    meta_result = {"meta": {call_with_retry.RECEIPT_META_KEY: receipt}}
    alias_result = {"_meta": {call_with_retry.RECEIPT_META_KEY: receipt}}
    assert call_with_retry.receipt_id(meta_result) == "rcpt-1"
    assert call_with_retry._outcome(meta_result) == "success"
    assert call_with_retry.receipt_id(alias_result) == "rcpt-1"
    assert call_with_retry.receipt_id({}) is None
    assert call_with_retry.receipt_id({"meta": {}}) is None


@pytest.mark.parametrize(
    ("tool", "field", "permit_id"),
    [
        ("partner.notes.write", "text", "explicit-permit"),
        ("partner.notes.write", "text", None),
        ("partner.echo", "message", None),
        ("partner.echo", "message", "explicit-permit"),
    ],
)
def test_retry_uses_the_same_permit_and_key_on_both_calls(
    monkeypatch: pytest.MonkeyPatch, tool: str, field: str, permit_id: str | None
) -> None:
    monkeypatch.setenv("AGENT_API_KEY", "local-test-key")
    monkeypatch.setattr(call_with_retry, "TOOL", tool)
    if permit_id is None:
        monkeypatch.delenv("AMW_PERMIT_ID", raising=False)
    else:
        monkeypatch.setenv("AMW_PERMIT_ID", permit_id)
    keys = []
    calls = []

    @asynccontextmanager
    async def stream(_url, *, http_client):
        keys.append(http_client.headers["Idempotency-Key"])
        yield None, None, None

    @asynccontextmanager
    async def session(_read, _write):
        result = Mock()
        result.model_dump.return_value = {
            "meta": {
                call_with_retry.RECEIPT_META_KEY: {
                    "receipt_id": "rcpt-same",
                    "outcome": "success",
                    "permit_id": permit_id or "auto-permit",
                }
            }
        }
        client = AsyncMock()
        client.call_tool.return_value = result
        yield client
        calls.append(client.call_tool.call_args)

    monkeypatch.setattr(call_with_retry, "streamable_http_client", stream)
    monkeypatch.setattr(call_with_retry, "ClientSession", session)
    assert asyncio.run(call_with_retry.main()) == 0
    assert len(keys) == 2 and keys[0] and keys[0] == keys[1]
    assert len(calls) == 2 and calls[0] == calls[1]
    assert calls[0].args == (tool, {field: "hello from an MCP client"})
    expected = {"io.agentmiddleware/permit_id": permit_id} if permit_id else None
    assert calls[0].kwargs == {"meta": expected}


@pytest.mark.parametrize("permit_id", ["", "   "])
def test_blank_permit_never_falls_back_to_auto_mint(
    monkeypatch: pytest.MonkeyPatch, permit_id: str
) -> None:
    monkeypatch.setenv("AGENT_API_KEY", "local-test-key")
    monkeypatch.setenv("AMW_PERMIT_ID", permit_id)
    call = AsyncMock()
    monkeypatch.setattr(call_with_retry, "call_once", call)
    assert asyncio.run(call_with_retry.main()) == 1
    call.assert_not_awaited()


@pytest.mark.parametrize(
    ("outcome", "receipt_permit"), [("denied", "requested"), ("success", "wrong")]
)
def test_retry_stops_on_denial_or_unexpected_permit(
    monkeypatch: pytest.MonkeyPatch, outcome: str, receipt_permit: str
) -> None:
    monkeypatch.setenv("AGENT_API_KEY", "local-test-key")
    monkeypatch.setenv("AMW_PERMIT_ID", "requested")
    receipt = {
        "receipt_id": "rcpt-same",
        "outcome": outcome,
        "permit_id": receipt_permit,
    }
    call = AsyncMock(return_value={"meta": {call_with_retry.RECEIPT_META_KEY: receipt}})
    monkeypatch.setattr(call_with_retry, "call_once", call)
    assert asyncio.run(call_with_retry.main()) == 1
    call.assert_awaited_once()


def test_retry_mismatch_returns_nonzero(monkeypatch: pytest.MonkeyPatch) -> None:
    """The script's job is one receipt reused on retry. A second id is a failure."""
    calls = {"n": 0}

    async def fake(_api_key: str, _key: str, _permit: str | None) -> dict:
        calls["n"] += 1
        return {
            "meta": {
                call_with_retry.RECEIPT_META_KEY: {
                    "receipt_id": f"rcpt-{calls['n']}",
                    "outcome": "success",
                }
            }
        }

    monkeypatch.setenv("AGENT_API_KEY", "local-test-key")
    monkeypatch.delenv("AMW_PERMIT_ID", raising=False)
    monkeypatch.setattr(call_with_retry, "call_once", fake)
    assert asyncio.run(call_with_retry.main()) == 1


def test_retry_same_receipt_returns_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    """Matching receipt ids are the successful demo."""

    async def fake(_api_key: str, _key: str, _permit: str | None) -> dict:
        return {
            "meta": {
                call_with_retry.RECEIPT_META_KEY: {
                    "receipt_id": "rcpt-same",
                    "outcome": "success",
                }
            }
        }

    monkeypatch.setenv("AGENT_API_KEY", "local-test-key")
    monkeypatch.delenv("AMW_PERMIT_ID", raising=False)
    monkeypatch.setattr(call_with_retry, "call_once", fake)
    assert asyncio.run(call_with_retry.main()) == 0


@pytest.mark.parametrize("error_call", [1, 2])
def test_retry_tool_error_returns_nonzero(
    monkeypatch: pytest.MonkeyPatch, error_call: int
) -> None:
    """A matching receipt does not make a failed tool call successful."""
    calls = 0

    async def fake(_api_key: str, _key: str, _permit: str | None) -> dict:
        nonlocal calls
        calls += 1
        return {
            "isError": calls == error_call,
            "meta": {
                call_with_retry.RECEIPT_META_KEY: {
                    "receipt_id": "rcpt-same",
                    "outcome": "success",
                }
            },
        }

    monkeypatch.setenv("AGENT_API_KEY", "local-test-key")
    monkeypatch.delenv("AMW_PERMIT_ID", raising=False)
    monkeypatch.setattr(call_with_retry, "call_once", fake)
    assert asyncio.run(call_with_retry.main()) == 1
    assert calls == error_call


def _status_error(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "http://127.0.0.1:9/v1/billing/wallets/sponsor")
    return httpx.HTTPStatusError(
        "error", request=request, response=httpx.Response(status, request=request)
    )


def test_dry_run_403_names_the_admin_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Issue #361: a wallet-scoped key gets 403; say which key the script needs."""
    hints = " ".join(dry_run_example._failure_hints(_status_error(403)))
    assert "bootstrap admin key" in hints
    assert "VALID_API_KEYS" in hints
    assert "localhost:8000" not in hints


def test_dry_run_connection_hint_uses_configured_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(dry_run_example, "API_URL", "http://127.0.0.1:9")
    hints = " ".join(dry_run_example._failure_hints(httpx.ConnectError("refused")))
    assert "http://127.0.0.1:9" in hints
    assert "localhost:8000" not in hints
    not_found = " ".join(dry_run_example._failure_hints(_status_error(404)))
    assert "ENABLE_PROOF_SURFACES=true" in not_found
    assert "http://127.0.0.1:9" in not_found


def test_dry_run_prints_server_initial_balance() -> None:
    source = Path(dry_run_example.__file__).read_text()
    assert "Initial virtual balance: {sim.initial_balance}" in source


def test_one_tool_call_runs_without_error() -> None:
    """Isolate gateway settings and singleton services from other example fixtures."""
    completed = subprocess.run(
        [sys.executable, one_tool_call.__file__],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    out = completed.stdout
    assert "Receipt ID: rcpt-" in out
    assert "Tool: partner.notes.write\n" in out
    assert "Outcome: success\n" in out
    assert "Credits charged: 2.00000000\n" in out
    assert "Verification: valid\n" in out


def test_serve_awaits_the_async_server_inside_the_running_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Issue #359: --serve runs under asyncio.run, so it must not call asyncio.run again."""
    import b2a_sdk.mcp

    calls: list[dict[str, object]] = []

    async def fake_serve_async(**kwargs: object) -> None:
        asyncio.get_running_loop()
        calls.append(kwargs)

    def nested_serve(**kwargs: object) -> None:
        asyncio.run(fake_serve_async(**kwargs))

    monkeypatch.setenv("B2A_API_URL", "http://127.0.0.1:9")
    monkeypatch.setattr(b2a_sdk.mcp, "serve_async", fake_serve_async)
    monkeypatch.setattr(b2a_sdk.mcp, "serve", nested_serve)

    asyncio.run(mcp_tool_example.main_serve())

    assert calls == [{"transport": "stdio", "api_url": "http://127.0.0.1:9"}]


def test_typed_action_fixture_runs_without_network() -> None:
    """Run the real fixture in isolation and reject any attempted socket connection."""
    script = _REPO_ROOT / "examples" / "typed-action" / "demo.py"
    runner = """
import runpy
import socket
import sys

def reject_network(*args, **kwargs):
    raise AssertionError("typed action fixture attempted network access")

socket.create_connection = reject_network
socket.socket.connect = reject_network
socket.socket.connect_ex = reject_network
runpy.run_path(sys.argv[1], run_name="__main__")
"""
    completed = subprocess.run(
        [sys.executable, "-c", runner, str(script)],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    result = json.loads(completed.stdout.strip().splitlines()[-1])
    assert result["receipt_id"]
    assert result["receipt_id"] == result["retry_receipt_id"]
    assert result["sdk_refusal"] == "action_payload_mismatch"
    assert result["gateway_refusal"] == "action_payload_mismatch"
    assert result["dispatch_count"] == 1
    assert Decimal(result["credits_charged"]) == Decimal(result["configured_cost"])
    assert f"Receipt ID: {result['receipt_id']}" in completed.stdout
