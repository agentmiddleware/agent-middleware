"""ExactlyOnce v2 P1 gateway fix: pre-dispatch denial releases the key.

Covers the Dec 26 2026 decision (gateway defect, fix the gateway):

* P1 FIXED: a key denied pre-dispatch under an exhausted permit
  (``permit_budget_exceeded``: no dispatch, no debit) retried under a
  fresh valid permit is accepted and processed exactly once.
* P2 UNCHANGED: a key accepted under one permit retried under a
  different permit still fails with ``idempotency_key_reused``.
* UNCHANGED: a same-key retry with a changed payload still fails
  closed with ``idempotency_key_reused`` (both after an accepted call
  and after a pre-dispatch denial when the fresh-permit retry also
  changes the arguments).
* UNCHANGED: a same-permit retry of a stored denial with an identical
  payload still replays that denial (same signed receipt, no dispatch).

These run on the default policy (MCP_RELEASE_EFFECT_FREE_DENIALS off):
the P1 release is unconditional and does not depend on that flag.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.db.database import get_session_factory
from app.db.models import LedgerEntryModel
from app.main import app
from app.schemas.billing import LedgerAction
from app.services.service_registry import get_service_registry
from tests.test_mcp_upstream_governed import (
    FakeUpstreamExecutor,
    _call_body,
    _register_upstream,
)
from tests.test_trust_helpers import create_tool_permit, provision_agent_wallet

pytestmark = pytest.mark.anyio


@pytest.fixture
async def client() -> AsyncClient:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as value:
        yield value


async def _debit_count(wallet_id: str) -> int:
    async with get_session_factory()() as session:
        rows = list(
            (
                await session.execute(
                    select(LedgerEntryModel).where(
                        LedgerEntryModel.wallet_id == wallet_id,
                        LedgerEntryModel.action == LedgerAction.DEBIT.value,
                    )
                )
            ).scalars()
        )
        return len(rows)


async def _post(client: AsyncClient, provisioned: dict, body: dict) -> dict:
    resp = await client.post(
        "/mcp/messages", json=body, headers=provisioned["agent_headers"]
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _is_success(payload: dict) -> bool:
    return "result" in payload and payload["result"] is not None


def _error_message(payload: dict) -> str:
    err = payload.get("error") or {}
    return str(err.get("message") or "")


def _receipt(payload: dict) -> dict | None:
    result = payload.get("result")
    if isinstance(result, dict) and isinstance(result.get("receipt"), dict):
        return result["receipt"]
    err = payload.get("error") or {}
    data = err.get("data") if isinstance(err, dict) else None
    if isinstance(data, dict) and isinstance(data.get("receipt"), dict):
        return data["receipt"]
    return None


async def test_p1_denied_under_exhausted_permit_retry_fresh_accepted_once(
    client: AsyncClient, clean_database: None
) -> None:
    tool = f"p1-fresh-{uuid4().hex[:8]}"
    executor = FakeUpstreamExecutor("success")
    _register_upstream(tool, executor)
    try:
        provisioned = await provision_agent_wallet(client)
        wallet_id = provisioned["agent_wallet_id"]
        # Each permit pays for exactly one call (price 2).
        permit_a = await create_tool_permit(
            client,
            wallet_id=wallet_id,
            key_id=provisioned["key_id"],
            tool_name=tool,
            max_credits=2,
            idem_key=f"p1-a-{uuid4().hex}",
        )
        permit_b = await create_tool_permit(
            client,
            wallet_id=wallet_id,
            key_id=provisioned["key_id"],
            tool_name=tool,
            max_credits=2,
            idem_key=f"p1-b-{uuid4().hex}",
        )
        first_key = f"p1-first-{uuid4().hex}"
        denied_key = f"p1-denied-{uuid4().hex}"

        first = await _post(
            client,
            provisioned,
            _call_body(
                tool_name=tool,
                wallet_id=wallet_id,
                permit_id=permit_a["permit_id"],
                idempotency_key=first_key,
                message="hello",
            ),
        )
        assert _is_success(first), first
        assert executor.dispatch_count == 1

        denied = await _post(
            client,
            provisioned,
            _call_body(
                tool_name=tool,
                wallet_id=wallet_id,
                permit_id=permit_a["permit_id"],
                idempotency_key=denied_key,
                message="hello",
            ),
        )
        assert not _is_success(denied), denied
        denied_receipt = _receipt(denied)
        assert denied_receipt is not None, denied
        assert denied_receipt["reason_code"] == "permit_budget_exceeded", denied
        assert executor.dispatch_count == 1
        assert await _debit_count(wallet_id) == 1

        # Fresh permit retry: must be accepted and processed once.
        retried = await _post(
            client,
            provisioned,
            _call_body(
                tool_name=tool,
                wallet_id=wallet_id,
                permit_id=permit_b["permit_id"],
                idempotency_key=denied_key,
                message="hello",
            ),
        )
        assert _is_success(retried), retried
        retried_receipt = _receipt(retried)
        assert (
            retried_receipt is not None and retried_receipt["outcome"] == "success"
        ), retried
        assert executor.dispatch_count == 2
        assert await _debit_count(wallet_id) == 2

        # Identical retry under the fresh permit replays, no second dispatch.
        replay = await _post(
            client,
            provisioned,
            _call_body(
                tool_name=tool,
                wallet_id=wallet_id,
                permit_id=permit_b["permit_id"],
                idempotency_key=denied_key,
                message="hello",
            ),
        )
        assert _is_success(replay), replay
        assert executor.dispatch_count == 2
        assert await _debit_count(wallet_id) == 2
    finally:
        get_service_registry().unregister_local(tool)


async def test_p2_accepted_retry_other_permit_still_reused(
    client: AsyncClient, clean_database: None
) -> None:
    tool = f"p2-other-{uuid4().hex[:8]}"
    executor = FakeUpstreamExecutor("success")
    _register_upstream(tool, executor)
    try:
        provisioned = await provision_agent_wallet(client)
        wallet_id = provisioned["agent_wallet_id"]
        permit_a = await create_tool_permit(
            client,
            wallet_id=wallet_id,
            key_id=provisioned["key_id"],
            tool_name=tool,
            max_credits=2,
            idem_key=f"p2-a-{uuid4().hex}",
        )
        permit_b = await create_tool_permit(
            client,
            wallet_id=wallet_id,
            key_id=provisioned["key_id"],
            tool_name=tool,
            max_credits=2,
            idem_key=f"p2-b-{uuid4().hex}",
        )
        key = f"p2-key-{uuid4().hex}"
        accepted = await _post(
            client,
            provisioned,
            _call_body(
                tool_name=tool,
                wallet_id=wallet_id,
                permit_id=permit_a["permit_id"],
                idempotency_key=key,
                message="hello",
            ),
        )
        assert _is_success(accepted), accepted
        assert executor.dispatch_count == 1

        retried = await _post(
            client,
            provisioned,
            _call_body(
                tool_name=tool,
                wallet_id=wallet_id,
                permit_id=permit_b["permit_id"],
                idempotency_key=key,
                message="hello",
            ),
        )
        assert _error_message(retried) == "idempotency_key_reused", retried
        assert executor.dispatch_count == 1
        assert await _debit_count(wallet_id) == 1
    finally:
        get_service_registry().unregister_local(tool)


async def test_changed_payload_after_accept_still_conflicts(
    client: AsyncClient, clean_database: None
) -> None:
    tool = f"p1-changed-accept-{uuid4().hex[:8]}"
    executor = FakeUpstreamExecutor("success")
    _register_upstream(tool, executor)
    try:
        provisioned = await provision_agent_wallet(client)
        wallet_id = provisioned["agent_wallet_id"]
        permit = await create_tool_permit(
            client,
            wallet_id=wallet_id,
            key_id=provisioned["key_id"],
            tool_name=tool,
            idem_key=f"changed-a-{uuid4().hex}",
        )
        key = f"changed-key-{uuid4().hex}"
        accepted = await _post(
            client,
            provisioned,
            _call_body(
                tool_name=tool,
                wallet_id=wallet_id,
                permit_id=permit["permit_id"],
                idempotency_key=key,
                message="hello",
            ),
        )
        assert _is_success(accepted), accepted
        changed = await _post(
            client,
            provisioned,
            _call_body(
                tool_name=tool,
                wallet_id=wallet_id,
                permit_id=permit["permit_id"],
                idempotency_key=key,
                message="different",
            ),
        )
        assert _error_message(changed) == "idempotency_key_reused", changed
        assert executor.dispatch_count == 1
        assert await _debit_count(wallet_id) == 1
    finally:
        get_service_registry().unregister_local(tool)


async def test_changed_payload_with_fresh_permit_after_denial_still_conflicts(
    client: AsyncClient, clean_database: None
) -> None:
    tool = f"p1-changed-denied-{uuid4().hex[:8]}"
    executor = FakeUpstreamExecutor("success")
    _register_upstream(tool, executor)
    try:
        provisioned = await provision_agent_wallet(client)
        wallet_id = provisioned["agent_wallet_id"]
        permit_a = await create_tool_permit(
            client,
            wallet_id=wallet_id,
            key_id=provisioned["key_id"],
            tool_name=tool,
            max_credits=2,
            idem_key=f"chg-den-a-{uuid4().hex}",
        )
        permit_b = await create_tool_permit(
            client,
            wallet_id=wallet_id,
            key_id=provisioned["key_id"],
            tool_name=tool,
            max_credits=2,
            idem_key=f"chg-den-b-{uuid4().hex}",
        )
        first_key = f"chg-first-{uuid4().hex}"
        denied_key = f"chg-denied-{uuid4().hex}"
        first = await _post(
            client,
            provisioned,
            _call_body(
                tool_name=tool,
                wallet_id=wallet_id,
                permit_id=permit_a["permit_id"],
                idempotency_key=first_key,
                message="hello",
            ),
        )
        assert _is_success(first), first
        denied = await _post(
            client,
            provisioned,
            _call_body(
                tool_name=tool,
                wallet_id=wallet_id,
                permit_id=permit_a["permit_id"],
                idempotency_key=denied_key,
                message="hello",
            ),
        )
        assert _receipt(denied) is not None
        assert _receipt(denied)["reason_code"] == "permit_budget_exceeded", denied

        changed = await _post(
            client,
            provisioned,
            _call_body(
                tool_name=tool,
                wallet_id=wallet_id,
                permit_id=permit_b["permit_id"],
                idempotency_key=denied_key,
                message="different",
            ),
        )
        assert _error_message(changed) == "idempotency_key_reused", changed
        assert executor.dispatch_count == 1
        assert await _debit_count(wallet_id) == 1
    finally:
        get_service_registry().unregister_local(tool)


async def test_same_permit_denied_retry_replays_denial(
    client: AsyncClient, clean_database: None
) -> None:
    tool = f"p1-same-permit-{uuid4().hex[:8]}"
    executor = FakeUpstreamExecutor("success")
    _register_upstream(tool, executor)
    try:
        provisioned = await provision_agent_wallet(client)
        wallet_id = provisioned["agent_wallet_id"]
        permit_a = await create_tool_permit(
            client,
            wallet_id=wallet_id,
            key_id=provisioned["key_id"],
            tool_name=tool,
            max_credits=2,
            idem_key=f"same-a-{uuid4().hex}",
        )
        first_key = f"same-first-{uuid4().hex}"
        denied_key = f"same-denied-{uuid4().hex}"
        first = await _post(
            client,
            provisioned,
            _call_body(
                tool_name=tool,
                wallet_id=wallet_id,
                permit_id=permit_a["permit_id"],
                idempotency_key=first_key,
                message="hello",
            ),
        )
        assert _is_success(first), first
        denied = await _post(
            client,
            provisioned,
            _call_body(
                tool_name=tool,
                wallet_id=wallet_id,
                permit_id=permit_a["permit_id"],
                idempotency_key=denied_key,
                message="hello",
            ),
        )
        receipt = _receipt(denied)
        assert (
            receipt is not None and receipt["reason_code"] == "permit_budget_exceeded"
        ), denied
        replay = await _post(
            client,
            provisioned,
            _call_body(
                tool_name=tool,
                wallet_id=wallet_id,
                permit_id=permit_a["permit_id"],
                idempotency_key=denied_key,
                message="hello",
            ),
        )
        replay_receipt = _receipt(replay)
        assert replay_receipt is not None, replay
        assert replay_receipt["receipt_id"] == receipt["receipt_id"], replay
        assert executor.dispatch_count == 1
        assert await _debit_count(wallet_id) == 1
    finally:
        get_service_registry().unregister_local(tool)
