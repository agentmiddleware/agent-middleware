"""Limiter protocol used by the dispatcher.

``PerfLimiterAdapter`` talks to the performance branch's ``SlackHubLimiter``
when that module is importable. On this branch the module is absent, so
``load_limiter`` falls back to ``FixtureLimiter`` and logs
``limiter_fallback_fixture``.

# TODO(perf-limiter): run against real SlackHubLimiter after merge.
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Protocol

import structlog

from slack_hub.clock import Clock, SystemClock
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


class PerfLimiterAdapter:
    """Map hub limit requests onto ``slack_hub.limiter.SlackHubLimiter``.

    The performance module is imported lazily so this branch imports cleanly
    when that file is not present.

    # TODO(consolidate after #454)
    This adapter reaches Performance's limiter through lazy import with a
    fixture fallback when the module is not present. After PR #454 merges,
    this adapter and FixtureLimiter can be consolidated.
    """

    def __init__(self, settings: HubSettings) -> None:
        limiter_mod = importlib.import_module("slack_hub.limiter")
        errors_mod = importlib.import_module("slack_hub.errors")
        self._request_cls = limiter_mod.DispatchLimitRequest
        self._limiter = limiter_mod.SlackHubLimiter  # constructed by the caller pattern below
        # The perf class needs a session factory. When tests inject a fake
        # module, SlackHubLimiter may be a simple stand-in that ignores args.
        try:
            self._impl = limiter_mod.SlackHubLimiter()
        except TypeError:
            self._impl = limiter_mod.SlackHubLimiter(None)
        self._errors = errors_mod
        self._settings = settings
        del self._limiter

    async def check_and_consume(self, req: LimitRequest) -> LimitDecision:
        request = self._request_cls(
            workspace_id=req.org_id,
            agent_id=req.bot_id,
            thread_id=req.thread_key,
            cost_credits=req.cost_credits,
            now=req.now,
        )
        try:
            result = await self._impl.check_and_consume(request)
        except self._errors.TurnsLimitExceeded as exc:
            return _denied(LimitKind.TURN, "turn_limit_exceeded", None, exc)
        except self._errors.WallTimeLimitExceeded as exc:
            return _denied(LimitKind.TIME, "deadline_exceeded", None, exc)
        except self._errors.RateLimitExceeded as exc:
            retry = float(self._settings.hub_rate_per_minute and 60)
            return _denied(LimitKind.RATE, "rate_limited", retry, exc)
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
    module = importlib.import_module(module_name)
    obj = getattr(module, attr)
    if isinstance(obj, type):
        try:
            return obj(settings=settings, clock=clock)  # type: ignore[no-any-return]
        except TypeError:
            return obj()  # type: ignore[no-any-return]
    return obj  # type: ignore[no-any-return]


def load_limiter(settings: HubSettings, *, clock: Clock | None = None) -> Limiter:
    """Select perf, fixture, or a dotted class path.

    Default ``perf`` uses the performance limiter when it imports, and the
    fixture limiter otherwise.
    """
    choice = (settings.hub_limiter or "perf").strip()
    if choice == "fixture":
        if settings.hub_env == "production":
            raise RuntimeError("production rejects the in-memory fixture limiter")
        return _fixture_from_settings(settings, clock)
    if choice == "perf":
        try:
            return PerfLimiterAdapter(settings)
        except ModuleNotFoundError:
            if settings.hub_env == "production":
                raise RuntimeError("production rejects the in-memory fixture limiter") from None
            log.warning("limiter_fallback_fixture")
            return _fixture_from_settings(settings, clock)
    return _load_dotted(choice, settings, clock)
