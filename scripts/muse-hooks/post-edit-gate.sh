#!/usr/bin/env bash
# Fast feedback gate: PostToolUse, PostToolBatch, Stop.
# Runs the exact deterministic test behind PR Guards / Engine Review Pass.
# Exiting 0 with empty stderr leaves no session-log bloat.
set -uo pipefail
cd "$(git rev-parse --show-toplevel 2>/dev/null || echo .)" || exit 0
if command -v node >/dev/null 2>&1 && [ -f scripts/ci/engine-review-pass.test.mjs ]; then
  node --test scripts/ci/engine-review-pass.test.mjs >/dev/null 2>&1 || {
    echo "engine-review-pass gate test failed: node --test scripts/ci/engine-review-pass.test.mjs" >&2
    exit 2
  }
fi
exit 0
