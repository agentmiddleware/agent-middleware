"""Regression gate: stable p95 is 2x, and the floor is only for near-zero baselines."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from slack_hub.bench import _check_regression


def _write_baseline(path: Path) -> None:
    path.write_text(
        json.dumps(
            {
                "paths": {
                    "idempotency_key_derivation": {"p95_ms": 0.015},
                    "upstream_status_lookup": {"p95_ms": 0.0002},
                    "limiter_check": {"p95_ms": 1.3},
                }
            }
        )
    )


def _report(limiter_p95: float, idem_p95: float = 0.02) -> dict:
    return {
        "paths": {
            "idempotency_key_derivation": {"p95_ms": idem_p95},
            "upstream_status_lookup": {"p95_ms": 0.0003},
            "limiter_check": {"p95_ms": limiter_p95},
        }
    }


def test_stable_limiter_p95_fails_above_2x(tmp_path: Path) -> None:
    baseline = tmp_path / "baseline.json"
    _write_baseline(baseline)
    _check_regression(_report(2.6), baseline)
    with pytest.raises(SystemExit, match="limiter_check"):
        _check_regression(_report(2.7), baseline)


def test_near_zero_path_uses_floor(tmp_path: Path) -> None:
    baseline = tmp_path / "baseline.json"
    _write_baseline(baseline)
    # 0.4 ms is far above 2x of 0.015 ms and still under the 0.5 ms floor.
    _check_regression(_report(1.3, idem_p95=0.4), baseline)
    with pytest.raises(SystemExit, match="idempotency_key_derivation"):
        _check_regression(_report(1.3, idem_p95=0.6), baseline)
