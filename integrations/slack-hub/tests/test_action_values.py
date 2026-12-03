"""Action values are a bare task UUID, and blocks carry no URL or host."""

from __future__ import annotations

import json
import re

import pytest

from amw_slack_hub.messages import (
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
# A host is a URL, an address literal, localhost, a name with a port, or a DNS
# name under a public or reserved suffix. A tool id such as weather.get is not.
_URL_OR_HOST = re.compile(
    r"(?:"
    r"\b[a-z][a-z0-9+.-]*://|//"
    r"|\blocalhost\b"
    r"|\b(?:\d{1,3}\.){3}\d{1,3}\b"
    r"|\[[0-9a-fA-F:]+\]"
    r"|\b(?:[a-z0-9-]+\.)+[a-z0-9-]+:\d+\b"
    r"|\b(?:[a-z0-9-]+\.)+"
    r"(?:com|net|org|io|dev|app|internal|local|example|invalid|test)\b"
    r")",
    re.IGNORECASE,
)


def _approval(*, request_id: str | None, nonce: str | None) -> dict:
    return build_approval_request(
        ApprovalRequestMessage(
            requester=FIXTURE_REQUESTER,
            action=FIXTURE_ACTION,
            scopes=FIXTURE_SCOPES,
            permit_id=FIXTURE_PERMIT_ID,
            request_id=request_id,
            nonce=nonce,
            expires_at=FIXTURE_EXPIRES_AT,
            task_id=FIXTURE_TASK_ID,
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


@pytest.mark.parametrize("payload", _payloads())
def test_no_block_contains_a_url_or_host(payload: dict) -> None:
    blocks = payload["blocks"]
    for key, value in _walk(blocks):
        assert key != "url"
        if isinstance(value, str):
            assert _URL_OR_HOST.search(value) is None, value
    rendered = json.dumps(blocks)
    assert "://" not in rendered
    assert "/slack/interactions" not in rendered


def _assert_blocks_have_no_url_or_host(payload: dict) -> None:
    for key, value in _walk(payload["blocks"]):
        assert key != "url"
        if isinstance(value, str):
            assert _URL_OR_HOST.search(value) is None, value
    assert _URL_OR_HOST.search(payload["text"]) is None, payload["text"]


@pytest.mark.parametrize(
    ("requester", "shown"),
    [
        ("https://192.0.2.1", "[link removed]"),
        ("192.0.2.1", "[link removed]"),
        ("see https://192.0.2.1 now", "see [link removed] now"),
        ("localhost", "[link removed]"),
        ("files.example", "[link removed]"),
        ("api.internal:443", "[link removed]"),
        ("[2001:db8::1]", "[link removed]"),
    ],
)
def test_requester_url_or_host_is_redacted(requester: str, shown: str) -> None:
    payload = build_approval_request(
        ApprovalRequestMessage(
            requester=requester,
            action=FIXTURE_ACTION,
            scopes=FIXTURE_SCOPES,
            permit_id=FIXTURE_PERMIT_ID,
            request_id=FIXTURE_REQUEST_ID,
            nonce=FIXTURE_NONCE,
            expires_at=FIXTURE_EXPIRES_AT,
            task_id=FIXTURE_TASK_ID,
        )
    )
    field_texts = [
        field["text"]
        for block in payload["blocks"]
        if block["type"] == "section"
        for field in block.get("fields", [])
    ]
    assert f"*Requested by*\n{shown}" in field_texts
    assert "weather.get" in payload["text"]
    actions = next(block for block in payload["blocks"] if block["type"] == "actions")
    assert {element["value"] for element in actions["elements"]} == {FIXTURE_TASK_ID}
    _assert_blocks_have_no_url_or_host(payload)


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
    _assert_blocks_have_no_url_or_host(payload)
