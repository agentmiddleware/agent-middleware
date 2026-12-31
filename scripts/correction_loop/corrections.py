#!/usr/bin/env python3
"""Correction log: record corrections given to coding agents and see which repeat.

    python3 scripts/correction_loop/corrections.py add --agent claude --pr 123 \
        --wrong "what was wrong" --correction "what the agent was told"
    python3 scripts/correction_loop/corrections.py sync      # pull review history from GitHub
    python3 scripts/correction_loop/corrections.py review    # group the log, mark candidates
    python3 scripts/correction_loop/corrections.py report    # metrics against the baseline

`sync` needs the GitHub CLI (`gh`) signed in with read access. It only reads.

The log lives under docs/correction-loop/:
  corrections.jsonl   rebuilt by `sync` from review history, one JSON object per line
  manual/*.json       one file per correction recorded with `add`
  metrics.json        one snapshot per `sync` day; the first one is the baseline
  review.md           written by `review --write`
  report.md           written by `report --write`
Set AMW_CORRECTION_LOG_DIR to keep all five somewhere else, for example outside the repository.
"""

from __future__ import annotations

import argparse
import datetime as dt
import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

import checks

REPO_ROOT = Path(__file__).resolve().parents[2]
LOG_DIR = "docs/correction-loop"
LOG_NAME = "corrections.jsonl"
MANUAL_NAME = "manual"
METRICS_NAME = "metrics.json"
REVIEW_NAME = "review.md"
REPORT_NAME = "report.md"
PATTERNS_PATH = Path(__file__).with_name("patterns.json")
DEFAULT_REPO = "agentmiddleware/agent-middleware"
RULE_FILES = ("AGENTS.md", ".cursor/BUGBOT.md")
OWN_SCRIPTS = "scripts/correction_loop/"
REQUIRED_CHECKS = ("CI result", "gitleaks")
CONVERTED = ("check", "existing-check")
HIGH_SIGNAL_SEVERITIES = ("blocking", "rule", "critical", "high", "p0", "p1")

# The two lists below are the ones Engine Review Pass keeps in
# .github/workflows/engine-review-pass.yml. A test compares them with that file.
GATE_REVIEWER_ENGINES = (
    "claude",
    "codex",
    "cursor",
    "gemini",
    "grok",
    "muse",
    "kimi",
    "pi",
    "qwen",
    "hermes",
    "antigravity",
    "visual-designer",
    "product-designer",
    "oz",
)
GATE_BRANCH_PREFIXES = (*GATE_REVIEWER_ENGINES, "ci", "dependabot")
# The gate lets `ci/` stand as the author. It names a kind of change and no engine,
# so the log does not take it for one.
AUTHOR_PREFIXES = tuple(prefix for prefix in GATE_BRANCH_PREFIXES if prefix != "ci")
# Engines the gate does not know. Their branch prefix is used when nothing is declared.
OTHER_ENGINES = ("devin", "kilo", "deepseek")
BOT_NAMES = {
    "coderabbitai": "coderabbit",
    "cursor": "bugbot",
    "chatgpt-codex-connector": "codex-review",
    "github-advanced-security": "codeql",
    "vercel": "vercel",
}

# Use identical selections for the initial page and the follow-up requests.
CONNECTIONS = {
    "labels": ("labels", "name"),
    "declared": ("declared: commits", "commit { oid message parents { totalCount } }"),
    "reviews": ("reviews", "databaseId url author { login } state submittedAt body"),
    "reviewThreads": (
        "reviewThreads",
        """isResolved path
        comments(first: 1) { totalCount nodes { databaseId url author { login } createdAt body } }""",
    ),
    "contexts": (
        "contexts",
        """__typename
        ... on CheckRun { name conclusion }
        ... on StatusContext { context state }""",
    ),
}


def connection(key: str, after: str = "null") -> str:
    field, fields = CONNECTIONS[key]
    return (
        f"{field}(first: 100, after: {after}) {{ totalCount pageInfo {{ hasNextPage endCursor }} "
        f"nodes {{ {fields} }} }}"
    )


PR_FIELDS = (
    """
    id number title state createdAt mergedAt url headRefName headRefOid body
    author { login }
    commits(last: 1) { nodes { commit { id oid statusCheckRollup {
"""
    + connection("contexts")
    + "} } } }"
    + "\n".join(
        connection(key) for key in ("declared", "reviews", "reviewThreads", "labels")
    )
)

QUERY = (
    """
query($owner: String!, $name: String!, $after: String) {
  repository(owner: $owner, name: $name) {
    pullRequests(first: 10, after: $after, orderBy: {field: CREATED_AT, direction: ASC}) {
      totalCount
      pageInfo { hasNextPage endCursor }
      nodes {
"""
    + PR_FIELDS
    + "} } } }"
)

# The gate wants the marker alone on its line with a full commit id. Reviews in the
# history also carry short ids and a few words after the id, so both are read here.
# What makes a line a marker is the capitals, the engine and the commit id.
MARKER = re.compile(
    r"^REVIEW:[ \t]+(PASS|FAIL|BLOCKED)[ \t]+([A-Za-z0-9._-]+)[ \t]+([0-9A-Fa-f]{7,40})\b",
    re.MULTILINE,
)
# A line written as a marker, well enough formed to be read as one or not: the whole
# shape in any case, or its beginning in capitals. Such a line is never one of the
# review's reasons. Prose that only begins with the word review is left alone.
MARKER_LINE = re.compile(
    r"^[ \t]*(?:"
    r"(?i:REVIEW:[ \t]*(?:PASS|FAIL|BLOCKED)[ \t]+[A-Za-z0-9._-]+[ \t]+[0-9A-Fa-f]{7,40}\b)"
    r"|REVIEW:[ \t]*(?:PASS|FAIL|BLOCKED)\b(?:[ \t]+[A-Za-z0-9._-]+)?"
    r")",
    re.MULTILINE,
)
BLOCKING_VERDICTS = ("FAIL", "BLOCKED")
# What JavaScript takes for white space in \s and trim(). The gate is written in
# JavaScript, so a declaration is read with the same set and with ASCII letters only.
JS_SPACES = (
    "\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007"
    "\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
)
AUTHOR_ENGINE = re.compile(
    f"Author-Engine:[{JS_SPACES}]*([A-Za-z0-9._-]+)[{JS_SPACES}]*",
    re.IGNORECASE | re.ASCII,
)
AUTHOR_LABEL = re.compile(r"author-engine:([A-Za-z0-9._-]+)", re.IGNORECASE | re.ASCII)
# What a review quotes or hides: a code fence, a comment, a folded section.
QUOTE_OPENS = re.compile(
    r"^ {0,3}(?:`{3,}|~{3,})|<!--|<details(?=[ \t>])[^>\n]*>",
    re.IGNORECASE | re.MULTILINE,
)
DETAILS_END = re.compile(r"</details\s*>", re.IGNORECASE)
BOLD_LINE = re.compile(r"^\*\*(.+?)\*\*\s*$", re.MULTILINE)
SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
FOOTER = re.compile(r"^_Generated by .*$|^---+$", re.MULTILINE)
BLOCKING = re.compile(
    r"\bFAIL\b|\bblock(?:s|ing|er)?\b|\bunresolved\b|\bunaddressed\b|\bis red\b|\bnot run\b"
    r"|\bhas not run\b|\bstill\b|\bmissing\b|\bneeds?\b|\bmust\b|\bbut\b|\bhowever\b",
    re.IGNORECASE,
)
CLEARED = re.compile(
    r"\bno force[- ]push\b|\bverified\b|\bpass(?:es|ed|ing)?\b|\bgreen\b|\bclean(?:ly)?\b|\bfixed\b"
    r"|\bclosed\b|\bresolved\b|\bconfirmed removed\b|\bOK\b|\bSUCCESS\b|\bcorrect(?:ly)?\b"
    r"|\blinear\b|\b(?:adds|introduces|has|found|contains|shows) no\b|\bchanges? nothing\b"
    r"|\bstays? (?:denied|unchanged|the same)\b|\bnon-blocking\b|\bnot blocking\b|\bno new\b",
    re.IGNORECASE,
)
FLAGGED = re.compile(
    r"\bblock(?:s|ing|er)?\b|\bunresolved\b|\bunaddressed\b|\bmust\b", re.IGNORECASE
)
PROBLEM = re.compile(
    r"\bis red\b|\b(?:has )?not run\b|\bmissing\b|\bnever\b|\bno tests?\b"
    r"|\bno longer (?:verif\w+|pass\w*|works?|runs?|holds?|match\w*)\b"
    r"|\b(?:does|do|did|is|are|was) not\b|\b(?:doesn|isn|aren|wasn|didn)['\u2019]t\b"
    r"|\bcannot\b|\bcan['\u2019]t\b|\bfails?\b|\bwrong(?:ly)?\b|\bincorrect(?:ly)?\b"
    r"|\bbroken\b|\bregress",
    re.IGNORECASE,
)
CONTRAST = re.compile(r"\bbut\b|\bhowever\b", re.IGNORECASE)
ASIDE = re.compile(
    r"^(?:QA\s+)?(?:FAIL|PASS)\b|^Head\b|^(?:Delta\s+)?re-?review\b|^Nit\b"
    r"|\breturned (?:FAIL|PASS)\b|\bnot an? block(?:er|ing)\b|(?<!no longer )(?<!never )\bverifies\b"
    r"|(?:\bnot|n['\u2019]t) treat (?:this|it) as blocking\b|\bintended\b",
    re.IGNORECASE,
)
CODE_SPAN = re.compile(r"`[^`]*`")
CODEX_TITLE = re.compile(r"</sub></sub>\s*(.+?)\*\*", re.DOTALL)
CODEX_PRIORITY = re.compile(r"!\[(P\d) Badge\]")
BUGBOT_TITLE = re.compile(r"^###\s+(.+)$", re.MULTILINE)
BUGBOT_SEVERITY = re.compile(r"\*\*(\w+) Severity\*\*")
CODERABBIT_SEVERITY = re.compile(r"\b(Critical|Major|Minor|Trivial)\b")
HTML_COMMENT = checks.HTML_COMMENT
HTML_COMMENT_END = re.compile(r"--!?>")
DETAILS = re.compile(r"<details>.*?</details>", re.DOTALL)
FENCE = re.compile(r"```.*?```", re.DOTALL)


def log_dir(root: Path) -> Path:
    override = os.environ.get("AMW_CORRECTION_LOG_DIR")
    return Path(override) if override else root / LOG_DIR


def is_reason(sentence: str) -> bool:
    """True for a sentence that states a problem, not one that reports a check that passed."""
    if BLOCKING.search(sentence):
        return True
    return not CLEARED.search(sentence)


def unknown_reason(stated: list[str], patterns: list[dict]) -> str | None:
    """The sentence that best states a problem no pattern covers, if there is one.

    A verdict is prose, so most of its sentences are context. A headline, a lead-in,
    an aside and a report of a check that passed are never taken. Of the rest, a
    sentence that names a blocker wins, then one that uses a problem word, then one
    that draws a contrast. Words such as "still" and "needs" are too common in context
    to count on their own, and a word inside a code span is a name, not a judgment.
    """
    candidates = [
        sentence
        for sentence in stated
        if not classify_all(sentence, None, patterns)
        and not ASIDE.search(sentence)
        and not CLEARED.search(sentence)
        and not sentence.endswith(":")
    ]
    for signal in (FLAGGED, PROBLEM, CONTRAST):
        for sentence in candidates:
            if signal.search(CODE_SPAN.sub(" ", sentence)):
                return sentence
    return None


def load_patterns() -> list[dict]:
    data = json.loads(PATTERNS_PATH.read_text(encoding="utf-8"))
    patterns = data["patterns"]
    for pattern in patterns:
        pattern["compiled"] = [
            re.compile(expr, re.IGNORECASE) for expr in pattern["match"]
        ]
    return patterns


def classify(text: str, path: str | None, patterns: list[dict]) -> str | None:
    """Return the id of the first pattern that matches, in file order."""
    for pattern in patterns:
        globs = pattern.get("paths")
        if globs and not (path and any(fnmatch.fnmatch(path, glob) for glob in globs)):
            continue
        if any(expr.search(text) for expr in pattern["compiled"]):
            return pattern["id"]
    return None


def classify_all(text: str, path: str | None, patterns: list[dict]) -> list[str]:
    """Return every matching pattern id that does not depend on the file path alone."""
    found = []
    for pattern in patterns:
        if pattern.get("paths"):
            continue
        if any(expr.search(text) for expr in pattern["compiled"]):
            found.append(pattern["id"])
    return found


def squash(text: str, limit: int) -> str:
    """Collapse whitespace, write dashes as plain punctuation, and cut to the limit."""
    text = " ".join(
        text.replace(checks.EM_DASH, ", ").replace(checks.EN_DASH, "-").split()
    )
    text = text.replace(" , ", ", ")
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


def declared_engines(text: str) -> list[str]:
    """Return the engines named on `Author-Engine:` lines that stand alone.

    The text is cut into lines and each line matched the way the gate does it.
    """
    lines = text.replace("\r\n", "\n").split("\n")
    return [
        named.group(1).lower()
        for line in lines
        if (named := AUTHOR_ENGINE.fullmatch(line))
    ]


def agent_of(pr: dict) -> str:
    """Name the engine or engines that wrote the pull request.

    Every engine posts from one account, so this reads the signals Engine Review Pass
    reads, in its order. A branch prefix the gate accepts as an engine decides. Any
    other branch is read from what it declares: its commits that are not merges first,
    then the pull request body, then an `author-engine:` label. Two engines that share
    a pull request are both kept.

    The log names an author where the gate would stop, so it differs from the gate
    in these ways. The gate lets a `ci/` prefix stand as the author; that names no
    engine, so here such a branch is read from what it declares. The gate rejects a
    branch name with no prefix at all; here what such a branch declares is read. The
    gate trims white space from a prefix; here it is taken as it is. The gate fails when its sources disagree or name an engine it does not know; here the
    first source that declares anything is used as written. And a branch that declares
    nothing is named after its prefix when that is an engine the gate does not list.
    """
    prefix = (
        pr["headRefName"].split("/", 1)[0].lower() if "/" in pr["headRefName"] else ""
    )
    if prefix in AUTHOR_PREFIXES:
        return prefix
    commits = [node["commit"] for node in pr.get("declared", {}).get("nodes", [])]
    sources = (
        [
            engine
            for commit in commits
            if commit["parents"]["totalCount"] <= 1
            for engine in declared_engines(commit["message"])
        ],
        declared_engines(pr.get("body") or ""),
        [
            named.group(1).lower()
            for label in pr.get("labels", {}).get("nodes", [])
            if (named := AUTHOR_LABEL.fullmatch(label["name"].strip(JS_SPACES)))
        ],
    )
    for engines in sources:
        if engines:
            return "+".join(sorted(set(engines)))
    if prefix in OTHER_ENGINES:
        return prefix
    return f"unknown ({prefix}/)" if prefix else "unknown"


def strip_noise(body: str) -> str:
    return FENCE.sub(" ", DETAILS.sub(" ", HTML_COMMENT.sub(" ", body)))


def same_commit(one: str, other: str) -> bool:
    """True when two commit ids, either of them shortened, can name one commit."""
    one, other = one.lower(), other.lower()
    return one.startswith(other) or other.startswith(one)


def unquoted(text: str) -> str:
    """Take out what a review quotes or hides: code fences, comments, folded sections.

    Whichever of them opens first holds until it closes, as when the text is rendered.
    So an opener inside a fence opens nothing, and neither does a fence line inside a
    comment. A comment or a folded section that is never closed is left as text. These
    are simple rules, not a Markdown renderer: inline code is not told apart from other
    text, and the first closer closes.
    """
    kept: list[str] = []
    position = 0
    unclosed: set[re.Pattern[str]] = set()
    while opener := QUOTE_OPENS.search(text, position):
        kept.append(text[position : opener.start()])
        kind = opener.group().lower()
        position = opener.end()
        if kind == "<!--" or kind.startswith("<details"):
            closer = HTML_COMMENT_END if kind == "<!--" else DETAILS_END
            close = None if closer in unclosed else closer.search(text, position)
            if close:
                # The space keeps what follows from moving to the start of the line.
                kept.append(" ")
                position = close.end()
            else:
                unclosed.add(closer)
                kept.append(opener.group())
            continue
        length = 0
        for line, inside in checks.fenced(text, opener.start()):
            if not inside:
                break
            length += len(line)
        # Backticks that open inline code are text, not a fence.
        if length:
            position = opener.start() + length
        else:
            kept.append(opener.group())
    kept.append(text[position:])
    return "".join(kept)


def shown(body: str) -> str:
    """The text a review says for itself: one kind of line break, then `unquoted`."""
    return unquoted(body.replace("\r\n", "\n").replace("\r", "\n"))


def review_verdicts(body: str) -> dict[str, str]:
    """Return the verdict each engine gives in one review, by engine.

    A marker starts a line. One inside a comment, a folded section or a code fence of
    either kind is quoted, as `unquoted` reads them, and an indented one is code, so
    neither is a verdict. Each engine keeps its own verdict, as at the gate: a later
    marker from the same engine replaces it, and a marker from another engine does
    not. The commit an engine names first is the one its verdict is about, so a later
    marker of its for another commit, a recalled round or the line to post after a
    fix, changes nothing. The log holds no record of which commit a review was made
    on, so it cannot go by more than that.
    """
    plain = shown(body)
    held: dict[str, tuple[str, str]] = {}
    for marker in MARKER.finditer(plain):
        verdict, engine, commit = (
            marker.group(1),
            marker.group(2).lower(),
            marker.group(3),
        )
        first = held[engine][1] if engine in held else commit
        if same_commit(first, commit):
            held[engine] = (verdict, first)
    return {engine: verdict for engine, (verdict, _) in held.items()}


def finding_parts(body: str, login: str) -> tuple[str, str, str]:
    """Return (severity, title, first paragraph after the title) for a bot finding."""
    clean = strip_noise(body)
    severity, title = "", ""
    if login == "coderabbitai":
        for match in BOLD_LINE.finditer(clean):
            line = match.group(1)
            if "|" in line or "·" in line or "<picture" in line:
                found = CODERABBIT_SEVERITY.search(line)
                severity = (
                    found.group(1).lower() if found and not severity else severity
                )
                continue
            title = line
            break
    elif login == "cursor":
        found = BUGBOT_TITLE.search(clean)
        title = found.group(1) if found else ""
        found = BUGBOT_SEVERITY.search(clean)
        severity = found.group(1).lower() if found else ""
    elif login == "chatgpt-codex-connector":
        found = CODEX_TITLE.search(body)
        title = found.group(1) if found else ""
        found = CODEX_PRIORITY.search(body)
        severity = found.group(1).lower() if found else ""
    if not title:
        title = next((line for line in clean.splitlines() if line.strip()), "")
    rest = clean.split(title, 1)[1] if title and title in clean else ""
    paragraph = next(
        (
            block
            for block in re.split(r"\n\s*\n", rest)
            if block.strip()
            and not block.lstrip().startswith(("**", "<", "#", "|", "_"))
        ),
        "",
    )
    return severity, squash(title.strip("* "), 200), squash(paragraph, 200)


def signal_of(source: str, severity: str) -> str:
    if source in ("review_verdict", "rule_file", "manual"):
        return "high"
    return "high" if severity in HIGH_SIGNAL_SEVERITIES else "corroborating"


def base_row(pr: dict, repo: str) -> dict:
    return {"repo": repo, "pr": pr["number"], "agent": agent_of(pr)}


def verdict_rows(pr: dict, review: dict, repo: str, patterns: list[dict]) -> list[dict]:
    """One row per reason in a failing verdict, so each reason can be counted.

    The verdict marker can stand anywhere in the review: some reviewers put it first
    and some after their findings. The review fails when any engine's verdict in it is
    FAIL or BLOCKED, and the review text on both sides of the marker holds the reasons.
    """
    verdicts = review_verdicts(review.get("body") or "")
    failing = sorted(
        engine for engine, verdict in verdicts.items() if verdict in BLOCKING_VERDICTS
    )
    if not failing:
        return []
    given = "/".join(sorted({verdicts[engine] for engine in failing}))
    body = shown(review.get("body") or "")
    text = FOOTER.sub(" ", MARKER_LINE.sub(" ", body)).strip()
    sentences = [
        s.strip(" -*") for s in SENTENCE.split(text) if len(s.strip(" -*")) > 15
    ]
    stated = [sentence for sentence in sentences if is_reason(sentence)]
    reasons: dict[str | None, str] = {}
    for sentence in stated:
        for pattern_id in classify_all(sentence, None, patterns):
            reasons.setdefault(pattern_id, sentence)
    if reasons:
        other = unknown_reason(stated, patterns)
        if other:
            reasons[None] = other
    else:
        flagged = [sentence for sentence in stated if BLOCKING.search(sentence)]
        open_ones = [sentence for sentence in flagged if not CLEARED.search(sentence)]
        reasons[None] = (
            open_ones or flagged or stated or [f"{given} verdict with no reason given."]
        )[0]
    rows = []
    for pattern_id, sentence in reasons.items():
        rows.append(
            {
                **base_row(pr, repo),
                "id": f"pr-{pr['number']}-review-{review['databaseId']}-{pattern_id or 'unclassified'}",
                "date": review["submittedAt"][:10],
                "source": "review_verdict",
                "reviewer": "+".join(failing),
                "severity": "blocking",
                "path": None,
                "wrong": squash(sentence, 200),
                "correction": squash(text or "No reason given.", 200),
                "url": review["url"],
                "resolved": pr["state"] == "MERGED",
                "pattern": pattern_id,
            }
        )
    return rows


def thread_row(pr: dict, thread: dict, repo: str, patterns: list[dict]) -> dict | None:
    comments = thread["comments"]["nodes"]
    if not comments:
        return None
    first = comments[0]
    login = (first.get("author") or {}).get("login") or "unknown"
    severity, title, paragraph = finding_parts(first.get("body") or "", login)
    path = thread.get("path")
    return {
        **base_row(pr, repo),
        "id": f"pr-{pr['number']}-thread-{first['databaseId']}",
        "date": first["createdAt"][:10],
        "source": "review_thread",
        "reviewer": BOT_NAMES.get(login, login),
        "severity": severity,
        "path": path,
        "wrong": title,
        "correction": paragraph,
        "url": first["url"],
        "resolved": bool(thread.get("isResolved")),
        "pattern": classify(f"{title}\n{paragraph}", path, patterns),
    }


def rows_from_pr(pr: dict, repo: str, patterns: list[dict]) -> list[dict]:
    rows = []
    for review in pr["reviews"]["nodes"]:
        rows.extend(verdict_rows(pr, review, repo, patterns))
    for thread in pr["reviewThreads"]["nodes"]:
        row = thread_row(pr, thread, repo, patterns)
        if row:
            rows.append(row)
    return rows


def rule_file_rows(
    root: Path, repo: str, patterns: list[dict], revision: str = "HEAD"
) -> list[dict]:
    """Each prose rule added to an agent rule file is a correction that was written down.

    A line that tells agents how to run this loop's own scripts is an instruction, not a
    correction anyone gave, so it is left out.
    """
    # No colour: with color.ui=always the added lines would not start with "+".
    out = checks.git(
        root,
        "log",
        "--reverse",
        "-p",
        "--no-color",
        "--format=@@commit %H %cs",
        revision,
        "--",
        *RULE_FILES,
    )
    rows, seen, sha, date = [], set(), "", ""
    for line in out.splitlines():
        if line.startswith("@@commit "):
            _, sha, date = line.split(" ", 2)
            continue
        if not line.startswith("+- "):
            continue
        text = line[3:].strip()
        if OWN_SCRIPTS in text:
            continue
        key = re.sub(r"\W+", " ", text.lower())[:60]
        if key in seen:
            continue
        seen.add(key)
        digest = hashlib.sha256(key.encode()).hexdigest()[:8]
        rows.append(
            {
                "repo": repo,
                "pr": None,
                "agent": "all",
                "id": f"rule-{digest}",
                "date": date,
                "source": "rule_file",
                "reviewer": "maintainer",
                "severity": "rule",
                "path": None,
                "wrong": squash(text, 200),
                "correction": "Written into the agent rule files as prose.",
                "url": f"https://github.com/{repo}/commit/{sha}",
                "resolved": True,
                "pattern": classify(text, None, patterns),
            }
        )
    return rows


def occurrence(row: dict) -> tuple[str, object] | None:
    """Where a correction was given: a pull request, or a hand-logged entry with none.

    A written rule is not an occurrence. It shows that a correction mattered enough to
    write down, not that it was given again.
    """
    if row.get("pr"):
        return (row["repo"], row["pr"])
    if row["source"] == "manual":
        return (row["repo"], row["id"])
    return None


def finish(rows: list[dict]) -> list[dict]:
    """Fill the derived fields and put the log in a stable order."""
    where: dict[str, set] = defaultdict(set)
    for row in rows:
        if row.get("pattern") and occurrence(row):
            where[row["pattern"]].add(occurrence(row))
    for row in rows:
        row["signal"] = signal_of(row["source"], row.get("severity") or "")
        row["repeated"] = bool(row.get("pattern")) and len(where[row["pattern"]]) >= 2
    return sorted(rows, key=lambda row: (row["date"], row["id"]))


def read_manual(folder: Path) -> list[dict]:
    manual = folder / MANUAL_NAME
    if not manual.is_dir():
        return []
    patterns = load_patterns()
    rows = []
    for path in sorted(manual.glob("*.json")):
        row = json.loads(path.read_text(encoding="utf-8"))
        if not row.get("pattern"):
            row["pattern"] = classify(
                f"{row['wrong']}\n{row['correction']}", row.get("path"), patterns
            )
        rows.append(row)
    return rows


def read_log(folder: Path) -> list[dict]:
    """Return the whole log: review history plus manual entries, with derived fields current."""
    path = folder / LOG_NAME
    rows = []
    if path.is_file():
        rows = [
            json.loads(line)
            for line in path.read_text(encoding="utf-8").split("\n")
            if line
        ]
    return finish(rows + read_manual(folder))


def keep_in_log(row: dict) -> bool:
    """Low severity bot findings that match no pattern are counted in metrics, not logged."""
    return row["signal"] == "high" or bool(row.get("pattern"))


def write_generated(folder: Path, rows: list[dict]) -> int:
    folder.mkdir(parents=True, exist_ok=True)
    kept = [row for row in rows if row["source"] != "manual" and keep_in_log(row)]
    lines = [json.dumps(row, sort_keys=True, ensure_ascii=False) for row in kept]
    (folder / LOG_NAME).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return len(kept)


def graphql(query: str, **variables: str) -> dict:
    args = ["gh", "api", "graphql", "-f", f"query={query}"]
    for name, value in variables.items():
        args.extend(["-f", f"{name}={value}"])
    result = subprocess.run(args, capture_output=True, check=True, text=True)
    response = json.loads(result.stdout)
    if response.get("errors"):
        raise RuntimeError("GitHub returned an incomplete GraphQL response")
    return response["data"]


def next_cursor(page: dict, seen: set[str]) -> str | None:
    info = page["pageInfo"]
    if not info["hasNextPage"]:
        return None
    cursor = info["endCursor"]
    if not cursor or cursor in seen:
        raise RuntimeError("Missing or repeated GitHub cursor")
    seen.add(cursor)
    return cursor


def complete_connection(parent: dict, key: str) -> None:
    # Status contexts belong to the original commit, not a moving PR head.
    status = key == "contexts"
    target = parent["statusCheckRollup"] if status else parent
    result = target[key]
    seen: set[str] = set()
    while after := next_cursor(result, seen):
        selection = connection(key, "$after")
        if status:
            fields = "... on Commit { statusCheckRollup { " + selection + " } }"
        else:
            fields = "... on PullRequest { headRefOid " + selection + " }"
        query = "query($id: ID!, $after: String!) { node(id: $id) { " + fields + " } }"
        node = graphql(query, id=parent["id"], after=after)["node"]
        if not node or (not status and node["headRefOid"] != parent["headRefOid"]):
            raise RuntimeError(
                "The pull request changed during pagination. Retry the sync."
            )
        page = (node["statusCheckRollup"] if status else node)[key]
        if page.get("totalCount") != result.get("totalCount"):
            raise RuntimeError(
                f"GitHub {key} changed during pagination. Retry the sync."
            )
        result["nodes"].extend(page["nodes"])
        result["pageInfo"] = page["pageInfo"]
    if result.get("totalCount", len(result["nodes"])) != len(result["nodes"]):
        raise RuntimeError(f"Incomplete {key} while reading GitHub. Retry the sync.")


def fetch_pull_requests(repo: str) -> list[dict]:
    owner, name = repo.split("/", 1)
    variables = {"owner": owner, "name": name}
    prs: list[dict] = []
    seen: set[str] = set()
    ids: set[str] = set()
    numbers: set[int] = set()
    expected: int | None = None
    while True:
        page = graphql(QUERY, **variables)["repository"]["pullRequests"]
        if expected is None:
            expected = page["totalCount"]
        elif page["totalCount"] != expected:
            raise RuntimeError(
                "GitHub pullRequests changed during pagination. Retry the sync."
            )
        for pr in page["nodes"]:
            if pr["id"] in ids or pr["number"] in numbers:
                raise RuntimeError("Duplicate pullRequests entry. Retry the sync.")
            ids.add(pr["id"])
            numbers.add(pr["number"])
            for key in ("declared", "reviews", "reviewThreads", "labels"):
                complete_connection(pr, key)
            for node in pr["commits"]["nodes"]:
                if node["commit"].get("statusCheckRollup"):
                    complete_connection(node["commit"], "contexts")
            prs.append(pr)
        after = next_cursor(page, seen)
        if not after:
            if len(prs) != expected:
                raise RuntimeError(
                    "Incomplete pullRequests while reading GitHub. Retry the sync."
                )
            return prs
        variables["after"] = after


# In older PRs an unfinished output block can consume the rest of the
# template, including an example's own closing fence. Treat section titles
# from the template as boundaries only for this historical estimate.
_TEMPLATE_BOUNDARY = re.compile(
    r"^ {0,3}#{1,3}[ \t]+(?:Summary|Related issues|Area and license|Spec changes|"
    r"Risk(?: and compatibility)?|(?:Contributor )?Checklist|Examples?)[ \t#]*$",
    re.IGNORECASE,
)


def evidence_kind(body: str) -> str:
    section = checks.validation_section(body)
    if checks.evidence_blocks(section):
        return "evidence-block"
    # A missing closer can put the rest of the PR template inside the fence.
    # Count output only after a nonempty block has closed.
    prose: list[str] = []
    has_output = False
    saw_heading = False
    for line, part, _ in checks.markdown_parts(section):
        if part == "text":
            prose.append(line)
        elif part == "open":
            has_output = False
            saw_heading = False
        elif part == "content" and line.strip():
            if _TEMPLATE_BOUNDARY.fullmatch(line.rstrip("\r\n")):
                break
            # A new labelled example following a custom heading is also
            # ambiguous. A plain hash-prefixed line in a log is still output.
            if re.match(r"^ {0,3}#{1,3}[ \t]+\S", line):
                saw_heading = True
            if (
                saw_heading
                and (marker := checks.FENCE_LINE.match(line))
                and marker.group(2).strip()
            ):
                break
            has_output = True
        elif part == "close" and has_output:
            return "fenced-output"
    visible = HTML_COMMENT.sub("", "".join(prose)).strip()
    return "prose" if len(visible) >= 40 else "none"


def checks_at_head(pr: dict) -> dict[str, str]:
    nodes = pr["commits"]["nodes"]
    rollup = nodes[0]["commit"].get("statusCheckRollup") if nodes else None
    results = {}
    for context in (rollup or {}).get("contexts", {}).get("nodes", []):
        if context["__typename"] == "CheckRun":
            results[context["name"]] = context.get("conclusion") or "PENDING"
        else:
            results[context["context"]] = context.get("state") or "PENDING"
    return results


def reverts_by_month(root: Path, branch: str) -> Counter:
    out = checks.git(root, "log", branch, "--no-merges", "--format=%cs%x1f%s")
    months: Counter = Counter()
    for line in out.splitlines():
        date, _, subject = line.partition("\x1f")
        if subject.lower().startswith("revert"):
            months[date[:7]] += 1
    return months


def unsigned_commits(root: Path, branch: str) -> dict[str, int]:
    """Count the commits on the branch and how many carry no sign off."""
    commits = checks.commit_log(root, "--no-merges", branch)
    unsigned = sum(1 for commit in commits if not commit.signed_off)
    return {"commits": len(commits), "unsigned": unsigned}


def snapshot(
    root: Path, rows: list[dict], prs: list[dict], patterns: list[dict], branch: str
) -> dict:
    """Measure every metric once, grouped by month, from the log, git and GitHub."""
    status = {pattern["id"]: pattern["status"] for pattern in patterns}
    by_month: dict[str, Counter] = defaultdict(Counter)
    for pr in prs:
        if (pr.get("author") or {}).get("login") == "dependabot":
            continue
        month = (pr.get("mergedAt") or pr["createdAt"])[:7]
        by_month[month]["agent_prs"] += 1
        kind = evidence_kind(pr.get("body") or "")
        by_month[month][f"evidence_{kind}"] += 1
        if pr["state"] == "MERGED":
            by_month[month]["merged_prs"] += 1
            results = checks_at_head(pr)
            if all(results.get(name) == "SUCCESS" for name in REQUIRED_CHECKS):
                by_month[month]["merged_required_green"] += 1
    for month, count in reverts_by_month(root, branch).items():
        by_month[month]["reverts"] += count
    for row in rows:
        month = row["date"][:7]
        by_month[month]["corrections"] += 1
        if row["source"] == "review_thread":
            by_month[month]["review_findings"] += 1
            if status.get(row.get("pattern") or "") in (*CONVERTED, "candidate"):
                by_month[month]["review_findings_checkable"] += 1
        if row.get("pattern"):
            by_month[month][f"pattern:{row['pattern']}"] += 1
    commit = checks.git(root, "rev-parse", "--verify", f"{branch}^{{commit}}").strip()
    tree = checks.run_tree_rules_at(root, commit, sorted(checks.TREE_SCANNERS))
    classified = [row for row in rows if row.get("pattern")]
    converted = [row for row in classified if status.get(row["pattern"]) in CONVERTED]
    return {
        "taken": dt.date.today().isoformat(),
        "commit": commit,
        "pull_requests_read": len(prs),
        "corrections": {
            "logged": len(rows),
            "high_signal": sum(1 for row in rows if row["signal"] == "high"),
            "classified": len(classified),
            "converted": len(converted),
            "repeated": sum(1 for row in rows if row["repeated"]),
        },
        "rule_occurrences": {rule_id: len(found) for rule_id, found in tree.items()},
        "sign_off": unsigned_commits(root, branch),
        "by_month": {
            month: dict(sorted(c.items())) for month, c in sorted(by_month.items())
        },
    }


def load_metrics(folder: Path) -> dict:
    path = folder / METRICS_NAME
    return (
        json.loads(path.read_text(encoding="utf-8"))
        if path.is_file()
        else {"snapshots": []}
    )


def pull_requests(rows: list[dict]) -> set[tuple[str, int]]:
    """The distinct pull requests behind the rows. A number alone is not unique."""
    return {(row["repo"], row["pr"]) for row in rows if row.get("pr")}


def share(part: int, whole: int) -> str:
    return f"{part}/{whole} ({part * 100 // whole}%)" if whole else "0/0"


def counts_on_main(root: Path, folder: Path) -> tuple[dict, str]:
    """Return what each rule counts on main, and a sentence that says where it was measured.

    The latest snapshot names the commit it measured. Before the first snapshot there
    is only the baseline, and that follows whatever this checkout holds.
    """
    snapshots = load_metrics(folder)["snapshots"]
    if not snapshots:
        counts = dict(checks.load_baseline(root).get("totals", {}))
        return counts, (
            "The last column is the baseline of this checkout. "
            "No snapshot has been taken yet."
        )
    latest = snapshots[-1]
    counts = dict(latest.get("rule_occurrences", {}))
    if "sign_off" in latest:
        signed = latest["sign_off"]
        counts["AMW004"] = f"{signed['unsigned']} of {signed['commits']} commits"
    return counts, (
        f"The last column is what main held at `{latest['commit'][:12]}`, "
        f"measured on {latest['taken']}."
    )


def render_review(
    rows: list[dict],
    patterns: list[dict],
    since: str | None,
    on_main: dict,
    measured: str = "",
) -> str:
    """Group the log by pattern and say what each group needs next."""
    window = [row for row in rows if not since or row["date"] >= since]
    groups: dict[str, list[dict]] = defaultdict(list)
    for row in window:
        if row.get("pattern"):
            groups[row["pattern"]].append(row)
    lines = [
        "# Correction review",
        "",
        f"Corrections in this review: {len(window)}"
        + (f" (since {since})." if since else " (whole log)."),
        (
            f"With a pattern: {sum(len(g) for g in groups.values())}. "
            f"Without one: {len(window) - sum(len(g) for g in groups.values())}."
        ),
        "",
        "A pattern repeats when it shows up in two or more places: pull requests, or entries logged by hand that name none.",
        *([measured] if measured else []),
        "",
        "| Pattern | Status | Enforced by, or note | Corrections | High signal | Pull requests | First | Last | On main |",
        "| --- | --- | --- | ---: | ---: | ---: | --- | --- | ---: |",
    ]
    order = {"candidate": 0, "check": 1, "judgment": 2, "existing-check": 3}

    def sort_key(pattern: dict):
        prs = pull_requests(groups.get(pattern["id"], []))
        return (order[pattern["status"]], -len(prs))

    for pattern in sorted(patterns, key=sort_key):
        group = groups.get(pattern["id"], [])
        if not group:
            continue
        prs = pull_requests(group)
        high = sum(1 for row in group if row["signal"] == "high")
        dates = sorted(row["date"] for row in group)
        enforced = pattern.get("enforced_by") or ""
        now = on_main.get(enforced, "")
        lines.append(
            f"| {pattern['name']} (`{pattern['id']}`) | {pattern['status']} "
            f"| {enforced or pattern.get('note') or ''} "
            f"| {len(group)} | {high} | {len(prs)} | {dates[0]} | {dates[-1]} | {now} |"
        )
    lines += [
        "",
        "## What each status means",
        "",
        "- `candidate`: a deterministic check looks possible. It needs the maintainer's yes before anyone builds it.",
        "- `check`: a rule in `scripts/correction_loop/checks.py` reports it. It stays advisory until the maintainer approves it as a required check.",
        "- `judgment`: needs a reviewer. No check is proposed.",
        "- `existing-check`: a required check, a test or the main ruleset already stops it.",
        "",
        "## High signal corrections with no pattern",
        "",
        "Read these when you look for the next pattern. Add a pattern to `scripts/correction_loop/patterns.json` when two or more belong together.",
        "",
    ]
    loose = [
        row for row in window if not row.get("pattern") and row["signal"] == "high"
    ]
    for row in loose[-40:]:
        where = f"#{row['pr']}" if row.get("pr") else row["id"]
        lines.append(
            f"- {row['date']} {where} ({row['agent']}, {row['reviewer']}): {row['wrong']}"
        )
    if not loose:
        lines.append("- None.")
    return "\n".join(lines) + "\n"


def render_report(metrics: dict) -> str:
    snapshots = metrics["snapshots"]
    if not snapshots:
        return "No snapshot yet. Run `corrections.py sync` first.\n"
    first, last = snapshots[0], snapshots[-1]

    def total(snap: dict, key: str) -> int:
        return sum(month.get(key, 0) for month in snap["by_month"].values())

    def row(name: str, fn) -> str:
        return f"| {name} | {fn(first)} | {fn(last)} |"

    lines = [
        "# Correction loop metrics",
        "",
        (
            f"Baseline taken {first['taken']} at `{first['commit'][:12]}`. "
            f"Latest taken {last['taken']} at `{last['commit'][:12]}`."
        ),
        "",
        "| Metric | Baseline | Latest |",
        "| --- | --- | --- |",
        row("Corrections read", lambda s: s["corrections"]["logged"]),
        row(
            "Corrections kept in the log",
            lambda s: s["corrections"].get("in_log", "not measured"),
        ),
        row("High signal corrections", lambda s: s["corrections"]["high_signal"]),
        row(
            "Corrections converted (a check or an existing check covers the pattern)",
            lambda s: share(s["corrections"]["converted"], s["corrections"]["logged"]),
        ),
        row(
            "Corrections whose pattern repeated", lambda s: s["corrections"]["repeated"]
        ),
        row(
            "Revert rate (reverts on main / merged pull requests)",
            lambda s: share(total(s, "reverts"), total(s, "merged_prs")),
        ),
        row(
            "Review findings per agent pull request",
            lambda s: (
                f"{total(s, 'review_findings') / max(total(s, 'agent_prs'), 1):.2f}"
            ),
        ),
        row(
            "Review findings a check could catch, per agent pull request",
            lambda s: (
                f"{total(s, 'review_findings_checkable') / max(total(s, 'agent_prs'), 1):.2f}"
            ),
        ),
        row(
            "Agent pull requests with attached run output",
            lambda s: share(
                total(s, "evidence_evidence-block")
                + total(s, "evidence_fenced-output"),
                total(s, "agent_prs"),
            ),
        ),
        row(
            "Merged pull requests with CI result and gitleaks green at the head",
            lambda s: share(total(s, "merged_required_green"), total(s, "merged_prs")),
        ),
    ]
    lines.append(
        row(
            "AMW004 commit-sign-off: commits on main with no sign off",
            lambda s: (
                share(s["sign_off"]["unsigned"], s["sign_off"]["commits"])
                if "sign_off" in s
                else "not measured"
            ),
        )
    )
    for rule_id in sorted(last["rule_occurrences"]):
        name = checks.RULES[rule_id].name
        lines.append(
            row(
                f"{rule_id} {name}: occurrences on the branch",
                lambda s, rule_id=rule_id: s["rule_occurrences"].get(
                    rule_id, "not measured"
                ),
            )
        )
    lines += [
        "",
        "## By month (latest snapshot)",
        "",
        "| Month | Merged | Reverts | Agent PRs | With run output | Required green | Findings | Checkable findings |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for month, data in last["by_month"].items():
        with_output = data.get("evidence_evidence-block", 0) + data.get(
            "evidence_fenced-output", 0
        )
        lines.append(
            f"| {month} | {data.get('merged_prs', 0)} | {data.get('reverts', 0)} "
            f"| {data.get('agent_prs', 0)} | {with_output} | {data.get('merged_required_green', 0)} "
            f"| {data.get('review_findings', 0)} | {data.get('review_findings_checkable', 0)} |"
        )
    lines += ["", "## Corrections per month for each rule's pattern", ""]
    rule_patterns = {rule.pattern: rule.id for rule in checks.RULES.values()}
    months = list(last["by_month"])
    lines.append("| Rule | " + " | ".join(months) + " |")
    lines.append("| --- | " + " | ".join("---:" for _ in months) + " |")
    for pattern_id, rule_id in sorted(rule_patterns.items(), key=lambda item: item[1]):
        counts = [
            str(last["by_month"][m].get(f"pattern:{pattern_id}", 0)) for m in months
        ]
        lines.append(f"| {rule_id} | " + " | ".join(counts) + " |")
    return "\n".join(lines) + "\n"


def cmd_sync(args: argparse.Namespace) -> int:
    root = args.root.resolve()
    patterns = load_patterns()
    if args.from_cache:
        prs = [
            json.loads(line)
            for line in args.from_cache.read_text().splitlines()
            if line
        ]
    else:
        prs = fetch_pull_requests(args.repo)
        if args.save_cache:
            args.save_cache.write_text("\n".join(json.dumps(pr) for pr in prs) + "\n")
    folder = log_dir(root)
    # One commit for every reading from git, so a fetch during the run changes nothing.
    commit = checks.git(
        root, "rev-parse", "--verify", f"{args.branch}^{{commit}}"
    ).strip()
    rows = read_manual(folder) + rule_file_rows(root, args.repo, patterns, commit)
    truncated = []
    for pr in prs:
        rows.extend(rows_from_pr(pr, args.repo, patterns))
        if pr["reviewThreads"]["totalCount"] > len(pr["reviewThreads"]["nodes"]):
            truncated.append(pr["number"])
        if pr["reviews"]["totalCount"] > len(pr["reviews"]["nodes"]):
            truncated.append(pr["number"])
        declared = pr.get("declared", {})
        if declared.get("totalCount", 0) > len(declared.get("nodes", [])):
            truncated.append(pr["number"])
    rows = finish(rows)
    metrics = load_metrics(folder)
    snap = snapshot(root, rows, prs, patterns, commit)
    snap["truncated_pull_requests"] = sorted(set(truncated))
    kept = write_generated(folder, rows)
    snap["corrections"]["in_log"] = kept + len(read_manual(folder))
    if metrics["snapshots"] and metrics["snapshots"][-1]["taken"] == snap["taken"]:
        metrics["snapshots"][-1] = snap
    else:
        metrics["snapshots"].append(snap)
    (folder / METRICS_NAME).write_text(
        json.dumps(metrics, indent=2, sort_keys=True) + "\n"
    )
    print(
        f"{len(rows)} corrections read from {len(prs)} pull requests, {kept} kept in {folder / LOG_NAME}"
    )
    if truncated:
        print(
            f"Review history was cut off for: {sorted(set(truncated))}", file=sys.stderr
        )
    return 0


def manual_digest(repo: str, pr: int | None, date: str, agent: str, wrong: str) -> str:
    """Identity of a hand-logged correction.

    The repository and pull request are part of it, so the same correction given on a
    second pull request is a second entry and the pattern counts as repeated. Logging
    the same correction on the same pull request again finds the entry already there.
    """
    parts = (
        repo,
        "" if pr is None else str(pr),
        date,
        agent.lower(),
        squash(wrong, 200),
    )
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:8]


def cmd_add(args: argparse.Namespace) -> int:
    root = args.root.resolve()
    patterns = load_patterns()
    folder = log_dir(root)
    date = args.date or dt.date.today().isoformat()
    digest = manual_digest(args.repo, args.pr, date, args.agent, args.wrong)
    known = {pattern["id"] for pattern in patterns}
    if args.pattern and args.pattern not in known:
        print(
            f"Unknown pattern {args.pattern!r}. Known: {', '.join(sorted(known))}",
            file=sys.stderr,
        )
        return 2
    row = {
        "repo": args.repo,
        "pr": args.pr,
        "agent": args.agent.lower(),
        "id": f"manual-{date}-{digest}",
        "date": date,
        "source": "manual",
        "reviewer": args.reviewer,
        "severity": "blocking",
        "path": args.path,
        "wrong": squash(args.wrong, 200),
        "correction": squash(args.correction, 240),
        "url": f"https://github.com/{args.repo}/pull/{args.pr}" if args.pr else None,
        "resolved": False,
        "pattern": args.pattern
        or classify(f"{args.wrong}\n{args.correction}", args.path, patterns),
    }
    target = folder / MANUAL_NAME / f"{row['id']}.json"
    if target.exists():
        print(f"Already logged as {row['id']}.")
        return 0
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(row, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    )
    logged = next(r for r in read_log(folder) if r["id"] == row["id"])
    print(
        f"Logged {logged['id']} pattern={logged['pattern']} repeated={logged['repeated']}"
    )
    if logged["repeated"]:
        status = {p["id"]: p for p in patterns}[logged["pattern"]]
        print(
            f"This pattern has come up before. Status: {status['status']}. {status.get('enforced_by') or ''}"
        )
    return 0


def cmd_review(args: argparse.Namespace) -> int:
    root = args.root.resolve()
    since = None
    if args.days:
        since = (dt.date.today() - dt.timedelta(days=args.days)).isoformat()
    folder = log_dir(root)
    on_main, measured = counts_on_main(root, folder)
    text = render_review(read_log(folder), load_patterns(), since, on_main, measured)
    if args.write:
        (folder / REVIEW_NAME).write_text(text, encoding="utf-8")
        print(f"Wrote {folder / REVIEW_NAME}")
    else:
        print(text, end="")
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    folder = log_dir(args.root.resolve())
    text = render_report(load_metrics(folder))
    if args.write:
        (folder / REPORT_NAME).write_text(text, encoding="utf-8")
        print(f"Wrote {folder / REPORT_NAME}")
    else:
        print(text, end="")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=REPO_ROOT)
    parser.add_argument("--repo", default=DEFAULT_REPO)
    commands = parser.add_subparsers(dest="command", required=True)

    sync = commands.add_parser(
        "sync",
        help="rebuild the log from GitHub review history and take a metrics snapshot",
    )
    sync.add_argument(
        "--branch",
        default="origin/main",
        help="branch the written rules and the git counts are read from",
    )
    sync.add_argument(
        "--from-cache", type=Path, help="read pull requests from a saved file"
    )
    sync.add_argument(
        "--save-cache", type=Path, help="save the fetched pull requests to a file"
    )
    sync.set_defaults(run=cmd_sync)

    add = commands.add_parser("add", help="record one correction")
    add.add_argument(
        "--agent", required=True, help="engine that was corrected, for example claude"
    )
    add.add_argument("--wrong", required=True, help="what was wrong")
    add.add_argument(
        "--correction", required=True, help="the correction that was given"
    )
    add.add_argument("--pr", type=int)
    add.add_argument("--path")
    add.add_argument("--date")
    add.add_argument("--pattern")
    add.add_argument("--reviewer", default="maintainer")
    add.set_defaults(run=cmd_add)

    review = commands.add_parser(
        "review", help="group the log and mark candidates for a check"
    )
    review.add_argument(
        "--days", type=int, help="only corrections from the last N days"
    )
    review.add_argument(
        "--write", action="store_true", help=f"write {REVIEW_NAME} next to the log"
    )
    review.set_defaults(run=cmd_review)

    report = commands.add_parser(
        "report", help="compare the latest metrics with the baseline"
    )
    report.add_argument(
        "--write", action="store_true", help=f"write {REPORT_NAME} next to the log"
    )
    report.set_defaults(run=cmd_report)

    args = parser.parse_args(argv)
    return args.run(args)


if __name__ == "__main__":
    raise SystemExit(main())
