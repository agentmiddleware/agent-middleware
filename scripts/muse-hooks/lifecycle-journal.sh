#!/usr/bin/env bash
# Observational lifecycle journal: SessionStart, PreLLMCall, PostLLMCall,
# PreCompact, PostCompact, SubagentStart, SubagentStop, SessionEnd.
# Appends one compact JSONL row per event to the untrusted capture buffer.
# Cannot block exit or inject context. Always exits 0.
set -uo pipefail
dir=".muse-state/friction"
mkdir -p "$dir"
printf '{"date":"%s","event":"%s","session_id":"%s","thread_id":"%s","branch":"%s","commit_sha":"%s"}\n' \
  "$(date -u +%FT%TZ)" \
  "${MUSE_HOOK_EVENT:-unknown}" \
  "${MUSE_SESSION_ID:-}" \
  "${MUSE_THREAD_ID:-}" \
  "$(git symbolic-ref --short -q HEAD 2>/dev/null || echo unknown)" \
  "$(git rev-parse -q --verify HEAD 2>/dev/null || echo unknown)" \
  >> "$dir/$(date +%F).jsonl"
exit 0
