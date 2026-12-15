"""Slack hub interactivity target.

The host is never hardcoded. Callers pass SLACK_HUB_BASE_URL.
"""

from __future__ import annotations

import os

INTERACTIONS_METHOD = "POST"
INTERACTIONS_PATH = "/slack/interactions"


def interactions_url(base_url: str) -> str:
    """Join a configured base URL to the interactions path."""
    trimmed = base_url.strip().rstrip("/")
    if not trimmed:
        raise ValueError("SLACK_HUB_BASE_URL is required")
    return f"{trimmed}{INTERACTIONS_PATH}"


def interactions_url_from_env() -> str:
    """Read SLACK_HUB_BASE_URL and return the interactions URL."""
    return interactions_url(os.environ.get("SLACK_HUB_BASE_URL", ""))
