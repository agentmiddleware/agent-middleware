"""Copy-rule unit tests for hub message text."""

from __future__ import annotations

import pytest

from slack_hub.copy import lint_copy


# Fixture IDs and ISO-8601 timestamps below are fixture inputs, not product records.
# Hyphens inside those tokens stay allowed.
@pytest.mark.parametrize(
    "text",
    [
        "Approval requested for weather.get by agent-principal-1",
        "Task 00000000-0000-4000-8000-000000000001 opened, status pending_approval, turn 1",
        (
            "Task 00000000-0000-4000-8000-000000000001 update, "
            "status running, turn 2, receipt ID rcpt_01fixture0001"
        ),
        "*Requested by*\nagent-principal-1",
        "*Receipt ID*\nrcpt_01fixture0001",
        "agent-principal-1",
        "perm_01fixture0001",
        "2026-12-03T20:00:00Z",
        "amw_hub_approve",
    ],
)
def test_allowed_copy_passes(text: str) -> None:
    assert lint_copy(text) == []


@pytest.mark.parametrize(
    "text,needle",
    [
        ("This is a signed receipt", "signed receipt"),
        ("Delivery is exactly once", "exactly once"),
        ("Uses exactly-once semantics", "exactly-once"),
        ("Ledger is tamper-proof", "tamper-proof"),
        ("Ledger is tamper proof", "tamper proof"),
        ("Status: running - approved", "spaced hyphen"),
        ("Range\u2013bound", "en dash"),
        ("Range\u2014bound", "em dash"),
        ("Range\u2015bound", "horizontal bar"),
        ("Read-only view", "unspaced hyphen"),
        ("Range\u2010bound", "forbidden hyphen"),
        ("Range\u2011bound", "non-breaking hyphen"),
        ("Verified agent requested this", "verified origin"),
        ("Requester origin was verified", "verified origin"),
        ("Agent origin is verified before permit evaluation", "verified origin"),
        ("Origin has been verified before permit evaluation", "verified origin"),
    ],
)
def test_banned_copy_fails(text: str, needle: str) -> None:
    violations = lint_copy(text)
    assert violations, f"expected violation for {text!r}"
    assert any(needle in v.lower() for v in violations)
