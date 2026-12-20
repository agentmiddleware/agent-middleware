"""FastAPI application factory.

``create_app`` takes no arguments when uvicorn starts it with ``--factory``.
Tests pass settings and dependencies explicitly. The request path writes rows
and returns. Provider calls happen in the dispatcher, not here.
"""

from __future__ import annotations

import asyncio
import os
import random
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import structlog
from fastapi import BackgroundTasks, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from slack_hub.audit import append_audit, audit_public_dict, verify_chain
from slack_hub.clock import Clock, SystemClock
from slack_hub.db import AuditEvent, Base, Task, make_engine, make_session_factory
from slack_hub.dispatcher import Dispatcher, _loop
from slack_hub.fallback.inbound import handle_fallback
from slack_hub.hub_errors import HubError
from slack_hub.limits import Limiter, load_limiter
from slack_hub.permits import PermitPort, build_permit_client
from slack_hub.providers.base import Provider
from slack_hub.providers.fake import FakeProvider
from slack_hub.providers.grok import GrokProvider
from slack_hub.queue import DurableQueue, PostgresQueue
from slack_hub.settings import HubSettings, assert_idempotency_key
from slack_hub.slack.events import handle_event_callback
from slack_hub.slack.signature import secure_compare, verify_slack_signature
from slack_hub.slack.transcript import FakeSlackTranscript, HttpSlackTranscript, SlackTranscript
from slack_hub.tasks import append_worker_turn as write_worker_turn
from slack_hub.tasks import (
    approve_task,
    cancel_task,
    create_task,
    deny_task,
    load_task,
    task_dict,
    turn_dict,
)

log = structlog.get_logger(__name__)

_ROLLBACK_CODES = frozenset({"thread_already_bound", "idempotency_conflict", "state_conflict"})
_MAX_PROCESSING_ATTEMPTS = 5


async def _atomic_dedup_insert(
    session: AsyncSession,
    team_id: str,
    event_id: str,
    kind: str,
    now: Any,
    outcome: str = "accepted",
) -> bool:
    """
    Atomically insert dedup row with ON CONFLICT DO NOTHING.
    Returns True if inserted (first time), False if duplicate.
    """
    from sqlalchemy import select
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    from slack_hub.db import InboundEvent as InboundEventModel

    # Try PostgreSQL first
    try:
        stmt = (
            pg_insert(InboundEventModel)
            .values(
                team_id=team_id,
                event_id=event_id,
                received_at=now,
                kind=kind,
                outcome=outcome,
            )
            .on_conflict_do_nothing(constraint="pk_inbound_events")
            .returning(InboundEventModel.team_id)
        )
        result = await session.scalar(stmt)
        return result is not None
    except Exception:
        # Fallback for SQLite tests: SELECT then INSERT
        existing = await session.scalar(
            select(InboundEventModel.team_id).where(
                InboundEventModel.team_id == team_id,
                InboundEventModel.event_id == event_id,
            )
        )
        if existing is not None:
            return False
        session.add(
            InboundEventModel(
                team_id=team_id,
                event_id=event_id,
                received_at=now,
                kind=kind,
                outcome=outcome,
            )
        )
        return True


class AppDeps:
    def __init__(
        self,
        *,
        settings: HubSettings,
        session_factory: async_sessionmaker[AsyncSession],
        ack_session_factory: async_sessionmaker[AsyncSession],
        queue: DurableQueue,
        limiter: Limiter,
        provider: Provider,
        transcript: SlackTranscript,
        permits: PermitPort,
        clock: Clock | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self.settings = settings
        self.session_factory = session_factory
        self.ack_session_factory = ack_session_factory
        self.background_tasks: set[asyncio.Task[Any]] = set()
        self.queue = queue
        self.limiter = limiter
        self.provider = provider
        self.transcript = transcript
        self.permits = permits
        self.clock = clock or SystemClock()
        self.rng = rng or random.Random()


def build_deps(settings: HubSettings, *, clock: Clock | None = None) -> AppDeps:
    engine = make_engine(settings.database_url)
    factory = make_session_factory(engine)

    # Dedicated pool for fast ack-path dedup inserts (larger to handle bursts)
    ack_engine = make_engine(settings.database_url, ack_pool=True)
    ack_factory = make_session_factory(ack_engine)

    clock = clock or SystemClock()
    if settings.hub_provider == "grok":
        provider: Provider = GrokProvider(
            base_url=settings.grok_api_base,
            model=settings.grok_model,
            api_key=settings.grok_api_key,
        )
    else:
        provider = FakeProvider()
    if settings.hub_env == "production":
        transcript: SlackTranscript = HttpSlackTranscript(settings.slack_bot_token)
    else:
        transcript = FakeSlackTranscript()
    return AppDeps(
        settings=settings,
        session_factory=factory,
        ack_session_factory=ack_factory,
        queue=PostgresQueue(factory, clock),
        limiter=load_limiter(settings, clock=clock, session_factory=factory),
        provider=provider,
        transcript=transcript,
        permits=build_permit_client(settings),
        clock=clock,
    )


def create_app(settings: HubSettings | None = None, deps: AppDeps | None = None) -> FastAPI:
    settings = settings or HubSettings()
    deps = deps or build_deps(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        stop = asyncio.Event()
        worker: asyncio.Task[None] | None = None
        recovery_task: asyncio.Task[None] | None = None

        if app.state.deps.settings.hub_run_dispatcher:
            dispatcher = Dispatcher(
                settings=app.state.deps.settings,
                session_factory=app.state.deps.session_factory,
                queue=app.state.deps.queue,
                limiter=app.state.deps.limiter,
                provider=app.state.deps.provider,
                transcript=app.state.deps.transcript,
                permits=app.state.deps.permits,
                clock=app.state.deps.clock,
                rng=app.state.deps.rng,
            )
            worker = asyncio.create_task(_loop(dispatcher, stop))

        # BLOCKER 1 & 2: Start recovery loop for stuck events/interactions
        recovery_task = asyncio.create_task(_recovery_loop(app.state.deps, stop))

        yield

        if worker is not None:
            stop.set()
            worker.cancel()
            with suppress(asyncio.CancelledError):
                await worker
        if recovery_task is not None:
            stop.set()
            recovery_task.cancel()
            with suppress(asyncio.CancelledError):
                await recovery_task

    app = FastAPI(title="Slack hub", lifespan=lifespan)
    app.state.deps = deps

    @app.exception_handler(HubError)
    async def hub_error(_request: Request, exc: HubError) -> JSONResponse:
        headers = {}
        if exc.code == "rate_limited" and exc.details.get("retry_after_seconds") is not None:
            headers["Retry-After"] = str(int(float(exc.details["retry_after_seconds"])))
        return JSONResponse(status_code=exc.http_status, content=exc.body(), headers=headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
        err = HubError(
            "validation_error", detail="request validation failed", details={"errors": exc.errors()}
        )
        return JSONResponse(status_code=err.http_status, content=err.body())

    @app.get("/health/live")
    async def live() -> dict[str, bool]:
        return {"ok": True}

    @app.get("/health/ready")
    async def ready() -> JSONResponse:
        try:
            async with deps.session_factory() as session:
                await session.execute(text("SELECT 1"))
                current = await session.scalar(
                    text("SELECT version_num FROM slack_hub_alembic_version")
                )
            head = _alembic_head()
            if head is None or current != head:
                err = HubError(
                    "db_unavailable",
                    detail="migrations are not at head",
                    details={"current": current, "head": head},
                )
                return JSONResponse(status_code=503, content=err.body())
        except Exception as exc:
            err = HubError(
                "db_unavailable",
                detail="database is not ready",
                details={"reason": type(exc).__name__},
            )
            return JSONResponse(status_code=503, content=err.body())
        return JSONResponse(status_code=200, content={"ok": True})

    @app.post("/slack/interactions")
    async def slack_interactions(request: Request) -> JSONResponse:
        """Handle Slack interactive components (buttons, etc).

        Block action values carry only the task_id. The base URL comes from
        SLACK_HUB_BASE_URL in the environment. Returns 200 immediately after
        verification; processing happens in background.
        """
        raw = await request.body()
        timestamp = request.headers.get("x-slack-request-timestamp")
        signature = request.headers.get("x-slack-signature")
        try:
            verify_slack_signature(
                raw_body=raw,
                timestamp=timestamp,
                signature=signature,
                secret=deps.settings.slack_signing_secret,
                now_unix=int(deps.clock.now().timestamp()),
                window_seconds=deps.settings.hub_slack_replay_window_seconds,
            )
        except HubError as exc:
            await _audit_signature(deps, exc)
            raise

        # Parse the already-read raw bytes (Slack sends form-urlencoded)
        from urllib.parse import parse_qs

        parsed = parse_qs(raw.decode("utf-8"))
        payload_str = parsed.get("payload", [b""])[0]
        if isinstance(payload_str, bytes):
            payload_str = payload_str.decode("utf-8")
        if not payload_str:
            raise HubError("validation_error", detail="payload field is required")

        import json

        try:
            payload = json.loads(payload_str)
        except json.JSONDecodeError:
            # MEDIUM 12: Bad interaction JSON returns 422
            raise HubError("validation_error", detail="invalid JSON in payload field")

        if not isinstance(payload, dict):
            raise HubError("validation_error", detail="payload must be a JSON object")

        # BLOCKER 2: Persist interaction durably before acking
        team_id_val = (
            payload.get("team", {}).get("id") if isinstance(payload.get("team"), dict) else None
        )
        team_id = str(team_id_val) if team_id_val else ""
        user_id_val = (
            payload.get("user", {}).get("id") if isinstance(payload.get("user"), dict) else None
        )
        user_id = str(user_id_val) if user_id_val else ""

        actions = payload.get("actions")
        if isinstance(actions, list) and actions:
            action = actions[0]
            if isinstance(action, dict):
                action_ts = action.get("action_ts", "")
                action_value = action.get("value", "")

                if team_id and action_ts and user_id and action_value:
                    async with deps.ack_session_factory() as session:
                        async with session.begin():
                            inserted = await _insert_interaction_once(
                                session,
                                team_id=team_id,
                                action_ts=action_ts,
                                user_id=user_id,
                                action_value=action_value,
                                received_at=deps.clock.now(),
                                payload=payload,
                                action=action.get("action_id"),
                            )
                            if not inserted:
                                return JSONResponse(status_code=200, content={"ok": True})

        # Return 200 immediately (within Slack's 3s window)
        # Process in background AFTER response (MEDIUM 10)
        return JSONResponse(
            status_code=200,
            content={"ok": True},
            background=_make_interaction_background(deps, payload),
        )

    @app.post("/slack/events")
    async def slack_events(request: Request) -> JSONResponse:
        raw = await request.body()
        timestamp = request.headers.get("x-slack-request-timestamp")
        signature = request.headers.get("x-slack-signature")
        try:
            verify_slack_signature(
                raw_body=raw,
                timestamp=timestamp,
                signature=signature,
                secret=deps.settings.slack_signing_secret,
                now_unix=int(deps.clock.now().timestamp()),
                window_seconds=deps.settings.hub_slack_replay_window_seconds,
            )
        except HubError as exc:
            await _audit_signature(deps, exc)
            raise

        # Parse the already-verified raw bytes
        import json

        payload = json.loads(raw.decode("utf-8"))
        if not isinstance(payload, dict):
            raise HubError("validation_error", detail="Slack body must be a JSON object")

        # Handle url_verification synchronously (must return challenge)
        if payload.get("type") == "url_verification":
            return JSONResponse(status_code=200, content={"challenge": payload.get("challenge")})

        if payload.get("type") != "event_callback":
            return JSONResponse(
                status_code=200, content={"ok": True, "ignored": "unsupported_type"}
            )

        retry_num = request.headers.get("x-slack-retry-num")
        retry_reason = request.headers.get("x-slack-retry-reason")

        # Check for retry: dedupe key is (team_id, event_id)
        team_id = payload.get("team_id")
        event_obj = payload.get("event")
        event_id = payload.get("event_id")

        if retry_num:
            log.info(
                "slack_retry",
                retry_num=retry_num,
                retry_reason=retry_reason,
                team_id=team_id,
                event_id=event_id,
            )

        event_obj = payload.get("event")
        # Perform fast allowlist checks synchronously before background processing
        # Write audit rows in the same transaction as dedup for idempotent retries
        if isinstance(event_obj, dict) and team_id and event_id:
            kind = str(event_obj.get("type") or "event")
            bot_id = event_obj.get("bot_id")
            # Check self-bot
            if isinstance(bot_id, str) and bot_id == deps.settings.hub_self_bot_id:
                return JSONResponse(status_code=200, content={"ok": True, "ignored": "self"})

            # Check team and channel allowlist
            from slack_hub.audit import append_audit
            from slack_hub.slack.allowlist import channel_allowed, requester_allowed, team_allowed
            from slack_hub.slack.events import normalize_command_text

            team_id_str = str(team_id) if team_id else ""
            channel_id = event_obj.get("channel")
            channel_id_str = str(channel_id) if isinstance(channel_id, str) else ""
            user_id = event_obj.get("user")
            user_id_str = str(user_id) if isinstance(user_id, str) else ""
            text = normalize_command_text(str(event_obj.get("text") or ""))

            if not team_allowed(deps.settings, team_id_str) or not channel_allowed(
                deps.settings, channel_id_str, team_id_str
            ):
                # Persist dedup + audit in one transaction for idempotent retry
                async with deps.ack_session_factory() as session:
                    async with session.begin():
                        inserted = await _atomic_dedup_insert(
                            session, team_id_str, event_id, kind, deps.clock.now(), outcome="denied"
                        )
                        if not inserted:
                            # Duplicate retry - already has audit row
                            return JSONResponse(
                                status_code=200, content={"ok": True, "ignored": "not_allowlisted"}
                            )
                        # Write audit row in same transaction
                        await append_audit(
                            session,
                            at=deps.clock.now(),
                            actor_type="slack_user",
                            actor_id=user_id_str or "unknown",
                            action="policy.decision",
                            task_id=None,
                            decision="deny",
                            reason_code="not_allowlisted",
                        )
                return JSONResponse(
                    status_code=200, content={"ok": True, "ignored": "not_allowlisted"}
                )

            # Check requester allowlist for user commands (not worker replies)
            # Worker messages (bot_id present) and worker replies (in thread) are checked later
            if not bot_id and text.lower().startswith("task ") and user_id_str:
                # This is a user-initiated task command
                if not requester_allowed(deps.settings, team_id_str, user_id_str):
                    # Persist dedup + audit in one transaction
                    async with deps.ack_session_factory() as session:
                        async with session.begin():
                            inserted = await _atomic_dedup_insert(
                                session,
                                team_id_str,
                                event_id,
                                kind,
                                deps.clock.now(),
                                outcome="denied",
                            )
                            if not inserted:
                                return JSONResponse(
                                    status_code=200,
                                    content={"ok": True, "ignored": "not_allowlisted"},
                                )
                            await append_audit(
                                session,
                                at=deps.clock.now(),
                                actor_type="slack_user",
                                actor_id=user_id_str,
                                action="policy.decision",
                                task_id=None,
                                decision="deny",
                                reason_code="not_allowlisted",
                            )
                    return JSONResponse(
                        status_code=200, content={"ok": True, "ignored": "not_allowlisted"}
                    )

                # Check if mentioned bot is allowed for this channel
                # Extract bot mention from "task @bot-name ..."
                words = text.split()
                if len(words) >= 2 and words[1].startswith("@"):
                    mentioned_bot = words[1][1:]  # Remove @ prefix
                    channel_config = deps.settings.hub_allowed_channels.get(channel_id_str)
                    if channel_config and channel_config.bots:
                        if mentioned_bot not in channel_config.bots:
                            # Persist dedup + audit in one transaction
                            async with deps.ack_session_factory() as session:
                                async with session.begin():
                                    inserted = await _atomic_dedup_insert(
                                        session,
                                        team_id_str,
                                        event_id,
                                        kind,
                                        deps.clock.now(),
                                        outcome="denied",
                                    )
                                    if not inserted:
                                        return JSONResponse(
                                            status_code=200,
                                            content={"ok": True, "ignored": "not_allowlisted"},
                                        )
                                    await append_audit(
                                        session,
                                        at=deps.clock.now(),
                                        actor_type="slack_user",
                                        actor_id=user_id_str,
                                        action="policy.decision",
                                        task_id=None,
                                        decision="deny",
                                        reason_code="not_allowlisted",
                                    )
                            return JSONResponse(
                                status_code=200, content={"ok": True, "ignored": "not_allowlisted"}
                            )

        # Persist dedup AND full event durably before acking (BLOCKER 1 fix)
        if isinstance(event_obj, dict) and team_id and event_id:
            async with deps.ack_session_factory() as session:
                async with session.begin():
                    # First, insert dedupe marker
                    inserted = await _atomic_dedup_insert(
                        session, str(team_id), event_id, kind, deps.clock.now()
                    )
                    if not inserted:
                        await _audit_duplicate(session, deps, str(team_id), str(event_id))
                        return JSONResponse(
                            status_code=200, content={"ok": True, "duplicate": True}
                        )

                    # Then, persist full verified event payload with status=received
                    from sqlalchemy.dialects.postgresql import insert as pg_insert

                    from slack_hub.db import PersistentEvent

                    try:
                        stmt = (
                            pg_insert(PersistentEvent)
                            .values(
                                team_id=str(team_id),
                                event_id=event_id,
                                received_at=deps.clock.now(),
                                status="received",
                                payload=payload,
                                task_id=None,
                                processed_at=None,
                                error=None,
                            )
                            .on_conflict_do_nothing(constraint="pk_persistent_events")
                        )
                        await session.execute(stmt)
                    except Exception:
                        # Fallback for SQLite
                        from sqlalchemy import select

                        existing = await session.scalar(
                            select(PersistentEvent).where(
                                PersistentEvent.team_id == str(team_id),
                                PersistentEvent.event_id == event_id,
                            )
                        )
                        if not existing:
                            session.add(
                                PersistentEvent(
                                    team_id=str(team_id),
                                    event_id=event_id,
                                    received_at=deps.clock.now(),
                                    status="received",
                                    payload=payload,
                                    task_id=None,
                                    processed_at=None,
                                    error=None,
                                )
                            )
                # If we reach here, persist succeeded - safe to ack
        else:
            # Missing required fields - withhold ack with 5xx
            raise HubError("validation_error", detail="team_id and event_id required")

        # Queue for background processing AFTER response (MEDIUM 10 fix)
        # Return 200 immediately (within 3s)
        return JSONResponse(
            status_code=200,
            content={"ok": True},
            background=_make_event_background(deps, payload, retry_num),
        )

    async def _authenticate_and_get_tenant(request: Request) -> tuple[str, str, str]:
        """Authenticate API token FIRST, before body parsing.

        Returns (amw_tenant_id, slack_team_id, org_id).
        Raises HubError with 401 if token is missing, invalid, or revoked.
        MEDIUM 7: Uses constant-time comparison via hmac.compare_digest.
        """
        import hashlib
        import hmac

        from slack_hub.db import ApiToken, Installation

        header = request.headers.get("authorization") or ""
        token = header[7:].strip() if header.lower().startswith("bearer ") else ""
        if not token:
            raise HubError("unauthorized", detail="bearer token required")

        token_sha256 = hashlib.sha256(token.encode()).hexdigest()

        async with deps.session_factory() as session:
            from sqlalchemy import select

            api_token_row = await session.scalar(
                select(ApiToken).where(
                    ApiToken.token_sha256 == token_sha256,
                    ApiToken.revoked_at.is_(None),
                )
            )
            if api_token_row is None:
                raise HubError("unauthorized", detail="invalid or revoked token")

            # MEDIUM 7: Constant-time verification
            if not hmac.compare_digest(api_token_row.token_sha256, token_sha256):
                raise HubError("unauthorized", detail="invalid or revoked token")

            amw_tenant_id = api_token_row.amw_tenant_id

            # Get slack_team_id from installation for this tenant
            installation = await session.scalar(
                select(Installation).where(
                    Installation.amw_tenant_id == amw_tenant_id,
                    Installation.revoked_at.is_(None),
                )
            )
            if installation is None:
                raise HubError(
                    "installation_not_found",
                    detail="no active installation for this tenant",
                )

            slack_team_id = installation.slack_team_id
            org_id = slack_team_id
            return amw_tenant_id, slack_team_id, org_id

    @app.post("/v1/tasks")
    async def post_task(request: Request) -> JSONResponse:
        # Authenticate FIRST, before reading body
        amw_tenant_id, slack_team_id, org_id = await _authenticate_and_get_tenant(request)

        # Now parse and validate body (422 errors OK after auth)
        key = assert_idempotency_key(request.headers.get("idempotency-key"))
        raw = await request.json()
        if not isinstance(raw, dict):
            raise HubError("validation_error", detail="JSON object required")

        # MEDIUM 8: Reject tenant aliases
        _reject_tenant_aliases(raw)

        required = [
            "channel_id",
            "requester_user_id",
            "bot_id",
            "title",
            "input_text",
            "budget_credits",
        ]
        missing = [name for name in required if name not in raw]
        if missing:
            raise HubError(
                "validation_error", detail="missing fields", details={"missing": missing}
            )

        async with deps.session_factory() as session:
            async with session.begin():
                outcome = await create_task(
                    session,
                    settings=deps.settings,
                    queue=deps.queue,
                    permits=deps.permits,
                    clock=deps.clock,
                    idempotency_key=key,
                    slack_team_id=slack_team_id,
                    amw_tenant_id=amw_tenant_id,
                    org_id=org_id,
                    channel_id=str(raw["channel_id"]),
                    requester_user_id=str(raw["requester_user_id"]),
                    bot_id=str(raw["bot_id"]),
                    title=str(raw["title"]),
                    input_text=str(raw["input_text"]),
                    budget_credits=_budget_credits(raw.get("budget_credits")),
                    max_turns=_optional_int(raw.get("max_turns")),
                    deadline_seconds=_optional_int(raw.get("deadline_seconds")),
                    requires_approval=_optional_bool(raw.get("requires_approval")),
                    actor_type="coordinator",
                    actor_id="admin",
                )
                view = task_dict(await load_task(session, outcome.task.task_id))
                if outcome.error is not None:
                    return JSONResponse(
                        status_code=outcome.error.http_status, content=outcome.error.body()
                    )
        status = 201 if outcome.created else 200
        return JSONResponse(status_code=status, content=view)

    @app.get("/v1/tasks/{task_id}")
    async def get_task(task_id: str, request: Request) -> JSONResponse:
        amw_tenant_id = await _require_tenant_token(request, deps.session_factory)
        async with deps.session_factory() as session:
            task = await load_task(session, task_id)
            if task.amw_tenant_id != amw_tenant_id:
                raise HubError("not_found", detail="task not found")
            return JSONResponse(status_code=200, content=task_dict(task))

    @app.post("/v1/tasks/{task_id}/turns")
    async def post_turn(task_id: str, request: Request) -> JSONResponse:
        # Authenticate and check access before reading even a malformed body.
        bot_id, tenant_id = _bot_from_token(request, deps.settings)
        async with deps.session_factory() as session:
            await _worker_task(session, task_id, bot_id, tenant_id)

        raw = await request.json()
        if not isinstance(raw, dict):
            raise HubError("validation_error", detail="JSON object required")

        # MEDIUM 8: Reject tenant aliases
        _reject_tenant_aliases(raw)

        if "dispatch" in raw or "target_bot" in raw:
            raise HubError(
                "worker_dispatch_forbidden",
                detail="workers cannot create a dispatch",
                details={"task_id": task_id},
            )
        if "content" not in raw or not isinstance(raw["content"], str):
            raise HubError("validation_error", detail="content is required")
        final = bool(raw.get("final"))

        async with deps.session_factory() as session:
            async with session.begin():
                # The installation or assignment may have changed during body parsing.
                if _bot_from_token(request, deps.settings) != (bot_id, tenant_id):
                    raise HubError("unauthorized", detail="worker binding changed")
                task = await _worker_task(session, task_id, bot_id, tenant_id, lock=True)
                try:
                    turn = await write_worker_turn(
                        session,
                        task,
                        settings=deps.settings,
                        queue=deps.queue,
                        clock=deps.clock,
                        actor_id=bot_id,
                        actor_type="bot",
                        content=raw["content"],
                        final=final,
                    )
                except HubError as exc:
                    if exc.code != "turn_limit_exceeded":
                        raise
                    # Preserve the terminal transition and its audit row on this 409.
                    return JSONResponse(status_code=exc.http_status, content=exc.body())
                body = turn_dict(turn)
        return JSONResponse(status_code=201, content=body)

    @app.post("/v1/tasks/{task_id}/approve")
    async def post_approve(task_id: str, request: Request) -> JSONResponse:
        amw_tenant_id = await _require_tenant_token(request, deps.session_factory)
        # Check tenant boundary BEFORE body validation (same as 90d3400)
        async with deps.session_factory() as session:
            task = await load_task(session, task_id)
            if task.amw_tenant_id != amw_tenant_id:
                raise HubError("not_found", detail="task not found")

        raw = await request.json()

        # MEDIUM 8: Reject tenant aliases
        _reject_tenant_aliases(raw)

        approver = raw.get("approver_user_id") if isinstance(raw, dict) else None
        if not isinstance(approver, str) or not approver:
            raise HubError("validation_error", detail="approver_user_id is required")
        async with deps.session_factory() as session:
            async with session.begin():
                task = await load_task(session, task_id)
                await approve_task(
                    session,
                    task,
                    approver_user_id=approver,
                    settings=deps.settings,
                    queue=deps.queue,
                    permits=deps.permits,
                    clock=deps.clock,
                    actor_type="coordinator",
                )
                view = task_dict(await load_task(session, task_id))
        return JSONResponse(status_code=200, content=view)

    @app.post("/v1/tasks/{task_id}/deny")
    async def post_deny(task_id: str, request: Request) -> JSONResponse:
        amw_tenant_id = await _require_tenant_token(request, deps.session_factory)
        # Check tenant boundary BEFORE body validation (same as 90d3400)
        async with deps.session_factory() as session:
            task = await load_task(session, task_id)
            if task.amw_tenant_id != amw_tenant_id:
                raise HubError("not_found", detail="task not found")

        raw = await request.json()

        # MEDIUM 8: Reject tenant aliases
        _reject_tenant_aliases(raw)

        approver = raw.get("approver_user_id") if isinstance(raw, dict) else None
        if not isinstance(approver, str) or not approver:
            raise HubError("validation_error", detail="approver_user_id is required")
        async with deps.session_factory() as session:
            async with session.begin():
                task = await load_task(session, task_id)
                await deny_task(
                    session,
                    task,
                    approver_user_id=approver,
                    settings=deps.settings,
                    clock=deps.clock,
                    actor_type="coordinator",
                )
                view = task_dict(await load_task(session, task_id))
        return JSONResponse(status_code=200, content=view)

    @app.post("/v1/tasks/{task_id}/cancel")
    async def post_cancel(task_id: str, request: Request) -> JSONResponse:
        amw_tenant_id = await _require_tenant_token(request, deps.session_factory)
        async with deps.session_factory() as session:
            async with session.begin():
                task = await load_task(session, task_id)
                if task.amw_tenant_id != amw_tenant_id:
                    raise HubError("not_found", detail="task not found")
                await cancel_task(
                    session,
                    task,
                    settings=deps.settings,
                    clock=deps.clock,
                    actor_type="coordinator",
                    actor_id="admin",
                )
                view = task_dict(await load_task(session, task_id))
        return JSONResponse(status_code=200, content=view)

    @app.get("/v1/tasks/{task_id}/audit")
    async def get_audit(task_id: str, request: Request) -> JSONResponse:
        amw_tenant_id = await _require_tenant_token(request, deps.session_factory)
        async with deps.session_factory() as session:
            task = await load_task(session, task_id)
            if task.amw_tenant_id != amw_tenant_id:
                raise HubError("not_found", detail="task not found")
            from sqlalchemy import select

            rows = (
                await session.scalars(
                    select(AuditEvent)
                    .where(AuditEvent.task_id == task_id)
                    .order_by(AuditEvent.audit_id.asc())
                )
            ).all()
            chain_ok = await verify_chain(session)
        return JSONResponse(
            status_code=200,
            content={"events": [audit_public_dict(row) for row in rows], "chain_ok": chain_ok},
        )

    @app.post("/v1/fallback/dispatch")
    async def fallback_dispatch(request: Request) -> JSONResponse:
        raw = await request.body()
        async with deps.session_factory() as session:
            async with session.begin():
                status, body = await handle_fallback(
                    session,
                    settings=deps.settings,
                    queue=deps.queue,
                    clock=deps.clock,
                    raw_body=raw,
                    method=request.method,
                    path=request.url.path,
                    key_id=request.headers.get("x-amw-hub-key-id"),
                    timestamp=request.headers.get("x-amw-hub-timestamp"),
                    nonce=request.headers.get("x-amw-hub-nonce"),
                    idempotency_key=request.headers.get("idempotency-key"),
                    signature=request.headers.get("x-amw-hub-signature"),
                )
        return JSONResponse(status_code=status, content=body)

    return app


async def _require_tenant_token(
    request: Request, session_factory: async_sessionmaker[AsyncSession]
) -> str:
    """Authenticate via API token and return the tenant's amw_tenant_id.

    Raises HubError with 401 if token is missing, invalid, or revoked.
    MEDIUM 7: Uses constant-time comparison via hmac.compare_digest.
    """
    import hashlib
    import hmac

    from slack_hub.db import ApiToken

    header = request.headers.get("authorization") or ""
    token = header[7:].strip() if header.lower().startswith("bearer ") else ""
    if not token:
        raise HubError("unauthorized", detail="bearer token required")

    token_sha256 = hashlib.sha256(token.encode()).hexdigest()

    async with session_factory() as session:
        from sqlalchemy import select

        # Look up by hash (indexed), then verify with constant-time comparison
        api_token_row = await session.scalar(
            select(ApiToken).where(
                ApiToken.token_sha256 == token_sha256,
                ApiToken.revoked_at.is_(None),
            )
        )
        if api_token_row is None:
            raise HubError("unauthorized", detail="invalid or revoked token")

        # MEDIUM 7: Constant-time verification of the hash
        if not hmac.compare_digest(api_token_row.token_sha256, token_sha256):
            raise HubError("unauthorized", detail="invalid or revoked token")

        return api_token_row.amw_tenant_id


def _bot_from_token(request: Request, settings: HubSettings) -> tuple[str, str]:
    values = request.headers.getlist("x-hub-bot-token")
    if len(values) != 1 or not values[0].strip():
        raise HubError("unauthorized", detail="a single worker token is required")
    matches = [
        (bot_id, bot.amw_tenant_id)
        for bot_id, bot in settings.hub_worker_bots.items()
        if secure_compare(values[0], settings.worker_token(bot_id))
    ]
    if len(matches) != 1:
        raise HubError("unauthorized", detail="worker token is invalid")
    bot_id, tenant_id = matches[0]
    if not tenant_id or not tenant_id.strip():
        raise HubError("unauthorized", detail="worker token is invalid")
    return bot_id, tenant_id


async def _worker_task(
    session: AsyncSession, task_id: str, bot_id: str, tenant_id: str, *, lock: bool = False
) -> Task:
    from sqlalchemy import select

    from slack_hub.db import Installation

    query = (
        select(Task)
        .join(Installation, Installation.slack_team_id == Task.slack_team_id)
        .where(
            Task.task_id == task_id,
            Task.amw_tenant_id == tenant_id,
            Task.assigned_bot_id == bot_id,
            Installation.amw_tenant_id == tenant_id,
            Installation.revoked_at.is_(None),
        )
    )
    task = await session.scalar(query.with_for_update() if lock else query)
    if task is None:
        raise HubError("not_found", detail="task not found")
    return task


_TENANT_BODY_FIELDS = ("tenant_id", "org_id", "amw_tenant_id", "slack_team_id", "team_id")


def _reject_tenant_aliases(raw: dict[str, Any]) -> None:
    supplied = [name for name in _TENANT_BODY_FIELDS if name in raw]
    if supplied:
        joined = ", ".join(supplied)
        raise HubError(
            "validation_error",
            detail=f"tenant fields cannot be supplied in request body: {joined}",
        )


def _budget_credits(value: Any) -> Decimal:
    try:
        amount = Decimal(str(value))
    except (ArithmeticError, ValueError, TypeError) as exc:
        raise HubError("validation_error", detail="budget_credits must be a number") from exc
    if not amount.is_finite():
        raise HubError("validation_error", detail="budget_credits must be a number")
    return amount


def _optional_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        if isinstance(value, bool):
            raise ValueError
        return int(value)
    except (TypeError, ValueError) as exc:
        raise HubError("validation_error", detail="integer field is invalid") from exc


def _optional_bool(value: Any) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    raise HubError("validation_error", detail="requires_approval must be a boolean")


def _error_text(exc: BaseException) -> str:
    if isinstance(exc, HubError):
        return exc.code
    return type(exc).__name__


def _must_roll_back(exc: BaseException) -> bool:
    """True when the DB transaction is aborted and cannot commit."""
    from sqlalchemy.exc import DBAPIError

    current: BaseException | None = exc
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, DBAPIError):
            return True
        current = current.__cause__
    return False


async def _insert_interaction_once(
    session: AsyncSession,
    *,
    team_id: str,
    action_ts: str,
    user_id: str,
    action_value: str,
    received_at: Any,
    payload: dict[str, Any],
    action: str | None,
) -> bool:
    """Insert one interaction row. False means this click was already stored."""
    from sqlalchemy import select
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    from sqlalchemy.dialects.sqlite import insert as sqlite_insert

    from slack_hub.db import PersistentInteraction

    values = {
        "team_id": team_id,
        "action_ts": action_ts,
        "user_id": user_id,
        "action_value": action_value,
        "received_at": received_at,
        "status": "received",
        "payload": payload,
        "task_id": action_value,
        "action": action,
        "processed_at": None,
        "error": None,
        "attempts": 0,
    }
    try:
        connection = await session.connection()
        inserter = pg_insert if connection.dialect.name == "postgresql" else sqlite_insert
        stmt = (
            inserter(PersistentInteraction)
            .values(**values)
            .on_conflict_do_nothing(
                index_elements=["team_id", "action_ts", "user_id", "action_value"]
            )
            .returning(PersistentInteraction.team_id)
        )
        return await session.scalar(stmt) is not None
    except Exception:
        existing = await session.scalar(
            select(PersistentInteraction).where(
                PersistentInteraction.team_id == team_id,
                PersistentInteraction.action_ts == action_ts,
                PersistentInteraction.user_id == user_id,
                PersistentInteraction.action_value == action_value,
            )
        )
        if existing is not None:
            return False
        session.add(PersistentInteraction(**values))
        return True


async def _settle_after_rollback(
    deps: AppDeps,
    model: type[Any],
    pk: dict[str, str],
    *,
    mode: str,
    error: str,
) -> None:
    """Record a terminal or retryable failure after the work transaction rolled back."""
    async with deps.session_factory() as session:
        async with session.begin():
            row = await session.get(model, pk)
            if row is None or row.status not in {"received", "processing"}:
                return
            row.attempts = int(row.attempts or 0) + 1
            row.error = error[:500]
            if mode == "terminal" or row.attempts >= _MAX_PROCESSING_ATTEMPTS:
                row.status = "denied" if mode == "terminal" else "failed"
                row.processed_at = deps.clock.now()
            else:
                row.status = "received"
                row.processed_at = None


def _make_event_background(
    deps: AppDeps, payload: dict[str, Any], retry_num: str | None
) -> BackgroundTasks:
    """Create BackgroundTasks for event processing after response."""
    tasks = BackgroundTasks()
    tasks.add_task(
        _process_event_from_persistence, deps, payload.get("event_id"), payload.get("team_id")
    )
    return tasks


async def _process_event_from_persistence(
    deps: AppDeps, event_id: str | None, team_id: str | None
) -> None:
    """Process event from persistent storage (BLOCKER 1: recovery-compatible)."""
    if not event_id or not team_id:
        return

    from sqlalchemy import update

    from slack_hub.db import PersistentEvent

    failure: tuple[str, BaseException] | None = None
    try:
        async with deps.session_factory() as session:
            async with session.begin():
                # Claim the event for processing with optimistic locking
                result = await session.execute(
                    update(PersistentEvent)
                    .where(
                        PersistentEvent.team_id == str(team_id),
                        PersistentEvent.event_id == str(event_id),
                        PersistentEvent.status == "received",
                        PersistentEvent.attempts < _MAX_PROCESSING_ATTEMPTS,
                    )
                    .values(status="processing")
                    .returning(
                        PersistentEvent.payload, PersistentEvent.team_id, PersistentEvent.event_id
                    )
                )
                row = result.first()
                if not row:
                    # Already processed or being processed
                    return

                payload = row[0]

                # Process the event
                try:
                    await handle_event_callback(
                        session,
                        settings=deps.settings,
                        queue=deps.queue,
                        permits=deps.permits,
                        clock=deps.clock,
                        payload=payload,
                        retry_num=None,
                    )
                    # Mark as processed
                    await session.execute(
                        update(PersistentEvent)
                        .where(
                            PersistentEvent.team_id == str(team_id),
                            PersistentEvent.event_id == str(event_id),
                        )
                        .values(status="processed", processed_at=deps.clock.now())
                    )
                except HubError as exc:
                    if exc.code in _ROLLBACK_CODES or _must_roll_back(exc):
                        failure = ("terminal", exc)
                        raise
                    await session.execute(
                        update(PersistentEvent)
                        .where(
                            PersistentEvent.team_id == str(team_id),
                            PersistentEvent.event_id == str(event_id),
                        )
                        .values(status="denied", processed_at=deps.clock.now(), error=exc.code)
                    )
                except Exception as exc:
                    failure = ("retry", exc)
                    raise
    except Exception:
        log.exception("event_processing_failed", event_id=event_id, team_id=team_id)
        if failure is not None:
            await _settle_after_rollback(
                deps,
                PersistentEvent,
                {"team_id": str(team_id), "event_id": str(event_id)},
                mode=failure[0],
                error=_error_text(failure[1]),
            )


async def _handle_event_background(
    deps: AppDeps,
    payload: dict[str, Any],
    retry_num: str | None,
) -> None:
    """Legacy: Process event in background after returning 200 to Slack."""
    try:
        async with deps.session_factory() as session:
            async with session.begin():
                try:
                    await handle_event_callback(
                        session,
                        settings=deps.settings,
                        queue=deps.queue,
                        permits=deps.permits,
                        clock=deps.clock,
                        payload=payload,
                        retry_num=retry_num,
                    )
                except HubError as exc:
                    if exc.code not in _ROLLBACK_CODES:
                        log.info("event_handled_with_code", code=exc.code)
                    else:
                        raise
    except Exception as exc:
        if _is_duplicate(exc):
            async with deps.session_factory.begin() as session:
                await _audit_duplicate(
                    session,
                    deps,
                    str(payload.get("team_id") or ""),
                    str(payload.get("event_id") or ""),
                )
        else:
            log.exception("event_background_failed")


def _make_interaction_background(deps: AppDeps, payload: dict[str, Any]) -> BackgroundTasks:
    """Create BackgroundTasks for interaction processing after response."""
    tasks = BackgroundTasks()

    team_id_val = (
        payload.get("team", {}).get("id") if isinstance(payload.get("team"), dict) else None
    )
    team_id = str(team_id_val) if team_id_val else ""
    user_id_val = (
        payload.get("user", {}).get("id") if isinstance(payload.get("user"), dict) else None
    )
    user_id = str(user_id_val) if user_id_val else ""

    actions = payload.get("actions")
    if isinstance(actions, list) and actions:
        action = actions[0]
        if isinstance(action, dict):
            action_ts = action.get("action_ts", "")
            action_value = action.get("value", "")
            tasks.add_task(
                _process_interaction_from_persistence,
                deps,
                team_id,
                action_ts,
                user_id,
                action_value,
            )

    return tasks


async def _process_interaction_from_persistence(
    deps: AppDeps, team_id: str, action_ts: str, user_id: str, action_value: str
) -> None:
    """Process interaction from persistent storage (BLOCKER 2: recovery-compatible)."""
    if not (team_id and action_ts and user_id and action_value):
        return

    from sqlalchemy import update

    from slack_hub.db import PersistentInteraction
    from slack_hub.slack.interactions import handle_interaction

    failure: tuple[str, BaseException] | None = None
    identity = {
        "team_id": team_id,
        "action_ts": action_ts,
        "user_id": user_id,
        "action_value": action_value,
    }
    try:
        async with deps.session_factory() as session:
            async with session.begin():
                # Claim the interaction for processing
                result = await session.execute(
                    update(PersistentInteraction)
                    .where(
                        PersistentInteraction.team_id == team_id,
                        PersistentInteraction.action_ts == action_ts,
                        PersistentInteraction.user_id == user_id,
                        PersistentInteraction.action_value == action_value,
                        PersistentInteraction.status == "received",
                        PersistentInteraction.attempts < _MAX_PROCESSING_ATTEMPTS,
                    )
                    .values(status="processing")
                    .returning(PersistentInteraction.payload)
                )
                row = result.first()
                if not row:
                    # Already processed
                    return

                payload = row[0]

                try:
                    await handle_interaction(
                        session,
                        settings=deps.settings,
                        clock=deps.clock,
                        queue=deps.queue,
                        permits=deps.permits,
                        payload=payload,
                    )
                    await session.execute(
                        update(PersistentInteraction)
                        .where(
                            PersistentInteraction.team_id == team_id,
                            PersistentInteraction.action_ts == action_ts,
                            PersistentInteraction.user_id == user_id,
                            PersistentInteraction.action_value == action_value,
                        )
                        .values(status="processed", processed_at=deps.clock.now())
                    )
                except HubError as exc:
                    if exc.code in _ROLLBACK_CODES or _must_roll_back(exc):
                        failure = ("terminal", exc)
                        raise
                    await session.execute(
                        update(PersistentInteraction)
                        .where(
                            PersistentInteraction.team_id == team_id,
                            PersistentInteraction.action_ts == action_ts,
                            PersistentInteraction.user_id == user_id,
                            PersistentInteraction.action_value == action_value,
                        )
                        .values(status="denied", processed_at=deps.clock.now(), error=exc.code)
                    )
                except Exception as exc:
                    failure = ("retry", exc)
                    raise
    except Exception:
        log.exception("interaction_processing_failed", team_id=team_id, action_ts=action_ts)
        if failure is not None:
            await _settle_after_rollback(
                deps,
                PersistentInteraction,
                identity,
                mode=failure[0],
                error=_error_text(failure[1]),
            )


async def _handle_interaction_background(
    deps: AppDeps,
    payload: dict[str, Any],
) -> None:
    """Legacy: Process interaction in background after returning 200 to Slack."""
    try:
        from slack_hub.slack.interactions import handle_interaction

        async with deps.session_factory() as session:
            async with session.begin():
                await handle_interaction(
                    session,
                    settings=deps.settings,
                    clock=deps.clock,
                    queue=deps.queue,
                    permits=deps.permits,
                    payload=payload,
                )
    except Exception:
        log.exception("interaction_background_failed")


def _alembic_head() -> str | None:
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    # The container installs a wheel outside the checkout. Use the same
    # config as the Alembic CLI and resolve its script path beside the file.
    configured = os.getenv("ALEMBIC_CONFIG")
    ini = (
        Path(configured).resolve()
        if configured
        else Path(__file__).resolve().parents[2] / "alembic.ini"
    )
    config = Config(str(ini))
    location = config.get_main_option("script_location")
    if location and not Path(location).is_absolute():
        config.set_main_option("script_location", str(ini.parent / location))
    return ScriptDirectory.from_config(config).get_current_head()


def _track_background_task(deps: AppDeps, task: asyncio.Task[Any]) -> None:
    """Track a background task with strong reference and exception logging."""
    deps.background_tasks.add(task)

    def _done_callback(t: asyncio.Task[Any]) -> None:
        deps.background_tasks.discard(t)
        if not t.cancelled() and (exc := t.exception()):
            log.exception("background_task_failed", exc_info=exc)

    task.add_done_callback(_done_callback)


def _is_duplicate(exc: Exception) -> bool:
    from sqlalchemy.exc import IntegrityError

    if isinstance(exc, IntegrityError):
        message = str(exc.orig).lower()
        return "inbound_events" in message or "event_id" in message
    return False


async def _audit_signature(deps: AppDeps, exc: HubError) -> None:
    try:
        async with deps.session_factory() as session:
            async with session.begin():
                await append_audit(
                    session,
                    at=deps.clock.now(),
                    actor_type="system",
                    actor_id="slack",
                    action="signature.rejected",
                    decision="deny",
                    reason_code=exc.code,
                )
    except Exception:
        log.warning("signature_audit_failed", code=exc.code)


async def _audit_duplicate(
    session: AsyncSession, deps: AppDeps, team_id: str, event_id: str
) -> None:
    await append_audit(
        session,
        at=deps.clock.now(),
        actor_type="system",
        actor_id="slack",
        action="event.duplicate",
        decision="deny",
        reason_code="event_duplicate",
        details={"team_id": team_id, "event_id": event_id},
    )


async def _recovery_loop(deps: AppDeps, stop: asyncio.Event) -> None:
    """BLOCKER 1 & 2: Recovery loop for stuck events and interactions.

    Runs on startup and periodically, reprocessing events/interactions
    still in 'received' status older than N seconds. Idempotent via status claim.
    """
    recovery_threshold_seconds = deps.settings.hub_recovery_threshold_seconds
    recovery_interval_seconds = deps.settings.hub_recovery_interval_seconds

    # Run once on startup
    await _recover_stuck_items(deps, recovery_threshold_seconds)

    # Then run periodically
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=recovery_interval_seconds)
            break  # stop was set
        except TimeoutError:
            # Timeout expired, run recovery
            await _recover_stuck_items(deps, recovery_threshold_seconds)


def _received_age_seconds(now: datetime, received_at: datetime) -> float:
    # SQLite drops timezone info from the UTC timestamps written at ack.
    if received_at.tzinfo is None:
        received_at = received_at.replace(tzinfo=UTC)
    return (now - received_at).total_seconds()


async def _recover_stuck_items(deps: AppDeps, threshold_seconds: int) -> None:
    """Recover events and interactions stuck in 'received' status."""
    from datetime import timedelta

    from sqlalchemy import select

    from slack_hub.db import PersistentEvent, PersistentInteraction

    cutoff = deps.clock.now() - timedelta(seconds=threshold_seconds)

    # Recover events
    try:
        async with deps.session_factory() as session:
            async with session.begin():
                stuck_events = (
                    await session.scalars(
                        select(PersistentEvent)
                        .where(
                            PersistentEvent.status == "received",
                            PersistentEvent.received_at < cutoff,
                        )
                        .limit(100)  # Process in batches
                    )
                ).all()

                for event in stuck_events:
                    log.info(
                        "recovering_stuck_event",
                        team_id=event.team_id,
                        event_id=event.event_id,
                        age_seconds=_received_age_seconds(deps.clock.now(), event.received_at),
                    )
                    _track_background_task(
                        deps,
                        asyncio.create_task(
                            _process_event_from_persistence(deps, event.event_id, event.team_id)
                        ),
                    )
    except Exception:
        log.exception("event_recovery_failed")

    # Recover interactions
    try:
        async with deps.session_factory() as session:
            async with session.begin():
                stuck_interactions = (
                    await session.scalars(
                        select(PersistentInteraction)
                        .where(
                            PersistentInteraction.status == "received",
                            PersistentInteraction.received_at < cutoff,
                        )
                        .limit(100)  # Process in batches
                    )
                ).all()

                for interaction in stuck_interactions:
                    log.info(
                        "recovering_stuck_interaction",
                        team_id=interaction.team_id,
                        action_ts=interaction.action_ts,
                        age_seconds=_received_age_seconds(
                            deps.clock.now(), interaction.received_at
                        ),
                    )
                    _track_background_task(
                        deps,
                        asyncio.create_task(
                            _process_interaction_from_persistence(
                                deps,
                                interaction.team_id,
                                interaction.action_ts,
                                interaction.user_id,
                                interaction.action_value,
                            )
                        ),
                    )
    except Exception:
        log.exception("interaction_recovery_failed")


def create_all_metadata() -> Any:
    return Base.metadata
