#!/usr/bin/env bash
# Failure and alert hook: PostToolUseFailure, StopFailure, Notification.
# Logs the failure signature to the untrusted friction buffer and, when a
# desktop notifier exists, raises a notification. Never blocks.
#
# Payload is read from a temp file (not the environment) so large inputs
# still produce a friction row instead of being dropped by ARG_MAX.
set -uo pipefail
dir=".muse-state/friction"
mkdir -p "$dir"
payload_file="$(mktemp)"
trap 'rm -f "$payload_file"' EXIT
cat > "$payload_file" 2>/dev/null || true
python3 - "$payload_file" >> "$dir/$(date +%F).jsonl" <<'PY'
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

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


def load_payload() -> tuple[str, dict]:
    raw = Path(sys.argv[1]).read_text(encoding="utf-8")
    try:
        data = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    return raw, data


def resolve_event(data: dict) -> str:
    env_event = os.environ.get("MUSE_HOOK_EVENT")
    if env_event:
        return env_event
    name = data.get("hook_event_name") or data.get("event_name") or data.get("event")
    if isinstance(name, str) and name:
        return name
    return "unknown"


raw, data = load_payload()
# Truncate before redact so large payloads cannot trigger regex backtracking.
detail = redact(raw.strip()[:4000])[:500]
row = {
    "date": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "event": resolve_event(data),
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
