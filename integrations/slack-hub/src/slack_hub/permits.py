"""AMW permit adapter.

Production issuance consumes only a committed immutable permit intent.
Legacy queued-task issuance remains available for nonproduction test fixtures;
the production SDK adapter refuses that path.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Protocol

import structlog
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from slack_hub.clock import Clock
from slack_hub.db import Installation, Task
from slack_hub.settings import HubSettings

log = structlog.get_logger(__name__)


def aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def gateway_fingerprint(settings: HubSettings) -> str:
    # Do not persist a URL that might contain credentials or a query token.
    return hashlib.sha256(settings.amw_gateway_url.encode()).hexdigest()


# The gateway's permit service generates "permit-" plus 16 lowercase hex digits.
# Restrict reconciliation evidence to this format; never retain a remote body
# or arbitrary string that could include credentials.
_GATEWAY_PERMIT_ID = re.compile(r"permit-[0-9a-f]{16}")


def gateway_permit_id(value: object) -> str | None:
    if isinstance(value, str) and _GATEWAY_PERMIT_ID.fullmatch(value):
        return value
    return None


class PermitResponseMismatch(ValueError):
    """A malformed or mismatched response may carry an unverified permit reference."""

    def __init__(self, candidate_id: object) -> None:
        self.candidate_id = gateway_permit_id(candidate_id)
        super().__init__("gateway permit response does not match intent")


class PermitPort(Protocol):
    async def create_for_task(self, task: Task) -> str | None:
        """Nonproduction fixture-only compatibility path."""

    async def issue_intent(self, request_json: dict[str, Any]) -> str:
        """Issue an immutable persisted request, returning a genuine permit ID."""


class NullPermitClient:
    """Dev and test default. Leaves ``permit_id`` empty. Does not mint receipt IDs."""

    async def create_for_task(self, task: Task) -> str | None:
        del task
        return None

    async def issue_intent(self, request_json: dict[str, Any]) -> str:
        raise RuntimeError("a production permit requires a gateway adapter")


class SdkPermitClient:
    """Wraps ``amw.AgentMiddlewareClient.create_permit`` once per task."""

    def __init__(self, settings: HubSettings) -> None:
        self._settings = settings

    async def create_for_task(self, task: Task) -> str | None:
        if self._settings.hub_env == "production":
            raise RuntimeError("gateway permit issuance requires a committed intent")
        from amw import AgentMiddlewareClient, PermitRequest

        issuer = self._settings.amw_issuer_wallet_id
        subject = self._settings.amw_subject_wallet_id or issuer
        client = AgentMiddlewareClient(
            api_key=self._settings.amw_api_key,
            base_url=self._settings.amw_gateway_url,
        )
        try:
            permit = await client.create_permit(
                PermitRequest(
                    issuer_wallet_id=issuer,
                    subject_wallet_id=subject,
                    max_credits=task.budget_credits,
                    expires_at=(
                        task.deadline_at
                        if task.deadline_at.tzinfo is not None
                        else task.deadline_at.replace(tzinfo=UTC)
                    ),
                    scopes=["slack-hub:dispatch"],
                    allowed_tools=[task.assigned_bot_id],
                ),
                idempotency_key=f"hub-task-{task.task_id}",
            )
        finally:
            await client.close()
        return permit.permit_id

    async def issue_intent(self, request_json: dict[str, Any]) -> str:
        from amw import AgentMiddlewareClient, APIError, PermitRequest

        fields = request_json["permit"]
        issuer = self._settings.amw_issuer_wallet_id
        subject = self._settings.amw_subject_wallet_id or issuer
        if (
            request_json["gateway_sha256"] != gateway_fingerprint(self._settings)
            or fields["issuer_wallet_id"] != issuer
            or fields["subject_wallet_id"] != subject
            or fields["nonce"]
            != hashlib.sha256(request_json["idempotency_key"].encode()).hexdigest()
        ):
            raise ValueError("permit intent gateway binding changed")
        request = PermitRequest(
            issuer_wallet_id=fields["issuer_wallet_id"],
            subject_wallet_id=fields["subject_wallet_id"],
            max_credits=Decimal(fields["max_credits"]),
            expires_at=datetime.fromisoformat(fields["expires_at"]),
            scopes=list(fields["scopes"]),
            allowed_tools=list(fields["allowed_tools"]),
            nonce=fields["nonce"],
        )
        client = AgentMiddlewareClient(
            api_key=self._settings.amw_api_key,
            base_url=self._settings.amw_gateway_url,
        )
        try:
            try:
                permit = await client.create_permit(
                    request, idempotency_key=request_json["idempotency_key"]
                )
            except APIError as exc:
                # The SDK distinguishes a successful HTTP response it could
                # not parse from a gateway HTTP error; only preserve a
                # shape-valid reference in the former, never the raw body.
                if (
                    exc.status_code is None
                    and exc.detail.startswith("invalid_permit_response:")
                    and isinstance(exc.payload, dict)
                ):
                    raise PermitResponseMismatch(exc.payload.get("permit_id")) from None
                raise
        finally:
            try:
                await client.close()
            except Exception:
                # An HTTP client cleanup error must not obscure a received
                # result or mismatch. Do not swallow task cancellation:
                # it still leaves the previously committed claim held.
                log.warning("permit_client_close_failed")
        # Accept a matching signed permit from the configured authenticated
        # gateway, not merely an arbitrary nonempty identifier. The gateway
        # remains responsible for signature verification on governed calls.
        if (
            not gateway_permit_id(permit.permit_id)
            or not permit.signature
            or not permit.key_id
            or permit.status != "active"
            or permit.revoked_at is not None
            or permit.issuer_wallet_id != request.issuer_wallet_id
            or permit.subject_wallet_id != request.subject_wallet_id
            or sorted(permit.scopes) != sorted(request.scopes)
            or sorted(permit.allowed_tools) != sorted(request.allowed_tools)
            or permit.nonce != request.nonce
            or permit.max_credits != request.max_credits
            or permit.spent_credits != 0
            or aware(permit.expires_at) != aware(request.expires_at)
        ):
            raise PermitResponseMismatch(permit.permit_id)
        return permit.permit_id


def build_permit_client(settings: HubSettings) -> PermitPort:
    if settings.hub_env != "production":
        return NullPermitClient()
    if not all(
        field.strip()
        for field in (settings.amw_gateway_url, settings.amw_api_key, settings.amw_issuer_wallet_id)
    ):
        raise ValueError("production requires AMW permit configuration")
    return SdkPermitClient(settings)


def stage_permit(session: AsyncSession, task: Task, permits: PermitPort) -> None:
    """Nonproduction compatibility hint for the queued-task fixture adapter."""
    pending = session.info.get("hub_queued_permits")
    if pending is not None and not task.permit_id:
        pending[task.task_id] = permits


@asynccontextmanager
async def permit_transaction(
    session: AsyncSession, factory: async_sessionmaker[AsyncSession], clock: Clock
) -> AsyncIterator[None]:
    """Commit first; only a nonproduction path stages queued-task hints."""
    pending: dict[str, PermitPort] = {}
    async with session.begin():
        session.info["hub_queued_permits"] = pending
        try:
            yield
        finally:
            session.info.pop("hub_queued_permits", None)
    # A rollback never reaches this point. A crash here is covered by the worker.
    for task_id, permits in pending.items():
        await issue_queued_permit(factory, clock, task_id, permits)


async def issue_queued_permit(
    factory: async_sessionmaker[AsyncSession], clock: Clock, task_id: str, permits: PermitPort
) -> bool:
    """Return False on an issuance failure so the unclaimed lease can expire.

    Ineligible tasks have no permit work. The dispatcher still checks policy,
    installation, expiry and the stored permit under lock before reserving.
    """
    if isinstance(permits, NullPermitClient):
        return True
    if isinstance(permits, SdkPermitClient) and permits._settings.hub_env == "production":
        raise RuntimeError("production permit issuance requires a committed intent")
    installed = (
        select(Installation.slack_team_id)
        .where(
            Installation.slack_team_id == Task.slack_team_id,
            Installation.amw_tenant_id == Task.amw_tenant_id,
            Installation.revoked_at.is_(None),
        )
        .exists()
    )

    def eligible():
        return (
            Task.task_id == task_id,
            Task.state == "queued",
            Task.permit_id.is_(None),
            Task.budget_credits > 0,
            Task.deadline_at > clock.now(),
            installed,
        )

    async with factory() as session:
        task = await session.scalar(select(Task).where(*eligible()))
        if task is None:
            return True
        version = task.version
        session.expunge(task)

    # A competing worker or crash recovery uses the same committed task ID,
    # deadline and budget, hence the same gateway idempotency key and body.
    try:
        async with asyncio.timeout(10):
            permit_id = await permits.create_for_task(task)
        if not isinstance(permit_id, str) or not permit_id.strip():
            raise ValueError("missing permit ID")
    except Exception as exc:
        log.warning("permit_pending", task_id=task_id, error=type(exc).__name__)
        return False
    async with factory.begin() as session:
        await session.execute(
            update(Task)
            .where(*eligible(), Task.version == version)
            .values(permit_id=permit_id)
            .execution_options(synchronize_session=False)
        )
    return True
