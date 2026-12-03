"""Block Kit builders for approval requests and task-thread messages."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from amw_slack_hub.limits import FIELD_TEXT_MAX, SECTION_FIELDS_MAX


def _field(label: str, value: str) -> dict[str, Any]:
    """One section field. Label and value share Slack's 2000-character cap."""
    prefix = f"*{label}*\n"
    if len(prefix) >= FIELD_TEXT_MAX:
        text = prefix[:FIELD_TEXT_MAX]
    else:
        text = prefix + value[: FIELD_TEXT_MAX - len(prefix)]
    return {"type": "mrkdwn", "text": text}


def _sections(fields: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Split fields so each section stays within Slack's 10-field cap."""
    return [
        {"type": "section", "fields": fields[start : start + SECTION_FIELDS_MAX]}
        for start in range(0, len(fields), SECTION_FIELDS_MAX)
    ]


def _header(text: str) -> dict[str, Any]:
    return {"type": "header", "text": {"type": "plain_text", "text": text, "emoji": False}}


def _preview_context() -> dict[str, Any]:
    return {"type": "context", "elements": [{"type": "mrkdwn", "text": "Preview"}]}


def _scope_text(scopes: list[str]) -> str:
    if not scopes:
        return "none"
    return ", ".join(scopes)


def _permit_id_text(permit_id: str | None) -> str:
    return permit_id if permit_id else "none"


# Canonical task id. Button values are this UUID and nothing else.
_TASK_UUID = re.compile(r"\A[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")


def _action_value(task_id: str) -> str:
    """Return the hub task_id. Callers must not put permit data in a value."""
    if not _TASK_UUID.fullmatch(task_id):
        raise ValueError("action value must be a bare task_id UUID")
    return task_id


@dataclass(frozen=True)
class ApprovalRequestMessage:
    requester: str
    action: str
    scopes: list[str]
    permit_id: str | None
    request_id: str | None
    nonce: str | None
    expires_at: str
    task_id: str


@dataclass(frozen=True)
class TaskThreadRoot:
    task_id: str
    action: str
    permit_id: str | None
    status: str
    turn: int


@dataclass(frozen=True)
class TaskThreadUpdate:
    task_id: str
    status: str
    turn: int
    approver: str | None
    receipt_ids: list[str]


def build_approval_request(msg: ApprovalRequestMessage) -> dict[str, Any]:
    fields = [
        _field("Requested by", msg.requester),
        _field("Action", msg.action),
        _field("Permit ID", _permit_id_text(msg.permit_id)),
        _field("Scope", _scope_text(msg.scopes)),
        _field("Expires at", msg.expires_at),
    ]
    if msg.nonce is not None:
        fields.append(_field("Approval nonce", msg.nonce))
    if msg.request_id is not None:
        fields.append(_field("Permit request ID", msg.request_id))

    value = _action_value(msg.task_id)
    blocks: list[dict[str, Any]] = [
        _header("Approval requested"),
        _preview_context(),
        *_sections(fields),
        {
            "type": "actions",
            "block_id": "amw_hub_approval_actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Approve", "emoji": False},
                    "style": "primary",
                    "action_id": "amw_hub_approve",
                    "value": value,
                },
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Deny", "emoji": False},
                    "style": "danger",
                    "action_id": "amw_hub_deny",
                    "value": value,
                },
            ],
        },
    ]
    return {
        "text": f"Approval requested for {msg.action} by {msg.requester}",
        "blocks": blocks,
    }


def build_task_thread_root(msg: TaskThreadRoot) -> dict[str, Any]:
    blocks = [
        _header("Task opened"),
        _preview_context(),
        *_sections(
            [
                _field("Task ID", msg.task_id),
                _field("Status", msg.status),
                _field("Turn", str(msg.turn)),
                _field("Action", msg.action),
                _field("Permit ID", _permit_id_text(msg.permit_id)),
            ]
        ),
    ]
    return {
        "text": (f"Task {msg.task_id} opened, status {msg.status}, turn {msg.turn}"),
        "blocks": blocks,
    }


def build_task_thread_update(msg: TaskThreadUpdate) -> dict[str, Any]:
    fields = [
        _field("Task ID", msg.task_id),
        _field("Status", msg.status),
        _field("Turn", str(msg.turn)),
        _field("Approver", msg.approver if msg.approver else "none"),
    ]
    if msg.receipt_ids:
        for receipt_id in msg.receipt_ids:
            fields.append(_field("Receipt ID", receipt_id))
        receipt_fallback = ", ".join(f"receipt ID {receipt_id}" for receipt_id in msg.receipt_ids)
    else:
        fields.append(_field("Receipt ID", "none"))
        receipt_fallback = "receipt ID none"

    blocks = [
        _header("Task update"),
        _preview_context(),
        *_sections(fields),
    ]
    return {
        "text": (
            f"Task {msg.task_id} update, status {msg.status}, turn {msg.turn}, {receipt_fallback}"
        ),
        "blocks": blocks,
    }
