#!/usr/bin/env bash
# Failure and alert hook: PostToolUseFailure, StopFailure, Notification.
# Logs the failure signature to the untrusted friction buffer and, when a
# desktop notifier exists, raises a notification. Never blocks.
set -uo pipefail
dir=".muse-state/friction"
mkdir -p "$dir"
payload="$(cat 2>/dev/null || true)"
PAYLOAD="$payload" python3 - >> "$dir/$(date +%F).jsonl" <<'PY'
import json
import os
import re
import subprocess
from datetime import datetime, timezone

SECRET_PATTERNS = [
    re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"
    ),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"sk-[A-Za-z0-9_-]+"),
    re.compile(r"ghp_[A-Za-z0-9]+"),
    re.compile(r"gho_[A-Za-z0-9]+"),
    re.compile(r"github_pat_[A-Za-z0-9_]+"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9-]+"),
    re.compile(r"Bearer\s+[A-Za-z0-9._-]+", re.IGNORECASE),
    # Match key/token/secret/password even when preceded by letters or underscores
    # (api_key=, access_token:, client_secret=, AWS_SECRET_ACCESS_KEY=).
    # Also cover quoted JSON/shell values: "api_key":"...", password='...'.
    re.compile(
        r"(?i)([\"']?[A-Za-z0-9_]*(?:key|token|secret|password)[\"']?\s*[:=]\s*)"
        r"(?:\"[^\"]*\"|'[^']*'|[^\s\"',;]+)"
    ),
]


def redact(text: str) -> str:
    redacted = text
    for pattern in SECRET_PATTERNS:
        if pattern.groups:
            # Group 1 is the key/prefix; replace only the value portion.
            redacted = pattern.sub(lambda match: match.group(1) + "[REDACTED]", redacted)
        else:
            redacted = pattern.sub("[REDACTED]", redacted)
    return redacted


def git_out(*args: str) -> str:
    try:
        completed = subprocess.run(
            ["git", *args],
            check=False,
            capture_output=True,
            text=True,
        )
        text = (completed.stdout or "").strip()
        return text if completed.returncode == 0 and text else "unknown"
    except OSError:
        return "unknown"


def resolve_event() -> str:
    env_event = os.environ.get("MUSE_HOOK_EVENT")
    if env_event:
        return env_event
    raw = os.environ.get("PAYLOAD") or ""
    try:
        data = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        data = {}
    if isinstance(data, dict):
        name = data.get("hook_event_name") or data.get("event_name") or data.get("event")
        if isinstance(name, str) and name:
            return name
    return "unknown"


detail = redact((os.environ.get("PAYLOAD") or "").strip())[:500]
row = {
    "date": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "event": resolve_event(),
    "branch": git_out("symbolic-ref", "--short", "-q", "HEAD"),
    "commit_sha": git_out("rev-parse", "-q", "--verify", "HEAD"),
    "detail": detail,
}
print(json.dumps(row, ensure_ascii=False), end="\n")
PY
if command -v osascript >/dev/null 2>&1; then
  osascript -e 'display notification "Approval or failure needs attention in agent-middleware" with title "Muse Code"' 2>/dev/null || true
elif command -v notify-send >/dev/null 2>&1; then
  notify-send "Muse Code" "Approval or failure needs attention in agent-middleware" 2>/dev/null || true
fi
exit 0
