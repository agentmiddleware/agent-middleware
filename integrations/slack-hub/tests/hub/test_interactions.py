"""Approve and Deny clicks go through POST /slack/interactions."""

from __future__ import annotations

import json
from datetime import timedelta
from decimal import Decimal
from urllib.parse import urlencode

from slack_hub.db import Approval, Task
from tests.hub.conftest import NOW, signed_slack

_OWNER = "00000000-0000-4000-8000-0000000000aa"
_OTHER = "00000000-0000-4000-8000-0000000000bb"


async def _pending(hub, task_id: str) -> None:
    async with hub.factory() as session:
        async with session.begin():
            session.add(
                Task(
                    task_id=task_id,
                    org_id="T_TEST",
                    channel_id="C_CONNECT",
                    thread_ts=None,
                    requester_user_id="U_REQUESTER",
                    assigned_bot_id="worker-bot",
                    title="approve me",
                    input_text="approve me",
                    state="pending_approval",
                    requires_approval=True,
                    budget_credits=Decimal("10"),
                    spent_credits=Decimal("0"),
                    max_turns=4,
                    turn_count=0,
                    deadline_at=NOW + timedelta(hours=1),
                    permit_id=None,
                    last_receipt_id=None,
                    idempotency_key=f"key-{task_id}",
                    version=0,
                    created_at=NOW,
                    updated_at=NOW,
                )
            )
            session.add(
                Approval(
                    approval_id=f"apr-{task_id}",
                    task_id=task_id,
                    status="pending",
                    requested_reason="approval_required",
                    approver_user_id=None,
                    decided_at=None,
                    expires_at=NOW + timedelta(hours=1),
                )
            )


def _form(payload: dict) -> tuple[bytes, dict[str, str]]:
    raw = urlencode({"payload": json.dumps(payload)}).encode()
    headers = signed_slack(raw)
    headers["Content-Type"] = "application/x-www-form-urlencoded"
    return raw, headers


def _click(task_id: str, action_id: str, team_id: str) -> dict:
    return {
        "type": "block_actions",
        "user": {"id": "U_APPROVER"},
        "team": {"id": team_id},
        "actions": [{"action_id": action_id, "value": task_id}],
    }


async def _state(hub, task_id: str) -> str:
    async with hub.factory() as session:
        task = await session.get(Task, task_id)
        assert task is not None
        return task.state


async def test_cross_team_click_does_not_change_the_task(hub) -> None:
    await _pending(hub, _OWNER)
    raw, headers = _form(_click(_OWNER, "amw_hub_approve", "T_OTHER"))
    response = await hub.client.post("/slack/interactions", content=raw, headers=headers)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "org_not_allowed"
    assert await _state(hub, _OWNER) == "pending_approval"

    raw, headers = _form(_click(_OWNER, "amw_hub_deny", "T_OTHER"))
    denied = await hub.client.post("/slack/interactions", content=raw, headers=headers)
    assert denied.status_code == 403
    assert await _state(hub, _OWNER) == "pending_approval"


async def test_same_team_approve_and_deny(hub) -> None:
    await _pending(hub, _OWNER)
    await _pending(hub, _OTHER)
    raw, headers = _form(_click(_OWNER, "amw_hub_approve", "T_TEST"))
    approved = await hub.client.post("/slack/interactions", content=raw, headers=headers)
    assert approved.status_code == 200
    assert approved.json()["state"] == "queued"
    assert await _state(hub, _OWNER) == "queued"

    raw, headers = _form(_click(_OTHER, "amw_hub_deny", "T_TEST"))
    denied = await hub.client.post("/slack/interactions", content=raw, headers=headers)
    assert denied.status_code == 200
    assert denied.json()["state"] == "denied"
    assert await _state(hub, _OTHER) == "denied"


async def test_malformed_interaction_payload_is_rejected(hub) -> None:
    raw = urlencode({"payload": "{"}).encode()
    headers = signed_slack(raw)
    headers["Content-Type"] = "application/x-www-form-urlencoded"
    response = await hub.client.post("/slack/interactions", content=raw, headers=headers)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"
