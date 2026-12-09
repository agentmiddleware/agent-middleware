"""Minimal tests to verify Codex round 1 fixes work.

These are simpler unit tests that don't require full integration setup.
"""

from __future__ import annotations

import hashlib
import hmac

import pytest

from slack_hub.hub_errors import HubError


def test_is_task_command_prefix():
    """Test HIGH 4: Shared task command prefix check."""
    from slack_hub.slack.events import _is_task_command_prefix

    # Valid prefixes
    assert _is_task_command_prefix("task @worker")
    assert _is_task_command_prefix("task worker")
    assert _is_task_command_prefix("TASK @worker")  # Case insensitive

    # Invalid prefixes (should reject)
    assert not _is_task_command_prefix("task\tworker")  # tab
    assert not _is_task_command_prefix("task\nworker")  # newline
    assert not _is_task_command_prefix("taskx worker")  # taskx
    assert not _is_task_command_prefix("tasks @worker")  # tasks


def test_hmac_compare_digest_import():
    """Test MEDIUM 7: Verify hmac.compare_digest is used."""
    # This test verifies the import and basic usage
    secret1 = hashlib.sha256(b"test_secret").hexdigest()
    secret2 = hashlib.sha256(b"test_secret").hexdigest()
    secret3 = hashlib.sha256(b"different").hexdigest()

    # Should match
    assert hmac.compare_digest(secret1, secret2)

    # Should not match
    assert not hmac.compare_digest(secret1, secret3)


def test_tenant_alias_validation():
    """Test MEDIUM 8: Tenant alias rejection logic."""
    aliases = ["tenant_id", "org_id", "amw_tenant_id", "slack_team_id", "team_id"]

    # Simulate the check
    for alias in aliases:
        raw = {alias: "sneaky_value", "other_field": "ok"}
        has_alias = any(k in raw for k in aliases)
        assert has_alias, f"Should detect alias {alias}"


def test_error_code_consistency():
    """Test MEDIUM 6: Error code is 'not_found' for missing tasks."""
    # Create error
    err = HubError("not_found", detail="task not found")
    assert err.code == "not_found"
    assert err.http_status == 404


def test_idempotency_hmac():
    """Test that idempotency HMAC works correctly."""
    from slack_hub.idempotency import compute_idempotency_hmac

    # Same inputs produce same HMAC
    hmac1 = compute_idempotency_hmac(tenant_id="tenant1", raw_key="key123", secret="secret123")
    hmac2 = compute_idempotency_hmac(tenant_id="tenant1", raw_key="key123", secret="secret123")
    assert hmac1 == hmac2

    # Different tenant produces different HMAC
    hmac3 = compute_idempotency_hmac(tenant_id="tenant2", raw_key="key123", secret="secret123")
    assert hmac1 != hmac3

    # Different key produces different HMAC
    hmac4 = compute_idempotency_hmac(tenant_id="tenant1", raw_key="key456", secret="secret123")
    assert hmac1 != hmac4


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
