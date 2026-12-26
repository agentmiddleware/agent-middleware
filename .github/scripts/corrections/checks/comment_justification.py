"""Flag comments that justify skipping a fix, and bare lint suppressions.

FR7: warn on workaround / hack / temporary / for now / TODO without an issue
link, and on noqa / type: ignore / ruff: noqa without a linked issue.
Not a blanket comment ban.
"""

from __future__ import annotations

import re
from pathlib import Path

from .types import Violation

RULE_ID = "amw-comment-justification"
ROOT_CAUSE = (
    "A comment justifies skipping a real fix, or a lint/type suppression has no "
    "linked issue, so the debt can hide forever."
)
FIX = (
    "Either fix the root cause, or keep the deferral and attach an issue/PR link "
    "(for example `#123` or a full GitHub URL) on the same line. Do not add another "
    "prose excuse."
)

JUSTIFICATION_RE = re.compile(
    r"\b(workaround|hack|temporary|for now|FIXME|XXX)\b",
    re.IGNORECASE,
)
TODO_RE = re.compile(r"\bTODO\b")
SUPPRESSION_RE = re.compile(
    r"(#\s*noqa\b|#\s*type:\s*ignore\b|#\s*ruff:\s*noqa\b|#\s*pylint:\s*disable\b)",
    re.IGNORECASE,
)
ISSUE_LINK_RE = re.compile(
    r"(#\d+|https?://github\.com/[^\s]+/(issues|pull)/\d+|"
    r"\b(?:SEL|AMA|AMW)-\d+\b|\bPR\s*#\d+\b|\bissue\s*#\d+\b)",
    re.IGNORECASE,
)

# Product and test Python only. Scripts and generated trees are noisier.
SCAN_ROOTS = (
    "gateway/app",
    "gateway/tests",
    "sdk/python/amw_sdk",
    "sdk/python/tests",
    "integrations",
)


def _python_files(repo_root: Path) -> list[Path]:
    files: list[Path] = []
    for rel in SCAN_ROOTS:
        root = repo_root / rel
        if not root.exists():
            continue
        files.extend(sorted(root.rglob("*.py")))
    return [p for p in files if p.is_file() and "node_modules" not in p.parts]


def _is_comment_line(line: str) -> bool:
    stripped = line.lstrip()
    return stripped.startswith("#") or "#" in line


def find_violations(repo_root: Path) -> list[Violation]:
    violations: list[Violation] = []
    for path in _python_files(repo_root):
        rel = path.relative_to(repo_root).as_posix()
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for line_no, line in enumerate(text.splitlines(), start=1):
            # Comment lines, or code lines that carry an end-of-line suppression.
            if not _is_comment_line(line) and not SUPPRESSION_RE.search(line):
                continue
            has_link = bool(ISSUE_LINK_RE.search(line))
            reasons: list[str] = []
            if JUSTIFICATION_RE.search(line) and not has_link:
                reasons.append("justification word without an issue link")
            if TODO_RE.search(line) and not has_link:
                reasons.append("TODO without an issue link")
            if SUPPRESSION_RE.search(line) and not has_link:
                reasons.append("lint/type suppression without an issue link")
            if not reasons:
                continue
            violations.append(
                Violation(
                    rule_id=RULE_ID,
                    path=rel,
                    line=line_no,
                    message=f"{rel}:{line_no}: {', '.join(reasons)}",
                    root_cause=ROOT_CAUSE,
                    fix=FIX,
                )
            )
    return violations
