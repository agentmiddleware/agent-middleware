"""Copy lint helpers for hub Slack message text."""

from __future__ import annotations

import re
from typing import Any

BANNED_PHRASES = (
    "signed receipt",
    "exactly once",
    "exactly-once",
    "tamper-proof",
    "tamper proof",
)

_DASH_CHARS = ("\u2013", "\u2014", "\u2015")
_SPACED_HYPHEN = re.compile(r" - ")
_VERIFIED_ORIGIN = re.compile(
    r"\bverified\s+agent\b|\borigin\s+was\s+verified\b|\bverified\s+origin\b",
    re.IGNORECASE,
)


def collect_text_strings(payload: Any) -> list[str]:
    """Collect every string value from a Block Kit payload for copy lint."""
    found: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, str):
            found.append(node)
        elif isinstance(node, dict):
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(payload)
    return found


def lint_copy(text: str) -> list[str]:
    """Return human-readable violations for a single user-facing string."""
    violations: list[str] = []
    lowered = text.lower()
    for phrase in BANNED_PHRASES:
        if phrase in lowered:
            violations.append(f"banned phrase: {phrase}")
    for ch in _DASH_CHARS:
        if ch in text:
            name = {
                "\u2013": "en dash",
                "\u2014": "em dash",
                "\u2015": "horizontal bar",
            }[ch]
            violations.append(f"forbidden {name}")
    if _SPACED_HYPHEN.search(text):
        violations.append("forbidden spaced hyphen")
    if _VERIFIED_ORIGIN.search(text):
        violations.append("claims verified origin")
    return violations
