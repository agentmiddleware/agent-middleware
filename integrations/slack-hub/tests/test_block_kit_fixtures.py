"""Fixture-only Block Kit shape, limit, and action_id checks."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from amw_slack_hub.copy import collect_text_strings, lint_copy
from amw_slack_hub.limits import (
    ACTION_ID_MAX,
    BLOCK_ID_MAX,
    BLOCKS_MAX,
    BUTTON_TEXT_MAX,
    BUTTON_VALUE_MAX,
    CONTEXT_TEXT_MAX,
    FALLBACK_TEXT_MAX,
    HEADER_TEXT_MAX,
    SECTION_FIELDS_MAX,
    SECTION_TEXT_MAX,
)
from amw_slack_hub.messages import (
    ApprovalRequestMessage,
    TaskThreadRoot,
    TaskThreadUpdate,
    build_approval_request,
    build_task_thread_root,
    build_task_thread_update,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
ALLOWED_BLOCK_TYPES = {"header", "context", "section", "actions"}


def _load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _fixture_messages() -> list[tuple[str, dict]]:
    return [
        (
            "approval_request.json",
            build_approval_request(
                ApprovalRequestMessage(
                    requester="agent-principal-1",
                    action="weather.get",
                    scopes=["read:weather"],
                    permit_id="perm_01fixture0001",
                    request_id=None,
                    nonce="nc_01fixture0001",
                    expires_at="2026-12-03T20:00:00Z",
                )
            ),
        ),
        (
            "task_thread_root.json",
            build_task_thread_root(
                TaskThreadRoot(
                    task_id="task_01fixture0001",
                    action="weather.get",
                    permit_id="perm_01fixture0001",
                    status="pending_approval",
                    turn=1,
                )
            ),
        ),
        (
            "task_thread_update.json",
            build_task_thread_update(
                TaskThreadUpdate(
                    task_id="task_01fixture0001",
                    status="running",
                    turn=2,
                    approver="U0123456789",
                    receipt_ids=["rcpt_01fixture0001"],
                )
            ),
        ),
    ]


@pytest.mark.parametrize("fixture_name,payload", _fixture_messages())
def test_builder_matches_fixture(fixture_name: str, payload: dict) -> None:
    expected = _load_fixture(fixture_name)
    assert payload == expected


@pytest.mark.parametrize("fixture_name,payload", _fixture_messages())
def test_message_shape(fixture_name: str, payload: dict) -> None:
    assert isinstance(payload.get("text"), str) and payload["text"]
    assert isinstance(payload.get("blocks"), list)
    for block in payload["blocks"]:
        assert block["type"] in ALLOWED_BLOCK_TYPES
        if block["type"] == "header":
            assert block["text"]["type"] == "plain_text"
        elif block["type"] == "context":
            for element in block["elements"]:
                assert element["type"] in {"mrkdwn", "plain_text"}
        elif block["type"] == "section":
            assert "fields" in block or "text" in block
        elif block["type"] == "actions":
            for element in block["elements"]:
                assert element["type"] == "button"
                assert element["text"]["type"] == "plain_text"
                assert "action_id" in element
                assert "value" in element


@pytest.mark.parametrize("fixture_name,payload", _fixture_messages())
def test_slack_limits(fixture_name: str, payload: dict) -> None:
    assert len(payload["text"]) <= FALLBACK_TEXT_MAX
    assert len(payload["blocks"]) <= BLOCKS_MAX
    for block in payload["blocks"]:
        if "block_id" in block:
            assert len(block["block_id"]) <= BLOCK_ID_MAX
        if block["type"] == "header":
            assert len(block["text"]["text"]) <= HEADER_TEXT_MAX
        elif block["type"] == "context":
            for element in block["elements"]:
                assert len(element["text"]) <= CONTEXT_TEXT_MAX
        elif block["type"] == "section":
            if "text" in block:
                assert len(block["text"]["text"]) <= SECTION_TEXT_MAX
            fields = block.get("fields", [])
            assert len(fields) <= SECTION_FIELDS_MAX
            for field in fields:
                assert len(field["text"]) <= SECTION_TEXT_MAX
        elif block["type"] == "actions":
            for element in block["elements"]:
                assert len(element["text"]["text"]) <= BUTTON_TEXT_MAX
                assert len(element["action_id"]) <= ACTION_ID_MAX
                assert len(element["value"]) <= BUTTON_VALUE_MAX


@pytest.mark.parametrize("fixture_name,payload", _fixture_messages())
def test_action_ids_unique(fixture_name: str, payload: dict) -> None:
    action_ids: list[str] = []
    for block in payload["blocks"]:
        if block["type"] != "actions":
            continue
        for element in block["elements"]:
            action_ids.append(element["action_id"])
    assert len(action_ids) == len(set(action_ids))


def test_approval_action_ids_and_preview() -> None:
    payload = build_approval_request(
        ApprovalRequestMessage(
            requester="agent-principal-1",
            action="weather.get",
            scopes=["read:weather"],
            permit_id="perm_01fixture0001",
            request_id=None,
            nonce="nc_01fixture0001",
            expires_at="2026-12-03T20:00:00Z",
        )
    )
    texts = collect_text_strings(payload)
    assert "Preview" in texts
    assert any("2026-12-03T20:00:00Z" in t for t in texts)
    actions = next(b for b in payload["blocks"] if b["type"] == "actions")
    ids = {el["action_id"] for el in actions["elements"]}
    assert ids == {"amw_hub_approve", "amw_hub_deny"}


def test_task_update_receipt_id_copy() -> None:
    payload = build_task_thread_update(
        TaskThreadUpdate(
            task_id="task_01fixture0001",
            status="running",
            turn=2,
            approver="U0123456789",
            receipt_ids=["rcpt_01fixture0001"],
        )
    )
    assert "receipt ID" in payload["text"]
    field_texts = [
        f["text"] for b in payload["blocks"] if b["type"] == "section" for f in b.get("fields", [])
    ]
    assert any(t.startswith("*Receipt ID*\n") for t in field_texts)


@pytest.mark.parametrize("fixture_name,payload", _fixture_messages())
def test_copy_lint_on_payload(fixture_name: str, payload: dict) -> None:
    for text in collect_text_strings(payload):
        violations = lint_copy(text)
        assert violations == [], f"{fixture_name}: {text!r} -> {violations}"
