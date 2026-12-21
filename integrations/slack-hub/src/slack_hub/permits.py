"""AMW permit adapter.

The gateway evaluates permits. This module only asks ``AgentMiddlewareClient``
to create one permit per task when the task is queued. The SDK class is
``amw.AgentMiddlewareClient`` (there is no ``AsyncClient`` alias).
The test adapter and gateway-issued permit fixture stay outside this package.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC
from typing import Protocol

import structlog
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from slack_hub.clock import Clock
from slack_hub.db import Installation, Task
from slack_hub.settings import HubSettings

log = structlog.get_logger(__name__)


class PermitPort(Protocol):
    async def create_for_task(self, task: Task) -> str | None:
        """Return a permit id, or None when AMW is not configured."""


class NullPermitClient:
    """Dev and test default. Leaves ``permit_id`` empty. Does not mint receipt IDs."""

    async def create_for_task(self, task: Task) -> str | None:
        del task
        return None


class SdkPermitClient:
    """Wraps ``amw.AgentMiddlewareClient.create_permit`` once per task."""

    def __init__(self, settings: HubSettings) -> None:
        self._settings = settings

    async def create_for_task(self, task: Task) -> str | None:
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
    """The queued task is the durable intent. This hint only accelerates issuance."""
    pending = session.info.get("hub_queued_permits")
    if pending is not None and not task.permit_id:
        pending[task.task_id] = permits


@asynccontextmanager
async def permit_transaction(
    session: AsyncSession, factory: async_sessionmaker[AsyncSession], clock: Clock
) -> AsyncIterator[None]:
    """Commit the task, approval, inbox and dispatch before contacting AMW."""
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
