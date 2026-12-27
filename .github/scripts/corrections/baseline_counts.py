#!/usr/bin/env python3
"""Count current violations per rule and write baselines (FR3)."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

_SCRIPTS = Path(__file__).resolve().parent
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from checks import CHECKS, all_violations


def repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def count_by_rule(repo: Path) -> dict[str, int]:
    counts: Counter[str] = Counter()
    for module in CHECKS:
        counts[module.RULE_ID] = 0
    for violation in all_violations(repo):
        counts[violation.rule_id] += 1
    # proof-section depends on PR env; baseline is 0 for the tree scan.
    counts["amw-proof-section"] = 0
    return dict(sorted(counts.items()))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--write",
        type=Path,
        default=None,
        help="Write baselines JSON (default: docs/corrections/baselines.json)",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=None,
    )
    args = parser.parse_args(argv)
    root = args.repo_root or repo_root()
    counts = count_by_rule(root)
    payload = {
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "repo": "agentmiddleware/agent-middleware",
        "counts": counts,
        "notes": {
            "amw-proof-section": (
                "Tree baseline is always 0; the check runs against the PR body in CI."
            ),
            "amw-layer-boundary": (
                "Includes relative imports such as "
                "gateway/app/services/demo_tenant.py -> app.routers.*"
            ),
        },
    }
    out = args.write or (root / "docs" / "corrections" / "baselines.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(payload, indent=2))
    print(f"Wrote {out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
