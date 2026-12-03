"""Copy-rule unit tests for hub message text."""

from __future__ import annotations

import pytest

from amw_slack_hub.copy import lint_copy


@pytest.mark.parametrize(
    "text",
    [
        "Approval requested for weather.get by agent-principal-1",
        "Task task_01fixture0001 opened, status pending_approval, turn 1",
        "Task task_01fixture0001 update, status running, turn 2, receipt ID rcpt_01fixture0001",
        "*Requested by*\nagent-principal-1",
        "*Receipt ID*\nrcpt_01fixture0001",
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
        ("Verified agent requested this", "verified origin"),
        ("Requester origin was verified", "verified origin"),
    ],
)
def test_banned_copy_fails(text: str, needle: str) -> None:
    violations = lint_copy(text)
    assert violations, f"expected violation for {text!r}"
    assert any(needle in v.lower() for v in violations)
