#!/usr/bin/env bash
# Security gates shared by publish-mcp-registry.yml tests.
# The workflow keeps the default-branch check inline before checkout so a
# non-default ref cannot weaken the gate by changing this file. Tests and the
# workflow must stay in lockstep: see publish-mcp-registry-gates.test.sh.
set -euo pipefail

# Refuse publish unless REF is refs/heads/<DEFAULT_BRANCH>.
require_default_branch() {
  local default_branch="${1:-}"
  local ref="${2:-}"
  local expected="refs/heads/${default_branch}"
  if [ -z "${default_branch}" ] || [ -z "${ref}" ]; then
    echo "Refuse to publish: DEFAULT_BRANCH and REF are required."
    return 1
  fi
  if [ "${ref}" != "${expected}" ]; then
    echo "Refuse to publish from '${ref}'. Run this workflow from '${default_branch}' only."
    return 1
  fi
}

# Verify archive bytes match the pinned sha256 before any further use.
verify_archive_sha256() {
  local archive="${1:-}"
  local expected_sha256="${2:-}"
  if [ -z "${archive}" ] || [ -z "${expected_sha256}" ]; then
    echo "Refuse to publish: archive path and expected sha256 are required."
    return 1
  fi
  if [ ! -f "${archive}" ]; then
    echo "Refuse to publish: archive '${archive}' is missing."
    return 1
  fi
  echo "${expected_sha256}  ${archive}" | sha256sum -c -
}
