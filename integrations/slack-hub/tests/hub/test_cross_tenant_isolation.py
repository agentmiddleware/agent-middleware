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
        "actor_id": "worker-bot",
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
            select(FallbackIdempotency).where(FallbackIdempotency.idempotency_key == expected_hmac)
        )
        assert our_row is not None, "Fallback idempotency row not found"
        assert our_row.idempotency_key == expected_hmac

        # 2. Check audit: details JSON must not contain raw key
        audit_rows = (await session.scalars(select(AuditEvent))).all()
        for audit in audit_rows:
            if audit.details:
                assert raw_key not in audit.details, f"Raw key in audit.details: {audit.details}"

        # 3. InboundEvent has no idempotency_key column
        from sqlalchemy import inspect

        inbound_cols = [c.name for c in inspect(InboundEvent).columns]
        assert "idempotency_key" not in inbound_cols

        # 4. Full-text: raw key not in fallback_idempotency as literal
        result = await session.execute(
            text("SELECT COUNT(*) FROM fallback_idempotency WHERE idempotency_key = :key"),
            {"key": raw_key},
        )
        count = result.scalar()
        assert count == 0, "Raw key found as literal in fallback_idempotency"


@pytest.mark.asyncio
async def test_persist_before_ack(hub, monkeypatch: pytest.MonkeyPatch):
    """Inbound event row is committed before 200 ack is returned.

    (a) Monkeypatch background task scheduling to no-op, so no post-ack work runs.
    Assert the InboundEvent row exists in a fresh session after receiving 200 ack.
    The background task scheduling was never called.
    """
    import json

    from slack_hub import app as app_module
    from slack_hub.slack.signature import sign_slack_body

    # Recorder for background task scheduling
    background_tasks_scheduled: list[str] = []

    async def record_background_task(tasks):
        background_tasks_scheduled.extend(task.func.__name__ for task in tasks.tasks)
        # No-op: do not actually schedule the task

    monkeypatch.setattr(app_module.BackgroundTasks, "__call__", record_background_task)

    # Build a valid signed Slack event
    event_payload = {
        "type": "event_callback",
        "team_id": "T_TEST",
        "event_id": "Ev_PERSIST_TEST_UNIQUE",
        "event": {
            "type": "message",
            "user": "U_REQUESTER",
            "text": "task @worker-bot test persist",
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

    assert background_tasks_scheduled == ["_process_event_from_persistence"]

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
            "Inbound event row not found after 200 ack - persistence must happen before response"
        )
        assert event_row.outcome == "accepted"
        assert event_row.kind == "message"


@pytest.mark.asyncio
async def test_ack_withheld_when_persist_fails(hub, monkeypatch: pytest.MonkeyPatch):
    """If InboundEvent persistence fails, 200 ack is withheld and background work never starts.

    (b) Monkeypatch the inbound-event insert/commit to raise, POST a valid
    signed event, assert the response is NOT 200 (5xx expected), and that
    the background recorder was never called.
    """
    import json

    from slack_hub import app as app_module
    from slack_hub.slack.signature import sign_slack_body

    # Recorder for background task scheduling
    background_tasks_scheduled: list[str] = []

    async def record_background_task(tasks):
        background_tasks_scheduled.extend(task.func.__name__ for task in tasks.tasks)

    monkeypatch.setattr(app_module.BackgroundTasks, "__call__", record_background_task)

    # Monkeypatch _atomic_dedup_insert to raise
    async def failing_atomic_dedup_insert(*args, **kwargs):
        raise RuntimeError("Simulated persistence failure")

    # Find and patch the nested function inside /slack/events handler
    # We'll patch at the module level where it's defined
    monkeypatch.setattr(app_module, "_atomic_dedup_insert", failing_atomic_dedup_insert)

    # Build a valid signed Slack event
    event_payload = {
        "type": "event_callback",
        "team_id": "T_TEST",
        "event_id": "Ev_FAIL_PERSIST_TEST",
        "event": {
            "type": "message",
            "user": "U_REQUESTER",
            "text": "task @worker-bot test persist failure",
            "channel": "C_CONNECT",
            "ts": "1700000003.000000",
        },
    }
    body = json.dumps(event_payload).encode()
    timestamp = "1700000000"
    signature = sign_slack_body(body, timestamp, hub.settings.slack_signing_secret)

    # Send the request - should fail (either exception or 5xx, depending on test client config)
    try:
        resp = await hub.client.post(
            "/slack/events",
            content=body,
            headers={
                "x-slack-request-timestamp": timestamp,
                "x-slack-signature": signature,
                "content-type": "application/json",
            },
        )
        # If we get here, check it's 5xx
        assert resp.status_code != 200, (
            f"Expected 5xx when persistence fails, got {resp.status_code}"
        )
        assert 500 <= resp.status_code < 600, f"Expected 5xx status code, got {resp.status_code}"
    except RuntimeError as e:
        # In test mode, httpx may raise the exception directly
        assert "Simulated persistence failure" in str(e)

    # Either exception was raised OR we got 5xx - both mean persistence failure prevented 200
    # The key is that background work was never scheduled
    assert len(background_tasks_scheduled) == 0, (
        "Background work should not be scheduled when persistence fails"
    )


@pytest.mark.asyncio
async def test_cross_tenant_valid_task_404(hub):
    """Tenant A creates a task, tenant B gets 404 on all task endpoints with valid bodies.

    The task must remain unchanged (B cannot modify A's task).
    Tenant lookup must happen before body validation (404, never 422).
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

    # POST /v1/tasks/{task_id}/approve - VALID body, tenant boundary is the only reason to fail
    resp_approve = await hub.client.post(
        f"/v1/tasks/{task_id}/approve",
        json={"approver_user_id": "U_APPROVER_TEST"},
        headers={
            "authorization": f"Bearer {token_test}",
            "idempotency-key": "IDEM-APPROVE-CROSS-TENANT",
        },
    )
    assert resp_approve.status_code == 404

    # POST /v1/tasks/{task_id}/deny - VALID body
    resp_deny = await hub.client.post(
        f"/v1/tasks/{task_id}/deny",
        json={"approver_user_id": "U_APPROVER_TEST"},
        headers={
            "authorization": f"Bearer {token_test}",
            "idempotency-key": "IDEM-DENY-CROSS-TENANT",
        },
    )
    assert resp_deny.status_code == 404

    # POST /v1/tasks/{task_id}/cancel - no body required
    resp_cancel = await hub.client.post(
        f"/v1/tasks/{task_id}/cancel",
        json={},
        headers={
            "authorization": f"Bearer {token_test}",
            "idempotency-key": "IDEM-CANCEL-CROSS-TENANT",
        },
    )
    assert resp_cancel.status_code == 404

    # Note: /v1/tasks/{task_id}/turns uses x-hub-bot-token header and bot-based auth,
    # not tenant-based auth, so it's not tested here for tenant isolation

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
    2. No task is created from C_NOT_ALLOWED / Ev_DENY_TEST
    3. Exactly one InboundEvent row for (T_TEST, Ev_DENY_TEST) with refusal outcome
    4. Exactly one refusal audit row is written
    5. Retry (X-Slack-Retry-Num: 1) adds no new task, audit row, or InboundEvent row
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
        # No task created from this channel/event
        tasks_from_event = (
            await session.scalars(select(Task).where(Task.channel_id == disallowed_channel))
        ).all()
        assert len(tasks_from_event) == 0, "No task should be created from disallowed channel"

        # Exactly one InboundEvent row with refusal outcome
        inbound_event = await session.scalar(
            select(InboundEvent).where(
                InboundEvent.team_id == "T_TEST",
                InboundEvent.event_id == "Ev_DENY_TEST",
            )
        )
        assert inbound_event is not None, "InboundEvent row must exist"
        assert inbound_event.outcome == "denied", (
            f"Expected denied outcome, got {inbound_event.outcome}"
        )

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

    # Verify no new task, audit row, or InboundEvent row
    async with hub.factory() as session:
        # Still no tasks from this event
        tasks_from_event = (
            await session.scalars(select(Task).where(Task.channel_id == disallowed_channel))
        ).all()
        assert len(tasks_from_event) == 0, "Retry should not create a new task"

        # Still exactly one InboundEvent row
        inbound_events = (
            await session.scalars(
                select(InboundEvent).where(
                    InboundEvent.team_id == "T_TEST",
                    InboundEvent.event_id == "Ev_DENY_TEST",
                )
            )
        ).all()
        assert len(inbound_events) == 1, "Retry should not create a new InboundEvent row"

        # Still exactly one refusal audit row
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
