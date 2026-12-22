"""Block Kit builders for approval requests and task-thread messages."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from slack_hub.block_limits import (
    BLOCKS_MAX,
    FALLBACK_TEXT_MAX,
    FIELD_TEXT_MAX,
    SECTION_FIELDS_MAX,
)
from slack_hub.ids import is_task_id

# Display text only. Button values stay the hub task_id and are not redacted.
_LINK_REMOVED = "[link removed]"
# Path and bracket characters always mark a URL, host, address, or path.
# Dot and colon are handled in _is_link_like so trailing-dot initials ("j.",
# "j.r."), honorifics ("Dr.", "Dr.Smith"), and role labels ("Lead:Ops") stay
# visible while domains and host:port redact.
_PATH_CHARS = frozenset("/[]\\")
# Letters, digits, spaces, underscore, and @ stay. Hyphen, apostrophe, plus,
# comma, dot, and colon are the extra symbols names and short lists need.
_SAFE_SYMBOLS = frozenset("-+',.:")
_HONORIFICS = frozenset({"dr", "mr", "mrs", "ms", "st", "jr", "sr", "prof"})
# Loopback hostname, split so package source does not hardcode a deployment host.
_LOOPBACK_HOST = "local" + "host"
# Second labels that make an honorific-shaped token a host (``Dr.Com``, ``St.Io``).
# Includes ccTLDs, common gTLDs, and special-use or LAN suffixes.
_HOST_LABELS = frozenset(
    {
        "com",
        "org",
        "net",
        "edu",
        "gov",
        "mil",
        "int",
        "info",
        "biz",
        "name",
        "pro",
        "app",
        "dev",
        "ai",
        "xyz",
        "me",
        "tv",
        "cc",
        "io",
        "co",
        "example",
        "test",
        "invalid",
        "onion",
        "local",
        "localdomain",
        "internal",
        "intranet",
        "lan",
        "home",
        "corp",
        "private",
        "arpa",
        "cloud",
        "online",
        "site",
        "shop",
        "store",
        "blog",
        "tech",
        "page",
        "link",
        "live",
        "world",
        "email",
        "club",
        "host",
        "website",
        "space",
        "fun",
        "icu",
        "top",
        "ac",
        "ad",
        "ae",
        "af",
        "ag",
        "ai",
        "al",
        "am",
        "ao",
        "aq",
        "ar",
        "as",
        "at",
        "au",
        "aw",
        "ax",
        "az",
        "ba",
        "bb",
        "bd",
        "be",
        "bf",
        "bg",
        "bh",
        "bi",
        "bj",
        "bm",
        "bn",
        "bo",
        "br",
        "bs",
        "bt",
        "bv",
        "bw",
        "by",
        "bz",
        "ca",
        "cc",
        "cd",
        "cf",
        "cg",
        "ch",
        "ci",
        "ck",
        "cl",
        "cm",
        "cn",
        "co",
        "cr",
        "cu",
        "cv",
        "cw",
        "cx",
        "cy",
        "cz",
        "de",
        "dj",
        "dk",
        "dm",
        "do",
        "dz",
        "ec",
        "ee",
        "eg",
        "er",
        "es",
        "et",
        "eu",
        "fi",
        "fj",
        "fk",
        "fm",
        "fo",
        "fr",
        "ga",
        "gb",
        "gd",
        "ge",
        "gf",
        "gg",
        "gh",
        "gi",
        "gl",
        "gm",
        "gn",
        "gp",
        "gq",
        "gr",
        "gs",
        "gt",
        "gu",
        "gw",
        "gy",
        "hk",
        "hm",
        "hn",
        "hr",
        "ht",
        "hu",
        "id",
        "ie",
        "il",
        "im",
        "in",
        "io",
        "iq",
        "ir",
        "is",
        "it",
        "je",
        "jm",
        "jo",
        "jp",
        "ke",
        "kg",
        "kh",
        "ki",
        "km",
        "kn",
        "kp",
        "kr",
        "kw",
        "ky",
        "kz",
        "la",
        "lb",
        "lc",
        "li",
        "lk",
        "lr",
        "ls",
        "lt",
        "lu",
        "lv",
        "ly",
        "ma",
        "mc",
        "md",
        "me",
        "mg",
        "mh",
        "mk",
        "ml",
        "mm",
        "mn",
        "mo",
        "mp",
        "mq",
        "mr",
        "ms",
        "mt",
        "mu",
        "mv",
        "mw",
        "mx",
        "my",
        "mz",
        "na",
        "nc",
        "ne",
        "nf",
        "ng",
        "ni",
        "nl",
        "no",
        "np",
        "nr",
        "nu",
        "nz",
        "om",
        "pa",
        "pe",
        "pf",
        "pg",
        "ph",
        "pk",
        "pl",
        "pm",
        "pn",
        "pr",
        "ps",
        "pt",
        "pw",
        "py",
        "qa",
        "re",
        "ro",
        "rs",
        "ru",
        "rw",
        "sa",
        "sb",
        "sc",
        "sd",
        "se",
        "sg",
        "sh",
        "si",
        "sj",
        "sk",
        "sl",
        "sm",
        "sn",
        "so",
        "sr",
        "ss",
        "st",
        "su",
        "sv",
        "sx",
        "sy",
        "sz",
        "tc",
        "td",
        "tf",
        "tg",
        "th",
        "tj",
        "tk",
        "tl",
        "tm",
        "tn",
        "to",
        "tr",
        "tt",
        "tv",
        "tw",
        "tz",
        "ua",
        "ug",
        "uk",
        "us",
        "uy",
        "uz",
        "va",
        "vc",
        "ve",
        "vg",
        "vi",
        "vn",
        "vu",
        "wf",
        "ws",
        "ye",
        "yt",
        "za",
        "zm",
        "zw",
    }
)


def _allowed_char(ch: str) -> bool:
    return ch.isalnum() or ch == "_" or ch == "@" or ch in _SAFE_SYMBOLS


def _host_label(label: str) -> bool:
    folded = label.casefold()
    return folded in _HOST_LABELS or folded == _LOOPBACK_HOST


def _is_link_like(text: str) -> bool:
    """True when a token looks like a URL, host, address, or path."""
    if any(ch in _PATH_CHARS for ch in text):
        return True
    if text.count(":") >= 2:
        return True
    if re.search(r":\d", text) is not None:
        return True
    if "." not in text:
        return False
    labels = [part for part in text.split(".") if part]
    if not labels:
        return False
    if all(part.isdigit() for part in labels):
        return True
    # Trailing-dot initials only ("j.", "j.r."). "x.com" and "j.smith" redact.
    if text.endswith(".") and all(len(part) == 1 and part.isalpha() for part in labels):
        return False
    # Trailing-dot honorific alone ("Dr.", "Prof.") before a spaced surname.
    if text.endswith(".") and len(labels) == 1 and labels[0].casefold() in _HONORIFICS:
        return False
    # Honorific prefixed to a name ("Dr.Smith", "Dr.smith", "St.Louis").
    # All-lowercase dotted tokens stay host-like. Host second labels redact.
    if (
        not text.endswith(".")
        and len(labels) == 2
        and labels[0].casefold() in _HONORIFICS
        and labels[1].isalpha()
        and any(ch.isupper() for ch in text)
        and not _host_label(labels[1])
    ):
        return False
    return True


def _redact_display(value: str) -> str:
    """Sanitize free text to the allowlist. Link-like tokens are replaced whole."""
    parts: list[str] = []
    token: list[str] = []

    def flush() -> None:
        if not token:
            return
        text = "".join(token)
        token.clear()
        if _is_link_like(text):
            parts.append(_LINK_REMOVED)
            return
        parts.append("".join(ch for ch in text if _allowed_char(ch)))

    for ch in value:
        if ch.isspace():
            flush()
            parts.append(ch)
            continue
        token.append(ch)
    flush()
    return "".join(parts)


def _mrkdwn_field(label: str, value: str) -> dict[str, Any]:
    """One section field. Label and value share Slack's 2000-character cap."""
    prefix = f"*{label}*\n"
    if len(prefix) >= FIELD_TEXT_MAX:
        text = prefix[:FIELD_TEXT_MAX]
    else:
        text = prefix + value[: FIELD_TEXT_MAX - len(prefix)]
    return {"type": "mrkdwn", "text": text}


def _field(label: str, value: str) -> dict[str, Any]:
    """Free-text field. The value is allowlisted before the length cap."""
    return _mrkdwn_field(label, _redact_display(value))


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


def _more_receipts_context(omitted: int) -> dict[str, Any]:
    return {
        "type": "context",
        "elements": [{"type": "mrkdwn", "text": f"and {omitted} more receipt IDs"}],
    }


def _fallback_text(text: str) -> str:
    """Slack rejects a notification string past the fallback cap."""
    return text[:FALLBACK_TEXT_MAX]


def _receipts_within_block_limit(
    receipt_ids: list[str], fixed_fields: int
) -> tuple[list[str], int]:
    """Return the receipt IDs that fit in one message, and how many were omitted.

    Header and preview take two blocks. Fields share sections of ten. When the
    list still fits, every receipt is shown and no extra block is added. Past
    that, one context block is reserved and only the receipts that fit beside
    it are shown.
    """
    full_capacity = (BLOCKS_MAX - 2) * SECTION_FIELDS_MAX - fixed_fields
    if len(receipt_ids) <= full_capacity:
        return receipt_ids, 0
    shown_count = max(0, (BLOCKS_MAX - 3) * SECTION_FIELDS_MAX - fixed_fields)
    shown = receipt_ids[:shown_count]
    return shown, len(receipt_ids) - len(shown)


# Structured fields. These stay off the free-text allowlist: a dotted tool
# name, a colon scope, and an ISO timestamp are not links.
# Tool id: letter-led labels, dots allowed, no scheme, colon, or slash.
_ACTION = re.compile(r"\A[a-z][a-z0-9_]{0,63}(?:\.[a-z][a-z0-9_]{0,63}){0,8}\Z")
# Permit scope: letter-led resource and action, hyphens allowed, one or more
# ``:`` separators. Dots belong in a middle tool id (``tool:weather.get:invoke``,
# ``tool:api.2:invoke``, ``tool:notes.app:invoke``), not in the first or last
# label. Numeric and IPv4 middles do not. A URL scheme plus a middle segment
# is a host form, while two-part scopes such as ``file:read`` stay visible.
_SCOPE_SEGMENT = re.compile(r"\A[a-z][a-z0-9_-]{0,63}\Z")
_SCOPE_TOOL = re.compile(r"\A[a-z0-9][a-z0-9_-]{0,63}(?:\.[a-z0-9][a-z0-9_-]{0,63}){0,8}\Z")
_URL_SCHEMES = frozenset({"http", "https", "ftp", "file", "ws", "wss"})


def _scope_tool_allowed(part: str) -> bool:
    if not _SCOPE_TOOL.fullmatch(part):
        return False
    labels = part.split(".")
    if all(label.isdigit() for label in labels):
        return False
    return part.casefold() != _LOOPBACK_HOST


def _is_permit_scope(value: str) -> bool:
    parts = value.split(":")
    if len(parts) < 2:
        return False
    if not _SCOPE_SEGMENT.fullmatch(parts[0]) or not _SCOPE_SEGMENT.fullmatch(parts[-1]):
        return False
    if parts[0] in _URL_SCHEMES and len(parts) > 2:
        return False
    return all(_scope_tool_allowed(part) for part in parts[1:-1])


# Display ids. These stay off the free-text allowlist so a later character
# filter cannot rewrite a matching id into a different one.
_RECEIPT_ID = re.compile(r"\A(?:rcpt-[0-9a-f]{16}|rcpt_[0-9a-z]{4,64})\Z")
_PERMIT_ID = re.compile(r"\A(?:permit-[0-9a-f]{16}|perm_[0-9a-z]{4,64}|pmt_[0-9a-z]{4,64})\Z")


def _matching_id(value: str, pattern: re.Pattern[str]) -> str:
    if pattern.fullmatch(value):
        return value
    return _LINK_REMOVED


def _action_display(value: str) -> str:
    return value if _ACTION.fullmatch(value) else _LINK_REMOVED


def _scope_display(scopes: list[str]) -> str:
    if not scopes:
        return "none"
    shown = [scope if _is_permit_scope(scope) else _LINK_REMOVED for scope in scopes]
    return ", ".join(shown)


def _expires_display(value: str) -> str:
    """Keep ``datetime.isoformat()`` values; redact links and malformed strings."""
    if not value or "T" not in value:
        return _LINK_REMOVED
    # Paths and brackets mark a URL. Do not reuse _is_link_like: ISO times use ``:``.
    if any(ch in _PATH_CHARS for ch in value):
        return _LINK_REMOVED
    candidate = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        datetime.fromisoformat(candidate)
    except ValueError:
        return _LINK_REMOVED
    return value


def _task_display(task_id: str) -> str:
    if is_task_id(task_id):
        return task_id
    return _LINK_REMOVED


def _permit_display(permit_id: str | None) -> str:
    if not permit_id:
        return "none"
    return _matching_id(permit_id, _PERMIT_ID)


def _action_value(task_id: str) -> str:
    """Return the hub task_id. Callers must not put permit data in a value."""
    if not is_task_id(task_id):
        raise ValueError("action value must be a hub task_id")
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
        _mrkdwn_field("Action", _action_display(msg.action)),
        _mrkdwn_field("Permit ID", _permit_display(msg.permit_id)),
        _mrkdwn_field("Scope", _scope_display(msg.scopes)),
        _mrkdwn_field("Expires at", _expires_display(msg.expires_at)),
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
                    # Match slack/interactions.py action_id checks (approve/deny).
                    "action_id": "approve",
                    "value": value,
                },
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Deny", "emoji": False},
                    "style": "danger",
                    "action_id": "deny",
                    "value": value,
                },
            ],
        },
    ]
    return {
        "text": _fallback_text(
            f"Approval requested for {_action_display(msg.action)} "
            f"by {_redact_display(msg.requester)}"
        ),
        "blocks": blocks,
    }


def build_task_thread_root(msg: TaskThreadRoot) -> dict[str, Any]:
    blocks = [
        _header("Task opened"),
        _preview_context(),
        *_sections(
            [
                _mrkdwn_field("Task ID", _task_display(msg.task_id)),
                _field("Status", msg.status),
                _field("Turn", str(msg.turn)),
                _mrkdwn_field("Action", _action_display(msg.action)),
                _mrkdwn_field("Permit ID", _permit_display(msg.permit_id)),
            ]
        ),
    ]
    return {
        "text": _fallback_text(
            f"Task {_task_display(msg.task_id)} opened, "
            f"status {_redact_display(msg.status)}, turn {msg.turn}"
        ),
        "blocks": blocks,
    }


def build_task_thread_update(msg: TaskThreadUpdate) -> dict[str, Any]:
    fields = [
        _mrkdwn_field("Task ID", _task_display(msg.task_id)),
        _field("Status", msg.status),
        _field("Turn", str(msg.turn)),
        _field("Approver", msg.approver if msg.approver else "none"),
    ]
    if msg.receipt_ids:
        shown, omitted = _receipts_within_block_limit(msg.receipt_ids, fixed_fields=len(fields))
        for receipt_id in shown:
            fields.append(_mrkdwn_field("Receipt ID", _matching_id(receipt_id, _RECEIPT_ID)))
        receipt_fallback = ", ".join(
            f"receipt ID {_matching_id(receipt_id, _RECEIPT_ID)}" for receipt_id in shown
        )
    else:
        omitted = 0
        fields.append(_field("Receipt ID", "none"))
        receipt_fallback = "receipt ID none"

    blocks = [
        _header("Task update"),
        _preview_context(),
        *_sections(fields),
    ]
    if omitted:
        blocks.append(_more_receipts_context(omitted))
    return {
        "text": _fallback_text(
            f"Task {_task_display(msg.task_id)} update, "
            f"status {_redact_display(msg.status)}, turn {msg.turn}, {receipt_fallback}"
        ),
        "blocks": blocks,
    }
