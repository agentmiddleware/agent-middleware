"""Slack signature, dedupe, and allowlist."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import func, select

from slack_hub.db import AuditEvent, Task
from slack_hub.hub_errors import HubError
from slack_hub.slack.signature import verify_slack_signature
from tests.hub.conftest import SECRET, load_json, signed_slack

NOW = 1_700_000_000


def test_signature_accepts_raw_bytes_and_rejects_tamper() -> None:
    raw = b'{"b":1,"a":2}'
    verify_slack_signature(
        raw_body=raw,
        timestamp=str(NOW),
        signature=signed_slack(raw, str(NOW))["X-Slack-Signature"],
        secret=SECRET,
        now_unix=NOW,
        window_seconds=300,
    )
    reordered = b'{"a":2,"b":1}'
    try:
        verify_slack_signature(
            raw_body=reordered,
            timestamp=str(NOW),
            signature=signed_slack(raw, str(NOW))["X-Slack-Signature"],
            secret=SECRET,
            now_unix=NOW,
            window_seconds=300,
        )
    except HubError as exc:
        assert exc.code == "slack_signature_invalid"
    else:
        raise AssertionError("reordered JSON must not verify")

    tampered = raw[:-1] + b"9"
    try:
        verify_slack_signature(
            raw_body=tampered,
            timestamp=str(NOW),
            signature=signed_slack(raw, str(NOW))["X-Slack-Signature"],
            secret=SECRET,
            now_unix=NOW,
            window_seconds=300,
        )
    except HubError as exc:
        assert exc.code == "slack_signature_invalid"
    else:
        raise AssertionError("tampered body must not verify")


def test_signature_window_and_missing_headers() -> None:
    raw = b"{}"
    signature = signed_slack(raw, str(NOW))["X-Slack-Signature"]
    for skew in (301, -301):
        try:
            verify_slack_signature(
                raw_body=raw,
                timestamp=str(NOW + skew),
                signature=signed_slack(raw, str(NOW + skew))["X-Slack-Signature"],
                secret=SECRET,
                now_unix=NOW,
                window_seconds=300,
            )
        except HubError as exc:
            assert exc.code == "slack_timestamp_out_of_window"
        else:
            raise AssertionError(f"skew {skew} must be rejected")
    verify_slack_signature(
        raw_body=raw,
        timestamp=str(NOW + 300),
        signature=signed_slack(raw, str(NOW + 300))["X-Slack-Signature"],
        secret=SECRET,
        now_unix=NOW,
        window_seconds=300,
    )
    try:
        verify_slack_signature(
            raw_body=raw,
            timestamp=None,
            signature=signature,
            secret=SECRET,
            now_unix=NOW,
            window_seconds=300,
        )
    except HubError as exc:
        assert exc.code == "slack_signature_missing"
    else:
        raise AssertionError("missing timestamp must be rejected")


async def test_url_verification_and_bad_signature(hub) -> None:
    payload = load_json("slack_url_verification.json")
    raw = json.dumps(payload).encode()
    response = await hub.client.post("/slack/events", content=raw, headers=signed_slack(raw))
    assert response.status_code == 200
    assert response.json()["challenge"] == "TEST-ONLY-challenge"
    bad = signed_slack(raw)
    bad["X-Slack-Signature"] = "v0=" + "ab" * 32
    rejected = await hub.client.post("/slack/events", content=raw, headers=bad)
    assert rejected.status_code == 401
    assert rejected.json()["error"]["code"] == "slack_signature_invalid"
    missing = await hub.client.post("/slack/events", content=raw)
    assert missing.status_code == 401
    assert missing.json()["error"]["code"] == "slack_signature_missing"


async def test_dedupe_creates_one_task(hub) -> None:
    payload = load_json("slack_event_app_mention.json")
    raw = json.dumps(payload).encode()
    headers = signed_slack(raw)
    first = await hub.client.post("/slack/events", content=raw, headers=headers)
    second = await hub.client.post(
        "/slack/events",
        content=raw,
        headers={**headers, "X-Slack-Retry-Num": "1"},
    )
    assert first.status_code == 200
    assert first.json()["task_id"]
    assert second.json()["duplicate"] is True
    async with hub.factory() as session:
        count = await session.scalar(select(func.count()).select_from(Task))
        duplicate = await session.scalar(
            select(func.count())
            .select_from(AuditEvent)
            .where(AuditEvent.action == "event.duplicate")
        )
    assert count == 1
    assert duplicate == 1


async def _post_event(hub, payload: dict):
    raw = json.dumps(payload).encode()
    return await hub.client.post("/slack/events", content=raw, headers=signed_slack(raw))


@pytest.mark.parametrize(
    "text",
    [
        "task @worker-bot   \t\n",
        "task @worker-bot/other check",
        "task <@BAD-ID> check",
        "task @ check",
        "task <@> check",
    ],
)
async def test_invalid_task_command_is_ignored(hub, text: str) -> None:
    payload = load_json("slack_event_app_mention.json")
    payload["event"]["text"] = text
    response = await _post_event(hub, payload)
    assert response.json()["ignored"] == "no_command"
    async with hub.factory() as session:
        assert await session.scalar(select(func.count()).select_from(Task)) == 0


async def test_task_preserves_multiline_body_after_whitespace(hub) -> None:
    payload = load_json("slack_event_app_mention.json")
    payload["event"]["text"] = "<@U123> TaSk\t@worker-bot" + " " * 256 + "one  two\nthree"
    response = await _post_event(hub, payload)
    async with hub.factory() as session:
        task = await session.get(Task, response.json()["task_id"])
        assert task.assigned_bot_id == "worker-bot"
        assert task.input_text == "one  two\nthree"


async def test_worker_cannot_submit_task_with_alternate_whitespace(hub) -> None:
    payload = load_json("slack_event_app_mention.json")
    payload["event"]["bot_id"] = "B_WORKER"
    payload["event"]["text"] = "task\t@worker-bot check"
    response = await _post_event(hub, payload)
    assert response.json()["ignored"] == "worker_dispatch_forbidden"
    async with hub.factory() as session:
        assert await session.scalar(select(func.count()).select_from(Task)) == 0


async def test_allowlist_and_self_bot(hub) -> None:
    base = load_json("slack_event_app_mention.json")
    unknown_team = json.loads(json.dumps(base))
    unknown_team["team_id"] = "T_OTHER"
    unknown_team["event_id"] = "Ev_TEAM"
    unknown_channel = json.loads(json.dumps(base))
    unknown_channel["event"]["channel"] = "C_OTHER"
    unknown_channel["event_id"] = "Ev_CHANNEL"
    unknown_user = json.loads(json.dumps(base))
    unknown_user["event"]["user"] = "U_OTHER"
    unknown_user["event_id"] = "Ev_USER"
    unknown_bot = json.loads(json.dumps(base))
    unknown_bot["event"]["text"] = "task @other-bot hello"
    unknown_bot["event_id"] = "Ev_BOT"
    self_bot = {
        "type": "event_callback",
        "team_id": "T_TEST",
        "event_id": "Ev_SELF",
        "event": {
            "type": "message",
            "bot_id": "B_SELF",
            "text": "hello",
            "channel": "C_CONNECT",
            "ts": "1700000003.000100",
        },
    }
    for payload in (unknown_team, unknown_channel, unknown_user, unknown_bot):
        response = await _post_event(hub, payload)
        assert response.status_code == 200
        assert response.json()["ignored"] == "not_allowlisted"
    self_response = await _post_event(hub, self_bot)
    assert self_response.json()["ignored"] == "self"
    async with hub.factory() as session:
        count = await session.scalar(select(func.count()).select_from(Task))
        denies = await session.scalar(
            select(func.count())
            .select_from(AuditEvent)
            .where(AuditEvent.decision == "deny", AuditEvent.reason_code == "not_allowlisted")
        )
    assert count == 0
    assert denies == 4
