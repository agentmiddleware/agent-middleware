"""Action values are a bare task UUID, and free-text display values are allowlisted."""

from __future__ import annotations

import json
import re

import pytest

from slack_hub.hub_messages import (
    ApprovalRequestMessage,
    TaskThreadRoot,
    TaskThreadUpdate,
    build_approval_request,
    build_task_thread_root,
    build_task_thread_update,
)

# Fixture inputs, not product records.
FIXTURE_REQUESTER = "agent-principal-1"
FIXTURE_ACTION = "weather.get"
FIXTURE_SCOPES = ["read:weather"]
FIXTURE_PERMIT_ID = "perm_01fixture0001"
FIXTURE_REQUEST_ID = "req_01fixture0001"
FIXTURE_NONCE = "nc_01fixture0001"
FIXTURE_EXPIRES_AT = "2026-12-03T20:00:00Z"
FIXTURE_TASK_ID = "00000000-0000-4000-8000-000000000001"
FIXTURE_APPROVER = "U0123456789"
FIXTURE_RECEIPT_ID = "rcpt_01fixture0001"

_BARE_UUID = re.compile(r"\A[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
# Hardcoded display inputs. Expectations below do not call the production check.
_LINK_REMOVED = "[link removed]"


def _approval(
    *,
    request_id: str | None,
    nonce: str | None,
    requester: str = FIXTURE_REQUESTER,
    action: str = FIXTURE_ACTION,
    scopes: list[str] | None = None,
    permit_id: str | None = FIXTURE_PERMIT_ID,
    expires_at: str = FIXTURE_EXPIRES_AT,
    task_id: str = FIXTURE_TASK_ID,
) -> dict:
    return build_approval_request(
        ApprovalRequestMessage(
            requester=requester,
            action=action,
            scopes=FIXTURE_SCOPES if scopes is None else scopes,
            permit_id=permit_id,
            request_id=request_id,
            nonce=nonce,
            expires_at=expires_at,
            task_id=task_id,
        )
    )


def _payloads() -> list[dict]:
    return [
        _approval(request_id=FIXTURE_REQUEST_ID, nonce=FIXTURE_NONCE),
        build_task_thread_root(
            TaskThreadRoot(
                task_id=FIXTURE_TASK_ID,
                action=FIXTURE_ACTION,
                permit_id=FIXTURE_PERMIT_ID,
                status="pending_approval",
                turn=1,
            )
        ),
        build_task_thread_update(
            TaskThreadUpdate(
                task_id=FIXTURE_TASK_ID,
                status="running",
                turn=2,
                approver=FIXTURE_APPROVER,
                receipt_ids=[FIXTURE_RECEIPT_ID],
            )
        ),
    ]


def _walk(node: object):
    if isinstance(node, dict):
        for key, value in node.items():
            yield key, value
            yield from _walk(value)
    elif isinstance(node, list):
        for item in node:
            yield from _walk(item)


def test_every_action_value_is_a_bare_uuid() -> None:
    saw_action = False
    for payload in _payloads():
        for block in payload["blocks"]:
            if block["type"] != "actions":
                continue
            for element in block["elements"]:
                saw_action = True
                value = element["value"]
                assert _BARE_UUID.fullmatch(value), value
                assert value == FIXTURE_TASK_ID
                assert "nonce" not in value
                assert "request_id" not in value
                assert FIXTURE_PERMIT_ID not in value
                assert FIXTURE_RECEIPT_ID not in value
                assert "{" not in value
    assert saw_action


def _field_texts(payload: dict) -> list[str]:
    return [
        field["text"]
        for block in payload["blocks"]
        if block["type"] == "section"
        for field in block.get("fields", [])
    ]


def _assert_no_url_key_or_scheme(payload: dict) -> None:
    for key, value in _walk(payload["blocks"]):
        assert key != "url"
        if isinstance(value, str):
            assert "://" not in value
    assert "://" not in payload["text"]
    rendered = json.dumps(payload["blocks"])
    assert "/slack/interactions" not in rendered


@pytest.mark.parametrize("payload", _payloads())
def test_no_block_contains_a_url_or_host(payload: dict) -> None:
    _assert_no_url_key_or_scheme(payload)


@pytest.mark.parametrize(
    ("requester", "shown"),
    [
        ("example.edu", _LINK_REMOVED),
        ("host.co.uk", _LINK_REMOVED),
        ("2001:db8::1", _LINK_REMOVED),
        ("printer:8080", _LINK_REMOVED),
        ("https://192.0.2.1", _LINK_REMOVED),
        ("[::1]", _LINK_REMOVED),
        ("localhost:3000", _LINK_REMOVED),
        ("192.0.2.1", _LINK_REMOVED),
        ("files.example", _LINK_REMOVED),
        ("api.internal:443", _LINK_REMOVED),
        ("[2001:db8::1]", _LINK_REMOVED),
        ("see https://192.0.2.1 now", f"see {_LINK_REMOVED} now"),
        (r"notes\share", _LINK_REMOVED),
    ],
)
def test_requester_link_token_is_replaced(requester: str, shown: str) -> None:
    payload = _approval(
        request_id=FIXTURE_REQUEST_ID,
        nonce=FIXTURE_NONCE,
        requester=requester,
        action="read_weather",
        scopes=["read_weather"],
    )
    assert f"*Requested by*\n{shown}" in _field_texts(payload)
    assert requester not in json.dumps(payload)
    assert "read_weather" in payload["text"]
    actions = next(block for block in payload["blocks"] if block["type"] == "actions")
    assert {element["value"] for element in actions["elements"]} == {FIXTURE_TASK_ID}
    _assert_no_url_key_or_scheme(payload)


@pytest.mark.parametrize(
    "name",
    [
        "agent-principal-1",
        "case worker",
        "ops_lead",
        "lead@desk",
        "O'Neil",
        "Lee, Pat",
        "ops+lead",
    ],
)
def test_plain_names_pass_unchanged(name: str) -> None:
    payload = _approval(
        request_id=FIXTURE_REQUEST_ID,
        nonce=FIXTURE_NONCE,
        requester=name,
        action="read_weather",
        scopes=["read_weather"],
    )
    assert f"*Requested by*\n{name}" in _field_texts(payload)
    assert f"by {name}" in payload["text"]


def test_action_scope_and_expiry_render_when_they_match() -> None:
    """These three values contain ``.`` or ``:`` and must still be visible."""
    from slack_hub.ids import new_task_id

    task_id = new_task_id()
    payload = _approval(
        request_id=None,
        nonce=None,
        action="payments.charge",
        scopes=["read:weather", "files.example"],
        task_id=task_id,
    )
    texts = _field_texts(payload)
    assert "*Action*\npayments.charge" in texts
    assert "*Scope*\nread:weather, [link removed]" in texts
    assert f"*Expires at*\n{FIXTURE_EXPIRES_AT}" in texts
    assert "payments.charge" in payload["text"]
    blob = json.dumps(payload)
    assert "files.example" not in blob
    actions = next(block for block in payload["blocks"] if block["type"] == "actions")
    assert {element["value"] for element in actions["elements"]} == {task_id}


def test_url_like_action_scope_and_expiry_are_removed() -> None:
    payload = _approval(
        request_id=None,
        nonce=None,
        action="https://192.0.2.1",
        scopes=["printer:8080"],
        expires_at="tomorrow at 8",
    )
    texts = _field_texts(payload)
    assert f"*Action*\n{_LINK_REMOVED}" in texts
    assert f"*Scope*\n{_LINK_REMOVED}" in texts
    assert f"*Expires at*\n{_LINK_REMOVED}" in texts
    blob = json.dumps(payload)
    assert "192.0.2.1" not in blob
    assert "printer:8080" not in blob
    assert "tomorrow" not in blob


def test_action_label_without_link_characters_is_unchanged() -> None:
    payload = _approval(
        request_id=None,
        nonce=None,
        action="read_weather",
        scopes=["read_weather"],
    )
    assert "*Action*\nread_weather" in _field_texts(payload)


def test_approver_link_token_is_replaced_and_plain_name_stays() -> None:
    linked = build_task_thread_update(
        TaskThreadUpdate(
            task_id=FIXTURE_TASK_ID,
            status="running",
            turn=2,
            approver="printer:8080",
            receipt_ids=[FIXTURE_RECEIPT_ID],
        )
    )
    assert f"*Approver*\n{_LINK_REMOVED}" in _field_texts(linked)
    assert "printer:8080" not in json.dumps(linked)
    named = build_task_thread_update(
        TaskThreadUpdate(
            task_id=FIXTURE_TASK_ID,
            status="running",
            turn=2,
            approver="case worker",
            receipt_ids=[FIXTURE_RECEIPT_ID],
        )
    )
    assert "*Approver*\ncase worker" in _field_texts(named)


def test_strict_ids_pass_through_unchanged() -> None:
    receipt_id = "rcpt-0123456789abcdef"
    permit_id = "permit-0123456789abcdef"
    task_id = "00000000-0000-4000-8000-000000000002"
    update = build_task_thread_update(
        TaskThreadUpdate(
            task_id=task_id,
            status="running",
            turn=2,
            approver=FIXTURE_APPROVER,
            receipt_ids=[receipt_id],
        )
    )
    assert f"*Receipt ID*\n{receipt_id}" in _field_texts(update)
    assert f"*Task ID*\n{task_id}" in _field_texts(update)
    assert receipt_id in update["text"]
    root = build_task_thread_root(
        TaskThreadRoot(
            task_id=task_id,
            action="read_weather",
            permit_id=permit_id,
            status="pending_approval",
            turn=1,
        )
    )
    assert f"*Task ID*\n{task_id}" in _field_texts(root)
    assert f"*Permit ID*\n{permit_id}" in _field_texts(root)
    assert task_id in root["text"]


def test_prefixed_task_id_is_rejected() -> None:
    """The old ``task_<32 hex>`` mint is not a button value or a display id."""
    old_mint = "task_" + ("ab" * 16)
    with pytest.raises(ValueError, match="task_id UUID"):
        _approval(request_id=None, nonce=None, task_id=old_mint)
    root = build_task_thread_root(
        TaskThreadRoot(
            task_id=old_mint,
            action="read_weather",
            permit_id=FIXTURE_PERMIT_ID,
            status="pending_approval",
            turn=1,
        )
    )
    assert f"*Task ID*\n{_LINK_REMOVED}" in _field_texts(root)
    assert old_mint not in json.dumps(root)


def test_ids_outside_their_pattern_are_not_rewritten_by_the_allowlist() -> None:
    receipt_id = "rcpt_01fixture0001!"
    permit_id = "perm_01fixture0001!"
    task_id = "task_01fixture0001!"
    update = build_task_thread_update(
        TaskThreadUpdate(
            task_id=task_id,
            status="running",
            turn=2,
            approver=FIXTURE_APPROVER,
            receipt_ids=[receipt_id],
        )
    )
    root = build_task_thread_root(
        TaskThreadRoot(
            task_id=task_id,
            action="read_weather",
            permit_id=permit_id,
            status="pending_approval",
            turn=1,
        )
    )
    blob = json.dumps(update) + json.dumps(root)
    assert "rcpt_01fixture0001" not in blob
    assert "perm_01fixture0001" not in blob
    assert "task_01fixture0001" not in blob
    assert f"*Receipt ID*\n{_LINK_REMOVED}" in _field_texts(update)
    assert f"*Task ID*\n{_LINK_REMOVED}" in _field_texts(update)
    assert f"*Permit ID*\n{_LINK_REMOVED}" in _field_texts(root)


def test_receipt_url_is_redacted() -> None:
    payload = build_task_thread_update(
        TaskThreadUpdate(
            task_id=FIXTURE_TASK_ID,
            status="running",
            turn=2,
            approver=FIXTURE_APPROVER,
            receipt_ids=["https://192.0.2.1"],
        )
    )
    field_texts = [
        field["text"]
        for block in payload["blocks"]
        if block["type"] == "section"
        for field in block.get("fields", [])
    ]
    assert "*Receipt ID*\n[link removed]" in field_texts
    assert "192.0.2.1" not in payload["text"]
    _assert_no_url_key_or_scheme(payload)
