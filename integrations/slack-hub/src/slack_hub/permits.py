"""AMW permit adapter.

The gateway evaluates permits. This module only asks ``AgentMiddlewareClient``
to create one permit per task when the task is queued. The SDK class is
``amw.AgentMiddlewareClient`` (there is no ``AsyncClient`` alias).
The test adapter and gateway-issued permit fixture stay outside this package.
"""

from __future__ import annotations

from typing import Protocol

from slack_hub.db import Task
from slack_hub.settings import HubSettings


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
                    expires_at=task.deadline_at,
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
