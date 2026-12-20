"""Grok HTTP provider skeleton.

Constructed only when ``HUB_PROVIDER=grok``. Tests use a mock transport.
The base URL, model, and key come from the environment via ``HubSettings``.
"""

from __future__ import annotations

from decimal import Decimal

import httpx

from slack_hub.db import Task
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
            return ProviderResult("permanent", "", Decimal("0"), error_code="provider_error")
        messages = [{"role": "user", "content": task.input_text}]
        # The hub owns the only assistant role. Worker text remains user input.
        messages.extend(
            {"role": "assistant" if turn.role == "coordinator" else "user", "content": turn.content}
            for turn in turns
        )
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
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            return ProviderResult("transient", "", Decimal("0"), error_code="provider_error")
        except httpx.TimeoutException:
            return ProviderResult("timeout", "", Decimal("0"), error_code="provider_timeout")
        except httpx.HTTPError:
            return ProviderResult("uncertain", "", Decimal("0"), error_code="provider_error")
        if response.status_code == 429:
            # A proxy can rate-limit after forwarding. Retry-After cannot prove
            # that the model did not run, so keep the dispatch held.
            return ProviderResult("uncertain", "", Decimal("0"), error_code="rate_limited")
        if response.status_code == 504:
            return ProviderResult("timeout", "", Decimal("0"), error_code="provider_timeout")
        if response.status_code >= 500:
            # An intermediary can fail after the upstream model already ran.
            return ProviderResult("uncertain", "", Decimal("0"), error_code="provider_error")
        if response.status_code >= 400:
            return ProviderResult(
                status="permanent",
                content="",
                credits=Decimal("0"),
                error_code="provider_error",
            )
        if response.status_code != 200:
            # This synchronous completion endpoint has no worker handoff
            # protocol. A 202, partial response or redirect may follow a send
            # but cannot confirm a final result, even with a choices body.
            return ProviderResult("uncertain", "", Decimal("0"), error_code="provider_error")
        try:
            payload = response.json()
        except ValueError:
            return ProviderResult("uncertain", "", Decimal("0"), error_code="provider_error")
        choices = payload.get("choices") if isinstance(payload, dict) else None
        choice = choices[0] if isinstance(choices, list) and choices else None
        # A truncated response or pending tool call may have consumed the request.
        # Keep the dispatch held instead of publishing partial text or retrying.
        if not isinstance(choice, dict) or choice.get("finish_reason") != "stop":
            return ProviderResult("uncertain", "", Decimal("0"), error_code="provider_error")
        message = choice.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            return ProviderResult("uncertain", "", Decimal("0"), error_code="provider_error")
        # This request went directly to the model. Only a governed gateway
        # call can supply a receipt for this turn.
        return ProviderResult(status="final", content=content, credits=Decimal("1"))
