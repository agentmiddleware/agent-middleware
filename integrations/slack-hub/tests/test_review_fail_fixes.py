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


@pytest.mark.parametrize(
    "domain",
    [
        "x.com",
        "t.co",
        "g.co",
        "a.b.com",
        "dr.com",
        "st.io",
        "example.org",
        "sr.ht",
        "st.ly",
        "dr.example",
        "Dr.Com",
        "St.Io",
        "dr.cloud",
        "Dr.cloud",
        "Dr.Cloud",
        "st.localhost",
        "dr.localhost",
        "Dr.Localhost",
        "st.local",
        "dr.internal",
        "Dr.Zip",
        "Dr.Mov",
        "St.Google",
        "Dr.Ninja",
        "dr.zip",
    ],
)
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


def _scope_field(payload: dict) -> str:
    for block in payload["blocks"]:
        if block["type"] != "section":
            continue
        for field in block.get("fields", []):
            text = field["text"]
            if text.startswith("*Scope*\n"):
                return text
    raise AssertionError("Scope field missing")


def _expires_field(payload: dict) -> str:
    for block in payload["blocks"]:
        if block["type"] != "section":
            continue
        for field in block.get("fields", []):
            text = field["text"]
            if text.startswith("*Expires at*\n"):
                return text
    raise AssertionError("Expires at field missing")


def test_scope_display_keeps_real_permit_scopes() -> None:
    """Hub and gateway scopes (hyphen, multi-colon, dotted tool id) must show."""
    scopes = [
        "slack-hub:dispatch",
        "tool:weather.get:invoke",
        "tool:api.2:invoke",
        "tool:v1.2:invoke",
        "billing:charge",
        "file:read",
        "ws:connect",
        "tool:app:invoke",
        "tool:dev:invoke",
        "tool:ai:invoke",
        "tool:notes.app:invoke",
    ]
    payload = build_approval_request(
        ApprovalRequestMessage(
            requester="agent-principal-1",
            action="read_weather",
            scopes=scopes,
            permit_id=None,
            request_id=None,
            nonce=None,
            expires_at=_FIXTURE_EXPIRES_AT,
            task_id=new_task_id(),
        )
    )
    assert _scope_field(payload) == (
        "*Scope*\n"
        "slack-hub:dispatch, tool:weather.get:invoke, tool:api.2:invoke, "
        "tool:v1.2:invoke, billing:charge, file:read, ws:connect, "
        "tool:app:invoke, tool:dev:invoke, tool:ai:invoke, tool:notes.app:invoke"
    )


@pytest.mark.parametrize(
    "bad_scope",
    [
        "https://example.com/scope",
        "http://192.0.2.1",
        "/absolute/path",
        "example.com:8080",
        "localhost:8000",
        "printer:8080",
        "https:example.com",
        "http:x.com",
        "example.com:read",
        "https:example.com:read",
        "http:x.com:get",
        "file:example.org:read",
        "ws:example.com:connect",
        "https:localhost:read",
        "http:192.0.2.1:get",
        "tool:127.0.0.1:invoke",
        "tool:192.0.2.1:invoke",
        "tool:123:invoke",
        "host:8080:invoke",
        "https:evil.zip:read",
        "https:a.mov:read",
        "zip:evil.zip:read",
    ],
)
def test_scope_display_redacts_urls_paths_and_host_ports(bad_scope: str) -> None:
    payload = build_approval_request(
        ApprovalRequestMessage(
            requester="agent-principal-1",
            action="read_weather",
            scopes=[bad_scope],
            permit_id=None,
            request_id=None,
            nonce=None,
            expires_at=_FIXTURE_EXPIRES_AT,
            task_id=new_task_id(),
        )
    )
    assert _scope_field(payload) == "*Scope*\n[link removed]"
    assert bad_scope not in _scope_field(payload)


@pytest.mark.parametrize(
    "expires_at",
    [
        "2026-12-03T20:00:00Z",
        "2026-12-03T20:00:00+00:00",
        "2026-12-03T12:00:00-08:00",
        "2026-12-03T20:00:00",
        "2026-12-03T20:00:00.123456",
        "2026-12-03T20:00:00.123456+00:00",
    ],
)
def test_expires_display_keeps_isoformat_timestamps(expires_at: str) -> None:
    """Hub deadline_at.isoformat() shapes must stay visible to approvers."""
    payload = build_approval_request(
        ApprovalRequestMessage(
            requester="agent-principal-1",
            action="read_weather",
            scopes=["billing:charge"],
            permit_id=None,
            request_id=None,
            nonce=None,
            expires_at=expires_at,
            task_id=new_task_id(),
        )
    )
    assert _expires_field(payload) == f"*Expires at*\n{expires_at}"


@pytest.mark.parametrize(
    "bad_expiry",
    [
        "tomorrow at 8",
        "https://example.com/expiry",
        "2026-13-01T20:00:00Z",
        "not-a-timestamp",
    ],
)
def test_expires_display_redacts_non_isoformat(bad_expiry: str) -> None:
    payload = build_approval_request(
        ApprovalRequestMessage(
            requester="agent-principal-1",
            action="read_weather",
            scopes=["billing:charge"],
            permit_id=None,
            request_id=None,
            nonce=None,
            expires_at=bad_expiry,
            task_id=new_task_id(),
        )
    )
    assert _expires_field(payload) == "*Expires at*\n[link removed]"
    assert bad_expiry not in _expires_field(payload)


@pytest.mark.parametrize(
    "name",
    [
        "Dr.Smith",
        "Dr. Smith",
        "Dr.smith",
        "dr.Smith",
        "St.Louis",
        "Mr. Jones",
        "Ms. Lee",
        "Prof. Ada",
        "Jr. Kim",
    ],
)
def test_redact_display_keeps_honorific_names(name: str) -> None:
    """Common abbreviations must not be treated as hosts."""
    payload = build_task_thread_update(
        TaskThreadUpdate(
            task_id=new_task_id(),
            status="running",
            turn=2,
            approver=name,
            receipt_ids=[_FIXTURE_RECEIPT_ID],
        )
    )
    assert _approver_field(payload) == f"*Approver*\n{name}"
