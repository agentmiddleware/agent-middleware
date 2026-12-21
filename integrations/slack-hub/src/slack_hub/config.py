"""Environment-backed Slack hub limiter configuration with safe defaults."""

from __future__ import annotations

import os
from dataclasses import dataclass
from math import isfinite


def _env_int(name: str, default: int, *, minimum: int = 1) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from exc
    if value < minimum:
        raise ValueError(f"{name} must be >= {minimum}, got {value}")
    return value


def _env_float(name: str, default: float, *, minimum: float = 0.0) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number, got {raw!r}") from exc
    if not isfinite(value) or value < minimum:
        raise ValueError(f"{name} must be finite and >= {minimum}, got {value}")
    return value


@dataclass(frozen=True)
class SlackHubLimiterConfig:
    """Per-dispatch ceilings for the Slack hub coordinator.

    Defaults are intentionally conservative so a missing env file does not
    open an unbounded dispatch path.
    """

    max_turns: int = 20
    max_wall_seconds: int = 600
    rate_limit: int = 60
    rate_window_seconds: int = 60
    default_budget_credits: float = 1000.0


def load_limiter_config(
    defaults: SlackHubLimiterConfig | None = None,
) -> SlackHubLimiterConfig:
    """Explicit limiter settings override the coordinator defaults."""
    defaults = defaults or SlackHubLimiterConfig()
    return SlackHubLimiterConfig(
        max_turns=_env_int("SLACK_HUB_MAX_TURNS", defaults.max_turns),
        max_wall_seconds=_env_int("SLACK_HUB_MAX_WALL_SECONDS", defaults.max_wall_seconds),
        rate_limit=_env_int("SLACK_HUB_RATE_LIMIT", defaults.rate_limit),
        rate_window_seconds=_env_int("SLACK_HUB_RATE_WINDOW_SECONDS", defaults.rate_window_seconds),
        default_budget_credits=_env_float(
            "SLACK_HUB_DEFAULT_BUDGET_CREDITS", defaults.default_budget_credits
        ),
    )
