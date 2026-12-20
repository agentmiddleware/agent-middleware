"""Host-side receiver for partner fallback delivery.

Accepts a worker turn for a task that already exists. It does not create a
task and it does not enqueue a dispatch.
"""

from __future__ import annotations

import json
from datetime import UTC
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from slack_hub.clock import Clock
from slack_hub.db import FallbackIdempotency, FallbackNonce, Task
from slack_hub.fallback.signing import body_sha256, verify_fallback_signature
from slack_hub.hub_errors import HubError
from slack_hub.idempotency import compute_idempotency_hmac
from slack_hub.queue import DurableQueue
from slack_hub.settings import HubSettings
from slack_hub.slack.signature import secure_compare
from slack_hub.tasks import append_worker_turn, turn_dict


async def handle_fallback(
    session: AsyncSession,
    *,
    settings: HubSettings,
    queue: DurableQueue,
    clock: Clock,
    raw_body: bytes,
    method: str,
    path: str,
    key_id: str | None,
    timestamp: str | None,
    nonce: str | None,
    idempotency_key: str | None,
    signature: str | None,
) -> tuple[int, dict[str, Any]]:
    # Auth and signature before any body parse or task lookup.
    if not key_id or key_id not in settings.hub_fallback_keys:
        raise HubError("fallback_key_unknown", detail="fallback key id is unknown")
    secret = settings.fallback_secret(key_id)
    binding = settings.hub_fallback_key_bindings.get(key_id)
    # The signed input does not contain key_id. Reusing a secret would allow
    # the same signature to select a different partner's permissions.
    if (
        not secret
        or not binding
        or any(
            other != key_id and secure_compare(secret, settings.fallback_secret(other))
            for other in settings.hub_fallback_keys
        )
    ):
        raise HubError("fallback_key_unknown", detail="fallback key is not configured")
    tenant_id = settings.fallback_tenant(key_id)
    if not tenant_id:
        raise HubError("fallback_key_unknown", detail="fallback key is not bound to a tenant")

    now = clock.now()
    verify_fallback_signature(
        secret=secret,
        method=method,
        path=path,
        timestamp=timestamp,
        nonce=nonce,
        idempotency_key=idempotency_key,
        signature=signature,
        body=raw_body,
        now_unix=int(now.timestamp()),
        window_seconds=settings.hub_slack_replay_window_seconds,
    )
    assert nonce is not None
    assert idempotency_key is not None

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HubError("validation_error", detail="fallback body is not JSON") from exc
    if not isinstance(payload, dict):
        raise HubError("validation_error", detail="fallback body must be JSON object")

    # Reject create/dispatch before looking up a task.
    if payload.get("kind") != "worker_turn":
        status, body = _error(
            HubError(
                "worker_dispatch_forbidden",
                detail="fallback delivery cannot create a task or a dispatch",
            )
        )
        return status, body

    task_id = payload.get("task_id")
    if not isinstance(task_id, str) or not task_id:
        raise HubError("validation_error", detail="task_id is required")
    content = payload.get("content")
    actor_id = payload.get("actor_id")
    final = bool(payload.get("final"))
    if (
        not isinstance(task_id, str)
        or not isinstance(content, str)
        or not isinstance(actor_id, str)
    ):
        raise HubError("validation_error", detail="worker turn fields are missing")

    # Authorize every delivery, including retries, before reading a cached response.
    task = await session.scalar(
        select(Task)
        .where(
            Task.task_id == task_id,
            Task.amw_tenant_id == tenant_id,
            Task.org_id == binding.org_id,
            Task.assigned_bot_id == binding.bot_id,
        )
        .with_for_update()
    )
    if task is None or actor_id != binding.bot_id:
        raise HubError("not_found", detail="task not found")

    digest = body_sha256(raw_body)

    # Compute HMAC of idempotency key, scoped by tenant
    idempotency_hmac = compute_idempotency_hmac(
        tenant_id=task.amw_tenant_id,
        raw_key=idempotency_key,
        secret=settings.hub_idempotency_hmac_key,
    )

    # Check idempotency
    stored = await session.get(FallbackIdempotency, idempotency_hmac)
    if stored is not None:
        if stored.body_hash != digest:
            raise HubError(
                "idempotency_conflict",
                detail="fallback idempotency key was reused with a different body",
            )
        # Remember nonce to prevent replay
        await _remember_nonce(session, nonce, now, settings.hub_slack_replay_window_seconds)
        return stored.status_code, json.loads(stored.response_json)

    # Remember nonce to prevent replay
    await _remember_nonce(session, nonce, now, settings.hub_slack_replay_window_seconds)

    try:
        turn = await append_worker_turn(
            session,
            task,
            settings=settings,
            queue=queue,
            clock=clock,
            actor_id=actor_id,
            actor_type="partner_gateway",
            content=content,
            final=final,
        )
    except HubError as exc:
        status, body = _error(exc)
        await _store(session, idempotency_hmac, digest, status, body, now)
        return status, body
    body = {"ok": True, "turn": turn_dict(turn), "task_id": task.task_id, "state": task.state}
    await _store(session, idempotency_hmac, digest, 201, body, now)
    return 201, body


async def _remember_nonce(session: AsyncSession, nonce: str, now: Any, window: int) -> None:
    existing = await session.get(FallbackNonce, nonce)
    if existing is not None:
        seen = existing.seen_at
        if seen.tzinfo is None:
            seen = seen.replace(tzinfo=UTC)
        age = (now - seen).total_seconds()
        if age <= window:
            raise HubError("fallback_nonce_replayed", detail="fallback nonce was already used")
        await session.execute(delete(FallbackNonce).where(FallbackNonce.nonce == nonce))
    session.add(FallbackNonce(nonce=nonce, seen_at=now))
    await session.flush()


async def _store(
    session: AsyncSession,
    key: str,
    digest: str,
    status: int,
    body: dict[str, Any],
    now: Any,
) -> None:
    session.add(
        FallbackIdempotency(
            idempotency_key=key,
            body_hash=digest,
            status_code=status,
            response_json=json.dumps(body, sort_keys=True),
            created_at=now,
        )
    )
    await session.flush()


def _error(exc: HubError) -> tuple[int, dict[str, Any]]:
    return exc.http_status, exc.body()
