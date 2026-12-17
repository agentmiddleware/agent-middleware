#!/usr/bin/env bash
# PreToolUse guard: block secret shapes and disallowed paths before execution.
# Hooks run OUTSIDE the sandbox - keep this tiny and reviewed.
set -euo pipefail
payload="$(cat)"
case "$payload" in
  *".git/"*|*".muse/"*|*".agents/"*|*".husky/"*|*"settings.json"*)
    echo "blocked: disallowed path in tool call" >&2; exit 2 ;;
esac
if printf '%s' "$payload" | grep -Eq '(sk-[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----)'; then
  echo "blocked: secret shape in tool call" >&2; exit 2
fi
exit 0
