#!/usr/bin/env python3
"""Run correction checks in warn-only or required mode (FR4/FR5).

Default: warn-only (exit 0). Emits GitHub annotations and a summary.
Set AMW_CORRECTION_CHECKS_REQUIRED=1 (or pass --required) to exit non-zero
when current counts exceed the committed baseline for any rule.

To flip a single rule to required after owner approval:
1. Add its RULE_ID to docs/corrections/required-rules.txt (one id per line)
2. Or set AMW_CORRECTION_REQUIRED_RULES=amw-no-em-dash,amw-layer-boundary
3. Keep the workflow job in CI; required mode fails only listed rules over baseline
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from pathlib import Path

_SCRIPTS = Path(__file__).resolve().parent
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from checks import CHECKS, all_violations  # import after sys.path


def repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def load_baselines(path: Path) -> dict[str, int]:
    if not path.is_file():
        return {module.RULE_ID: 0 for module in CHECKS}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {str(k): int(v) for k, v in data.get("counts", {}).items()}


def load_required_rules(root: Path) -> set[str]:
    env = os.environ.get("AMW_CORRECTION_REQUIRED_RULES", "").strip()
    rules: set[str] = set()
    if env:
        rules.update(part.strip() for part in env.split(",") if part.strip())
    path = root / "docs" / "corrections" / "required-rules.txt"
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            raw = line.split("#", 1)[0].strip()
            if raw:
                rules.add(raw)
    return rules


def emit_annotation(violation) -> None:
    # GitHub workflow command; keep the message on one line.
    file_part = f"file={violation.path}"
    line_part = f",line={violation.line}" if violation.line else ""
    text = (
        f"{violation.message} | ROOT CAUSE: {violation.root_cause} | FIX: {violation.fix}"
    ).replace("\n", " ")
    print(f"::warning {file_part}{line_part}::{text}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, default=None)
    parser.add_argument(
        "--baselines",
        type=Path,
        default=None,
        help="baselines.json path",
    )
    parser.add_argument(
        "--required",
        action="store_true",
        help="Fail when required rules exceed baseline (or all rules if none listed)",
    )
    parser.add_argument(
        "--max-print",
        type=int,
        default=50,
        help="Max violations to print per rule",
    )
    args = parser.parse_args(argv)
    root = args.repo_root or repo_root()
    baselines_path = args.baselines or (
        root / "docs" / "corrections" / "baselines.json"
    )
    baselines = load_baselines(baselines_path)
    required_mode = args.required or os.environ.get(
        "AMW_CORRECTION_CHECKS_REQUIRED", ""
    ).strip() in {"1", "true", "TRUE", "yes", "YES"}
    required_rules = load_required_rules(root)

    violations = all_violations(root)
    counts: Counter[str] = Counter(v.rule_id for v in violations)
    for module in CHECKS:
        counts.setdefault(module.RULE_ID, 0)

    print("AMW correction checks (warn-only unless required flags are set)")
    print(f"baselines: {baselines_path}")
    print(f"required_mode: {required_mode}")
    print(f"required_rules: {sorted(required_rules) or '(none listed)'}")
    print()

    over: list[str] = []
    for rule_id in sorted(counts):
        current = counts[rule_id]
        baseline = baselines.get(rule_id, 0)
        delta = current - baseline
        status = "OK"
        if delta > 0:
            status = f"NEW +{delta}"
            over.append(rule_id)
        elif delta < 0:
            status = f"BELOW_BASELINE {delta}"
        print(f"- {rule_id}: current={current} baseline={baseline} ({status})")

    print()
    printed: Counter[str] = Counter()
    for violation in violations:
        if printed[violation.rule_id] >= args.max_print:
            continue
        printed[violation.rule_id] += 1
        emit_annotation(violation)
        print(
            f"{violation.rule_id}: {violation.message}\n"
            f"  ROOT CAUSE: {violation.root_cause}\n"
            f"  FIX: {violation.fix}"
        )

    if not required_mode:
        print()
        print(
            "Warn-only: exiting 0. To require a rule after owner approval, see "
            "docs/corrections/candidates.md (How to flip a rule to required)."
        )
        return 0

    failing = [
        rule for rule in over if (not required_rules) or (rule in required_rules)
    ]
    if failing:
        print(
            f"::error::correction checks exceeded baseline for: {', '.join(failing)}",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
