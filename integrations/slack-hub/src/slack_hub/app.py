"""FastAPI application factory.

``create_app`` takes no arguments when uvicorn starts it with ``--factory``.
Tests pass settings and dependencies explicitly. The request path writes rows
and returns. Provider calls happen in the dispatcher, not here.
"""

from __future__ import annotations

import asyncio
import random
from contextlib import asynccontextmanager, suppress
from decimal import Decimal
from pathlib import Path
from typing import Any

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from slack_hub.audit import append_audit, audit_public_dict, verify_chain
from slack_hub.clock import Clock, SystemClock
from slack_hub.db import AuditEvent, Base, make_engine, make_session_factory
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
        limiter=load_limiter(settings, clock=clock),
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
        yield
        if worker is not None:
            stop.set()
            worker.cancel()
            with suppress(asyncio.CancelledError):
                await worker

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
            if current != head:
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

        payload = json.loads(payload_str)
        if not isinstance(payload, dict):
            raise HubError("validation_error", detail="payload must be a JSON object")

        # Queue the interaction for background processing with strong reference
        task = asyncio.create_task(
            _handle_interaction_background(
                deps=deps,
                payload=payload,
            )
        )
        _track_background_task(deps, task)

        # Return 200 immediately (within Slack's 3s window)
        return JSONResponse(status_code=200, content={"ok": True})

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

        # Persist dedup row before queueing (handle retries idempotently)
        if isinstance(event_obj, dict) and team_id and event_id:
            async with deps.ack_session_factory() as session:
                async with session.begin():
                    inserted = await _atomic_dedup_insert(
                        session, str(team_id), event_id, kind, deps.clock.now()
                    )
                    if not inserted:
                        # Duplicate - already processed
                        return JSONResponse(status_code=200, content={"ok": True})

        # Queue for background processing (return 200 within 3s)
        task = asyncio.create_task(
            _handle_event_background(
                deps=deps,
                payload=payload,
                retry_num=retry_num,
            )
        )
        _track_background_task(deps, task)

        return JSONResponse(status_code=200, content={"ok": True})

    async def _authenticate_and_get_tenant(request: Request) -> tuple[str, str, str]:
        """Authenticate API token FIRST, before body parsing.

        Returns (amw_tenant_id, slack_team_id, org_id).
        Raises HubError with 401 if token is missing, invalid, or revoked.
        """
        import hashlib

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

        # Reject any attempt to supply tenant fields - they must be derived from auth
        if "slack_team_id" in raw or "amw_tenant_id" in raw or "org_id" in raw:
            raise HubError(
                "validation_error",
                detail=(
                    "slack_team_id, amw_tenant_id, and org_id cannot be supplied in request body"
                ),
            )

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
                    budget_credits=Decimal(str(raw["budget_credits"])),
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
        raw = await request.json()
        if not isinstance(raw, dict):
            raise HubError("validation_error", detail="JSON object required")
        if "dispatch" in raw or "target_bot" in raw:
            raise HubError(
                "worker_dispatch_forbidden",
                detail="workers cannot create a dispatch",
                details={"task_id": task_id},
            )
        bot_id = _bot_from_token(request, deps.settings)
        if "content" not in raw or not isinstance(raw["content"], str):
            raise HubError("validation_error", detail="content is required")
        final = bool(raw.get("final"))
        async with deps.session_factory() as session:
            async with session.begin():
                task = await load_task(session, task_id)
                if task.assigned_bot_id != bot_id:
                    raise HubError("bot_not_allowed", detail="token is not the assigned worker")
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
    """
    import hashlib

    from slack_hub.db import ApiToken

    header = request.headers.get("authorization") or ""
    token = header[7:].strip() if header.lower().startswith("bearer ") else ""
    if not token:
        raise HubError("unauthorized", detail="bearer token required")

    token_sha256 = hashlib.sha256(token.encode()).hexdigest()

    async with session_factory() as session:
        from sqlalchemy import select

        api_token_row = await session.scalar(
            select(ApiToken).where(
                ApiToken.token_sha256 == token_sha256,
                ApiToken.revoked_at.is_(None),
            )
        )
        if api_token_row is None:
            raise HubError("unauthorized", detail="invalid or revoked token")

        return api_token_row.amw_tenant_id


def _bot_from_token(request: Request, settings: HubSettings) -> str:
    token = request.headers.get("x-hub-bot-token") or ""
    if not token:
        raise HubError("unauthorized", detail="worker token is missing")
    for bot_id in settings.hub_worker_bots:
        configured = settings.worker_token(bot_id)
        if configured and secure_compare(token, configured):
            return bot_id
    raise HubError("unauthorized", detail="worker token is invalid")


def _optional_int(value: Any) -> int | None:
    if value is None:
        return None
    return int(value)


def _optional_bool(value: Any) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    raise HubError("validation_error", detail="requires_approval must be a boolean")


async def _handle_event_background(
    deps: AppDeps,
    payload: dict[str, Any],
    retry_num: str | None,
) -> None:
    """Process event in background after returning 200 to Slack."""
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
            await _audit_duplicate(deps, str(payload.get("event_id") or ""))
        else:
            log.exception("event_background_failed")


async def _handle_interaction_background(
    deps: AppDeps,
    payload: dict[str, Any],
) -> None:
    """Process interaction in background after returning 200 to Slack."""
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

    ini = Path(__file__).resolve().parents[2] / "alembic.ini"
    config = Config(str(ini))
    # Ensure script_location is absolute
    script_location = config.get_main_option("script_location")
    if script_location and not Path(script_location).is_absolute():
        config.set_main_option("script_location", str(ini.parent / script_location))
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


async def _audit_duplicate(deps: AppDeps, event_id: str) -> None:
    async with deps.session_factory() as session:
        async with session.begin():
            await append_audit(
                session,
                at=deps.clock.now(),
                actor_type="system",
                actor_id="slack",
                action="event.duplicate",
                decision="deny",
                reason_code="event_duplicate",
                details={"event_id": event_id},
            )


def create_all_metadata() -> Any:
    return Base.metadata
