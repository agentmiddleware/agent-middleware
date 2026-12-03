"""Slack hub coordinator: every dispatch path enforces the limiter first.

# TODO(consolidate after #454): This module duplicates coordinator dispatch logic
# that exists in the main coordinator branch. After PR #454 merges, reconcile the
# dispatch paths with the canonical coordinator implementation.

Dispatch call sites (all must call ``_guarded_dispatch``):

1. ``dispatch_mention``
2. ``dispatch_thread_reply``
3. ``dispatch_slash_command``
4. ``dispatch_reaction``
5. ``dispatch_app_home``
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from slack_hub.cost import (
    DISPATCH_APP_HOME,
    DISPATCH_MENTION,
    DISPATCH_REACTION,
    DISPATCH_SLASH_COMMAND,
    DISPATCH_THREAD_REPLY,
    estimate_dispatch_cost,
)
from slack_hub.idempotency import derive_slack_hub_idempotency_key
from slack_hub.limiter import DispatchLimitRequest, LimitCheckResult, SlackHubLimiter

DispatchHandler = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]


@dataclass(frozen=True)
class DispatchOutcome:
    """Result of a limiter-approved hub dispatch."""

    kind: str
    idempotency_key: str
    limit: LimitCheckResult
    result: dict[str, Any]


class SlackHubCoordinator:
    """Routes Slack events through the limiter, then a caller-supplied handler."""

    def __init__(
        self,
        limiter: SlackHubLimiter,
        handler: DispatchHandler | None = None,
    ) -> None:
        self._limiter = limiter
        self._handler = handler or _default_handler
        self._executed: list[str] = []

    @property
    def executed_kinds(self) -> tuple[str, ...]:
        """Kinds that actually ran (empty when every attempt was rejected)."""
        return tuple(self._executed)

    async def dispatch_mention(
        self,
        *,
        workspace_id: str,
        agent_id: str,
        thread_id: str,
        event_id: str,
        text: str,
        token_estimate: int | None = None,
        now: datetime | None = None,
    ) -> DispatchOutcome:
        """Dispatch call site 1: @agent mention in a channel or DM."""
        return await self._guarded_dispatch(
            kind=DISPATCH_MENTION,
            workspace_id=workspace_id,
            agent_id=agent_id,
            thread_id=thread_id,
            event_id=event_id,
            payload={"text": text},
            token_estimate=token_estimate,
            now=now,
        )

    async def dispatch_thread_reply(
        self,
        *,
        workspace_id: str,
        agent_id: str,
        thread_id: str,
        event_id: str,
        text: str,
        token_estimate: int | None = None,
        now: datetime | None = None,
    ) -> DispatchOutcome:
        """Dispatch call site 2: follow-up reply inside an existing thread."""
        return await self._guarded_dispatch(
            kind=DISPATCH_THREAD_REPLY,
            workspace_id=workspace_id,
            agent_id=agent_id,
            thread_id=thread_id,
            event_id=event_id,
            payload={"text": text},
            token_estimate=token_estimate,
            now=now,
        )

    async def dispatch_slash_command(
        self,
        *,
        workspace_id: str,
        agent_id: str,
        thread_id: str,
        event_id: str,
        command: str,
        text: str,
        token_estimate: int | None = None,
        now: datetime | None = None,
    ) -> DispatchOutcome:
        """Dispatch call site 3: slash-command invocation."""
        return await self._guarded_dispatch(
            kind=DISPATCH_SLASH_COMMAND,
            workspace_id=workspace_id,
            agent_id=agent_id,
            thread_id=thread_id,
            event_id=event_id,
            payload={"command": command, "text": text},
            token_estimate=token_estimate,
            now=now,
        )

    async def dispatch_reaction(
        self,
        *,
        workspace_id: str,
        agent_id: str,
        thread_id: str,
        event_id: str,
        reaction: str,
        token_estimate: int | None = None,
        now: datetime | None = None,
    ) -> DispatchOutcome:
        """Dispatch call site 4: reaction_added trigger."""
        return await self._guarded_dispatch(
            kind=DISPATCH_REACTION,
            workspace_id=workspace_id,
            agent_id=agent_id,
            thread_id=thread_id,
            event_id=event_id,
            payload={"reaction": reaction},
            token_estimate=token_estimate,
            now=now,
        )

    async def dispatch_app_home(
        self,
        *,
        workspace_id: str,
        agent_id: str,
        thread_id: str,
        event_id: str,
        user_id: str,
        token_estimate: int | None = None,
        now: datetime | None = None,
    ) -> DispatchOutcome:
        """Dispatch call site 5: App Home opened / refreshed."""
        return await self._guarded_dispatch(
            kind=DISPATCH_APP_HOME,
            workspace_id=workspace_id,
            agent_id=agent_id,
            thread_id=thread_id,
            event_id=event_id,
            payload={"user_id": user_id},
            token_estimate=token_estimate,
            now=now,
        )

    async def _guarded_dispatch(
        self,
        *,
        kind: str,
        workspace_id: str,
        agent_id: str,
        thread_id: str,
        event_id: str,
        payload: dict[str, Any],
        token_estimate: int | None,
        now: datetime | None,
    ) -> DispatchOutcome:
        cost = estimate_dispatch_cost(kind, token_estimate=token_estimate)
        idempotency_key = derive_slack_hub_idempotency_key(
            workspace_id=workspace_id,
            thread_id=thread_id,
            agent_id=agent_id,
            event_id=event_id,
            kind=kind,
            payload=payload,
        )
        # Limiter runs first. On SlackHubLimitExceeded the handler must not run.
        limit = await self._limiter.check_and_consume(
            DispatchLimitRequest(
                workspace_id=workspace_id,
                agent_id=agent_id,
                thread_id=thread_id,
                cost_credits=cost,
                now=now or datetime.now(UTC),
            )
        )
        result = await self._handler(
            {
                "kind": kind,
                "workspace_id": workspace_id,
                "agent_id": agent_id,
                "thread_id": thread_id,
                "event_id": event_id,
                "idempotency_key": idempotency_key,
                "payload": payload,
                "cost_credits": str(cost),
                "limit_turn_count": limit.turn_count,
            }
        )
        self._executed.append(kind)
        return DispatchOutcome(
            kind=kind,
            idempotency_key=idempotency_key,
            limit=limit,
            result=result,
        )


async def _default_handler(event: dict[str, Any]) -> dict[str, Any]:
    """Echo handler for tests; production injects a real Slack/agent runner."""
    return {"ok": True, "echo_kind": event["kind"], "event_id": event["event_id"]}


__all__ = [
    "DispatchOutcome",
    "SlackHubCoordinator",
]
