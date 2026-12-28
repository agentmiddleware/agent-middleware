#!/usr/bin/env bash
# PreToolUse / PermissionRequest guard: block secret shapes and disallowed
# write/mutation targets before execution. Hooks run OUTSIDE the sandbox -
# keep this tiny and reviewed.
#
# Path policy (parsed from JSON, not raw substring match):
# - UserPromptSubmit: never blocked for path mentions (agents must be able to
#   reference .agents/memory/MEMORY.md in prompts).
# - Read-only tools (Read, read_file, Glob, Grep, LS, WebFetch, ...): allowed
#   even when arguments name protected paths.
# - Write/edit/delete/shell-mutation tools targeting protected paths exit 2.
# Protected paths (case-insensitive): AGENTS.md, .agents/, .muse/, .git/,
# .husky/, settings.json.
#
# Payload is read from a temp file (not the environment) so large tool inputs
# cannot bypass the guard via ARG_MAX / MAX_ARG_STRLEN failures.
set -euo pipefail
payload_file="$(mktemp)"
trap 'rm -f "$payload_file"' EXIT
cat > "$payload_file"
python3 - "$payload_file" <<'PY'
import fnmatch
import json
import re
import sys
from pathlib import Path

READ_ONLY_TOOLS = {
    "read",
    "read_file",
    "glob",
    "grep",
    "ls",
    "listdir",
    "webfetch",
    "websearch",
    "semanticsearch",
    "semsearch",
    "searchfiles",
    "notebook_read",
    "readlints",
    "getdiagnostics",
}

WRITE_TOOLS = {
    "write",
    "write_file",
    "edit",
    "edit_file",
    "strreplace",
    "delete",
    "multiedit",
    "applypatch",
    "apply_patch",
    "create",
    "create_file",
    "delete_file",
    "editnotebook",
    "notebook_edit",
}

SHELL_TOOLS = {
    "bash",
    "shell",
    "execute",
    "run_terminal_cmd",
    "exec_command",
}

# Delimiters around protected names include shell metacharacters and backticks.
_BOUND = r"""(?:^|[\s\"'`=/;|&<>()])"""
_END = r"""(?:$|[\s\"'`;|&<>()])"""

PROTECTED_PATH_RE = re.compile(
    rf"{_BOUND}agents\.md{_END}"
    r"|(?:^|/)\.agents/(?:$|.)"
    r"|(?:^|/)\.muse/(?:$|.)"
    r"|(?:^|/)\.git/(?:$|.)"
    r"|(?:^|/)\.husky/(?:$|.)"
    rf"|{_BOUND}settings\.json{_END}",
    re.IGNORECASE,
)

BARE_DIR_RE = re.compile(
    rf"{_BOUND}\.(?:agents|muse|git|husky){_END}",
    re.IGNORECASE,
)

SECRET_RE = re.compile(
    # Allow hyphens inside sk- values (sk-proj-..., sk-ant-...).
    r"(sk-[A-Za-z0-9_-]{20,}"
    r"|ghp_[A-Za-z0-9]{20,}"
    r"|AKIA[0-9A-Z]{16}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----)"
)

SHELL_MUTATION_RE = re.compile(
    r"(?:^|[;&|]\s*|\n\s*)"
    r"(?:rm|mv|cp|tee|dd|truncate|chmod|chown|mkdir|touch|install)\b"
    r"|>>|"
    r"(?:^|[;&|]\s*|\n\s*)(?:cat|printf|echo)\s+.*>"
    r"|sed\s+-i"
    r"|\bfind\b[\s\S]*?(?:-delete\b|-exec(?:dir)?\b|-ok(?:dir)?\b)"
    # Hidden mutations: command/process substitution, xargs, interpreters.
    r"|`|\$\(|\$\{|<\("
    r"|\bxargs\b"
    r"|\b(?:python3?|perl|ruby|node|php|osascript)\b",
    re.IGNORECASE,
)

# Each shell segment must match this when a protected path is named.
SHELL_READ_SEGMENT_RE = re.compile(
    r"^(?:"
    r"cd\s+\S+"
    r"|(?:cat|head|tail|less|more|bat|rg|grep|ls|stat|file|wc|nl)\b"
    r"|find\b(?![\s\S]*(?:-delete\b|-exec(?:dir)?\b|-ok(?:dir)?\b))"
    r"|git\s+(?:status|log|diff|show|cat-file|ls-files|grep)\b"
    r")",
    re.IGNORECASE,
)

PATH_KEYS = {
    "file_path",
    "path",
    "target",
    "destination",
    "filename",
    "filepath",
    "patch",
}

PROTECTED_NAMES = (
    "agents.md",
    "settings.json",
    ".agents",
    ".muse",
    ".git",
    ".husky",
)


def walk_strings(value, out):
    if isinstance(value, str):
        out.append(value)
    elif isinstance(value, dict):
        for item in value.values():
            walk_strings(item, out)
    elif isinstance(value, list):
        for item in value:
            walk_strings(item, out)


def path_candidates(tool_input):
    found = []
    if not isinstance(tool_input, dict):
        return found
    for key, value in tool_input.items():
        if key in PATH_KEYS and isinstance(value, str):
            found.append(value)
        elif key == "command" and isinstance(value, str):
            found.append(value)
        elif key == "paths" and isinstance(value, list):
            found.extend(item for item in value if isinstance(item, str))
    if not found:
        walk_strings(tool_input, found)
    return found


def is_protected(text: str) -> bool:
    normalized = text.replace("\\", "/")
    folded = normalized.casefold()
    if PROTECTED_PATH_RE.search(folded):
        return True
    if any(
        marker in folded
        for marker in (".agents/", ".muse/", ".git/", ".husky/")
    ):
        return True
    if BARE_DIR_RE.search(folded):
        return True
    return False


def _brace_parts(token: str) -> list[str]:
    if "{" not in token or "}" not in token:
        return [token]
    start = token.find("{")
    end = token.rfind("}")
    if end <= start:
        return [token]
    prefix = token[:start]
    suffix = token[end + 1 :]
    inner = token[start + 1 : end]
    return [f"{prefix}{part}{suffix}" for part in inner.split(",")]


def token_targets_protected(token: str) -> bool:
    cleaned = token.strip().strip("'\"`").replace("\\", "/").casefold()
    if not cleaned:
        return False
    for part in _brace_parts(cleaned):
        part = part.strip().strip("'\"`")
        if is_protected(part):
            return True
        base = part.rsplit("/", 1)[-1]
        if any(c in base for c in "*?[]"):
            for name in PROTECTED_NAMES:
                if fnmatch.fnmatch(name, base) or fnmatch.fnmatch(name, part):
                    return True
        elif base in PROTECTED_NAMES or part in PROTECTED_NAMES:
            return True
    return False


def shell_glob_targets_protected(command: str) -> bool:
    for token in re.split(r"[\s;|&<>()]+", command):
        if token_targets_protected(token):
            return True
    return False


def shell_is_read_only(command: str) -> bool:
    """Allow only pure read segments when a protected path is named.

    A leading read command is not enough: later segments, command
    substitution, xargs, and interpreters can still mutate.
    """
    if SHELL_MUTATION_RE.search(command):
        return False
    parts = [
        part.strip()
        for part in re.split(r"(?:&&|\|\||[;&|\n])", command)
        if part.strip()
    ]
    if not parts:
        return False
    return all(SHELL_READ_SEGMENT_RE.match(part) for part in parts)


raw = Path(sys.argv[1]).read_text(encoding="utf-8")
try:
    data = json.loads(raw) if raw.strip() else {}
except json.JSONDecodeError:
    print("blocked: invalid hook payload JSON", file=sys.stderr)
    sys.exit(2)

if not isinstance(data, dict):
    print("blocked: invalid hook payload JSON", file=sys.stderr)
    sys.exit(2)

event = (
    data.get("hook_event_name")
    or data.get("event_name")
    or data.get("event")
    or ""
)
if isinstance(event, str) and event == "UserPromptSubmit":
    if SECRET_RE.search(raw):
        print("blocked: secret shape in tool call", file=sys.stderr)
        sys.exit(2)
    sys.exit(0)

tool_name = data.get("tool_name") or data.get("toolName") or ""
if not isinstance(tool_name, str):
    tool_name = ""
tool_key = tool_name.casefold()

tool_input = data.get("tool_input") or data.get("toolInput") or data.get("input") or {}
candidates = path_candidates(tool_input) if isinstance(tool_input, dict) else []
if not candidates:
    candidates = [raw]

command = ""
if isinstance(tool_input, dict) and isinstance(tool_input.get("command"), str):
    command = tool_input["command"]

targets_protected = any(is_protected(item) for item in candidates)
if tool_key in SHELL_TOOLS or (not tool_key and command):
    targets_protected = targets_protected or shell_glob_targets_protected(
        command or " ".join(candidates)
    )

if tool_key in READ_ONLY_TOOLS:
    pass
elif tool_key in WRITE_TOOLS and targets_protected:
    print("blocked: disallowed path in tool call", file=sys.stderr)
    sys.exit(2)
elif tool_key in SHELL_TOOLS and targets_protected:
    if not command:
        command = " ".join(candidates)
    if not shell_is_read_only(command):
        print("blocked: disallowed path in tool call", file=sys.stderr)
        sys.exit(2)
elif tool_key and tool_key not in READ_ONLY_TOOLS and targets_protected:
    # Unknown tools that name a protected path are treated as write-capable.
    print("blocked: disallowed path in tool call", file=sys.stderr)
    sys.exit(2)
elif (
    not tool_key
    and targets_protected
    and event in {"PreToolUse", "PermissionRequest", ""}
):
    writeish = (
        '"Write"',
        '"write_file"',
        '"Edit"',
        '"edit_file"',
        '"StrReplace"',
        '"Delete"',
        '"Bash"',
        '"bash"',
        '"Shell"',
        '"exec_command"',
        '"apply_patch"',
    )
    if any(needle.casefold() in raw.casefold() for needle in writeish):
        print("blocked: disallowed path in tool call", file=sys.stderr)
        sys.exit(2)

if SECRET_RE.search(raw):
    print("blocked: secret shape in tool call", file=sys.stderr)
    sys.exit(2)

sys.exit(0)
PY
