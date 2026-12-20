"""Test idempotency key HMAC storage and tenant isolation."""

import hashlib

import pytest
from sqlalchemy import select

from slack_hub.db import Task
from slack_hub.idempotency import compute_idempotency_hmac


@pytest.mark.asyncio
async def test_idempotency_key_stored_as_hmac(hub):
    """POST /v1 twice with same key: 1 task, DB stores only HMAC, no raw key."""
    # Use tenant-test which is already seeded in conftest
    tenant = "tenant-test"
    raw_key = f"RAWIDEM-{hashlib.sha256(b'test1').hexdigest()}"
    token_plain = "test-token-tenant-test"  # Already seeded in conftest

    # First request (use allowed channel and bot from conftest)
    resp1 = await hub.client.post(
        "/v1/tasks",
        json={
            "channel_id": "C_CONNECT",
            "requester_user_id": "U_REQUESTER",
            "bot_id": "worker-bot",
            "title": "Task A",
            "input_text": "Do something",
            "budget_credits": "100.0",
        },
        headers={
            "authorization": f"Bearer {token_plain}",
            "idempotency-key": raw_key,
        },
    )
    assert resp1.status_code == 201
    task1_id = resp1.json()["task_id"]

    # Second request with same key
    resp2 = await hub.client.post(
        "/v1/tasks",
        json={
            "channel_id": "C_CONNECT",
            "requester_user_id": "U_REQUESTER",
            "bot_id": "worker-bot",
            "title": "Task A",
            "input_text": "Do something",
            "budget_credits": "100.0",
        },
        headers={
            "authorization": f"Bearer {token_plain}",
            "idempotency-key": raw_key,
        },
    )
    assert resp2.status_code == 200
    task2_id = resp2.json()["task_id"]
    assert task1_id == task2_id

    # Verify DB state
    async with hub.factory() as sess:
        # Exactly 1 task created by this test
        our_tasks = (await sess.scalars(select(Task).where(Task.task_id == task1_id))).all()
        assert len(our_tasks) == 1

        # Stored key is HMAC, not raw
        task = our_tasks[0]
        expected_hmac = compute_idempotency_hmac(
            tenant_id=tenant,
            raw_key=raw_key,
            secret=hub.settings.hub_idempotency_hmac_key,
        )
        assert task.idempotency_key == expected_hmac
        assert task.idempotency_key != raw_key

        # Raw key not found as idempotency_key value
        raw_key_tasks = (
            await sess.scalars(select(Task).where(Task.idempotency_key == raw_key))
        ).all()
        assert len(raw_key_tasks) == 0, "Raw key stored in tasks.idempotency_key"


@pytest.mark.asyncio
async def test_revoked_token_malformed_body_returns_401(hub):
    """Revoked token with malformed body gets 401, not 422."""
    # Use test-token-revoked which is already seeded as revoked in conftest
    token_plain = "test-token-revoked"

    # Malformed body (not a JSON object)
    resp = await hub.client.post(
        "/v1/tasks",
        content=b'"this is a string, not an object"',
        headers={
            "authorization": f"Bearer {token_plain}",
            "idempotency-key": "IDEM-12345678",
            "content-type": "application/json",
        },
    )
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_revoked_token_valid_body_returns_401(hub):
    """Revoked token with valid body gets 401, not 422."""
    # Use test-token-revoked which is already seeded as revoked in conftest
    token_plain = "test-token-revoked"

    # Valid body structure
    resp = await hub.client.post(
        "/v1/tasks",
        json={
            "channel_id": "C_CONNECT",
            "requester_user_id": "U_REQUESTER",
            "bot_id": "worker-bot",
            "title": "Task",
            "input_text": "Do something",
            "budget_credits": "100.0",
        },
        headers={
            "authorization": f"Bearer {token_plain}",
            "idempotency-key": "IDEM-87654321",
        },
    )
    assert resp.status_code == 401
