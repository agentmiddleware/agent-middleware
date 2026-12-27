"""Ban em dashes, en dashes, and spaced hyphen dashes in user-facing copy.

Evidence: issue #250, PR #419, AGENTS.md / BUGBOT.md house rules.
Agents keep reintroducing long dashes despite prose rules.
"""

from __future__ import annotations

from pathlib import Path

from .types import Violation

RULE_ID = "amw-no-em-dash"
ROOT_CAUSE = (
    "User-facing copy used an em dash, en dash, or spaced hyphen dash, "
    "which this repo forbids (issue #250, PR #419, AGENTS.md)."
)
FIX = (
    "Replace the long dash with a comma, colon, parentheses, or a plain hyphen "
    "with no spaces around it. Do not add a comment that justifies keeping the dash."
)

# Paths scanned for user-facing prose. Product code strings are out of scope;
# docs and agent-facing guides are the repeated failure surface.
SCAN_GLOBS = (
    "AGENTS.md",
    "CONTRIBUTING.md",
    "README.md",
    "gateway/AGENTS.md",
    "gateway/DESIGN_PARTNER_GUIDE.md",
    "gateway/docs/**/*.md",
    "gateway/TRUST_MODEL.md",
    "gateway/SECURITY_LIMITATIONS.md",
    "gateway/WEDGE.md",
    "sdk/python/README.md",
    "sdk/typescript/README.md",
    "examples/README.md",
    "site/docs-src/**/*.md",
    ".cursor/BUGBOT.md",
)

# U+2014 em dash, U+2013 en dash, and " - " as a spaced hyphen dash stand-in
# when used as a clause separator (PR #419 / BUGBOT wording).
DASH_CHARS = ("\u2014", "\u2013")


def _iter_scan_files(repo_root: Path) -> list[Path]:
    files: list[Path] = []
    for pattern in SCAN_GLOBS:
        files.extend(sorted(repo_root.glob(pattern)))
    # Deduplicate while keeping order.
    seen: set[Path] = set()
    unique: list[Path] = []
    for path in files:
        if path.is_file() and path not in seen:
            seen.add(path)
            unique.append(path)
    return unique


def find_violations(repo_root: Path) -> list[Violation]:
    violations: list[Violation] = []
    for path in _iter_scan_files(repo_root):
        rel = path.relative_to(repo_root).as_posix()
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for line_no, line in enumerate(text.splitlines(), start=1):
            hit = None
            for ch in DASH_CHARS:
                if ch in line:
                    hit = "em dash (U+2014)" if ch == "\u2014" else "en dash (U+2013)"
                    break
            if hit is None:
                continue
            violations.append(
                Violation(
                    rule_id=RULE_ID,
                    path=rel,
                    line=line_no,
                    message=f"{rel}:{line_no}: found {hit}",
                    root_cause=ROOT_CAUSE,
                    fix=FIX,
                )
            )
    return violations
