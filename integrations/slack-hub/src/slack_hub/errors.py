"""Typed over-limit errors for Slack hub dispatch rejection."""

from __future__ import annotations


class SlackHubLimitExceeded(Exception):
    """Base typed rejection when a dispatch would exceed a hub limit.

    Raised before the dispatch body runs. Callers must not execute the
    agent turn after catching this (or any subclass).
    
    HTTP responses should return 429 with Retry-After header set to
    retry_after_seconds.
    """

    limit: str
    retry_after_seconds: int

    def __init__(
        self,
        *,
        limit: str,
        detail: str,
        workspace_id: str,
        agent_id: str,
        thread_id: str,
        retry_after_seconds: int = 60,
    ) -> None:
        self.limit = limit
        self.detail = detail
        self.workspace_id = workspace_id
        self.agent_id = agent_id
        self.thread_id = thread_id
        self.retry_after_seconds = retry_after_seconds
        super().__init__(
            f"slack_hub_{limit}_exceeded: {detail} "
            f"(workspace={workspace_id} agent={agent_id} thread={thread_id})"
        )


class TurnsLimitExceeded(SlackHubLimitExceeded):
    """Too many turns in this conversation/thread."""

    def __init__(
        self,
        *,
        detail: str,
        workspace_id: str,
        agent_id: str,
        thread_id: str,
        retry_after_seconds: int = 300,
    ) -> None:
        super().__init__(
            limit="turns",
            detail=detail,
            workspace_id=workspace_id,
            agent_id=agent_id,
            thread_id=thread_id,
            retry_after_seconds=retry_after_seconds,
        )


class WallTimeLimitExceeded(SlackHubLimitExceeded):
    """Dispatch chain exceeded max wall-clock elapsed time."""

    def __init__(
        self,
        *,
        detail: str,
        workspace_id: str,
        agent_id: str,
        thread_id: str,
        retry_after_seconds: int = 300,
    ) -> None:
        super().__init__(
            limit="wall_time",
            detail=detail,
            workspace_id=workspace_id,
            agent_id=agent_id,
            thread_id=thread_id,
            retry_after_seconds=retry_after_seconds,
        )


class RateLimitExceeded(SlackHubLimitExceeded):
    """Too many requests in the current rate window for agent/workspace."""

    def __init__(
        self,
        *,
        detail: str,
        workspace_id: str,
        agent_id: str,
        thread_id: str,
        retry_after_seconds: int = 60,
    ) -> None:
        super().__init__(
            limit="rate",
            detail=detail,
            workspace_id=workspace_id,
            agent_id=agent_id,
            thread_id=thread_id,
            retry_after_seconds=retry_after_seconds,
        )


class BudgetLimitExceeded(SlackHubLimitExceeded):
    """Agent credit/token budget would be exceeded by this dispatch."""

    def __init__(
        self,
        *,
        detail: str,
        workspace_id: str,
        agent_id: str,
        thread_id: str,
        retry_after_seconds: int = 300,
    ) -> None:
        super().__init__(
            limit="budget",
            detail=detail,
            workspace_id=workspace_id,
            agent_id=agent_id,
            thread_id=thread_id,
            retry_after_seconds=retry_after_seconds,
        )
