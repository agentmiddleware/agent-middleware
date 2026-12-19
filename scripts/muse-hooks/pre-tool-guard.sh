#!/usr/bin/env bash
# PreToolUse / PermissionRequest guard: block secret shapes and disallowed
# write/mutation targets before execution. Hooks run OUTSIDE the sandbox -
# keep this tiny and reviewed.
#
# Path policy (parsed from JSON, not raw substring match):
# - UserPromptSubmit: never blocked for path mentions (agents must be able to
#   reference .agents/memory/MEMORY.md in prompts).
# - Read-only tools (Read, Glob, Grep, LS, WebFetch, ...): allowed even when
#   arguments name protected paths.
# - Write/edit/delete/shell-mutation tools targeting protected paths exit 2.
# Protected paths: AGENTS.md, .agents/, .muse/, .git/, .husky/, settings.json.
set -euo pipefail
payload="$(cat)"
PAYLOAD="$payload" python3 - <<'PY'
import json
import os
import re
import sys

READ_ONLY_TOOLS = {
    "Read",
    "Glob",
    "Grep",
    "LS",
    "ListDir",
    "WebFetch",
    "WebSearch",
    "SemanticSearch",
    "SemSearch",
    "SearchFiles",
    "notebook_read",
    "ReadLints",
    "GetDiagnostics",
}

WRITE_TOOLS = {
    "Write",
    "Edit",
    "StrReplace",
    "Delete",
    "MultiEdit",
    "ApplyPatch",
    "Create",
    "create_file",
    "delete_file",
    "EditNotebook",
    "notebook_edit",
}

SHELL_TOOLS = {"Bash", "Shell", "Execute", "run_terminal_cmd"}

PROTECTED_PATH_RE = re.compile(
    r"(?:^|/)(?:AGENTS\.md)(?:$|/)"
    r"|(?:^|/)\.agents/"
    r"|(?:^|/)\.muse/"
    r"|(?:^|/)\.git/"
    r"|(?:^|/)\.husky/"
    r"|(?:^|/)settings\.json(?:$|/)"
)

SECRET_RE = re.compile(
    r"(sk-[A-Za-z0-9]{20,}"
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
)

PATH_KEYS = {
    "file_path",
    "path",
    "target",
    "destination",
    "filename",
    "filepath",
}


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
    if PROTECTED_PATH_RE.search(normalized):
        return True
    if re.search(r"(?:^|[\s\"'=/])AGENTS\.md(?:$|[\s\"'])", normalized):
        return True
    if re.search(r"(?:^|[\s\"'=/])settings\.json(?:$|[\s\"'])", normalized):
        return True
    if any(
        marker in normalized
        for marker in (".agents/", ".muse/", ".git/", ".husky/")
    ):
        return True
    return False


raw = os.environ.get("PAYLOAD") or ""
try:
    data = json.loads(raw) if raw.strip() else {}
except json.JSONDecodeError:
    data = {}

if not isinstance(data, dict):
    data = {}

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

tool_input = data.get("tool_input") or data.get("toolInput") or data.get("input") or {}
candidates = path_candidates(tool_input) if isinstance(tool_input, dict) else []
if not candidates:
    candidates = [raw]

targets_protected = any(is_protected(item) for item in candidates)

if tool_name in READ_ONLY_TOOLS:
    pass
elif tool_name in WRITE_TOOLS and targets_protected:
    print("blocked: disallowed path in tool call", file=sys.stderr)
    sys.exit(2)
elif tool_name in SHELL_TOOLS and targets_protected:
    command = ""
    if isinstance(tool_input, dict) and isinstance(tool_input.get("command"), str):
        command = tool_input["command"]
    else:
        command = " ".join(candidates)
    read_only_shell = bool(
        re.match(
            r"^\s*(?:cd\s+\S+\s*(?:&&|;)\s*)?"
            r"(?:cat|head|tail|less|more|bat|rg|grep|find|ls|stat|file|wc|nl)\b",
            command,
        )
    )
    if (not read_only_shell) or SHELL_MUTATION_RE.search(command):
        print("blocked: disallowed path in tool call", file=sys.stderr)
        sys.exit(2)
elif (
    not tool_name
    and targets_protected
    and event in {"PreToolUse", "PermissionRequest", ""}
):
    if any(
        needle in raw
        for needle in (
            '"Write"',
            '"Edit"',
            '"StrReplace"',
            '"Delete"',
            '"Bash"',
            '"Shell"',
        )
    ):
        print("blocked: disallowed path in tool call", file=sys.stderr)
        sys.exit(2)

if SECRET_RE.search(raw):
    print("blocked: secret shape in tool call", file=sys.stderr)
    sys.exit(2)

sys.exit(0)
PY
