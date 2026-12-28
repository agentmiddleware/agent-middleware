#!/usr/bin/env bash
# Observational lifecycle journal: SessionStart, PreLLMCall, PostLLMCall,
# PreCompact, PostCompact, SubagentStart, SubagentStop, SessionEnd.
# Appends one compact JSONL row per event to the untrusted capture buffer.
# Cannot block exit or inject context. Always exits 0.
#
# Payload is read from a temp file (not the environment) so large inputs
# still produce a journal row instead of being dropped by ARG_MAX.
set -uo pipefail
dir=".muse-state/friction"
mkdir -p "$dir"
payload_file="$(mktemp)"
trap 'rm -f "$payload_file"' EXIT
cat > "$payload_file" 2>/dev/null || true
python3 - "$payload_file" >> "$dir/$(date +%F).jsonl" <<'PY'
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path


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


def load_payload() -> dict:
    raw = Path(sys.argv[1]).read_text(encoding="utf-8")
    try:
        data = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        data = {}
    return data if isinstance(data, dict) else {}


def resolve_event(data: dict) -> str:
    env_event = os.environ.get("MUSE_HOOK_EVENT")
    if env_event:
        return env_event
    name = data.get("hook_event_name") or data.get("event_name") or data.get("event")
    if isinstance(name, str) and name:
        return name
    return "unknown"


def resolve_id(data: dict, *keys: str, env_key: str) -> str:
    env_val = os.environ.get(env_key, "")
    if env_val:
        return env_val
    for key in keys:
        value = data.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


data = load_payload()
row = {
    "date": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "event": resolve_event(data),
    "session_id": resolve_id(data, "session_id", "sessionId", env_key="MUSE_SESSION_ID"),
    "thread_id": resolve_id(data, "thread_id", "threadId", env_key="MUSE_THREAD_ID"),
    "branch": git_out("symbolic-ref", "--short", "-q", "HEAD"),
    "commit_sha": git_out("rev-parse", "-q", "--verify", "HEAD"),
}
print(json.dumps(row, ensure_ascii=False), end="\n")
PY
exit 0
