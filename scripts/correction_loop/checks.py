#!/usr/bin/env python3
"""Deterministic checks that take the place of repeated review corrections.

Each rule here started as a correction that reviewers kept giving by hand.
A rule reports where the problem is and how to fix its cause, so the next
agent fixes the cause and does not patch around the report.

Run from the repository root:

    python3 scripts/correction_loop/checks.py            # every tree rule
    python3 scripts/correction_loop/checks.py --rule AMW001
    python3 scripts/correction_loop/checks.py --count    # counts only
    python3 scripts/correction_loop/checks.py --update-baseline
    python3 scripts/correction_loop/checks.py --base origin/main   # commit rules too

Existing occurrences are recorded per file in docs/correction-loop/baseline.json.
A file fails only when it holds more occurrences than its baseline, so a rule
stops new cases first and the old ones are cleaned up one pull request at a
time. The baseline can only go down unless --allow-increase is passed. A renamed
file keeps the baseline of its old path.
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import io
import json
import os
import re
import subprocess
import sys
import tokenize
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
BASELINE_PATH = "docs/correction-loop/baseline.json"

EM_DASH = "\u2014"
EN_DASH = "\u2013"


@dataclass(frozen=True)
class Rule:
    id: str
    name: str
    pattern: str
    kind: str
    problem: str
    fix: str


@dataclass(frozen=True)
class Finding:
    rule: str
    path: str
    line: int
    col: int
    detail: str


RULES: dict[str, Rule] = {
    rule.id: rule
    for rule in (
        Rule(
            id="AMW001",
            name="dash-in-copy",
            pattern="dashes-in-copy",
            kind="tree",
            problem="Em dash or en dash in user facing copy.",
            fix=(
                "Rewrite the sentence so it needs no dash: use a comma, a colon, "
                "parentheses, or two sentences. Do not swap in a hyphen with spaces "
                "around it, and do not move the text into a file this rule skips."
            ),
        ),
        Rule(
            id="AMW002",
            name="apache-code-imports-gateway",
            pattern="sdk-imports-gateway",
            kind="tree",
            problem="Apache-2.0 code imports the gateway package `app`.",
            fix=(
                "The SDK, integrations, verifier and spec ship without the gateway "
                "and under a different license. Call the gateway over HTTP, or "
                "move the shared code into sdk/python. Do not hide the import behind "
                "`# type: ignore`, a lazy import, or importlib."
            ),
        ),
        Rule(
            id="AMW003",
            name="suppression-comment",
            pattern="suppression-or-workaround-comment",
            kind="tree",
            problem="New comment that silences a checker or excuses a workaround.",
            fix=(
                "Fix what the checker reported, or finish the work the note defers. "
                "If the checker is wrong for the whole project, change its "
                "configuration in one place. A comment cannot be enforced, and the "
                "next agent copies the workaround it excuses."
            ),
        ),
        Rule(
            id="AMW004",
            name="commit-sign-off",
            pattern="commit-not-signed-off",
            kind="commits",
            problem="Commit has no Signed-off-by trailer.",
            fix=(
                "Create commits with `git commit -s`. For commits that already exist "
                "on your branch, run `git rebase --signoff <base>` before the first "
                "push. If the branch is already pushed, do not force push: ask the "
                "maintainer how to proceed."
            ),
        ),
        Rule(
            id="AMW005",
            name="pr-evidence",
            pattern="no-run-evidence",
            kind="pr",
            problem="Pull request body has no run evidence for a commit in this pull request.",
            fix=(
                "Run the changed code or its tests with "
                "`python3 scripts/correction_loop/evidence.py -- <command>` and paste "
                "the block it prints under the Validation heading. A sentence such as "
                "'22 passed' is a claim, not evidence. Run it again after you push."
            ),
        ),
    )
}

COPY_GLOBS = ("*.md", "*.mdx", "*.html", "*.txt")
COPY_FILES = ("server.json",)
COPY_EXCLUDE = (
    "LICENSE*",
    "*/LICENSE*",
    "NOTICE",
    "CODE_OF_CONDUCT.md",
    "*requirements*.txt",
    "*/node_modules/*",
)
PRODUCT_PY_GLOBS = (
    "gateway/app/*",
    "gateway/failure_lab/*",
    "sdk/python/src/*",
    "integrations/*/src/*",
)
JS_COPY_GLOBS = ("site/*.js", "site/*.mjs", "sdk/typescript/src/*")
TEST_MARKERS = ("/tests/", "/test/", "test_", ".test.", "conftest.py")

APACHE_ROOTS = ("sdk/", "integrations/", "verifier/", "spec/")
GATEWAY_PACKAGE = "app"

COMMENT_SCAN_GLOBS = ("*.py", "*.js", "*.mjs", "*.ts", "*.tsx")
HASH_COMMENT_GLOBS = ("*.toml", "*.yml", "*.yaml", "*.sh", "*.ini", "*.cfg")
COMMENT_SCAN_EXCLUDE = ("*/node_modules/*",)
SUPPRESSION = re.compile(
    r"type:\s*ignore|\bnoqa\b|pragma:\s*no\s*cover|\bnosec\b|pylint:\s*disable"
    r"|eslint-disable|@ts-ignore|@ts-expect-error|@ts-nocheck",
    re.IGNORECASE,
)
WORKAROUND = re.compile(
    r"\b(?:TODO|FIXME|HACK|XXX)\b|\bwork[- ]?around\b|\bfor now\b|\btemporar(?:y|ily)\b"
    r"|\bquick fix\b|\buntil that lands\b",
    re.IGNORECASE,
)
FENCE_LINE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
HASH_COMMENT = re.compile(r"(?:^|\s)#(?!!)(.*)$")

HTML_DASH_ENTITY = re.compile(
    r"&(?:mdash|ndash|#0*821[12]|#x0*201[34]);", re.IGNORECASE
)
SIGN_OFF = re.compile(r"^Signed-off-by: .+ <.+>$", re.MULTILINE)
EVIDENCE = re.compile(
    r"<!--\s*amw-evidence\s+commit=([0-9a-f]{7,40})\s+exit=(\d+)(?:\s+tree=(clean|dirty))?\s*-->"
)


def tracked_files(root: Path) -> list[str]:
    """Return repository files: tracked plus untracked files that are not ignored."""
    try:
        out = subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "ls-files",
                "-z",
                "--cached",
                "--others",
                "--exclude-standard",
            ],
            capture_output=True,
            check=True,
        ).stdout.decode("utf-8", "surrogateescape")
        return sorted(
            path for path in out.split("\0") if path and (root / path).is_file()
        )
    except (OSError, subprocess.CalledProcessError):
        found = []
        for base, dirs, names in os.walk(root):
            dirs[:] = [d for d in dirs if d not in {".git", "node_modules", ".venv"}]
            for name in names:
                found.append(
                    str((Path(base) / name).relative_to(root)).replace(os.sep, "/")
                )
        return sorted(found)


def matches(path: str, globs: Iterable[str]) -> bool:
    return any(fnmatch.fnmatch(path, glob) for glob in globs)


def is_test_path(path: str) -> bool:
    probe = "/" + path
    return any(marker in probe for marker in TEST_MARKERS)


def read_text(root: Path, path: str) -> str | None:
    try:
        return (root / path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def is_copy_file(path: str) -> bool:
    if matches(path, COPY_EXCLUDE):
        return False
    return matches(path, COPY_GLOBS) or path in COPY_FILES


def dash_positions(text: str) -> Iterable[tuple[int, str]]:
    for index, char in enumerate(text):
        if char == EM_DASH:
            yield index, "em dash"
        elif char == EN_DASH:
            yield index, "en dash"
    for match in HTML_DASH_ENTITY.finditer(text):
        yield match.start(), f"dash entity {match.group(0)}"


def python_strings(source: str) -> Iterable[tuple[int, int, str]]:
    """Yield (line, col, text) for each string token, including docstrings."""
    try:
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type == tokenize.STRING or token.type == getattr(
                tokenize, "FSTRING_MIDDLE", -1
            ):
                yield token.start[0], token.start[1], token.string
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return


def python_comments(source: str) -> Iterable[tuple[int, int, str]]:
    try:
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type == tokenize.COMMENT:
                yield token.start[0], token.start[1], token.string
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return


def split_js(source: str) -> tuple[list[str], list[tuple[int, int, str]]]:
    """Split JavaScript or TypeScript into code and comments.

    Returns the source lines with every comment blanked out, so columns still line up,
    and each comment as (line, column, text), one entry per line of a block comment.
    Text inside a string or a template literal is code, so `//` there starts no comment.
    Regular expression literals and templates nested inside `${}` are not parsed.
    """
    code: list[str] = []
    comments: list[tuple[int, int, str]] = []
    line, line_start, quote, i = 1, 0, "", 0
    while i < len(source):
        char, after = source[i], source[i + 1 : i + 2]
        if quote:
            step = 2 if char == "\\" and after else 1
            if step == 1 and (char == quote or (char == "\n" and quote != "`")):
                quote = ""
        elif char == "/" and after == "/" and source[i - 1 : i] != ":":
            end = source.find("\n", i)
            end = len(source) if end == -1 else end
            comments.append((line, i - line_start, source[i:end]))
            code.append(" " * (end - i))
            i = end
            continue
        elif char == "/" and after == "*":
            end = source.find("*/", i + 2)
            end = len(source) if end == -1 else end + 2
            for extra, piece in enumerate(source[i:end].split("\n")):
                indent = len(piece) - len(piece.lstrip())
                if piece.strip():
                    column = i - line_start if extra == 0 else indent
                    comments.append((line + extra, column, piece.strip()))
            code.append(re.sub(r"[^\n]", " ", source[i:end]))
            if "\n" in source[i:end]:
                line += source.count("\n", i, end)
                line_start = source.rindex("\n", i, end) + 1
            i = end
            continue
        else:
            step = 1
            if char in "'\"`":
                quote = char
        chunk = source[i : i + step]
        code.append(chunk)
        if "\n" in chunk:
            line += 1
            line_start = i + chunk.index("\n") + 1
        i += step
    return "".join(code).split("\n"), comments


def scan_dash_in_copy(root: Path, files: list[str]) -> list[Finding]:
    findings: list[Finding] = []
    for path in files:
        if is_copy_file(path):
            text = read_text(root, path)
            if text is None:
                continue
            for number, line in enumerate(text.splitlines(), start=1):
                for col, what in dash_positions(line):
                    findings.append(Finding("AMW001", path, number, col + 1, what))
        elif (
            path.endswith(".py")
            and matches(path, PRODUCT_PY_GLOBS)
            and not is_test_path(path)
        ):
            text = read_text(root, path)
            if text is None:
                continue
            for line, col, string in python_strings(text):
                for offset, what in dash_positions(string):
                    extra_lines = string.count("\n", 0, offset)
                    findings.append(
                        Finding(
                            "AMW001",
                            path,
                            line + extra_lines,
                            col + 1,
                            f"{what} in a string",
                        )
                    )
        elif matches(path, JS_COPY_GLOBS) and not is_test_path(path):
            text = read_text(root, path)
            if text is None:
                continue
            for number, line in enumerate(split_js(text)[0], start=1):
                for col, what in dash_positions(line):
                    findings.append(Finding("AMW001", path, number, col + 1, what))
    return findings


def imported_gateway_modules(source: str) -> Iterable[tuple[int, int, str]]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == GATEWAY_PACKAGE or alias.name.startswith(
                    GATEWAY_PACKAGE + "."
                ):
                    yield node.lineno, node.col_offset, f"import {alias.name}"
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level == 0 and (
                module == GATEWAY_PACKAGE or module.startswith(GATEWAY_PACKAGE + ".")
            ):
                yield node.lineno, node.col_offset, f"from {module} import ..."
        elif isinstance(node, ast.Call) and node.args:
            func = node.func
            name = (
                func.attr
                if isinstance(func, ast.Attribute)
                else getattr(func, "id", "")
            )
            first = node.args[0]
            if (
                name in {"import_module", "__import__"}
                and isinstance(first, ast.Constant)
                and isinstance(first.value, str)
                and (
                    first.value == GATEWAY_PACKAGE
                    or first.value.startswith(GATEWAY_PACKAGE + ".")
                )
            ):
                yield node.lineno, node.col_offset, f'{name}("{first.value}")'


def has_local_app_module(root: Path, path: str) -> bool:
    """True when the importing file sits next to its own `app` module or package."""
    folder = (root / path).parent
    return (folder / "app.py").is_file() or (folder / "app" / "__init__.py").is_file()


def scan_apache_imports_gateway(root: Path, files: list[str]) -> list[Finding]:
    findings: list[Finding] = []
    for path in files:
        if not path.endswith(".py") or not path.startswith(APACHE_ROOTS):
            continue
        text = read_text(root, path)
        if text is None or has_local_app_module(root, path):
            continue
        for line, col, what in imported_gateway_modules(text):
            findings.append(Finding("AMW002", path, line, col + 1, what))
    return findings


def comment_kind(comment: str) -> str | None:
    if SUPPRESSION.search(comment):
        return "silences a checker"
    if WORKAROUND.search(comment):
        return "excuses a workaround or defers work"
    return None


def scan_suppression_comments(root: Path, files: list[str]) -> list[Finding]:
    findings: list[Finding] = []
    for path in files:
        scanned = matches(path, COMMENT_SCAN_GLOBS) or matches(path, HASH_COMMENT_GLOBS)
        if not scanned or matches(path, COMMENT_SCAN_EXCLUDE):
            continue
        text = read_text(root, path)
        if text is None:
            continue
        if matches(path, HASH_COMMENT_GLOBS):
            for number, line in enumerate(text.splitlines(), start=1):
                match = HASH_COMMENT.search(line)
                kind = comment_kind(match.group(0)) if match else None
                if kind and match:
                    findings.append(
                        Finding("AMW003", path, number, match.start() + 1, kind)
                    )
        elif path.endswith(".py"):
            for line, col, comment in python_comments(text):
                kind = comment_kind(comment)
                if kind:
                    findings.append(Finding("AMW003", path, line, col + 1, kind))
        else:
            for number, col, comment in split_js(text)[1]:
                kind = comment_kind(comment)
                if kind:
                    findings.append(Finding("AMW003", path, number, col + 1, kind))
    return findings


TREE_SCANNERS: dict[str, Callable[[Path, list[str]], list[Finding]]] = {
    "AMW001": scan_dash_in_copy,
    "AMW002": scan_apache_imports_gateway,
    "AMW003": scan_suppression_comments,
}


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, check=True, text=True
    ).stdout


def commits_in_range(
    root: Path, base: str, head: str = "HEAD", merges: bool = False
) -> list[tuple[str, str]]:
    """Return (sha, message) for the commits in base..head.

    Merge commits are left out unless asked for. Nobody signs off a merge of the base
    branch, but run evidence taken on one still belongs to the pull request.
    """
    only = [] if merges else ["--no-merges"]
    out = git(root, "log", *only, "--format=%H%x1f%B%x1e", f"{base}..{head}")
    commits = []
    for record in out.split("\x1e"):
        record = record.strip("\n")
        if record:
            sha, _, message = record.partition("\x1f")
            commits.append((sha, message))
    return commits


def scan_commit_sign_off(commits: list[tuple[str, str]]) -> list[Finding]:
    findings = []
    for sha, message in commits:
        if not SIGN_OFF.search(message):
            subject = message.strip().splitlines()[0] if message.strip() else ""
            findings.append(Finding("AMW004", sha[:12], 0, 0, subject[:80]))
    return findings


def validation_section(body: str) -> str:
    """Return the text under the first Validation or Verification heading.

    The section runs to the next heading of the same level or a higher one. A deeper
    heading belongs to it. So does everything inside a code fence, where a line of
    captured output may start with a hash sign.
    """
    heading = re.compile(
        r"^(#{1,3})[ \t]*(?:Validation|Verification|How verified|Test plan|Tests)\b[^\n]*\n",
        re.IGNORECASE | re.MULTILINE,
    )
    match = heading.search(body)
    if not match:
        return ""
    closing = re.compile(rf"#{{1,{len(match.group(1))}}}[ \t]+\S")
    kept: list[str] = []
    fence = ""
    for line in body[match.end() :].splitlines(keepends=True):
        marker = FENCE_LINE.match(line)
        if marker and not fence:
            fence = marker.group(1)
        elif marker and fence:
            run, rest = marker.groups()
            if run[0] == fence[0] and len(run) >= len(fence) and not rest.strip():
                fence = ""
        elif not fence and closing.match(line):
            break
        kept.append(line)
    return "".join(kept)


def scan_pr_evidence(body: str, pr_commits: list[str]) -> list[Finding]:
    """Check that the body carries an evidence block for a commit in the pull request."""
    section = validation_section(body)
    blocks = EVIDENCE.findall(section)
    if not section.strip():
        return [Finding("AMW005", "pull request body", 0, 0, "no Validation section")]
    if not blocks:
        return [
            Finding(
                "AMW005", "pull request body", 0, 0, "Validation has no evidence block"
            )
        ]
    findings = []
    known = False
    for sha, exit_code, tree in blocks:
        in_pr = any(commit.startswith(sha) for commit in pr_commits)
        known = known or in_pr
        if in_pr and exit_code != "0":
            findings.append(
                Finding(
                    "AMW005",
                    "pull request body",
                    0,
                    0,
                    f"evidence for {sha} exited {exit_code}",
                )
            )
        if in_pr and tree == "dirty":
            findings.append(
                Finding(
                    "AMW005",
                    "pull request body",
                    0,
                    0,
                    f"evidence for {sha} was taken with uncommitted changes; commit, then run it again",
                )
            )
    if not known:
        findings.append(
            Finding(
                "AMW005",
                "pull request body",
                0,
                0,
                "evidence names no commit of this pull request: "
                + ", ".join(b[0] for b in blocks),
            )
        )
    return findings


def load_baseline(root: Path) -> dict:
    path = root / BASELINE_PATH
    if not path.is_file():
        return {"rules": {}}
    return json.loads(path.read_text(encoding="utf-8"))


def count_by_file(findings: list[Finding]) -> dict[str, int]:
    return dict(sorted(Counter(finding.path for finding in findings).items()))


def renames_since_baseline(root: Path) -> dict[str, str]:
    """Map each file renamed since the baseline was last committed to its old path."""
    try:
        commit = git(root, "log", "-1", "--format=%H", "--", BASELINE_PATH).strip()
        if not commit:
            return {}
        out = git(root, "diff", "--name-status", "-M", "-z", "--diff-filter=R", commit)
    except (OSError, subprocess.CalledProcessError):
        return {}
    fields = [field for field in out.split("\0") if field]
    return {fields[i + 2]: fields[i + 1] for i in range(0, len(fields) - 2, 3)}


def follow_renames(allowed: dict[str, int], renamed: dict[str, str]) -> dict[str, int]:
    """Give a renamed file the baseline its old path had. A moved file adds nothing."""
    moved = {
        new: allowed[old]
        for new, old in renamed.items()
        if new not in allowed and old in allowed
    }
    return {**allowed, **moved}


def over_baseline(findings: list[Finding], allowed: dict[str, int]) -> list[Finding]:
    """Keep the findings of files that hold more occurrences than their baseline."""
    counts = Counter(finding.path for finding in findings)
    return [f for f in findings if counts[f.path] > allowed.get(f.path, 0)]


def run_tree_rules(root: Path, rule_ids: list[str]) -> dict[str, list[Finding]]:
    files = tracked_files(root)
    return {rule_id: TREE_SCANNERS[rule_id](root, files) for rule_id in rule_ids}


def write_baseline(
    root: Path, results: dict[str, list[Finding]], allow_increase: bool
) -> list[str]:
    """Record current per-file counts. Refuse to raise a count unless allowed."""
    baseline = load_baseline(root)
    rules = baseline.setdefault("rules", {})
    renamed = renames_since_baseline(root)
    raised = []
    for rule_id, findings in results.items():
        current = count_by_file(findings)
        previous = rules.get(rule_id)
        if previous is not None and not allow_increase:
            known = follow_renames(previous, renamed)
            for path, count in current.items():
                if count > known.get(path, 0):
                    raised.append(f"{rule_id} {path}: {known.get(path, 0)} -> {count}")
        rules[rule_id] = current
    if raised:
        return raised
    # No commit id is stored: one read on a pull request branch is gone after a squash merge.
    baseline.pop("commit", None)
    baseline["totals"] = {
        rule_id: sum(files.values()) for rule_id, files in sorted(rules.items())
    }
    (root / BASELINE_PATH).parent.mkdir(parents=True, exist_ok=True)
    (root / BASELINE_PATH).write_text(
        json.dumps(baseline, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return []


def format_finding(finding: Finding, github: bool) -> str:
    rule = RULES[finding.rule]
    where = (
        finding.path
        if finding.line == 0
        else f"{finding.path}:{finding.line}:{finding.col}"
    )
    text = f"{where}: {rule.id} {rule.problem} ({finding.detail})"
    if not github:
        return text
    title = f"title={rule.id} {rule.name}"
    if finding.line:
        return (
            f"::warning file={finding.path},line={finding.line},{title}::"
            f"{rule.problem} ({finding.detail}) {rule.fix}"
        )
    return f"::warning {title}::{text} {rule.fix}"


def report(rule_id: str, findings: list[Finding], github: bool, out) -> None:
    if not findings:
        return
    rule = RULES[rule_id]
    for finding in findings:
        print(format_finding(finding, github), file=out)
    print(f"\n{rule.id} {rule.name}: {len(findings)} to fix.", file=out)
    print(f"  Why: {rule.problem}", file=out)
    print(f"  Fix: {rule.fix}\n", file=out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=REPO_ROOT)
    parser.add_argument(
        "--rule", action="append", choices=sorted(RULES), help="run only this rule"
    )
    parser.add_argument(
        "--count", action="store_true", help="print totals per rule and exit 0"
    )
    parser.add_argument("--update-baseline", action="store_true")
    parser.add_argument("--allow-increase", action="store_true")
    parser.add_argument(
        "--no-baseline", action="store_true", help="report every occurrence"
    )
    parser.add_argument("--advisory", action="store_true", help="report but exit 0")
    parser.add_argument(
        "--github", action="store_true", help="emit GitHub warning annotations"
    )
    parser.add_argument(
        "--base", help="base ref for AMW004 and AMW005, for example origin/main"
    )
    parser.add_argument(
        "--head",
        default="HEAD",
        help="last commit of the pull request for AMW004 and AMW005; HEAD if not given",
    )
    parser.add_argument(
        "--pr-body-file", type=Path, help="pull request body for AMW005"
    )
    args = parser.parse_args(argv)

    root = args.root.resolve()
    selected = args.rule or sorted(RULES)
    tree_rules = [rule_id for rule_id in selected if RULES[rule_id].kind == "tree"]
    results = run_tree_rules(root, tree_rules)

    if args.count:
        for rule_id in tree_rules:
            print(f"{rule_id} {RULES[rule_id].name}: {len(results[rule_id])}")
        return 0

    if args.update_baseline:
        raised = write_baseline(root, results, args.allow_increase)
        if raised:
            print("Baseline not written. These counts went up:", file=sys.stderr)
            for line in raised:
                print(f"  {line}", file=sys.stderr)
            print(
                "Fix the new occurrences. The baseline only goes down.", file=sys.stderr
            )
            return 1
        print(f"Wrote {BASELINE_PATH}")
        return 0

    baseline = {} if args.no_baseline else load_baseline(root).get("rules", {})
    renamed = renames_since_baseline(root) if baseline else {}
    failures = 0
    for rule_id in tree_rules:
        allowed = follow_renames(baseline.get(rule_id, {}), renamed)
        new = over_baseline(results[rule_id], allowed)
        report(rule_id, new, args.github, sys.stdout)
        failures += len(new)

    if "AMW004" in selected and args.base:
        unsigned = scan_commit_sign_off(commits_in_range(root, args.base, args.head))
        report("AMW004", unsigned, args.github, sys.stdout)
        failures += len(unsigned)

    if "AMW005" in selected and args.pr_body_file and args.base:
        body = args.pr_body_file.read_text(encoding="utf-8")
        in_range = commits_in_range(root, args.base, args.head, merges=True)
        shas = [sha for sha, _ in in_range]
        missing = scan_pr_evidence(body, shas)
        report("AMW005", missing, args.github, sys.stdout)
        failures += len(missing)

    if failures == 0:
        print("Correction checks passed.")
        return 0
    print(f"Correction checks found {failures} problem(s).")
    return 0 if args.advisory else 1


if __name__ == "__main__":
    raise SystemExit(main())
