"""Warn when an agent PR body has an empty Proof section (FR10).

Looks at:
- AMW_PR_BODY / GITHUB_EVENT_PATH pull_request.body when present
- Otherwise skips with no violations (local runs without a PR body)

Agent PRs are detected from branch name prefixes (cursor/, claude/, codex/,
grok/, amw/) or title markers ([cursor], [claude], [codex], [grok]).
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .types import Violation

RULE_ID = "amw-proof-section"
ROOT_CAUSE = (
    "An agent-authored pull request left the required Proof section empty, so "
    "reviewers cannot see the commands and output that validate the change."
)
FIX = (
    "Fill the Proof section in the PR body with the exact test/lint commands "
    "you ran and their output (or a short log excerpt). Follow the check error "
    "messages instead of writing comments that justify skipping proof."
)

PROOF_HEADER_RE = re.compile(r"^##\s+Proof\s*$", re.IGNORECASE)
# Any other PR-template H2 ends Proof. Matched even inside an unclosed fence so
# later template sections cannot be swallowed as "proof".
TEMPLATE_SECTION_RE = re.compile(
    r"^##\s+("
    r"Summary|Related issues|Area and license|Spec changes|Validation|"
    r"Risk and compatibility|Contributor checklist"
    r")\s*$",
    re.IGNORECASE,
)
FENCE_OPEN_RE = re.compile(r"^(`{3,})(.*)$")
HEADING_LINE_RE = re.compile(r"(?m)^##\s+.*$")
AGENT_BRANCH_RE = re.compile(
    r"^(cursor|claude|codex|grok|amw|dependabot)/",
    re.IGNORECASE,
)
AGENT_TITLE_RE = re.compile(
    r"\[(cursor|claude|codex|grok|muse|kimi)\]",
    re.IGNORECASE,
)
# Template / boilerplate that is not real proof.
PLACEHOLDER_LINE_RE = re.compile(
    r"(?im)^\s*(?:TODO|TBD|\.\.\.|#\s*paste command output here)\s*$"
)
# Empty fenced block: optional whitespace before/after a language tag.
EMPTY_FENCE_RE = re.compile(
    r"```[^\n`]*\n?\s*```",
    re.DOTALL,
)


def _strip_html_comments(text: str) -> str:
    """Remove HTML comments, including ones that span newlines.

    Uses index scanning instead of a tag-filter regexp so multiline comments
    are handled and CodeQL py/bad-tag-filter stays quiet.
    """
    out: list[str] = []
    i = 0
    while i < len(text):
        start = text.find("<!--", i)
        if start < 0:
            out.append(text[i:])
            break
        out.append(text[i:start])
        end = text.find("-->", start + 4)
        if end < 0:
            # Unclosed comment: drop the rest (treat as non-proof markup).
            break
        i = end + 3
    return "".join(out)


def _extract_proof_section(body: str) -> str | None:
    lines = body.splitlines(keepends=True)
    start_idx: int | None = None
    for i, line in enumerate(lines):
        if PROOF_HEADER_RE.match(line.rstrip("\n")):
            start_idx = i + 1
            break
    if start_idx is None:
        return None

    in_fence = False
    fence_marker: str | None = None
    end_idx = len(lines)
    for i in range(start_idx, len(lines)):
        raw = lines[i]
        stripped = raw.rstrip("\n")
        # Known template H2s always end Proof, even if a fence was left open.
        if TEMPLATE_SECTION_RE.match(stripped):
            end_idx = i
            break
        fence = FENCE_OPEN_RE.match(stripped)
        if fence:
            marker = fence.group(1)
            if not in_fence:
                in_fence = True
                fence_marker = marker
            elif fence_marker and stripped.startswith(fence_marker):
                in_fence = False
                fence_marker = None
    return "".join(lines[start_idx:end_idx])


def _proof_is_empty(section: str | None) -> bool:
    if section is None:
        return True
    cleaned = _strip_html_comments(section)
    cleaned = PLACEHOLDER_LINE_RE.sub("", cleaned)
    cleaned = EMPTY_FENCE_RE.sub("", cleaned)
    # Drop leftover fence markers after placeholder stripping.
    cleaned = re.sub(r"```+", "", cleaned)
    # Headings alone (for example a lone ## Commands with no output) are not proof.
    cleaned = HEADING_LINE_RE.sub("", cleaned)
    return cleaned.strip() == ""


def _is_agent_pr(branch: str, title: str) -> bool:
    if branch and AGENT_BRANCH_RE.search(branch.strip()):
        return True
    return bool(title and AGENT_TITLE_RE.search(title))


def _load_pr_context() -> tuple[str, str, str]:
    """Return (body, branch, title). Empty strings when unavailable."""
    body = os.environ.get("AMW_PR_BODY", "")
    branch = os.environ.get("AMW_PR_BRANCH", "") or os.environ.get(
        "GITHUB_HEAD_REF", ""
    )
    title = os.environ.get("AMW_PR_TITLE", "")
    event_path = os.environ.get("GITHUB_EVENT_PATH")
    if event_path and Path(event_path).is_file():
        try:
            payload = json.loads(Path(event_path).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            payload = {}
        pr = payload.get("pull_request") or {}
        body = body or (pr.get("body") or "")
        branch = branch or (pr.get("head", {}) or {}).get("ref", "") or ""
        title = title or (pr.get("title") or "")
    return body, branch, title


def find_violations(repo_root: Path) -> list[Violation]:
    del repo_root  # PR body comes from the environment, not the tree.
    body, branch, title = _load_pr_context()
    if not body and not branch and not title:
        return []
    if not _is_agent_pr(branch, title):
        return []
    section = _extract_proof_section(body)
    if not _proof_is_empty(section):
        return []
    detail = "missing ## Proof section" if section is None else "empty ## Proof section"
    return [
        Violation(
            rule_id=RULE_ID,
            path=".github/PULL_REQUEST_TEMPLATE.md",
            line=None,
            message=f"agent PR {detail}",
            root_cause=ROOT_CAUSE,
            fix=FIX,
        )
    ]
