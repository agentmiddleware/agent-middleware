"""Regression tests for review FAIL on 4238d14.

Each case fails on that head and passes once is_task_id, button action_ids,
and _redact_display match the hub coordinator contract.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from slack_hub.hub_messages import (
    ApprovalRequestMessage,
    TaskThreadUpdate,
    build_approval_request,
    build_task_thread_update,
)
from slack_hub.ids import new_task_id
from slack_hub.slack.interactions import handle_interaction

# Fixture inputs only. Not product records.
_FIXTURE_EXPIRES_AT = "2026-12-03T20:00:00Z"
_FIXTURE_RECEIPT_ID = "rcpt_01fixture0001"


def test_approval_request_accepts_real_new_task_id() -> None:
    """Finding 1: builders must accept the hub mint (task_ + 32 hex)."""
    task_id = new_task_id()
    assert task_id.startswith("task_")
    payload = build_approval_request(
        ApprovalRequestMessage(
            requester="agent-principal-1",
            action="read_weather",
            scopes=["read_weather"],
            permit_id=None,
            request_id=None,
            nonce=None,
            expires_at=_FIXTURE_EXPIRES_AT,
            task_id=task_id,
        )
    )
    actions = next(block for block in payload["blocks"] if block["type"] == "actions")
    assert {element["value"] for element in actions["elements"]} == {task_id}


@pytest.mark.asyncio
async def test_built_approve_button_routes_through_interactions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Finding 2: a built Approve button must hit the interactions approve path."""
    task_id = new_task_id()
    built = build_approval_request(
        ApprovalRequestMessage(
            requester="agent-principal-1",
            action="read_weather",
            scopes=["read_weather"],
            permit_id=None,
            request_id=None,
            nonce=None,
            expires_at=_FIXTURE_EXPIRES_AT,
            task_id=task_id,
        )
    )
    actions = next(block for block in built["blocks"] if block["type"] == "actions")
    approve = next(
        element for element in actions["elements"] if element["text"]["text"] == "Approve"
    )

    task = SimpleNamespace(task_id=task_id, org_id="T_TEST", slack_team_id="T_TEST")
    approved: dict[str, Any] = {}

    async def fake_get_tenant_id(session: object, team_id: str) -> str:
        assert team_id == "T_TEST"
        return "tenant-a"

    async def fake_load_task(
        session: object,
        loaded_id: str,
        *,
        slack_team_id: str,
        amw_tenant_id: str,
    ) -> SimpleNamespace:
        assert loaded_id == task_id
        assert slack_team_id == "T_TEST"
        assert amw_tenant_id == "tenant-a"
        return task

    async def fake_approve_task(*args: object, **kwargs: object) -> None:
        approved["task"] = kwargs.get("approver_user_id") or (args[2] if len(args) > 2 else None)

    monkeypatch.setattr("slack_hub.db.get_tenant_id", fake_get_tenant_id)
    monkeypatch.setattr("slack_hub.tasks.load_task", fake_load_task)
    monkeypatch.setattr("slack_hub.slack.interactions.load_task", fake_load_task)
    monkeypatch.setattr("slack_hub.slack.interactions.approve_task", fake_approve_task)

    result = await handle_interaction(
        AsyncMock(),
        settings=SimpleNamespace(),
        clock=SimpleNamespace(),
        queue=AsyncMock(),
        permits=AsyncMock(),
        payload={
            "type": "block_actions",
            "team": {"id": "T_TEST"},
            "user": {"id": "U_APPROVER"},
            "actions": [
                {
                    "action_id": approve["action_id"],
                    "value": approve["value"],
                }
            ],
        },
    )
    assert result == {"ok": True, "action": "approved"}
    assert approved.get("task") == "U_APPROVER"


def _approver_field(payload: dict) -> str:
    for block in payload["blocks"]:
        if block["type"] != "section":
            continue
        for field in block.get("fields", []):
            text = field["text"]
            if text.startswith("*Approver*\n"):
                return text
    raise AssertionError("Approver field missing")


def test_redact_display_keeps_dotted_and_colon_names() -> None:
    """Display names with trailing-dot initials or ':' must stay visible."""
    dotted = build_task_thread_update(
        TaskThreadUpdate(
            task_id=new_task_id(),
            status="running",
            turn=2,
            approver="j. smith",
            receipt_ids=[_FIXTURE_RECEIPT_ID],
        )
    )
    assert _approver_field(dotted) == "*Approver*\nj. smith"

    initials = build_task_thread_update(
        TaskThreadUpdate(
            task_id=new_task_id(),
            status="running",
            turn=2,
            approver="j.r. smith",
            receipt_ids=[_FIXTURE_RECEIPT_ID],
        )
    )
    assert _approver_field(initials) == "*Approver*\nj.r. smith"

    colon = build_task_thread_update(
        TaskThreadUpdate(
            task_id=new_task_id(),
            status="running",
            turn=2,
            approver="Lead:Ops",
            receipt_ids=[_FIXTURE_RECEIPT_ID],
        )
    )
    assert _approver_field(colon) == "*Approver*\nLead:Ops"


@pytest.mark.parametrize("domain", ["x.com", "t.co", "g.co", "a.b.com"])
def test_redact_display_removes_short_domains(domain: str) -> None:
    """Short domains must stay redacted; single-letter labels are not initials."""
    payload = build_task_thread_update(
        TaskThreadUpdate(
            task_id=new_task_id(),
            status="running",
            turn=2,
            approver=domain,
            receipt_ids=[_FIXTURE_RECEIPT_ID],
        )
    )
    assert _approver_field(payload) == "*Approver*\n[link removed]"
    assert domain not in _approver_field(payload)
