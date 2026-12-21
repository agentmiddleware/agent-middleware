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
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock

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


def test_scripts_import_the_expected_sdk() -> None:
    """Source runs need the checkout. Distribution runs must import the installed wheel."""
    from importlib.metadata import distribution

    import b2a_sdk

    expected = os.environ.get("AMW_EXAMPLE_WHEEL_VERSION")
    if expected is not None:
        dist = distribution("amw-sdk")
        installed = Path(b2a_sdk.__file__).resolve()
        assert not _SDK_SRC.exists()
        assert dist.version == expected == b2a_sdk.__version__
        assert installed.is_relative_to(Path(sys.prefix).resolve())
        assert installed.samefile(dist.locate_file("b2a_sdk/__init__.py"))
        return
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


def test_receipt_id_tolerates_missing_metadata() -> None:
    assert call_with_retry.receipt_id({}) is None
    assert call_with_retry.receipt_id({"meta": {}}) is None


@pytest.mark.parametrize("permit_id", ["", "   "])
def test_blank_permit_never_falls_back_to_auto_mint(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], permit_id: str
) -> None:
    monkeypatch.setenv("AGENT_API_KEY", "")
    monkeypatch.setenv("AMW_PERMIT_ID", permit_id)
    call = AsyncMock()
    monkeypatch.setattr(call_with_retry, "call_once", call)
    assert asyncio.run(call_with_retry.main()) == 1
    assert "AMW_PERMIT_ID is blank" in capsys.readouterr().out
    call.assert_not_awaited()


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
