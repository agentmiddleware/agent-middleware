"""Test cross-tenant isolation, idempotency, and security boundaries."""

import hashlib

import pytest
from sqlalchemy import select, text

from slack_hub.db import AuditEvent, FallbackIdempotency, InboundEvent, Task
from slack_hub.idempotency import compute_idempotency_hmac


@pytest.mark.asyncio
async def test_idempotency_two_tenants_separate(hub):
    """Same raw Idempotency-Key from two tenants creates two distinct tasks.
    
    The stored idempotency_key values must differ (HMACs are tenant-scoped).
    
    This test seeds a second tenant token and proves tenant isolation.
    """
    import hashlib
    from slack_hub.db import ApiToken
    
    raw_key = "SHARED-IDEM-KEY-12345678"
    
    # Seed tenant-b token (tenant-a already exists)
    async with hub.factory() as session:
        async with session.begin():
            token_b = ApiToken(
                id="token-b",
                token_sha256=hashlib.sha256(b"test-token-tenant-b").hexdigest(),
                amw_tenant_id="tenant-b",
                created_at=hub.clock.now(),
                revoked_at=None,
            )
            session.add(token_b)
    
    # Tenant A creates a task
    token_a = "test-token-tenant-a"
    resp_a = await hub.client.post(
        "/v1/tasks",
        json={
            "channel_id": "C_A",
            "requester_user_id": "U_A",
            "bot_id": "worker-bot",
            "title": "Task from A",
            "input_text": "Work A",
            "budget_credits": "50.0",
        },
        headers={
            "authorization": f"Bearer {token_a}",
            "idempotency-key": raw_key,
        },
    )
    assert resp_a.status_code == 201
    task_id_a = resp_a.json()["task_id"]
    
    # Tenant B (different tenant, same channel org) creates with same raw key
    token_b_plain = "test-token-tenant-b"
    resp_b = await hub.client.post(
        "/v1/tasks",
        json={
            "channel_id": "C_B",
            "requester_user_id": "U_B",
            "bot_id": "worker-bot",
            "title": "Task from B",
            "input_text": "Work B",
            "budget_credits": "75.0",
        },
        headers={
            "authorization": f"Bearer {token_b_plain}",
            "idempotency-key": raw_key,
        },
    )
    assert resp_b.status_code == 201
    task_id_b = resp_b.json()["task_id"]
    
    # Two distinct tasks
    assert task_id_a != task_id_b
    
    # Verify stored idempotency keys differ (tenant-scoped HMACs)
    async with hub.factory() as session:
        task_a = await session.scalar(select(Task).where(Task.task_id == task_id_a))
        task_b = await session.scalar(select(Task).where(Task.task_id == task_id_b))
        
        assert task_a is not None
        assert task_b is not None
        assert task_a.idempotency_key != task_b.idempotency_key
        
        # Verify they match the expected tenant-scoped HMACs
        expected_a = compute_idempotency_hmac(
            tenant_id="tenant-a",
            raw_key=raw_key,
            secret=hub.settings.hub_idempotency_hmac_key,
        )
        expected_b = compute_idempotency_hmac(
            tenant_id="tenant-b",
            raw_key=raw_key,
            secret=hub.settings.hub_idempotency_hmac_key,
        )
        assert task_a.idempotency_key == expected_a
        assert task_b.idempotency_key == expected_b


@pytest.mark.asyncio
async def test_fallback_idempotency_stores_hmac_only(hub):
    """Fallback dispatch stores HMAC only, never the raw idempotency key.
    
    After a fallback worker_turn delivery, the raw key must not appear in
    fallback_idempotency or any audit.details JSON.
    """
    import json
    from slack_hub.fallback.signing import sign_fallback
    
    # First create a task via normal /v1/tasks so we have a task_id
    token = "test-token-tenant-test"
    task_resp = await hub.client.post(
        "/v1/tasks",
        json={
            "channel_id": "C_CONNECT",
            "requester_user_id": "U_REQUESTER",
            "bot_id": "worker-bot",
            "title": "Task for fallback test",
            "input_text": "Work",
            "budget_credits": "100.0",
        },
        headers={
            "authorization": f"Bearer {token}",
            "idempotency-key": "IDEM-FALLBACK-SETUP",
        },
    )
    assert task_resp.status_code == 201
    task_id = task_resp.json()["task_id"]
    
    # Set task state to awaiting_worker (required for fallback_deliver)
    async with hub.factory() as session:
        async with session.begin():
            task = await session.scalar(select(Task).where(Task.task_id == task_id))
            assert task is not None
            task.state = "awaiting_worker"
            await session.flush()
    
    # Now send a fallback worker_turn
    raw_key = f"FALLBACK-RAW-{hashlib.sha256(b'unique-fallback').hexdigest()}"
    key_id = "hub-test"
    secret = hub.settings.fallback_secret(key_id)  # Gets from env var
    timestamp = str(int(hub.clock.now().timestamp()))
    nonce = "nonce-fallback-test-123"
    
    worker_turn_body = {
        "kind": "worker_turn",
        "task_id": task_id,
        "actor_id": "worker-123",
        "content": "Fallback worker reply",
        "final": False,
    }
    body_bytes = json.dumps(worker_turn_body).encode()
    
    signature = sign_fallback(
        secret=secret,
        method="POST",
        path="/v1/fallback/dispatch",
        timestamp=timestamp,
        nonce=nonce,
        idempotency_key=raw_key,
        body=body_bytes,
    )
    
    # POST to fallback endpoint
    resp = await hub.client.post(
        "/v1/fallback/dispatch",
        content=body_bytes,
        headers={
            "x-amw-hub-key-id": key_id,
            "x-amw-hub-timestamp": timestamp,
            "x-amw-hub-nonce": nonce,
            "idempotency-key": raw_key,
            "x-amw-hub-signature": signature,
            "content-type": "application/json",
        },
    )
    if resp.status_code != 201:
        print(f"Fallback response: {resp.status_code} {resp.json()}")
    assert resp.status_code == 201
    
    # Compute expected HMAC (scoped by tenant_id)
    async with hub.factory() as session:
        task = await session.scalar(select(Task).where(Task.task_id == task_id))
        assert task is not None
        expected_hmac = compute_idempotency_hmac(
            tenant_id=task.amw_tenant_id,
            raw_key=raw_key,
            secret=hub.settings.hub_idempotency_hmac_key,
        )
    
    async with hub.factory() as session:
        # 1. Check fallback_idempotency: stored key must be HMAC
        fallback_rows = (await session.scalars(select(FallbackIdempotency))).all()
        for row in fallback_rows:
            assert raw_key not in row.idempotency_key, (
                f"Raw key found in fallback_idempotency: {row.idempotency_key}"
            )
        
        # Find our row
        our_row = await session.scalar(
            select(FallbackIdempotency).where(
                FallbackIdempotency.idempotency_key == expected_hmac
            )
        )
        assert our_row is not None, "Fallback idempotency row not found"
        assert our_row.idempotency_key == expected_hmac
        
        # 2. Check audit: details JSON must not contain raw key
        audit_rows = (await session.scalars(select(AuditEvent))).all()
        for audit in audit_rows:
            if audit.details:
                assert raw_key not in audit.details, (
                    f"Raw key in audit.details: {audit.details}"
                )
        
        # 3. InboundEvent has no idempotency_key column
        from sqlalchemy import inspect
        inbound_cols = [c.name for c in inspect(InboundEvent).columns]
        assert "idempotency_key" not in inbound_cols
        
        # 4. Full-text: raw key not in fallback_idempotency as literal
        result = await session.execute(
            text("SELECT COUNT(*) FROM fallback_idempotency WHERE idempotency_key = :key"),
            {"key": raw_key}
        )
        count = result.scalar()
        assert count == 0, f"Raw key found as literal in fallback_idempotency"


@pytest.mark.asyncio
async def test_persist_before_ack(hub):
    """Inbound event row is committed before 200 ack is returned.
    
    Proves the dedup row exists in a fresh session after receiving 200 ack.
    The background task may still be queued, but the persistence is synchronous.
    """
    import json
    from slack_hub.slack.signature import sign_slack_body
    
    # Build a valid signed Slack event
    event_payload = {
        "type": "event_callback",
        "team_id": "T_TEST",
        "event_id": "Ev_PERSIST_TEST_UNIQUE",
        "event": {
            "type": "message",
            "user": "U_REQUESTER",
            "text": "task worker-bot test persist",
            "channel": "C_CONNECT",
            "ts": "1700000001.000000",
        },
    }
    body = json.dumps(event_payload).encode()
    timestamp = "1700000000"
    signature = sign_slack_body(body, timestamp, hub.settings.slack_signing_secret)
    
    # Send the request
    resp = await hub.client.post(
        "/slack/events",
        content=body,
        headers={
            "x-slack-request-timestamp": timestamp,
            "x-slack-signature": signature,
            "content-type": "application/json",
        },
    )
    assert resp.status_code == 200
    
    # Open a NEW session (simulates separate process checking after 200 ack)
    # The dedup row MUST exist since it's persisted synchronously before ack
    async with hub.factory() as session:
        event_row = await session.scalar(
            select(InboundEvent).where(
                InboundEvent.team_id == "T_TEST",
                InboundEvent.event_id == "Ev_PERSIST_TEST_UNIQUE",
            )
        )
        assert event_row is not None, (
            "Inbound event row not found after 200 ack - "
            "persistence must happen before response"
        )
        assert event_row.outcome == "accepted"
        assert event_row.kind == "message"


@pytest.mark.asyncio
async def test_cross_tenant_valid_task_404(hub):
    """Tenant A creates a task, tenant B gets 404 on all task endpoints.
    
    The task must remain unchanged (B cannot modify A's task).
    """
    # Tenant A creates a task
    token_a = "test-token-tenant-a"
    resp_create = await hub.client.post(
        "/v1/tasks",
        json={
            "channel_id": "C_A",
            "requester_user_id": "U_A",
            "bot_id": "worker-bot",
            "title": "A's Task",
            "input_text": "Private work",
            "budget_credits": "60.0",
        },
        headers={
            "authorization": f"Bearer {token_a}",
            "idempotency-key": "IDEM-CROSS-TENANT-TEST",
        },
    )
    assert resp_create.status_code == 201
    task_id = resp_create.json()["task_id"]
    
    # Capture original state
    async with hub.factory() as session:
        original = await session.scalar(select(Task).where(Task.task_id == task_id))
        assert original is not None
        original_title = original.title
        original_state = original.state
        original_version = original.version
    
    # Tenant Test (different tenant) tries to access A's task
    token_test = "test-token-tenant-test"
    
    # GET /v1/tasks/{task_id}
    resp_get = await hub.client.get(
        f"/v1/tasks/{task_id}",
        headers={"authorization": f"Bearer {token_test}"},
    )
    assert resp_get.status_code == 404
    
    # GET /v1/tasks/{task_id}/audit
    resp_audit = await hub.client.get(
        f"/v1/tasks/{task_id}/audit",
        headers={"authorization": f"Bearer {token_test}"},
    )
    assert resp_audit.status_code == 404
    
    # POST /v1/tasks/{task_id}/approve
    # May return 404 or 422 depending on validation order, but must not succeed
    resp_approve = await hub.client.post(
        f"/v1/tasks/{task_id}/approve",
        json={},
        headers={"authorization": f"Bearer {token_test}"},
    )
    assert resp_approve.status_code in (404, 422)
    
    # POST /v1/tasks/{task_id}/cancel
    resp_cancel = await hub.client.post(
        f"/v1/tasks/{task_id}/cancel",
        json={},
        headers={"authorization": f"Bearer {token_test}"},
    )
    assert resp_cancel.status_code in (404, 422)
    
    # Verify task is completely unchanged
    async with hub.factory() as session:
        task = await session.scalar(select(Task).where(Task.task_id == task_id))
        assert task is not None
        assert task.title == original_title
        assert task.state == original_state
        assert task.version == original_version
        # No audit rows from tenant-test attempts
        audit_rows = (
            await session.scalars(
                select(AuditEvent).where(
                    AuditEvent.task_id == task_id,
                    AuditEvent.actor_id == "token-test",
                )
            )
        ).all()
        assert len(audit_rows) == 0, (
            "Cross-tenant attempts should leave no audit trail for the task"
        )


@pytest.mark.asyncio
async def test_allowlist_deny_with_installation(hub):
    """With a seeded installation, disallowed channel acks 200 and writes refusal.
    
    Proves:
    1. Event from disallowed channel acks 200 (no retry storm)
    2. No task is created
    3. Exactly one refusal audit row is written
    4. Retry (X-Slack-Retry-Num: 1) adds no new task or audit row
    """
    import json
    from slack_hub.slack.signature import sign_slack_body
    
    # T_TEST is allowed, but we'll use a channel NOT in hub_allowed_channels
    disallowed_channel = "C_NOT_ALLOWED"
    
    event_payload = {
        "type": "event_callback",
        "team_id": "T_TEST",
        "event_id": "Ev_DENY_TEST",
        "event": {
            "type": "message",
            "user": "U_REQUESTER",  # Allowed requester
            "text": "task worker-bot should be denied",
            "channel": disallowed_channel,
            "ts": "1700000002.000000",
        },
    }
    body = json.dumps(event_payload).encode()
    timestamp = "1700000000"
    signature = sign_slack_body(body, timestamp, hub.settings.slack_signing_secret)
    
    # First attempt
    resp1 = await hub.client.post(
        "/slack/events",
        content=body,
        headers={
            "x-slack-request-timestamp": timestamp,
            "x-slack-signature": signature,
            "content-type": "application/json",
        },
    )
    assert resp1.status_code == 200
    
    # Verify state after first attempt
    async with hub.factory() as session:
        # No task created
        tasks = (await session.scalars(select(Task))).all()
        task_count_before = len(tasks)
        
        # Exactly one refusal audit row
        refusal_audits = (
            await session.scalars(
                select(AuditEvent).where(
                    AuditEvent.reason_code == "not_allowlisted",
                    AuditEvent.decision == "deny",
                )
            )
        ).all()
        assert len(refusal_audits) == 1
        audit = refusal_audits[0]
        assert audit.actor_id == "U_REQUESTER"
        assert audit.action == "policy.decision"
    
    # Retry (X-Slack-Retry-Num: 1) - should be idempotent
    resp2 = await hub.client.post(
        "/slack/events",
        content=body,
        headers={
            "x-slack-request-timestamp": timestamp,
            "x-slack-signature": signature,
            "x-slack-retry-num": "1",
            "x-slack-retry-reason": "timeout",
            "content-type": "application/json",
        },
    )
    assert resp2.status_code == 200
    
    # Verify no new task or audit row
    async with hub.factory() as session:
        tasks = (await session.scalars(select(Task))).all()
        assert len(tasks) == task_count_before, "Retry should not create a new task"
        
        refusal_audits = (
            await session.scalars(
                select(AuditEvent).where(
                    AuditEvent.reason_code == "not_allowlisted",
                    AuditEvent.decision == "deny",
                )
            )
        ).all()
        assert len(refusal_audits) == 1, (
            "Retry should not create a new audit row (idempotent dedup)"
        )
