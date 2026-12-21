"""Limiter protocol used by the dispatcher.

``load_limiter`` selects ``perf`` (default), ``fixture``, or a dotted class
path. ``perf`` constructs ``SlackHubLimiter`` with the app session factory and
a config mapped from ``HubSettings``. Only local environments may use the fallback.
If that module cannot be imported in development,
``load_limiter`` logs ``limiter_fallback_fixture`` and uses ``FixtureLimiter``.
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Protocol, runtime_checkable

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from slack_hub.clock import Clock, SystemClock
from slack_hub.config import SlackHubLimiterConfig, load_limiter_config
from slack_hub.settings import HubSettings

log = structlog.get_logger(__name__)


class LimitKind(StrEnum):
    TURN = "turn"
    TIME = "time"
    RATE = "rate"
    BUDGET = "budget"


@dataclass(frozen=True)
class LimitRequest:
    org_id: str
    bot_id: str
    task_id: str
    thread_key: str
    cost_credits: Decimal
    now: datetime | None = None


@dataclass(frozen=True)
class LimitDecision:
    allowed: bool
    kind: LimitKind | None
    reason_code: str | None
    retry_after_seconds: float | None
    snapshot: dict[str, object]


@runtime_checkable
class Limiter(Protocol):
    async def check_and_consume(self, req: LimitRequest) -> LimitDecision:
        """Reserve capacity or return a denial. Denials do not consume."""


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class _ThreadWindow:
    def __init__(self) -> None:
        self.turns = 0
        self.started: datetime | None = None
        self.spent = Decimal("0")


class FixtureLimiter:
    """In-memory turn, wall-clock, per-org rate window, and budget limiter."""

    def __init__(
        self,
        *,
        max_turns: int = 20,
        max_wall_seconds: int = 3600,
        rate_per_minute: int = 30,
        default_budget: Decimal = Decimal("1000"),
        clock: Clock | None = None,
    ) -> None:
        self.max_turns = max_turns
        self.max_wall_seconds = max_wall_seconds
        self.rate_per_minute = rate_per_minute
        self.default_budget = default_budget
        self.clock = clock or SystemClock()
        self._threads: dict[str, _ThreadWindow] = {}
        self._rates: dict[tuple[str, str, datetime], int] = {}
        self._ceilings: dict[str, tuple[Decimal, int, datetime | None]] = {}

    def set_task_ceiling(
        self,
        task_id: str,
        *,
        budget: Decimal,
        max_turns: int,
        deadline_at: datetime | None,
    ) -> None:
        self._ceilings[task_id] = (budget, max_turns, deadline_at)

    def _window_start(self, now: datetime) -> datetime:
        epoch = datetime(1970, 1, 1, tzinfo=UTC)
        elapsed = int((now - epoch).total_seconds())
        aligned = elapsed - (elapsed % 60)
        return epoch + timedelta(seconds=aligned)

    async def check_and_consume(self, req: LimitRequest) -> LimitDecision:
        now = _as_utc(req.now or self.clock.now())
        budget, max_turns, deadline = self._ceilings.get(
            req.task_id,
            (self.default_budget, self.max_turns, None),
        )
        window = self._threads.get(req.thread_key) or _ThreadWindow()
        window_start = self._window_start(now)
        rate_key = (req.org_id, req.bot_id, window_start)
        rate_count = self._rates.get(rate_key, 0)

        if rate_count >= self.rate_per_minute:
            retry = 60 - (now - window_start).total_seconds()
            return LimitDecision(
                False,
                LimitKind.RATE,
                "rate_limited",
                max(retry, 0.0),
                {"rate_count": rate_count, "rate_limit": self.rate_per_minute},
            )
        if window.turns >= max_turns:
            return LimitDecision(
                False,
                LimitKind.TURN,
                "turn_limit_exceeded",
                None,
                {"turn_count": window.turns, "max_turns": max_turns},
            )
        if deadline is not None and now > _as_utc(deadline):
            return LimitDecision(
                False,
                LimitKind.TIME,
                "deadline_exceeded",
                None,
                {"deadline_at": _as_utc(deadline).isoformat()},
            )
        if window.started is not None:
            elapsed = (now - window.started).total_seconds()
            if elapsed > self.max_wall_seconds:
                return LimitDecision(
                    False,
                    LimitKind.TIME,
                    "deadline_exceeded",
                    None,
                    {"elapsed": elapsed, "max_wall_seconds": self.max_wall_seconds},
                )
        cost = Decimal(req.cost_credits)
        if window.spent + cost > budget:
            return LimitDecision(
                False,
                LimitKind.BUDGET,
                "budget_exceeded",
                None,
                {"spent": format(window.spent, "f"), "budget": format(budget, "f")},
            )

        window.turns += 1
        if window.started is None:
            window.started = now
        window.spent += cost
        self._threads[req.thread_key] = window
        self._rates[rate_key] = rate_count + 1
        return LimitDecision(
            True,
            None,
            None,
            None,
            {
                "turn_count": window.turns,
                "spent_credits": format(window.spent, "f"),
                "rate_count": rate_count + 1,
            },
        )


def limiter_config_from_settings(settings: HubSettings) -> SlackHubLimiterConfig:
    """Map hub settings onto the Postgres limiter config."""
    # Per-task credits are already enforced by policy. Never initialize
    # the agent's shared lifetime ceiling with a single task's allowance.
    return load_limiter_config(
        SlackHubLimiterConfig(
            max_turns=settings.hub_default_max_turns,
            max_wall_seconds=settings.hub_default_deadline_seconds,
            rate_limit=settings.hub_rate_per_minute,
        )
    )


def _import_module(name: str):
    return importlib.import_module(name)


class PerfLimiterAdapter:
    """Map hub limit requests onto ``slack_hub.limiter.SlackHubLimiter``."""

    def __init__(self, settings: HubSettings, session_factory: object) -> None:
        if session_factory is None:
            raise TypeError("session_factory is required")
        limiter_mod = _import_module("slack_hub.limiter")
        errors_mod = _import_module("slack_hub.errors")
        self._request_cls = limiter_mod.DispatchLimitRequest
        self._impl = limiter_mod.SlackHubLimiter(
            session_factory,
            limiter_config_from_settings(settings),
        )
        self._errors = errors_mod

    async def check_and_consume(
        self, req: LimitRequest, *, session: AsyncSession | None = None
    ) -> LimitDecision:
        request = self._request_cls(
            workspace_id=req.org_id,
            agent_id=req.bot_id,
            thread_id=req.thread_key,
            cost_credits=req.cost_credits,
            now=req.now,
        )
        try:
            if session is None:
                result = await self._impl.check_and_consume(request)
            else:
                result = await self._impl.check_and_consume(request, session=session)
        except self._errors.TurnsLimitExceeded as exc:
            return _denied(LimitKind.TURN, "turn_limit_exceeded", None, exc)
        except self._errors.WallTimeLimitExceeded as exc:
            return _denied(LimitKind.TIME, "deadline_exceeded", None, exc)
        except self._errors.RateLimitExceeded as exc:
            return _denied(
                LimitKind.RATE,
                "rate_limited",
                float(exc.retry_after_seconds),
                exc,
            )
        except self._errors.BudgetLimitExceeded as exc:
            return _denied(LimitKind.BUDGET, "budget_exceeded", None, exc)
        snapshot = {
            "turn_count": result.turn_count,
            "rate_count": result.rate_count,
            "spent_credits": str(result.spent_credits),
            "max_credits": str(result.max_credits),
        }
        return LimitDecision(True, None, None, None, snapshot)


def _denied(kind: LimitKind, reason: str, retry: float | None, exc: BaseException) -> LimitDecision:
    return LimitDecision(
        False,
        kind,
        reason,
        retry,
        {"detail": str(exc), "kind": kind.value},
    )


def _fixture_from_settings(settings: HubSettings, clock: Clock | None) -> FixtureLimiter:
    return FixtureLimiter(
        max_turns=settings.hub_default_max_turns,
        max_wall_seconds=settings.hub_default_deadline_seconds,
        rate_per_minute=settings.hub_rate_per_minute,
        default_budget=settings.hub_default_budget_credits,
        clock=clock,
    )


def _load_dotted(path: str, settings: HubSettings, clock: Clock | None) -> Limiter:
    module_name, _, attr = path.rpartition(".")
    if not module_name:
        raise ImportError(f"HUB_LIMITER dotted path is missing a module: {path}")
    module = _import_module(module_name)
    obj = getattr(module, attr)
    if isinstance(obj, type):
        try:
            obj = obj(settings=settings, clock=clock)
        except TypeError:
            obj = obj()
    if not isinstance(obj, Limiter):
        raise TypeError("HUB_LIMITER must implement check_and_consume")
    return obj


def load_limiter(
    settings: HubSettings,
    *,
    clock: Clock | None = None,
    session_factory: object | None = None,
) -> Limiter:
    """Select perf, fixture, or a dotted class path.

    Default ``perf`` uses ``SlackHubLimiter`` on ``session_factory``. Only local
    environments may fall back to the fixture limiter.
    """
    choice = (settings.hub_limiter or "perf").strip()
    if choice == "fixture":
        if settings.hub_env == "production":
            raise RuntimeError("production rejects the in-memory fixture limiter")
        return _fixture_from_settings(settings, clock)
    if choice == "perf":
        try:
            return PerfLimiterAdapter(settings, session_factory)
        except ModuleNotFoundError:
            if settings.hub_env == "production":
                raise RuntimeError("production rejects the in-memory fixture limiter") from None
            log.warning("limiter_fallback_fixture")
            return _fixture_from_settings(settings, clock)
    limiter = _load_dotted(choice, settings, clock)
    if settings.hub_env == "production" and isinstance(limiter, FixtureLimiter):
        raise RuntimeError("production rejects the in-memory fixture limiter")
    return limiter
