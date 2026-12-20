#!/usr/bin/env bash
# Observational lifecycle journal: SessionStart, PreLLMCall, PostLLMCall,
# PreCompact, PostCompact, SubagentStart, SubagentStop, SessionEnd.
# Appends one compact JSONL row per event to the untrusted capture buffer.
# Cannot block exit or inject context. Always exits 0.
set -uo pipefail
dir=".muse-state/friction"
mkdir -p "$dir"
payload="$(cat 2>/dev/null || true)"
PAYLOAD="$payload" python3 - >> "$dir/$(date +%F).jsonl" <<'PY'
import json
import os
import subprocess
from datetime import datetime, timezone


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


row = {
    "date": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "event": resolve_event(),
    "session_id": os.environ.get("MUSE_SESSION_ID", ""),
    "thread_id": os.environ.get("MUSE_THREAD_ID", ""),
    "branch": git_out("symbolic-ref", "--short", "-q", "HEAD"),
    "commit_sha": git_out("rev-parse", "-q", "--verify", "HEAD"),
}
print(json.dumps(row, ensure_ascii=False), end="\n")
PY
exit 0
