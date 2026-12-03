"""Grok HTTP provider skeleton.

Constructed only when ``HUB_PROVIDER=grok``. Tests do not call ``run``.
The base URL, model, and key come from the environment via ``HubSettings``.
"""

from __future__ import annotations

from decimal import Decimal

import httpx

from slack_hub.db import Task
from slack_hub.hub_errors import HubError
from slack_hub.providers.base import ProviderResult, TurnView


class GrokProvider:
    name = "grok"

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 30.0,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._api_key = api_key
        self._transport = transport
        self._timeout = timeout

    async def run(self, task: Task, turns: list[TurnView]) -> ProviderResult:
        if not self._base_url or not self._api_key or not self._model:
            raise HubError("provider_error", detail="grok provider is not configured")
        messages = [{"role": "user", "content": task.input_text}]
        messages.extend({"role": turn.role, "content": turn.content} for turn in turns)
        try:
            async with httpx.AsyncClient(
                base_url=self._base_url,
                timeout=self._timeout,
                transport=self._transport,
            ) as client:
                response = await client.post(
                    "/v1/chat/completions",
                    headers={"Authorization": f"Bearer {self._api_key}"},
                    json={"model": self._model, "messages": messages},
                )
        except httpx.TimeoutException as exc:
            raise HubError("provider_timeout", detail="grok request timed out") from exc
        except httpx.HTTPError:
            return _transient("grok transport error")
        if response.status_code == 504:
            return ProviderResult(
                status="timeout",
                content="",
                credits=Decimal("0"),
                error_code="provider_timeout",
            )
        if response.status_code >= 500:
            return ProviderResult(
                status="transient",
                content="",
                credits=Decimal("0"),
                error_code="provider_error",
            )
        if response.status_code >= 400:
            return ProviderResult(
                status="permanent",
                content="",
                credits=Decimal("0"),
                error_code="provider_error",
            )
        payload = response.json()
        # Receipt ID is taken from the gateway when the call is governed.
        # A direct model response does not include one, so it stays unset.
        content = ""
        choices = payload.get("choices") if isinstance(payload, dict) else None
        if isinstance(choices, list) and choices:
            message = choices[0].get("message") if isinstance(choices[0], dict) else None
            if isinstance(message, dict):
                content = str(message.get("content") or "")
        receipt = payload.get("receipt_id") if isinstance(payload, dict) else None
        receipt_id = receipt if isinstance(receipt, str) else None
        return ProviderResult(
            status="final",
            content=content,
            credits=Decimal("1"),
            receipt_id=receipt_id,
        )


def _transient(detail: str) -> ProviderResult:
    del detail
    return ProviderResult(
        status="transient",
        content="",
        credits=Decimal("0"),
        error_code="provider_error",
    )
