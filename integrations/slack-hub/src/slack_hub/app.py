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


class AppDeps:
    def __init__(
        self,
        *,
        settings: HubSettings,
        session_factory: async_sessionmaker[AsyncSession],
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
        SLACK_HUB_BASE_URL in the environment.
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
        # Slack sends interactions as form-urlencoded with a 'payload' field
        from urllib.parse import parse_qs

        body = await request.body()
        parsed = parse_qs(body.decode("utf-8"))
        payload_str = parsed.get("payload", [""])[0]
        if not payload_str:
            raise HubError("validation_error", detail="payload field is required")
        import json

        payload = json.loads(payload_str)
        if not isinstance(payload, dict):
            raise HubError("validation_error", detail="payload must be a JSON object")

        # For now, acknowledge all interactions
        # Block action values should contain only task_id for future implementation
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
        payload = await request.json()
        if not isinstance(payload, dict):
            raise HubError("validation_error", detail="Slack body must be a JSON object")
        if payload.get("type") == "url_verification":
            return JSONResponse(status_code=200, content={"challenge": payload.get("challenge")})
        if payload.get("type") != "event_callback":
            return JSONResponse(
                status_code=200, content={"ok": True, "ignored": "unsupported_type"}
            )
        retry = request.headers.get("x-slack-retry-num")
        async with deps.session_factory() as session:
            try:
                async with session.begin():
                    try:
                        body = await handle_event_callback(
                            session,
                            settings=deps.settings,
                            queue=deps.queue,
                            permits=deps.permits,
                            clock=deps.clock,
                            payload=payload,
                            retry_num=retry,
                        )
                    except HubError as exc:
                        if exc.code in _ROLLBACK_CODES:
                            raise
                        body = {"ok": True, "ignored": exc.code}
            except Exception as exc:
                if _is_duplicate(exc):
                    await _audit_duplicate(deps, str(payload.get("event_id") or ""))
                    return JSONResponse(status_code=200, content={"ok": True, "duplicate": True})
                raise
        return JSONResponse(status_code=200, content=body)

    @app.post("/v1/tasks")
    async def post_task(request: Request) -> JSONResponse:
        _require_admin(request, deps.settings.hub_admin_token)
        key = assert_idempotency_key(request.headers.get("idempotency-key"))
        raw = await request.json()
        if not isinstance(raw, dict):
            raise HubError("validation_error", detail="JSON object required")
        required = [
            "org_id",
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
                    org_id=str(raw["org_id"]),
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
        _require_admin(request, deps.settings.hub_admin_token)
        async with deps.session_factory() as session:
            task = await load_task(session, task_id)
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
        _require_admin(request, deps.settings.hub_admin_token)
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
        _require_admin(request, deps.settings.hub_admin_token)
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
        _require_admin(request, deps.settings.hub_admin_token)
        async with deps.session_factory() as session:
            async with session.begin():
                task = await load_task(session, task_id)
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
        _require_admin(request, deps.settings.hub_admin_token)
        async with deps.session_factory() as session:
            await load_task(session, task_id)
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


def _require_admin(request: Request, expected: str) -> None:
    header = request.headers.get("authorization") or ""
    token = header[7:].strip() if header.lower().startswith("bearer ") else ""
    if not token or not expected or not secure_compare(token, expected):
        raise HubError("unauthorized", detail="admin token is missing or invalid")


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
