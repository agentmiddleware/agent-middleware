"""AMW permit adapter.

The gateway evaluates permits. This module only asks ``AgentMiddlewareClient``
to create one permit per task when the task is queued. The SDK class is
``b2a_sdk.AgentMiddlewareClient`` (there is no ``AsyncClient`` alias).
Tests use :class:`FakePermitClient`, which builds a ``Permit`` via ``from_dict``.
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


class FakePermitClient:
    """Deterministic permit client for fixtures. No network."""

    def __init__(self) -> None:
        self.created: list[str] = []

    async def create_for_task(self, task: Task) -> str | None:
        from b2a_sdk.models import Permit

        permit = Permit.from_dict(
            {
                "permit_id": f"perm_{task.task_id}",
                "issuer_wallet_id": "wal_hub_issuer",
                "subject_wallet_id": "wal_hub_subject",
                "subject_key_id": None,
                "scopes": ["slack-hub:dispatch"],
                "allowed_tools": [task.assigned_bot_id],
                "max_credits": format(task.budget_credits, "f"),
                "spent_credits": "0",
                "expires_at": task.deadline_at.isoformat(),
                "nonce": "TEST-ONLY-permit-nonce",
                "status": "active",
                "signature": "TEST-ONLY-permit-signature",
                "key_id": "TEST-ONLY-permit-key",
                "issued_at": task.created_at.isoformat(),
                "revoked_at": None,
            }
        )
        self.created.append(permit.permit_id)
        return permit.permit_id


class SdkPermitClient:
    """Wraps ``b2a_sdk.AgentMiddlewareClient.create_permit`` once per task."""

    def __init__(self, settings: HubSettings) -> None:
        self._settings = settings

    async def create_for_task(self, task: Task) -> str | None:
        from b2a_sdk import AgentMiddlewareClient
        from b2a_sdk.models import PermitRequest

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
    if (
        settings.hub_env == "production"
        and settings.amw_gateway_url
        and settings.amw_api_key
        and settings.amw_issuer_wallet_id
    ):
        return SdkPermitClient(settings)
    return NullPermitClient()
