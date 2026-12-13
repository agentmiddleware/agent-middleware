#!/usr/bin/env python3
"""Report repeat violations, revert rate, and Proof coverage (FR11)."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

_SCRIPTS = Path(__file__).resolve().parent
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from checks import CHECKS, all_violations  # import after sys.path
from checks.proof_section import (
    _extract_proof_section,
    _is_agent_pr,
    _proof_is_empty,
)


def repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def load_baselines(path: Path) -> dict[str, int]:
    if not path.is_file():
        return {module.RULE_ID: 0 for module in CHECKS}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {str(k): int(v) for k, v in data.get("counts", {}).items()}


def gh_json(args: list[str]) -> object:
    env = os.environ.copy()
    try:
        out = subprocess.check_output(
            ["gh", *args],
            text=True,
            stderr=subprocess.PIPE,
            env=env,
        )
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        return {"_error": str(exc)}
    try:
        return json.loads(out) if out.strip() else None
    except json.JSONDecodeError:
        return {"_error": "invalid json", "_raw": out[:500]}


def week_buckets(merged: list[dict], revert_events: list[dict]) -> list[dict]:
    """Compute per-week revert rate for the last 8 weeks."""
    now = datetime.now(UTC)
    weeks: list[dict] = []
    for offset in range(7, -1, -1):
        end = now - timedelta(days=7 * offset)
        start = end - timedelta(days=7)
        merged_count = 0
        for pr in merged:
            merged_at = pr.get("mergedAt")
            if not merged_at:
                continue
            when = datetime.fromisoformat(merged_at)
            if start <= when < end:
                merged_count += 1
        reverted_count = 0
        for event in revert_events:
            when = datetime.fromisoformat(event["date"])
            if start <= when < end:
                reverted_count += 1
        rate = (reverted_count / merged_count) if merged_count else 0.0
        weeks.append(
            {
                "week_ending": end.strftime("%Y-%m-%d"),
                "merged_prs": merged_count,
                "revert_commits": reverted_count,
                "revert_rate": round(rate, 4),
            }
        )
    return weeks


def find_revert_events(repo: Path) -> list[dict]:
    """Commits whose subject is a git revert (`Revert \"...\"`)."""
    import re

    try:
        log = subprocess.check_output(
            [
                "git",
                "-C",
                str(repo),
                "log",
                "--format=%H%x09%aI%x09%s",
                "-E",
                "--grep",
                r'^Revert "',
            ],
            text=True,
        )
    except subprocess.CalledProcessError:
        return []
    events: list[dict] = []
    for line in log.splitlines():
        parts = line.split("\t", 2)
        if len(parts) != 3:
            continue
        sha, date, subject = parts
        if not re.match(r'^Revert "', subject):
            continue
        prs = [int(m.group(1)) for m in re.finditer(r"#(\d+)", subject)]
        events.append({"sha": sha, "date": date, "subject": subject, "pr_numbers": prs})
    return events


def proof_share(prs: list[dict]) -> dict:
    agent_prs = []
    with_proof = 0
    for pr in prs:
        title = pr.get("title") or ""
        branch = pr.get("headRefName") or ""
        if not _is_agent_pr(branch, title):
            continue
        agent_prs.append(pr)
        body = pr.get("body") or ""
        if not _proof_is_empty(_extract_proof_section(body)):
            with_proof += 1
    total = len(agent_prs)
    return {
        "agent_prs_sampled": total,
        "agent_prs_with_proof": with_proof,
        "proof_share": round((with_proof / total), 4) if total else None,
        "note": (
            "Proof section was added with the correction-to-check loop; "
            "historical PRs are expected to score near zero until agents adopt it."
        ),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, default=None)
    parser.add_argument(
        "--baselines",
        type=Path,
        default=None,
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Optional path to write the JSON report",
    )
    args = parser.parse_args(argv)
    root = args.repo_root or repo_root()
    baselines_path = args.baselines or (
        root / "docs" / "corrections" / "baselines.json"
    )
    baselines = load_baselines(baselines_path)

    counts: Counter[str] = Counter(v.rule_id for v in all_violations(root))
    for module in CHECKS:
        counts.setdefault(module.RULE_ID, 0)
    counts["amw-proof-section"] = counts.get("amw-proof-section", 0)

    repeat_vs_baseline = []
    for rule_id in sorted(set(baselines) | set(counts)):
        current = int(counts.get(rule_id, 0))
        baseline = int(baselines.get(rule_id, 0))
        repeat_vs_baseline.append(
            {
                "rule_id": rule_id,
                "baseline": baseline,
                "current": current,
                "delta": current - baseline,
            }
        )

    merged_raw = gh_json(
        [
            "pr",
            "list",
            "--state",
            "merged",
            "--limit",
            "100",
            "--json",
            "number,title,mergedAt,body,headRefName",
        ]
    )
    if isinstance(merged_raw, list):
        merged = merged_raw
        merge_error = None
    else:
        merged = []
        merge_error = (
            merged_raw if isinstance(merged_raw, dict) else {"_error": "unavailable"}
        )

    # Prefer search with bodies for proof share; fall back to the list above.
    recent_for_proof = merged
    revert_events = find_revert_events(root)
    weeks = week_buckets(merged, revert_events) if merged else []

    report = {
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "repeat_violations_vs_baseline": repeat_vs_baseline,
        "revert_rate_by_week": weeks,
        "proof_share": proof_share(recent_for_proof),
        "revert_commits_detected": revert_events[:20],
        "errors": {"merged_pr_fetch": merge_error} if merge_error else {},
    }
    text = json.dumps(report, indent=2) + "\n"
    print(text)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
