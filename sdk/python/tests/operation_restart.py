"""Shared worker for the process-restart operation tests.

Run as a script, this module acts as one worker process. It reads a durable
operation record and talks to a mock gateway, then prints what it sent.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import httpx

import amw
from amw import AgentMiddlewareClient, SyncAgentMiddlewareClient, request_key

INTENT = "signed-intent-grant"


def outcome_payload(receipt_id: str = "receipt-success", *, sequence: int = 1) -> dict:
    return {
        "version": "outcome-v1",
        "receipt_id": receipt_id,
        "sequence": sequence,
        "signing_input": '{"version":"outcome-v1"}',
        "signature": "outcome-signature",
        "outcome": "delivery_uncertain",
        "observation_trust": "agent_self_report",
        "kid": "signing-key-1",
    }


def evidence_body(business_operation_id: str) -> dict:
    return {
        "schema_version": "amw-evidence-v0.1",
        "effect_contract_ref": "stripe:test-refund@1",
        "invocation_id": "invocation-1",
        "receipt_digest": "a" * 64,
        "business_operation_id": business_operation_id,
        "intended_effect_digest": "b" * 64,
        "observed_effect_digest": None,
        "verdict": "NO_EVIDENCE",
        "assertion_results": [],
        "observation_source": "agent_self_report",
        "evidence_ref": None,
        "observed_at": "2026-01-01T00:00:00Z",
    }


def _gateway(seen: list[dict]) -> httpx.MockTransport:
    async def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content) if request.content else None
        seen.append(
            {
                "method": request.method,
                "path": path,
                "api_key": request.headers.get("X-API-Key"),
                "key": request.headers.get("idempotency-key"),
                "intent": request.headers.get("X-AMW-Intent"),
                "body": body,
            }
        )
        if path == "/mcp/messages" and body is not None:
            receipt = {
                "receipt_id": "receipt-success",
                "permit_id": "permit-1",
                "wallet_id": "wallet-1",
                "key_id": "key-1",
                "tool": "partner.search",
                "request_hash": "request-hash",
                "response_hash": "response-hash",
                "ledger_entry_id": "ledger-1",
                "dispatch_attempt_id": "dispatch-1",
                "credits_authorized": "2",
                "credits_charged": "2",
                "outcome": "success",
                "audit_event_id": "audit-1",
                "created_at": datetime.now(timezone.utc).isoformat(),
                "signature": "receipt-signature",
                "signature_key_id": "signing-key-1",
            }
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {
                        "content": [{"type": "text", "text": '{"ok": true}'}],
                        "structuredContent": {"ok": True},
                        "isError": False,
                        "receipt": receipt,
                    },
                },
            )
        if (request.method, path) == ("GET", "/v1/receipts/receipt-success/outcome"):
            return httpx.Response(200, json=outcome_payload())
        if (request.method, path) == ("POST", "/v1/receipts/receipt-success/evidence"):
            return httpx.Response(200, json=outcome_payload(sequence=2))
        raise AssertionError(f"unexpected request: {request.method} {path}")

    return httpx.MockTransport(handler)


async def _async_worker(record: dict, recover: bool, seen: list[dict]) -> dict:
    key = request_key.for_operation(**record["identity"])
    sequences: list[int] = []
    async with AgentMiddlewareClient(
        api_key="test-key", base_url="http://test", transport=_gateway(seen)
    ) as client:
        result = await client.invoke_tool(
            "partner.search",
            {"query": "stable-operation"},
            wallet_id="wallet-1",
            permit_id="permit-1",
            idempotency_key=key,
            intent=record["intent"],
        )
        receipt_id = result.receipt.receipt_id
        if recover:
            outcome = await client.get_outcome(receipt_id)
            evidence = evidence_body(record["identity"]["business_operation_id"])
            revised = await client.submit_evidence(receipt_id, evidence)
            sequences = [outcome["sequence"], revised["sequence"]]
    return {"key": key, "receipt_id": receipt_id, "sequences": sequences}


def _sync_worker(record: dict, recover: bool, seen: list[dict]) -> dict:
    key = request_key.for_operation(**record["identity"])
    sequences: list[int] = []
    with SyncAgentMiddlewareClient(
        api_key="test-key", base_url="http://test", transport=_gateway(seen)
    ) as client:
        result = client.invoke_tool(
            "partner.search",
            {"query": "stable-operation"},
            wallet_id="wallet-1",
            permit_id="permit-1",
            idempotency_key=key,
            intent=record["intent"],
        )
        receipt_id = result.receipt.receipt_id
        if recover:
            outcome = client.get_outcome(receipt_id)
            evidence = evidence_body(record["identity"]["business_operation_id"])
            revised = client.submit_evidence(receipt_id, evidence)
            sequences = [outcome["sequence"], revised["sequence"]]
    return {"key": key, "receipt_id": receipt_id, "sequences": sequences}


def _run_worker(mode: str, record: Path, *, recover: bool) -> dict:
    sdk_root = str(Path(amw.__file__).resolve().parents[1])
    script = str(Path(__file__).resolve())
    argv = [script, mode, str(record), "recover" if recover else "start"]
    code = (
        "import runpy, sys\n"
        f"sys.path.insert(0, {sdk_root!r})\n"
        f"sys.argv = {argv!r}\n"
        f"runpy.run_path({script!r}, run_name='__main__')\n"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-c", code],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def assert_operation_survives_restart(mode: str, record: Path, identity: dict) -> None:
    """Start an operation in one process and recover it in a second process."""
    record.write_text(json.dumps({"identity": identity, "intent": INTENT}))
    first = _run_worker(mode, record, recover=False)
    second = _run_worker(mode, record, recover=True)

    expected = request_key.for_operation(**identity)
    assert os.getpid() not in (first["pid"], second["pid"])
    assert first["key"] == second["key"] == expected
    assert first["receipt_id"] == second["receipt_id"] == "receipt-success"
    for worker in (first, second):
        invoke = worker["seen"][0]
        assert invoke["path"] == "/mcp/messages"
        assert invoke["key"] == expected
        assert invoke["body"]["params"]["mcpContext"]["idempotency_key"] == expected
        assert invoke["intent"] == INTENT
        assert "intent" not in invoke["body"]["params"]
    assert first["seen"][0]["body"] == second["seen"][0]["body"]

    read, submit = second["seen"][1:]
    assert (read["method"], read["path"]) == ("GET", "/v1/receipts/receipt-success/outcome")
    assert (submit["method"], submit["path"]) == (
        "POST",
        "/v1/receipts/receipt-success/evidence",
    )
    assert read["api_key"] == submit["api_key"] == "test-key"
    assert submit["body"] == evidence_body(identity["business_operation_id"])
    assert second["sequences"] == [1, 2]


if __name__ == "__main__":
    mode, record_path, phase = sys.argv[1:]
    record = json.loads(Path(record_path).read_text())
    seen: list[dict] = []
    recover = phase == "recover"
    if mode == "async":
        report = asyncio.run(_async_worker(record, recover, seen))
    else:
        report = _sync_worker(record, recover, seen)
    print(json.dumps({**report, "pid": os.getpid(), "seen": seen}))
