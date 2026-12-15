#!/usr/bin/env python3
"""Deterministic checks that take the place of repeated review corrections.

Most rules here started as a correction that reviewers kept giving by hand.
AMW006 came from an import audit. A rule reports where the problem is and how
to fix its cause, so the next agent fixes the cause and does not patch around
the report.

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
from tempfile import TemporaryDirectory
from typing import NamedTuple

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
    """One thing to fix. `count` is above 1 when a finding stands for several."""

    rule: str
    path: str
    line: int
    col: int
    detail: str
    count: int = 1


class Commit(NamedTuple):
    sha: str
    message: str
    signed_off: bool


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
        Rule(
            id="AMW006",
            name="module-imports-router",
            pattern="module-imports-router",
            kind="tree",
            problem="Gateway module outside `app/routers` imports from a router.",
            fix=(
                "Routers are the gateway's HTTP layer and import the packages below "
                "them. A module below that imports a router back is tied to the "
                "transport and can close an import cycle. Move what the import needs "
                "out of the router into `app/services` or `app/core`, and import it "
                "from there in both places. A lazy import inside a function, "
                "importlib, or `# type: ignore` hides the import and does not fix it."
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

GATEWAY_APP = "gateway/app/"
ROUTERS_PACKAGE = f"{GATEWAY_PACKAGE}.routers"
# The routers themselves, and the entry point that mounts them.
ROUTERS_FOLDER = "gateway/app/routers/"
ENTRY_POINT = "gateway/app/main.py"
# The modules a file can get an import function from. `importlib.__import__` is the
# builtin under its other name.
IMPORT_HOMES = ("importlib", "builtins")
IMPORT_FUNCTIONS = {
    ("importlib", "import_module"),
    ("importlib", "__import__"),
    ("builtins", "__import__"),
}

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
# A browser ends a comment at --!> as well as at -->.
HTML_COMMENT = re.compile(r"<!--.*?--!?>", re.DOTALL)
MARKUP = re.compile(r"`[^`\r\n]*`|<!--")
COMMENT_END = re.compile(r"--!?>")
# A line of Markdown ends at a line feed, a carriage return, or the two together.
# str.splitlines() also breaks at form feeds and other separators, which do not
# end a line on GitHub.
LINE = re.compile(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+")
HASH_COMMENT = re.compile(r"(?:^|\s)#(?!!)(.*)$")

HTML_DASH_ENTITY = re.compile(
    r"&(?:mdash|ndash|#0*821[12]|#x0*201[34]);", re.IGNORECASE
)
# Git reads the Signed-off-by trailers of a commit; this is what one must hold.
SIGN_OFF = re.compile(r".+ <.+>")
TRAILER_GAP = "\x1d"
SIGN_OFF_TRAILERS = "%(trailers:key=Signed-off-by,valueonly,separator=%x1d)"
SIGN_OFF_LINE = re.compile(r"^Signed-off-by: .+ <.+>$", re.MULTILINE)
SIGN_OFF_MISPLACED = (
    "it has a Signed-off-by line, but not in the trailer block that ends the "
    "message, so git does not read it as a trailer"
)
EVIDENCE = re.compile(
    r" {0,3}<!--\s*amw-evidence\s+commit=([0-9a-f]{7,40})\s+exit=(-?\d+)"
    r"(?:\s+tree=(clean|dirty))?\s*-->[ \t\r\n]*\Z"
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
        # A file in a merge conflict is listed once per stage.
        return sorted(
            {path for path in out.split("\0") if path and (root / path).is_file()}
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


def scan_apache_imports_gateway(root: Path, files: list[str]) -> list[Finding]:
    findings: list[Finding] = []
    for path in files:
        if not path.endswith(".py") or not path.startswith(APACHE_ROOTS):
            continue
        text = read_text(root, path)
        folder = (root / path).parent
        # A local `app` package is what `app` names there, submodules and all.
        if text is None or (folder / "app" / "__init__.py").is_file():
            continue
        # A sibling app.py is a module, so it cannot provide a submodule of `app`.
        module_beside = (folder / "app.py").is_file()
        for line, col, what in imported_gateway_modules(text):
            if module_beside and f"{GATEWAY_PACKAGE}." not in what:
                continue
            findings.append(Finding("AMW002", path, line, col + 1, what))
    return findings


# A value that is there but not written out, so that it is never taken for one that
# is not there at all.
UNREAD = object()

IMPORT_PARAMETERS = {
    "import_module": ("name", "package"),
    "__import__": ("name", "globals", "locals", "fromlist", "level"),
}


def arguments(call: ast.Call, function: str) -> dict[str, ast.expr] | None:
    """What a call passes for each parameter of `function`.

    None when `*` or `**` hides that, or when the function does not take the call.
    """
    names = IMPORT_PARAMETERS[function]
    if len(call.args) > len(names):
        return None
    if any(isinstance(item, ast.Starred) for item in call.args):
        return None
    given = dict(zip(names, call.args))
    for item in call.keywords:
        # `**options` is a keyword with no name.
        if item.arg not in names or item.arg in given:
            return None
        given[item.arg] = item.value
    return given


def written(node: ast.expr | None) -> object:
    """The value of a constant, or of a list, tuple or set of them. None for no node."""
    if node is None:
        return None
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        items = [written(item) for item in node.elts]
        return UNREAD if UNREAD in items else items
    return UNREAD


def import_bindings(
    tree: ast.AST,
) -> tuple[dict[str, set[tuple[str, str]]], set[str]]:
    """What a file's import statements make of each name, and the names bound otherwise.

    `from importlib import import_module as load` gives `load` the meaning
    `("importlib", "import_module")`, and `import importlib as il` gives `il` the
    meaning `("importlib", "")`. This reads the whole file and knows neither the order
    it runs in nor scope. So a name has every meaning an import statement gives it,
    and a name that the file also binds or deletes in any other way has none that can
    be trusted.
    """
    # The builtin needs no import statement.
    meanings = {"__import__": {("builtins", "__import__")}}
    other: set[str] = set()
    # `load: object` gives `load` no value, so in a module or a class it changes
    # nothing. In a function it still makes `load` a local name.
    unbound = {
        id(node.target)
        for node in ast.walk(tree)
        if isinstance(node, ast.AnnAssign) and node.value is None
    }
    for function in ast.walk(tree):
        if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            unbound.difference_update(id(node) for node in ast.walk(function))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                # `import importlib.util` binds `importlib`. With `as`, only the
                # module itself is bound to the new name.
                home = alias.name if alias.asname else alias.name.split(".")[0]
                if home in IMPORT_HOMES:
                    meanings.setdefault(alias.asname or home, set()).add((home, ""))
                else:
                    other.add(alias.asname or home)
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                bound = alias.asname or alias.name
                found = ("" if node.level else node.module or "", alias.name)
                if found in IMPORT_FUNCTIONS:
                    meanings.setdefault(bound, set()).add(found)
                else:
                    other.add(bound)
        elif isinstance(node, ast.Name):
            if not isinstance(node.ctx, ast.Load) and id(node) not in unbound:
                other.add(node.id)
        elif not isinstance(node, (ast.alias, ast.keyword)):
            # Functions, classes, parameters, `except ... as`, match patterns and type
            # parameters each keep the name they bind in one of these fields.
            for field in ("name", "arg", "rest"):
                bound = getattr(node, field, None)
                if isinstance(bound, str):
                    other.add(bound)
    return {name: m for name, m in meanings.items() if name not in other}, other


def is_test_module(path: str) -> bool:
    """A Python test file, judged by whole path parts: `latest_prices.py` is not one."""
    *folders, name = path.split("/")
    return (
        not {"tests", "test"}.isdisjoint(folders)
        or name == "conftest.py"
        or (name.startswith("test_") and name.endswith(".py"))
        or name.endswith("_test.py")
    )


def imported_router_modules(source: str, path: str) -> Iterable[tuple[int, int, str]]:
    """Yield each import of `app.routers` in a gateway module that can be read in full."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return
    # gateway/app/services/demo.py and gateway/app/services/__init__.py are both in
    # the package app.services, which is what one leading dot names. `__name__` is
    # one part longer than that in demo.py, and the same in __init__.py.
    *package, file_name = path.removeprefix("gateway/").split("/")
    stem = file_name.removesuffix(".py")
    module_name = package if stem == "__init__" else [*package, stem]
    meanings, other = import_bindings(tree)

    def is_router(module: str) -> bool:
        return module == ROUTERS_PACKAGE or module.startswith(ROUTERS_PACKAGE + ".")

    def absolute(name: str, level: int, base: list[str] | None) -> str | None:
        """Resolve a name with `level` leading dots. None when it cannot be."""
        if not level:
            return name
        # Dots count from a package. With none that can be read there is no answer,
        # and with none at all Python refuses the import.
        if base is None:
            return None
        kept = len(base) - (level - 1)
        if kept <= 0:
            return None
        return ".".join([*base[:kept], *(name.split(".") if name else [])])

    def called(func: ast.expr) -> list[str]:
        """Each of `import_module` and `__import__` that the call may be."""
        if isinstance(func, ast.Name):
            return sorted({name for _, name in meanings.get(func.id, ()) if name})
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            homes = {home for home, name in meanings.get(func.value.id, ()) if not name}
            if any((home, func.attr) in IMPORT_FUNCTIONS for home in homes):
                return [func.attr]
        return []

    def own(node: ast.expr | None, name: str) -> bool:
        """Whether this is a name Python sets for every module, and the file does not."""
        return isinstance(node, ast.Name) and node.id == name and name not in other

    def given_package(node: ast.expr | None) -> list[str] | None:
        """The package `import_module` is told to count dots from."""
        if own(node, "__package__"):
            return package
        if own(node, "__name__"):
            return module_name
        anchor = written(node)
        return anchor.split(".") if isinstance(anchor, str) and anchor else None

    def globals_package(node: ast.expr | None) -> list[str] | None:
        """The package the globals handed to `__import__` put a relative name in."""
        if (
            isinstance(node, ast.Call)
            and own(node.func, "globals")
            and not node.args
            and not node.keywords
        ):
            return package
        if isinstance(node, ast.Dict):
            anchor: object = None
            for key, value in zip(node.keys, node.values):
                if key is None or written(key) is UNREAD:
                    # `**other` or a computed key may bring its own `__package__`,
                    # so what came before it is no longer known.
                    anchor = None
                elif written(key) == "__package__":
                    anchor = written(value)
            return anchor.split(".") if isinstance(anchor, str) and anchor else None
        return None

    def router_called(call: ast.Call, function: str) -> str | None:
        """The router a call imports when it is read as a call of `function`."""
        given = arguments(call, function)
        if given is None:
            return None
        name = written(given.get("name"))
        if not isinstance(name, str):
            return None
        listed: list[str] = []
        if function == "import_module":
            # import_module("..routers.mcp", __package__) is a relative import too.
            bare = name.lstrip(".")
            level, name = len(name) - len(bare), bare
            base = given_package(given.get("package"))
        else:
            counted = written(given["level"]) if "level" in given else 0
            if not isinstance(counted, int) or counted < 0:
                return None
            level = counted
            base = globals_package(given.get("globals"))
            names = written(given.get("fromlist"))
            if isinstance(names, list):
                # Python takes strings here and refuses anything else.
                listed = names if all(isinstance(item, str) for item in names) else []
        module = absolute(name, level, base)
        if module is None:
            return None
        # A fromlist imports the submodules it names, as `from app import routers` does.
        candidates = (module, *(f"{module}.{item}" for item in listed))
        return next((found for found in candidates if is_router(found)), None)

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if is_router(alias.name):
                    yield node.lineno, node.col_offset, f"import {alias.name}"
        elif isinstance(node, ast.ImportFrom):
            module = absolute(node.module or "", node.level, package)
            if module is None:
                continue
            if is_router(module):
                yield node.lineno, node.col_offset, f"from {module} import ..."
            elif module == GATEWAY_PACKAGE and any(
                alias.name == "routers" for alias in node.names
            ):
                yield node.lineno, node.col_offset, "from app import routers"
        elif isinstance(node, ast.Call):
            for function in called(node.func):
                found = router_called(node, function)
                if found is not None:
                    yield node.lineno, node.col_offset, f'{function}("{found}")'
                    break


def scan_router_imports(root: Path, files: list[str]) -> list[Finding]:
    findings: list[Finding] = []
    for path in files:
        if (
            not path.endswith(".py")
            or not path.startswith(GATEWAY_APP)
            or path.startswith(ROUTERS_FOLDER)
            or path == ENTRY_POINT
            or is_test_module(path)
        ):
            continue
        text = read_text(root, path)
        if text is None:
            continue
        for line, col, what in imported_router_modules(text, path):
            findings.append(Finding("AMW006", path, line, col + 1, what))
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
    "AMW006": scan_router_imports,
}


def git(root: Path, *args: str) -> str:
    # Signature diagnostics precede the format string when log.showSignature is on.
    if args[0] == "log":
        args = ("log", "--no-show-signature", *args[1:])
    return subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, check=True, text=True
    ).stdout


def signed_off(trailers: str) -> bool:
    """Say whether the Signed-off-by trailers git found name a person and an address.

    `trailers` is what the SIGN_OFF_TRAILERS format prints for one commit. Git reads
    trailers from the last paragraph of a message and nowhere else. A Signed-off-by
    line higher up is not one: `git commit -s` never puts it there.
    """
    return any(
        SIGN_OFF.fullmatch(value.strip()) for value in trailers.split(TRAILER_GAP)
    )


def log_records(out: str, fields: int) -> list[list[str]]:
    """Split `git log` output whose format ends every field with %x00.

    A commit message can hold any byte but that one, so no message can be taken for
    the end of a field. Git starts each commit after the first on a new line.
    """
    parts = out.split("\0")[:-1]
    if len(parts) % fields:
        raise ValueError(f"git log printed {len(parts)} fields, not rows of {fields}")
    return [
        [parts[start].lstrip("\n"), *parts[start + 1 : start + fields]]
        for start in range(0, len(parts), fields)
    ]


def commit_log(root: Path, *revisions: str) -> list[Commit]:
    """Return the commits `git log` lists for the given revisions and options."""
    out = git(root, "log", f"--format=%H%x00{SIGN_OFF_TRAILERS}%x00%B%x00", *revisions)
    return [
        Commit(sha, message.rstrip("\n"), signed_off(trailers))
        for sha, trailers, message in log_records(out, 3)
    ]


def commits_in_range(
    root: Path, base: str, head: str = "HEAD", merges: bool = False
) -> list[Commit]:
    """Return the commits in base..head.

    Merge commits are left out unless asked for. Nobody signs off a merge of the base
    branch, but run evidence taken on one still belongs to the pull request.
    """
    only = [] if merges else ["--no-merges"]
    return commit_log(root, *only, f"{base}..{head}")


def scan_commit_sign_off(commits: list[Commit]) -> list[Finding]:
    findings = []
    for commit in commits:
        if not commit.signed_off:
            message = commit.message.strip()
            detail = message.split("\n", 1)[0][:80]
            if SIGN_OFF_LINE.search(message):
                detail += "; " + SIGN_OFF_MISPLACED
            findings.append(Finding("AMW004", commit.sha[:12], 0, 0, detail))
    return findings


def markdown_lines(text: str, start: int = 0) -> Iterable[tuple[str, bool, bool]]:
    """Yield each original line, whether fenced, and whether it starts in a comment.

    A template can quote an unmatched fence. Captured output can quote an
    unclosed comment. Whichever opens first owns the text until it closes.
    """
    comment = False
    fence = ""
    for found in LINE.finditer(text, start):
        line = found.group()
        marker = FENCE_LINE.match(line)
        if fence:
            yield line, True, False
            if marker:
                run, rest = marker.groups()
                closes = run[0] == fence[0] and len(run) >= len(fence)
                if closes and not rest.strip(" \t\r\n"):
                    fence = ""
            continue
        # Backticks after an opening run of backticks make the line inline code.
        if (
            not comment
            and marker
            and not (marker.group(1)[0] == "`" and "`" in marker.group(2))
        ):
            fence = marker.group(1)
            yield line, True, False
            continue
        yield line, False, comment
        pos = 0
        while token := (COMMENT_END if comment else MARKUP).search(line, pos):
            pos = token.end()
            if comment or token.group() == "<!--":
                comment = not comment


def fenced(text: str, start: int = 0) -> Iterable[tuple[str, bool]]:
    """Fence delimiters belong to the fence, as do lines up to its closer."""
    for line, inside, _ in markdown_lines(text, start):
        yield line, inside


def validation_section(body: str) -> str:
    """Return the text under the first Validation or Verification heading.

    The section runs to the next heading of the same level or a higher one. A deeper
    heading belongs to it. Nothing inside a code fence or an HTML comment is a heading:
    a line of captured output may start with a hash sign, and an example or a template
    note may show this very heading.
    """
    heading = re.compile(
        r" {0,3}(#{1,3})[ \t]*(?:Validation|Verification|How verified|Test plan|Tests)\b",
        re.IGNORECASE,
    )
    closing: re.Pattern[str] | None = None
    kept: list[str] = []
    for line, in_fence, in_comment in markdown_lines(body):
        quoted = in_fence or in_comment
        if closing is None:
            match = None if quoted else heading.match(line)
            if match:
                level = len(match.group(1))
                closing = re.compile(rf" {{0,3}}#{{1,{level}}}[ \t]+\S")
            continue
        if not quoted and closing.match(line):
            break
        if not kept and in_comment:
            # The discarded heading opened a comment. Preserve that state
            # when evidence and fence checks parse the section on its own.
            kept.append("<!--\n")
        kept.append(line)
    return "".join(kept)


def evidence_blocks(section: str) -> list[tuple[str, str, str]]:
    """Return (commit, exit code, tree) for each evidence marker outside a code fence.

    `evidence.py` prints the marker on its own line, above the fence that holds the
    output. A marker inside a fence is an example or captured output, and one that
    shares its line with other text is a mention. Neither is a run.
    """
    found = (
        EVIDENCE.match(line)
        for line, in_fence, in_comment in markdown_lines(section)
        if not in_fence and not in_comment
    )
    return [marker.groups(default="") for marker in found if marker]


def scan_pr_evidence(body: str, pr_commits: list[str]) -> list[Finding]:
    """Check that the body carries an evidence block for a commit in the pull request."""
    section = validation_section(body)
    blocks = evidence_blocks(section)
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


# What shows the lines a branch added to a file, whatever its base has done since.
# Asked for one path only, git shows a renamed file whole.
BRANCH_DIFF = "git diff --merge-base <base> -- <file>"
RENAMED_DIFF = "git diff --merge-base -M <base> -- <old path> <file>"


def count_by_file(findings: list[Finding]) -> dict[str, int]:
    return dict(sorted(Counter(finding.path for finding in findings).items()))


def renames_since_baseline(root: Path) -> dict[str, str]:
    """Map each file renamed since the baseline was last committed to its old path."""
    try:
        commit = git(root, "log", "-1", "--format=%H", "--", BASELINE_PATH).strip()
        if not commit:
            return {}
        # A staged forwarding page at the original path would hide a committed
        # rename in an endpoint diff. Follow each subsequent move in order.
        moved: dict[str, str] = {}
        for revisions in ((commit, "HEAD"), ("--cached", "HEAD"), ()):
            out = git(
                root, "diff", "--name-status", "-M", "-z", "--diff-filter=R", *revisions
            )
            fields = out.rstrip("\0").split("\0")
            for i in range(0, len(fields) - 2, 3):
                old, new = fields[i + 1 : i + 3]
                if old not in moved.values():
                    moved[new] = moved.pop(old, old)
        return moved
    except (OSError, subprocess.CalledProcessError):
        return {}


def follow_renames(allowed: dict[str, int], renamed: dict[str, str]) -> dict[str, int]:
    """Give a renamed file the baseline its old path had. A moved file adds nothing.

    The allowance moves with the file, so a new file at the old path starts with none.
    """
    moved = {
        new: allowed[old]
        for new, old in renamed.items()
        if new not in allowed and old in allowed
    }
    spent = {renamed[new] for new in moved}
    return {
        **{path: count for path, count in allowed.items() if path not in spent},
        **moved,
    }


def over_baseline(findings: list[Finding], allowed: dict[str, int]) -> list[Finding]:
    """Keep what each file holds beyond its baseline.

    A file with no baseline is new to the rule, so each occurrence in it is new and is
    reported where it stands. A file with a baseline also holds the old occurrences, and
    the baseline counts them without recording their lines. Such a file gets one finding
    that says how far over its baseline it is. That is a count of the whole file: it
    does not say which change added the occurrences.
    """
    counts = Counter(finding.path for finding in findings)
    kept: list[Finding] = []
    summed: set[str] = set()
    for finding in findings:
        here, known = counts[finding.path], allowed.get(finding.path, 0)
        if here <= known:
            continue
        if not known:
            kept.append(finding)
        elif finding.path not in summed:
            summed.add(finding.path)
            over = here - known
            detail = f"{here} here, {known} in the baseline: {over} over"
            kept.append(Finding(finding.rule, finding.path, 0, 0, detail, over))
    return kept


def total(findings: list[Finding]) -> int:
    return sum(finding.count for finding in findings)


def run_tree_rules(root: Path, rule_ids: list[str]) -> dict[str, list[Finding]]:
    files = tracked_files(root)
    return {rule_id: TREE_SCANNERS[rule_id](root, files) for rule_id in rule_ids}


def run_tree_rules_at(
    root: Path, revision: str, rule_ids: list[str]
) -> dict[str, list[Finding]]:
    """Run the tree rules on the files of one commit instead of on the checkout.

    The commit is written out to a scratch folder through an index of its own, so
    edits, staged changes and untracked files in the checkout play no part in the
    result. Git writes the files the way a checkout would: attributes and filters set
    for this clone apply, and a symbolic link is read through, as in a working tree.
    """
    with TemporaryDirectory() as temp:
        scratch = Path(temp) / "tree"
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(temp) / "index")}
        for command in (
            ("read-tree", revision),
            ("checkout-index", "--all", f"--prefix={scratch}{os.sep}"),
        ):
            subprocess.run(
                ["git", "-C", str(root), *command],
                capture_output=True,
                check=True,
                env=env,
            )
        listed = subprocess.run(
            ["git", "-C", str(root), "ls-tree", "-r", "-z", "--name-only", revision],
            capture_output=True,
            check=True,
        ).stdout.decode("utf-8", "surrogateescape")
        files = sorted(
            path for path in listed.split("\0") if path and (scratch / path).is_file()
        )
        return {rule_id: TREE_SCANNERS[rule_id](scratch, files) for rule_id in rule_ids}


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
    if rule.kind == "tree":
        return (
            f"::warning file={finding.path},{title}::"
            f"{rule.problem} ({finding.detail}) {rule.fix}"
        )
    return f"::warning {title}::{text} {rule.fix}"


def report(rule_id: str, findings: list[Finding], github: bool, out) -> None:
    if not findings:
        return
    rule = RULES[rule_id]
    for finding in findings:
        print(format_finding(finding, github), file=out)
    print(f"\n{rule.id} {rule.name}: {total(findings)} to fix.", file=out)
    print(f"  Why: {rule.problem}", file=out)
    if rule.kind == "tree" and any(finding.line == 0 for finding in findings):
        print(
            "  Where: a file with a baseline is counted as a whole, so no lines are "
            "listed and the count does not say which change went over. To see what "
            f"your branch added, run: {BRANCH_DIFF} (for a file the branch renamed: "
            f"{RENAMED_DIFF})",
            file=out,
        )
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
    # A rule asked for by name must not be skipped and then reported as passed.
    named = args.rule or []
    if "AMW004" in named and not args.base:
        parser.error("AMW004 needs --base")
    if "AMW005" in named and not (args.base and args.pr_body_file):
        parser.error("AMW005 needs --base and --pr-body-file")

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
        failures += total(new)

    if "AMW004" in selected and args.base:
        unsigned = scan_commit_sign_off(commits_in_range(root, args.base, args.head))
        report("AMW004", unsigned, args.github, sys.stdout)
        failures += len(unsigned)

    if "AMW005" in selected and args.pr_body_file and args.base:
        body = args.pr_body_file.read_text(encoding="utf-8")
        in_range = commits_in_range(root, args.base, args.head, merges=True)
        shas = [commit.sha for commit in in_range]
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
