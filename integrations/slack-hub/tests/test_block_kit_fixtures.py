"""Fixture-only Block Kit shape, limit, and action_id checks."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from slack_hub.block_limits import (
    ACTION_ID_MAX,
    BLOCK_ID_MAX,
    BLOCKS_MAX,
    BUTTON_TEXT_MAX,
    BUTTON_VALUE_MAX,
    CONTEXT_TEXT_MAX,
    FALLBACK_TEXT_MAX,
    FIELD_TEXT_MAX,
    HEADER_TEXT_MAX,
    SECTION_FIELDS_MAX,
    SECTION_TEXT_MAX,
)
from slack_hub.copy import collect_text_strings, lint_copy
from slack_hub.hub_messages import (
    ApprovalRequestMessage,
    TaskThreadRoot,
    TaskThreadUpdate,
    build_approval_request,
    build_task_thread_root,
    build_task_thread_update,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
ALLOWED_BLOCK_TYPES = {"header", "context", "section", "actions"}

# Fixture inputs only. These are not product records; the builders echo them.
FIXTURE_REQUESTER = "agent-principal-1"
FIXTURE_ACTION = "weather.get"
FIXTURE_SCOPES = ["read:weather"]
FIXTURE_PERMIT_ID = "perm_01fixture0001"
FIXTURE_NONCE = "nc_01fixture0001"
FIXTURE_EXPIRES_AT = "2026-12-03T20:00:00Z"
FIXTURE_TASK_ID = "00000000-0000-4000-8000-000000000001"
FIXTURE_ACTION_TASK_ID = FIXTURE_TASK_ID
FIXTURE_APPROVER = "U0123456789"
FIXTURE_RECEIPT_ID = "rcpt_01fixture0001"


def _load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _fixture_messages() -> list[tuple[str, dict]]:
    return [
        (
            "approval_request.json",
            build_approval_request(
                ApprovalRequestMessage(
                    requester=FIXTURE_REQUESTER,
                    action=FIXTURE_ACTION,
                    scopes=FIXTURE_SCOPES,
                    permit_id=FIXTURE_PERMIT_ID,
                    request_id=None,
                    nonce=FIXTURE_NONCE,
                    expires_at=FIXTURE_EXPIRES_AT,
                    task_id=FIXTURE_ACTION_TASK_ID,
                )
            ),
        ),
        (
            "task_thread_root.json",
            build_task_thread_root(
                TaskThreadRoot(
                    task_id=FIXTURE_TASK_ID,
                    action=FIXTURE_ACTION,
                    permit_id=FIXTURE_PERMIT_ID,
                    status="pending_approval",
                    turn=1,
                )
            ),
        ),
        (
            "task_thread_update.json",
            build_task_thread_update(
                TaskThreadUpdate(
                    task_id=FIXTURE_TASK_ID,
                    status="running",
                    turn=2,
                    approver=FIXTURE_APPROVER,
                    receipt_ids=[FIXTURE_RECEIPT_ID],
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
                assert len(field["text"]) <= FIELD_TEXT_MAX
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
            requester=FIXTURE_REQUESTER,
            action=FIXTURE_ACTION,
            scopes=FIXTURE_SCOPES,
            permit_id=FIXTURE_PERMIT_ID,
            request_id=None,
            nonce=FIXTURE_NONCE,
            expires_at=FIXTURE_EXPIRES_AT,
            task_id=FIXTURE_ACTION_TASK_ID,
        )
    )
    texts = collect_text_strings(payload)
    assert "Preview" in texts
    assert any(t == "*Action*\nweather.get" for t in texts)
    assert any(t == "*Scope*\nread:weather" for t in texts)
    assert any(t == "*Expires at*\n2026-12-03T20:00:00Z" for t in texts)
    actions = next(b for b in payload["blocks"] if b["type"] == "actions")
    ids = {el["action_id"] for el in actions["elements"]}
    assert ids == {"amw_hub_approve", "amw_hub_deny"}


def test_task_update_receipt_id_copy() -> None:
    payload = build_task_thread_update(
        TaskThreadUpdate(
            task_id=FIXTURE_TASK_ID,
            status="running",
            turn=2,
            approver=FIXTURE_APPROVER,
            receipt_ids=[FIXTURE_RECEIPT_ID],
        )
    )
    assert "receipt ID" in payload["text"]
    field_texts = [
        f["text"] for b in payload["blocks"] if b["type"] == "section" for f in b.get("fields", [])
    ]
    assert any(t.startswith("*Receipt ID*\n") for t in field_texts)


def _fixture_receipt_ids(count: int) -> list[str]:
    return [f"rcpt_01fixture{index:04d}" for index in range(1, count + 1)]


@pytest.mark.parametrize("receipt_count", [7, 20])
def test_receipt_list_splits_before_section_field_cap(receipt_count: int) -> None:
    """4 fixed fields plus this many receipts overflow one 10-field section."""
    receipt_ids = _fixture_receipt_ids(receipt_count)
    payload = build_task_thread_update(
        TaskThreadUpdate(
            task_id=FIXTURE_TASK_ID,
            status="running",
            turn=2,
            approver=FIXTURE_APPROVER,
            receipt_ids=receipt_ids,
        )
    )
    sections = [block for block in payload["blocks"] if block["type"] == "section"]
    assert len(sections) > 1
    assert all(len(section["fields"]) <= SECTION_FIELDS_MAX for section in sections)
    rendered = [
        field["text"].split("\n", 1)[1]
        for section in sections
        for field in section["fields"]
        if field["text"].startswith("*Receipt ID*\n")
    ]
    assert rendered == receipt_ids
    for section in sections:
        for field in section["fields"]:
            assert len(field["text"]) <= FIELD_TEXT_MAX


def _receipt_field_values(payload: dict) -> list[str]:
    return [
        field["text"].split("\n", 1)[1]
        for block in payload["blocks"]
        if block["type"] == "section"
        for field in block["fields"]
        if field["text"].startswith("*Receipt ID*\n")
    ]


def test_task_update_shows_every_receipt_at_block_limit() -> None:
    """4 fixed fields and 48 sections fill the message with no overflow line."""
    receipt_count = (BLOCKS_MAX - 2) * SECTION_FIELDS_MAX - 4
    assert receipt_count == 476
    receipt_ids = _fixture_receipt_ids(receipt_count)
    payload = build_task_thread_update(
        TaskThreadUpdate(
            task_id=FIXTURE_TASK_ID,
            status="running",
            turn=2,
            approver=FIXTURE_APPROVER,
            receipt_ids=receipt_ids,
        )
    )
    assert len(payload["blocks"]) == BLOCKS_MAX
    assert len(payload["text"]) <= FALLBACK_TEXT_MAX
    assert _receipt_field_values(payload) == receipt_ids
    assert all(
        "more receipt IDs" not in element["text"]
        for block in payload["blocks"]
        if block["type"] == "context"
        for element in block["elements"]
    )
    for text in collect_text_strings(payload):
        assert lint_copy(text) == [], text


def test_task_update_caps_receipts_past_block_limit() -> None:
    """477 receipts would be 51 blocks. Show the first 466, then the overflow line."""
    receipt_count = 477
    shown_count = (BLOCKS_MAX - 3) * SECTION_FIELDS_MAX - 4
    assert shown_count == 466
    omitted = receipt_count - shown_count
    assert omitted == 11
    receipt_ids = _fixture_receipt_ids(receipt_count)
    payload = build_task_thread_update(
        TaskThreadUpdate(
            task_id=FIXTURE_TASK_ID,
            status="running",
            turn=2,
            approver=FIXTURE_APPROVER,
            receipt_ids=receipt_ids,
        )
    )
    assert len(payload["blocks"]) == BLOCKS_MAX
    assert len(payload["text"]) <= FALLBACK_TEXT_MAX
    assert _receipt_field_values(payload) == receipt_ids[:shown_count]
    overflow = payload["blocks"][-1]
    assert overflow == {
        "type": "context",
        "elements": [{"type": "mrkdwn", "text": f"and {omitted} more receipt IDs"}],
    }
    rendered = json.dumps(payload["blocks"])
    assert receipt_ids[shown_count] not in rendered
    assert receipt_ids[-1] not in rendered
    for text in collect_text_strings(payload):
        assert lint_copy(text) == [], text


def test_field_text_limit_includes_label() -> None:
    prefix = "*Status*\n"
    exact_value = "y" * (FIELD_TEXT_MAX - len(prefix))
    over_value = "x" * FIELD_TEXT_MAX
    exact = build_task_thread_update(
        TaskThreadUpdate(
            task_id=FIXTURE_TASK_ID,
            status=exact_value,
            turn=2,
            approver=None,
            receipt_ids=[],
        )
    )
    over = build_task_thread_update(
        TaskThreadUpdate(
            task_id=FIXTURE_TASK_ID,
            status=over_value,
            turn=2,
            approver=None,
            receipt_ids=[],
        )
    )

    def task_field(payload: dict) -> str:
        for block in payload["blocks"]:
            if block["type"] != "section":
                continue
            for field in block["fields"]:
                if field["text"].startswith(prefix):
                    return field["text"]
        raise AssertionError("missing Task ID field")

    assert task_field(exact) == prefix + exact_value
    assert len(task_field(exact)) == FIELD_TEXT_MAX
    truncated = task_field(over)
    assert truncated.startswith(prefix)
    assert len(truncated) == FIELD_TEXT_MAX
    assert truncated != prefix + over_value


@pytest.mark.parametrize("fixture_name,payload", _fixture_messages())
def test_copy_lint_on_payload(fixture_name: str, payload: dict) -> None:
    for text in collect_text_strings(payload):
        violations = lint_copy(text)
        assert violations == [], f"{fixture_name}: {text!r} -> {violations}"
