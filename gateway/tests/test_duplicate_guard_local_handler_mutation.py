"""Cross-key duplicate guard when a local handler changes its arguments.

The gateway stores one hash of a request, taken when it admits the call, on
the idempotency record, and the cross-key guard looks that hash up. The
receipt carries that same hash. The audit event is written after the tool
returns and hashes the request payload again. A local handler runs in
process, so it must not be able to change that payload: if it could, the
audit event would name a request nobody sent, and the evidence bundle would
report that it disagrees with the signed receipt it is linked to.

Every call here is a real ``POST /mcp/messages``. The only test inputs beyond
the request are the handler body, timing, and one injected refund fault.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import select

from app.core.config import DuplicateGuardMode, get_settings
from app.db.database import get_session_factory
from app.db.models import ControlPlaneAuditEventModel, IdempotencyRecordModel
from app.main import app
from app.schemas.billing import ServiceCategory
from app.services.agent_money import AgentMoney
from app.services.service_registry import get_service_registry
from app.services.signing_keys import sha256_hex
from tests.test_duplicate_guard_local_backend import (
    _ledger_count,
    _permit,
    _receipt_outcomes,
)
from tests.test_trust_helpers import provision_agent_wallet
from tests.test_upstream_retry_cap_enforcement import _call_body

# What every call in this file sends. Each call gets its own copy. One value
# sits two levels below the arguments, so only a deep copy protects it.
_ARGUMENTS: dict[str, Any] = {
    "items": ["A", "B"],
    "options": {"notify": True, "route": {"hops": ["x"]}},
}


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def _enforce(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(
        settings, "MCP_UPSTREAM_DUPLICATE_GUARD", DuplicateGuardMode.ENFORCE
    )
    monkeypatch.setattr(settings, "MCP_UPSTREAM_DUPLICATE_GUARD_OVERRIDES", "")


def _register_tool(tool_name: str, func: Callable[..., Any]) -> None:
    get_service_registry().register_local(
        service_id=tool_name,
        name="Test Local Tool",
        description="Test local tool for the cross-key duplicate guard",
        category=ServiceCategory.AGENT_COMMS,
        func=func,
        credits_per_unit=2.0,
        unit_name="call",
    )


def _register(tool_name: str, *, mutates: bool, raises: bool = False) -> dict[str, Any]:
    """Register a local tool that records what it was given on each run."""
    runs: dict[str, Any] = {"count": 0, "received": []}

    def _handler(items: list[str], options: dict[str, Any]) -> dict[str, Any]:
        runs["count"] += 1
        taken = list(items)
        runs["received"].append(
            json.loads(json.dumps({"items": taken, "options": options}))
        )
        if mutates:
            # In place, on the nested values the gateway parsed from the
            # request: a list emptied, a mapping entry rewritten, and a list
            # two levels down emptied.
            items.clear()
            options["notify"] = False
            options["route"]["hops"].clear()
        if raises:
            raise RuntimeError("injected tool failure")
        return {"taken": taken}

    _register_tool(tool_name, _handler)
    return runs


async def _call(
    client: AsyncClient,
    provisioned: dict[str, Any],
    *,
    tool_name: str,
    permit_id: str,
    key: str,
) -> Response:
    body = _call_body(
        tool_name=tool_name,
        wallet_id=provisioned["agent_wallet_id"],
        permit_id=permit_id,
        idempotency_key=key,
    )
    body["params"]["arguments"] = json.loads(json.dumps(_ARGUMENTS))
    return await client.post(
        "/mcp/messages", json=body, headers=provisioned["agent_headers"]
    )


def _admitted_hash(*, tool_name: str, wallet_id: str, permit_id: str) -> str:
    """The hash of the request as the caller sent it.

    Recomputed here from the caller's side, the way a client that kept its
    own record of the call would check a receipt.
    """
    return sha256_hex(
        {
            "tool_name": tool_name,
            "arguments": json.loads(json.dumps(_ARGUMENTS)),
            "wallet_id": wallet_id,
            "permit_id": permit_id,
        }
    )


async def _record_for(key: str) -> IdempotencyRecordModel:
    """Read back the idempotency record the gateway wrote for ``key``."""
    async with get_session_factory()() as session:
        return (
            await session.execute(
                select(IdempotencyRecordModel).where(
                    IdempotencyRecordModel.idempotency_key == key
                )
            )
        ).scalar_one()


async def _audit_request_hash(audit_event_id: str) -> str:
    """The request hash on the audit event the gateway linked to a receipt."""
    async with get_session_factory()() as session:
        event = await session.get(ControlPlaneAuditEventModel, audit_event_id)
        assert event is not None
        return json.loads(event.metadata_json)["request_hash"]


def _receipt_of(response: Response) -> dict[str, Any]:
    payload = response.json()
    if "error" in payload:
        return payload["error"]["data"]["receipt"]
    return payload["result"]["receipt"]


def _duplicate_denial(response: Response) -> dict[str, Any] | None:
    """The denial's ``error`` object, or None when the call was not refused."""
    error = response.json().get("error")
    if error and error["message"] == "duplicate_request_new_key":
        return error
    return None


async def _refund_down(*_args: Any, **_kwargs: Any) -> None:
    raise RuntimeError("refund down")


@pytest.mark.anyio
async def test_receipt_names_the_request_as_sent_when_the_handler_leaves_it_alone(
    client, clean_database, monkeypatch
):
    """The ordinary case: the receipt's hash is the hash of the request.

    This holds with or without the handler's own copy of the arguments, so it
    pins the receipt hash of a handler that changes nothing.
    """
    _enforce(monkeypatch)
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    tool_name = "guard.local.args.untouched"
    runs = _register(tool_name, mutates=False)
    try:
        permit_id = await _permit(
            client,
            wallet_id=wallet_id,
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            idem_key="permit-guard-local-args-untouched",
        )
        first = await _call(
            client,
            provisioned,
            tool_name=tool_name,
            permit_id=permit_id,
            key="guard-local-args-untouched-1",
        )
        assert first.status_code == 200, first.text
        receipt = first.json()["result"]["receipt"]
        assert receipt["outcome"] == "success"
        assert runs["received"] == [_ARGUMENTS]

        expected = _admitted_hash(
            tool_name=tool_name, wallet_id=wallet_id, permit_id=permit_id
        )
        record = await _record_for("guard-local-args-untouched-1")
        assert record.request_hash == expected
        assert receipt["request_hash"] == expected
        assert await _audit_request_hash(receipt["audit_event_id"]) == expected
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("raises", "refund_fails", "outcome"),
    [
        (False, False, "success"),
        (True, False, "failed_refunded"),
        (True, True, "failed_unrefunded"),
    ],
)
async def test_a_handler_that_changes_its_arguments_still_blocks_a_fresh_key(
    client, clean_database, monkeypatch, raises, refund_fails, outcome
):
    """The tool ran once. Whatever it did to its arguments, an identical
    request under a new key must find that run and must not start another."""
    _enforce(monkeypatch)
    provisioned = await provision_agent_wallet(client)
    wallet_id = provisioned["agent_wallet_id"]
    tool_name = f"guard.local.args.changed.{outcome}"
    runs = _register(tool_name, mutates=True, raises=raises)
    try:
        permit_id = await _permit(
            client,
            wallet_id=wallet_id,
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            idem_key=f"permit-guard-local-args-changed-{outcome}",
        )
        if refund_fails:
            with patch.object(AgentMoney, "refund_charge", _refund_down):
                first = await _call(
                    client,
                    provisioned,
                    tool_name=tool_name,
                    permit_id=permit_id,
                    key="guard-local-args-changed-1",
                )
        else:
            first = await _call(
                client,
                provisioned,
                tool_name=tool_name,
                permit_id=permit_id,
                key="guard-local-args-changed-1",
            )
        assert first.status_code == 200, first.text
        receipt = _receipt_of(first)
        assert receipt["outcome"] == outcome, first.text
        # The handler was given the request's values, and it did change the
        # values it was given.
        assert runs["received"] == [_ARGUMENTS]
        if not raises:
            content = first.json()["result"]["content"][0]["text"]
            assert json.loads(content) == {"taken": ["A", "B"]}
        ledger_after_first = await _ledger_count(wallet_id)

        duplicate = await _call(
            client,
            provisioned,
            tool_name=tool_name,
            permit_id=permit_id,
            key="guard-local-args-changed-2",
        )
        assert duplicate.status_code == 200, duplicate.text
        # Refused before any effect: no second run and no second debit.
        assert runs["count"] == 1, duplicate.text
        error = _duplicate_denial(duplicate)
        assert error is not None, duplicate.text
        assert await _ledger_count(wallet_id) == ledger_after_first
        assert await _receipt_outcomes(permit_id) == [outcome, "denied"]

        # The record, the receipt and the audit event all name the request
        # the gateway admitted, which is the request the caller sent. The
        # audit event is the one that depends on the handler's own copy.
        expected = _admitted_hash(
            tool_name=tool_name, wallet_id=wallet_id, permit_id=permit_id
        )
        record = await _record_for("guard-local-args-changed-1")
        assert record.request_hash == expected
        assert receipt["request_hash"] == expected
        assert await _audit_request_hash(receipt["audit_event_id"]) == expected
        assert error["data"]["details"] == {
            "prior_receipt_id": receipt["receipt_id"],
            "prior_outcome": outcome,
            "request_hash": expected,
        }
        # The evidence bundle only compares the receipt's hash with the hash
        # its audit event recorded, so it would pass if both changed together.
        # The comparisons with `expected` above are what tie both to the
        # request as sent. Without the handler's own copy the two differ and
        # this reports audit_request_hash_mismatch.
        evidence = await client.get(
            f"/v1/evidence/{receipt['receipt_id']}",
            headers=provisioned["agent_headers"],
        )
        assert evidence.status_code == 200, evidence.text
        assert evidence.json()["verification"]["request_hash"] == "ok"
    finally:
        get_service_registry().unregister_local(tool_name)


@pytest.mark.anyio
async def test_a_handler_that_changes_its_arguments_blocks_before_and_after_its_receipt(
    client, clean_database, monkeypatch
):
    """The guard reads the idempotency record while the call runs and the
    receipt once it is written. Both must carry the same hash, or the call
    stops blocking at the moment it finishes."""
    _enforce(monkeypatch)
    provisioned = await provision_agent_wallet(client)
    tool_name = "guard.local.args.changed.inflight"
    runs = {"count": 0}
    started = asyncio.Event()
    release = asyncio.Event()

    async def _slow(items: list[str], options: dict[str, Any]) -> dict[str, Any]:
        runs["count"] += 1
        taken = list(items)
        items.clear()
        options["notify"] = False
        options["route"]["hops"].clear()
        if runs["count"] == 1:
            # Only the first run waits, so a repeat the guard lets through
            # finishes and is counted instead of hanging the test.
            started.set()
            await release.wait()
        return {"taken": taken}

    _register_tool(tool_name, _slow)
    first_call = None
    try:
        permit_id = await _permit(
            client,
            wallet_id=provisioned["agent_wallet_id"],
            key_id=provisioned["key_id"],
            tool_name=tool_name,
            idem_key="permit-guard-local-args-changed-inflight",
        )
        first_call = asyncio.create_task(
            _call(
                client,
                provisioned,
                tool_name=tool_name,
                permit_id=permit_id,
                key="guard-local-args-inflight-1",
            )
        )
        await asyncio.wait_for(started.wait(), timeout=20)
        record = await _record_for("guard-local-args-inflight-1")

        while_running = await _call(
            client,
            provisioned,
            tool_name=tool_name,
            permit_id=permit_id,
            key="guard-local-args-inflight-2",
        )
        error = _duplicate_denial(while_running)
        assert error is not None, while_running.text
        assert error["data"]["details"] == {
            "prior_idempotency_record_id": record.record_id,
            "prior_state": "in_progress",
            "request_hash": record.request_hash,
        }

        release.set()
        first = await asyncio.wait_for(first_call, timeout=20)
        success = first.json()["result"]["receipt"]
        assert success["outcome"] == "success"

        after_settling = await _call(
            client,
            provisioned,
            tool_name=tool_name,
            permit_id=permit_id,
            key="guard-local-args-inflight-3",
        )
        assert runs["count"] == 1, after_settling.text
        error = _duplicate_denial(after_settling)
        assert error is not None, after_settling.text
        assert success["request_hash"] == record.request_hash
        assert error["data"]["details"] == {
            "prior_receipt_id": success["receipt_id"],
            "prior_outcome": "success",
            "request_hash": record.request_hash,
        }
    finally:
        release.set()
        if first_call is not None:
            await asyncio.wait({first_call}, timeout=20)
        get_service_registry().unregister_local(tool_name)
