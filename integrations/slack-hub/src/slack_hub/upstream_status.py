"""Fixture-friendly upstream status lookup path for Slack hub dispatches.

Mirrors the gateway reconciliation contract shape without claiming the
gateway verifies signed agent origin before permit evaluation (it does not
yet). Lookups are read-only; a miss leaves the attempt unresolved.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class SlackHubStatusQuery:
    """Identity of one Slack hub dispatch whose upstream fate is unknown."""

    dispatch_id: str
    idempotency_key: str
    workspace_id: str
    agent_id: str
    thread_id: str
    upstream_origin: str


@dataclass(frozen=True)
class SlackHubStatusAnswer:
    """Authoritative upstream answer for one hub dispatch."""

    delivered: bool
    result_payload: dict[str, Any] | None = None
    receipt_id: str | None = None


SlackHubStatusLookup = Callable[[SlackHubStatusQuery], Awaitable[SlackHubStatusAnswer | None]]

_REGISTERED: dict[str, SlackHubStatusLookup] = {}


def register_slack_hub_status_lookup(
    upstream_origin: str,
    lookup: SlackHubStatusLookup,
) -> None:
    """Register a read-only status lookup for one upstream origin."""
    _REGISTERED[upstream_origin] = lookup


def clear_slack_hub_status_lookups() -> None:
    """Drop all registered lookups (tests only)."""
    _REGISTERED.clear()


async def lookup_slack_hub_status(
    query: SlackHubStatusQuery,
) -> SlackHubStatusAnswer | None:
    """Run the registered lookup for ``query.upstream_origin``, if any.

    Returns None when no lookup is registered or the lookup returns None.
    Exceptions propagate to the caller so benches and tests can measure the
    path without swallowing failures.
    """
    lookup = _REGISTERED.get(query.upstream_origin)
    if lookup is None:
        return None
    return await lookup(query)


async def fixture_memory_status_lookup(
    query: SlackHubStatusQuery,
    *,
    store: dict[str, SlackHubStatusAnswer],
) -> SlackHubStatusAnswer | None:
    """In-memory fixture lookup used by micro-benchmarks and unit tests."""
    return store.get(query.dispatch_id)
