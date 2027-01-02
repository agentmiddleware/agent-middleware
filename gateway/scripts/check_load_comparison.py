#!/usr/bin/env python3
"""Validate a PostgreSQL load-comparison candidate against an approved reference.

Exit codes:
  0  candidate is comparable, correct, and within release limits
  1  validation failed
  2  usage or I/O error

Reports must contain no credentials, raw keys, or tool payloads. This checker
only reads the JSON summary fields defined in ``load_comparison.py``.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Compare a candidate PostgreSQL load report to an approved "
            "same-machine reference."
        )
    )
    parser.add_argument(
        "--candidate",
        required=True,
        type=Path,
        help="Path to the candidate report JSON",
    )
    parser.add_argument(
        "--reference",
        required=True,
        type=Path,
        help="Path to the approved reference report JSON",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable findings on stdout",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    scripts_dir = Path(__file__).resolve().parent
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    from load_comparison import (
        P95_CEILING_RATIO,
        THROUGHPUT_FLOOR_RATIO,
        compare_reports,
        load_report,
    )

    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        candidate = load_report(args.candidate)
        reference = load_report(args.reference)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"check_load_comparison: failed to read reports: {exc}", file=sys.stderr)
        return 2

    findings = compare_reports(candidate, reference)
    if args.json:
        print(
            json.dumps(
                {
                    "ok": not findings,
                    "throughput_floor_ratio": THROUGHPUT_FLOOR_RATIO,
                    "p95_ceiling_ratio": P95_CEILING_RATIO,
                    "findings": [
                        {"code": item.code, "detail": item.detail} for item in findings
                    ],
                },
                indent=2,
                sort_keys=True,
            )
        )
    elif findings:
        print("check_load_comparison: FAIL")
        for item in findings:
            print(f"  [{item.code}] {item.detail}")
    else:
        print("check_load_comparison: PASS")
        print(
            f"  gates: throughput>={THROUGHPUT_FLOOR_RATIO:.0%} reference median, "
            f"p95<={P95_CEILING_RATIO:.0%} reference median; "
            "direct overhead reported separately"
        )
    return 0 if not findings else 1


if __name__ == "__main__":
    raise SystemExit(main())
