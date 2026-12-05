"""Fixture micro-benchmarks for Slack hub hot paths.

Measures:
  1. idempotency key derivation (``derive_slack_hub_idempotency_key``)
  2. upstream status lookup (in-memory fixture registry)
  3. limiter check (SQLite fixture with the real atomic SQL path)

Repo-native style matches ``gateway/scripts/awi_representation_benchmark.py``:
print JSON, optional ``--check`` shape validation, and ``--fail-on-regression``
against a recorded baseline (stable paths fail above 2x p95; near-zero
baselines use an absolute floor).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import platform
import statistics
import sys
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from slack_hub.config import SlackHubLimiterConfig
from slack_hub.idempotency import derive_slack_hub_idempotency_key
from slack_hub.limiter import DispatchLimitRequest, SlackHubLimiter
from slack_hub.upstream_status import (
    SlackHubStatusAnswer,
    SlackHubStatusQuery,
    clear_slack_hub_status_lookups,
    lookup_slack_hub_status,
    register_slack_hub_status_lookup,
)

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS slack_hub_thread_limits (
    workspace_id VARCHAR(64) NOT NULL,
    thread_id VARCHAR(128) NOT NULL,
    turn_count INTEGER NOT NULL DEFAULT 0,
    chain_started_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    PRIMARY KEY (workspace_id, thread_id)
);
CREATE TABLE IF NOT EXISTS slack_hub_rate_buckets (
    workspace_id VARCHAR(64) NOT NULL,
    agent_id VARCHAR(128) NOT NULL,
    window_start DATETIME NOT NULL,
    request_count INTEGER NOT NULL DEFAULT 0,
    updated_at DATETIME NOT NULL,
    PRIMARY KEY (workspace_id, agent_id, window_start)
);
CREATE TABLE IF NOT EXISTS slack_hub_agent_budgets (
    agent_id VARCHAR(128) NOT NULL,
    spent_credits NUMERIC(20, 8) NOT NULL DEFAULT 0,
    max_credits NUMERIC(20, 8) NOT NULL,
    updated_at DATETIME NOT NULL,
    PRIMARY KEY (agent_id)
);
"""

DEFAULT_BASELINE_PATH = Path(__file__).resolve().parents[2] / "bench_baseline.json"
DEFAULT_ITERATIONS = 200
WARMUP = 20


def _percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    rank = (pct / 100.0) * (len(sorted_values) - 1)
    low = int(rank)
    high = min(low + 1, len(sorted_values) - 1)
    weight = rank - low
    return sorted_values[low] * (1.0 - weight) + sorted_values[high] * weight


def _summarize(samples_ms: list[float]) -> dict[str, float]:
    ordered = sorted(samples_ms)
    return {
        "n": float(len(ordered)),
        "mean_ms": statistics.fmean(ordered) if ordered else 0.0,
        "p50_ms": _percentile(ordered, 50),
        "p95_ms": _percentile(ordered, 95),
        "p99_ms": _percentile(ordered, 99),
    }


async def _bench_idempotency(iterations: int) -> dict[str, float]:
    samples: list[float] = []
    for i in range(WARMUP + iterations):
        start = time.perf_counter()
        derive_slack_hub_idempotency_key(
            workspace_id="T_BENCH",
            thread_id="thread-bench",
            agent_id="agent-bench",
            event_id=f"evt-{i}",
            kind="mention",
            payload={"text": "benchmark"},
        )
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        if i >= WARMUP:
            samples.append(elapsed_ms)
    return _summarize(samples)


async def _bench_upstream_status(iterations: int) -> dict[str, float]:
    clear_slack_hub_status_lookups()
    store = {
        "dispatch-bench": SlackHubStatusAnswer(
            delivered=True,
            result_payload={"ok": True},
            receipt_id="receipt-bench-1",
        )
    }

    async def _lookup(query: SlackHubStatusQuery) -> SlackHubStatusAnswer | None:
        return store.get(query.dispatch_id)

    register_slack_hub_status_lookup("https://slack-hub.example", _lookup)
    query = SlackHubStatusQuery(
        dispatch_id="dispatch-bench",
        idempotency_key="amwk1_bench",
        workspace_id="T_BENCH",
        agent_id="agent-bench",
        thread_id="thread-bench",
        upstream_origin="https://slack-hub.example",
    )
    samples: list[float] = []
    try:
        for i in range(WARMUP + iterations):
            start = time.perf_counter()
            await lookup_slack_hub_status(query)
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            if i >= WARMUP:
                samples.append(elapsed_ms)
    finally:
        clear_slack_hub_status_lookups()
    return _summarize(samples)


async def _bench_limiter_check(iterations: int) -> dict[str, float]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with engine.begin() as conn:
        for statement in _SCHEMA_SQL.strip().split(";"):
            stmt = statement.strip()
            if stmt:
                await conn.exec_driver_sql(stmt)

    config = SlackHubLimiterConfig(
        max_turns=10_000_000,
        max_wall_seconds=10_000_000,
        rate_limit=10_000_000,
        rate_window_seconds=3600,
        default_budget_credits=1_000_000_000.0,
    )
    limiter = SlackHubLimiter(session_factory, config=config)
    samples: list[float] = []
    try:
        for i in range(WARMUP + iterations):
            request = DispatchLimitRequest(
                workspace_id="T_BENCH",
                agent_id="agent-bench",
                thread_id=f"thread-{i}",
                cost_credits=Decimal(1),
            )
            start = time.perf_counter()
            await limiter.check_and_consume(request)
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            if i >= WARMUP:
                samples.append(elapsed_ms)
    finally:
        await engine.dispose()
    return _summarize(samples)


def _merge_path_stats(trials: list[dict[str, float]]) -> dict[str, float]:
    """Keep the worst (highest) latency across trials for a stable baseline."""
    if not trials:
        return _summarize([])
    return {
        "n": trials[0]["n"],
        "mean_ms": max(t["mean_ms"] for t in trials),
        "p50_ms": max(t["p50_ms"] for t in trials),
        "p95_ms": max(t["p95_ms"] for t in trials),
        "p99_ms": max(t["p99_ms"] for t in trials),
    }


async def run_benchmark(
    iterations: int = DEFAULT_ITERATIONS,
    *,
    trials: int = 1,
) -> dict[str, Any]:
    """Run fixture micro-benchmarks and return a JSON-serializable report."""
    idem_trials = [await _bench_idempotency(iterations) for _ in range(trials)]
    status_trials = [await _bench_upstream_status(iterations) for _ in range(trials)]
    limiter_trials = [await _bench_limiter_check(iterations) for _ in range(trials)]
    return {
        "benchmark": "slack-hub-micro-v1",
        "iterations": iterations,
        "warmup": WARMUP,
        "trials": trials,
        "machine": {
            "platform": platform.platform(),
            "python": sys.version.split()[0],
            "implementation": platform.python_implementation(),
            "machine": platform.machine(),
        },
        "paths": {
            "idempotency_key_derivation": _merge_path_stats(idem_trials),
            "upstream_status_lookup": _merge_path_stats(status_trials),
            "limiter_check": _merge_path_stats(limiter_trials),
        },
    }


def _validate(report: dict[str, Any]) -> None:
    required = {
        "idempotency_key_derivation",
        "upstream_status_lookup",
        "limiter_check",
    }
    paths = report.get("paths") or {}
    missing = sorted(required - set(paths))
    if missing:
        raise SystemExit(f"missing benchmark paths: {missing}")
    for name, stats in paths.items():
        for key in ("p50_ms", "p95_ms", "p99_ms", "mean_ms", "n"):
            if key not in stats:
                raise SystemExit(f"{name} missing {key}")
            if float(stats[key]) < 0:
                raise SystemExit(f"{name}.{key} is negative")


# Baselines below this are timer noise. Stable measurements use a strict 2x gate.
_NEAR_ZERO_P95_MS = 0.05
_ABS_FLOOR_MS = {
    "idempotency_key_derivation": 0.5,
    "upstream_status_lookup": 0.5,
    "limiter_check": 3.0,
}


def _p95_threshold(name: str, base_p95: float) -> float:
    """2x for a stable baseline. The floor applies only when the baseline is near zero."""
    doubled = base_p95 * 2.0
    if base_p95 < _NEAR_ZERO_P95_MS:
        return max(doubled, _ABS_FLOOR_MS.get(name, 1.0))
    return doubled


def _check_regression(report: dict[str, Any], baseline_path: Path) -> None:
    if not baseline_path.is_file():
        raise SystemExit(f"baseline not found: {baseline_path}")
    baseline = json.loads(baseline_path.read_text())
    failures: list[str] = []
    for name, stats in report["paths"].items():
        base = (baseline.get("paths") or {}).get(name) or {}
        base_p95 = float(base.get("p95_ms", 0.0))
        if base_p95 <= 0:
            continue
        actual_p95 = float(stats["p95_ms"])
        threshold = _p95_threshold(name, base_p95)
        if actual_p95 > threshold:
            failures.append(
                f"{name}: p95_ms {actual_p95:.4f} > threshold {threshold:.4f} "
                f"(baseline {base_p95:.4f})"
            )
    if failures:
        raise SystemExit("regression above the p95 gate:\n" + "\n".join(failures))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iterations", type=int, default=DEFAULT_ITERATIONS)
    parser.add_argument(
        "--trials",
        type=int,
        default=1,
        help="repeat each path this many times; report keeps the worst p95",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="validate report shape without writing a baseline",
    )
    parser.add_argument(
        "--write-baseline",
        type=Path,
        default=None,
        help="write the measured report to this baseline JSON path",
    )
    parser.add_argument(
        "--fail-on-regression",
        action="store_true",
        help="exit non-zero when a stable path p95 exceeds 2x the baseline",
    )
    parser.add_argument(
        "--baseline",
        type=Path,
        default=DEFAULT_BASELINE_PATH,
        help="baseline JSON for --fail-on-regression",
    )
    args = parser.parse_args(argv)

    write_trials = max(args.trials, 3 if args.write_baseline is not None else 1)
    report = asyncio.run(run_benchmark(args.iterations, trials=write_trials))
    if args.check:
        _validate(report)
    if args.write_baseline is not None:
        args.write_baseline.parent.mkdir(parents=True, exist_ok=True)
        args.write_baseline.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    if args.fail_on_regression:
        _validate(report)
        _check_regression(report, args.baseline)
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
