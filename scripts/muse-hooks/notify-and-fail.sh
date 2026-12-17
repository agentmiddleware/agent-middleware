#!/usr/bin/env bash
# Failure and alert hook: PostToolUseFailure, StopFailure, Notification.
# Logs the failure signature to the untrusted friction buffer and, when a
# desktop notifier exists, raises a notification. Never blocks.
set -uo pipefail
dir=".muse-state/friction"
mkdir -p "$dir"
payload="$(cat 2>/dev/null || true)"
printf '{"date":"%s","event":"%s","branch":"%s","commit_sha":"%s","detail":%s}\n' \
  "$(date -u +%FT%TZ)" \
  "${MUSE_HOOK_EVENT:-unknown}" \
  "$(git symbolic-ref --short -q HEAD 2>/dev/null || echo unknown)" \
  "$(git rev-parse -q --verify HEAD 2>/dev/null || echo unknown)" \
  "$(printf '%s' "$payload" | python3 -c 'import json,sys; d=sys.stdin.read().strip(); print(json.dumps(d[:500]))' 2>/dev/null || echo '""')" \
  >> "$dir/$(date +%F).jsonl"
if command -v osascript >/dev/null 2>&1; then
  osascript -e 'display notification "Approval or failure needs attention in agent-middleware" with title "Muse Code"' 2>/dev/null || true
elif command -v notify-send >/dev/null 2>&1; then
  notify-send "Muse Code" "Approval or failure needs attention in agent-middleware" 2>/dev/null || true
fi
exit 0
