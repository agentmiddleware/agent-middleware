#!/usr/bin/env bash
# Run: bash scripts/ci/publish-mcp-registry-gates.test.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=scripts/ci/publish-mcp-registry-gates.sh
source "${ROOT}/scripts/ci/publish-mcp-registry-gates.sh"

failures=0

assert_ok() {
  local name="$1"
  shift
  if "$@"; then
    echo "ok - ${name}"
  else
    echo "not ok - ${name} (expected success)"
    failures=$((failures + 1))
  fi
}

assert_fail() {
  local name="$1"
  shift
  if "$@" >/dev/null 2>&1; then
    echo "not ok - ${name} (expected failure)"
    failures=$((failures + 1))
  else
    echo "ok - ${name}"
  fi
}

# Default-branch gate: positive and negative paths.
assert_ok "default branch ref is allowed" \
  require_default_branch main refs/heads/main
assert_fail "feature branch ref is refused" \
  require_default_branch main refs/heads/cursor/feature
assert_fail "tag ref is refused" \
  require_default_branch main refs/tags/v1.0.0
assert_fail "empty ref is refused" \
  require_default_branch main ""
assert_fail "empty default branch is refused" \
  require_default_branch "" refs/heads/main

# Checksum gate: positive and negative paths.
tmpdir="$(mktemp -d)"
trap 'rm -rf "${tmpdir}"' EXIT
archive="${tmpdir}/mcp-publisher_linux_amd64.tar.gz"
printf 'publisher-bytes\n' >"${archive}"
good_sha="$(sha256sum "${archive}" | awk '{print $1}')"
bad_sha="0000000000000000000000000000000000000000000000000000000000000000"

assert_ok "matching sha256 is accepted" \
  verify_archive_sha256 "${archive}" "${good_sha}"
assert_fail "mismatched sha256 is refused" \
  verify_archive_sha256 "${archive}" "${bad_sha}"
assert_fail "missing archive is refused" \
  verify_archive_sha256 "${tmpdir}/missing.tar.gz" "${good_sha}"
assert_fail "empty expected sha256 is refused" \
  verify_archive_sha256 "${archive}" ""

# Workflow must keep the job-level if:, pre-checkout default-branch refusal,
# and pinned sha256sum -c check in lockstep with the shared gate helpers.
workflow="${ROOT}/.github/workflows/publish-mcp-registry.yml"
gates="${ROOT}/scripts/ci/publish-mcp-registry-gates.sh"

if grep -q "if: github.ref == format('refs/heads/{0}', github.event.repository.default_branch)" "${workflow}"; then
  echo "ok - workflow has job-level default-branch if:"
else
  echo "not ok - workflow missing job-level default-branch if:"
  failures=$((failures + 1))
fi

if grep -q 'Refuse to publish from' "${workflow}" \
  && grep -q 'expected="refs/heads/${DEFAULT_BRANCH}"' "${workflow}" \
  && grep -q '\[ "${REF}" != "${expected}" \]' "${workflow}"; then
  echo "ok - workflow keeps inline default-branch refusal before checkout"
else
  echo "not ok - workflow default-branch refusal drifted from gate contract"
  failures=$((failures + 1))
fi

if grep -q 'echo "${MCP_PUBLISHER_SHA256}  ${archive}" | sha256sum -c -' "${workflow}" \
  && grep -q 'MCP_PUBLISHER_SHA256:' "${workflow}"; then
  echo "ok - workflow verifies archive with pinned sha256sum -c"
else
  echo "not ok - workflow missing pinned sha256sum -c check"
  failures=$((failures + 1))
fi

if grep -q 'Refuse to publish from' "${gates}" \
  && grep -q 'sha256sum -c -' "${gates}"; then
  echo "ok - shared gate helpers cover default-branch and checksum refusals"
else
  echo "not ok - shared gate helpers missing refusal paths"
  failures=$((failures + 1))
fi

# Require default branch step must appear before checkout in the workflow file.
require_line="$(grep -n 'name: Require default branch' "${workflow}" | head -n1 | cut -d: -f1)"
checkout_line="$(grep -n 'name: Checkout code' "${workflow}" | head -n1 | cut -d: -f1)"
if [ -n "${require_line}" ] && [ -n "${checkout_line}" ] && [ "${require_line}" -lt "${checkout_line}" ]; then
  echo "ok - default-branch gate runs before checkout"
else
  echo "not ok - default-branch gate must run before checkout"
  failures=$((failures + 1))
fi

if [ "${failures}" -ne 0 ]; then
  echo "${failures} failure(s)"
  exit 1
fi
echo "all tests passed"
