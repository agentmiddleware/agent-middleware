"""Copy lint helpers for hub Slack message text."""

from __future__ import annotations

import re
from typing import Any

BANNED_PHRASES = (
    "signed receipt",  # never write (case-insensitive)
    "exactly once",  # never write (case-insensitive)
    "exactly-once",  # never write (case-insensitive)
    "tamper-proof",  # never write (case-insensitive)
    "tamper proof",  # never write (case-insensitive)
)

_DASH_CHARS = ("\u2010", "\u2011", "\u2013", "\u2014", "\u2015")
_DASH_NAMES = {
    "\u2010": "hyphen",
    "\u2011": "non-breaking hyphen",
    "\u2013": "en dash",
    "\u2014": "em dash",
    "\u2015": "horizontal bar",
}
_SPACED_HYPHEN = re.compile(r" - ")
# Letter-only compounds ("Read-only"). Digits, underscores, slashes, colons,
# at-signs, and dots mark IDs, action_ids, ISO-8601 timestamps, URLs, and code.
_ID_OR_CODE_TOKEN = re.compile(r"[0-9_/:@.]")
_WORD_HYPHEN_WORD = re.compile(r"[A-Za-z]+(?:-[A-Za-z]+)+")
_VERIFIED_ORIGIN = re.compile(
    r"\bverified\s+agent\b"
    r"|\bverified\s+origin\b"
    r"|\borigin\s+was\s+verified\b"
    r"|\borigin\s+is\s+verified\b"
    r"|\borigin\s+has\s+been\s+verified\b",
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


def _unspaced_hyphen_between_words(text: str) -> bool:
    """True when an ASCII hyphen joins words rather than an id or code token."""
    for token in text.split():
        core = token.strip("*_`\"'()[]{}.,;!?")
        if _ID_OR_CODE_TOKEN.search(core):
            continue
        if _WORD_HYPHEN_WORD.fullmatch(core):
            return True
    return False


def lint_copy(text: str) -> list[str]:
    """Return human-readable violations for a single user-facing string."""
    violations: list[str] = []
    lowered = text.lower()
    for phrase in BANNED_PHRASES:
        if phrase in lowered:
            violations.append(f"banned phrase: {phrase}")
    for ch in _DASH_CHARS:
        if ch in text:
            violations.append(f"forbidden {_DASH_NAMES[ch]}")
    if _SPACED_HYPHEN.search(text):
        violations.append("forbidden spaced hyphen")
    if _unspaced_hyphen_between_words(text):
        violations.append("forbidden unspaced hyphen")
    if _VERIFIED_ORIGIN.search(text):
        violations.append("claims verified origin")
    return violations
