#!/usr/bin/env bash
# Offline acceptance for the uptime workflow JSON body gate.
# Run: bash scripts/ci/uptime-api-json-acceptance.sh
# No network. Filters match .github/workflows/uptime-api.yml.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
WORKFLOW="$ROOT/.github/workflows/uptime-api.yml"

SINGLE_OBJECT_FILTER='length == 1 and (.[0] | type == "object")'
HEALTH_STATUS_FILTER='.status == "healthy"'
DEGRADED_FILTER='.runtime_degradation.degraded == false'

if [[ ! -f "$WORKFLOW" ]]; then
  echo "missing workflow: $WORKFLOW" >&2
  exit 1
fi

gate_needle="jq -e -s '${SINGLE_OBJECT_FILTER}' \"\$BODY_FILE\" >/dev/null"
gate_count="$(grep -F -c "$gate_needle" "$WORKFLOW" || true)"
if [[ "$gate_count" -ne 3 ]]; then
  echo "expected the single-object jq gate in all three HTTP steps, found ${gate_count}" >&2
  exit 1
fi

if grep -F -q 'jq -e . "$BODY_FILE"' "$WORKFLOW"; then
  echo "workflow still parses with jq -e . which accepts multiple top-level values" >&2
  exit 1
fi

if grep -F 'jq -e -s' "$WORKFLOW" | grep -F -q '|| true'; then
  echo "single-object jq gate must not be swallowed with || true" >&2
  exit 1
fi

curl_gates="$(grep -F -c 'if [ "$CURL_RC" -eq 0 ] && jq -e -s' "$WORKFLOW" || true)"
if [[ "$curl_gates" -ne 3 ]]; then
  echo "expected all three HTTP steps to require CURL_RC 0 before the JSON gate, found ${curl_gates}" >&2
  exit 1
fi

for filter in "$HEALTH_STATUS_FILTER" "$DEGRADED_FILTER"; do
  field_needle="jq -e '${filter}' \"\$BODY_FILE\" >/dev/null"
  if ! grep -F -q "$field_needle" "$WORKFLOW"; then
    echo "workflow is missing field check: ${filter}" >&2
    exit 1
  fi
done

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

# Exercise the actual readiness and dependency steps against a fake HTTP transport.
# Only these steps get the test doubles. A failed first response must be retried.
ready_step="$(sed -n '/^        id: readiness$/,/^      - name: Check TLS/{ /^          /s/^          //p; }' "$WORKFLOW")"
deps_step="$(sed -n '/^        id: dependencies$/,/^      - name: Check \/health\/ready/{ /^          /s/^          //p; }' "$WORKFLOW")"
if [[ -z "$ready_step" || -z "$deps_step" ]]; then
  echo 'missing readiness or dependency step' >&2
  exit 1
fi
check_step() (
  export GITHUB_OUTPUT="$TMP/output"
  export endpoint="$1"
  step="$2"
  shift 2
  export GITHUB_STEP_SUMMARY="$TMP/summary"
  expected="$1"
  first="$2"
  second="$3"
  attempts="$4"
  sleep() { [[ "$1" = 20 ]]; }
  curl() {
    local file
    while [[ "$1" != "-o" ]]; do shift; done
    file="$2"
    [[ "${!#}" = "https://api.agentmiddleware.dev/health/$endpoint" ]] || return 22
    if [[ -f "$TMP/calls" ]]; then
      printf '%s' "$second" > "$file"
    else
      printf '%s' "$first" > "$file"
    fi
    echo request >> "$TMP/calls"
    printf '200'
  }
  export -f curl sleep
  export TMP first second
  rm -f "$TMP/calls"
  actual=0
  bash -eo pipefail -c "$step" >/dev/null || actual=$?
  if [[ "$expected" != "$actual" || "$(wc -l < "$TMP/calls")" -ne "$attempts" ]]; then
    echo "unexpected result for $endpoint (exit $actual, expected $expected, expected attempts $attempts)" >&2
    exit 1
  fi
)
ready='{"status":"ready","checks":{"state_store":{"status":"up"},"database":{"status":"up"},"signing_key":{"status":"up"},"mqtt":{"status":"not_used"}}}'
broken="$(jq '.checks.state_store.status = "down"' <<< "$ready")"
check_step ready "$ready_step" 0 "$ready" "$ready" 1
check_step ready "$ready_step" 0 "$broken" "$ready" 2
check_step ready "$ready_step" 1 "$broken" "$broken" 2
check_step ready "$ready_step" 1 "$ready$ready" '{"status":"healthy"}' 2

# A healthy gateway can be configured without a primary upstream. These
# hosted APIs require it. Older revisions omit the optional demo field.
primary='{"status":"healthy","runtime_degradation":{"degraded":false},"dependencies":{"upstream_mcp":{"enabled":true,"status":"up","upstream_tool_count":1}}}'
registered="$(jq '.dependencies.upstream_mcp |= (.upstream_tool_count = 2 | .demo_echo = {"status":"registered"})' <<< "$primary")"
check_step dependencies "$deps_step" 0 "$primary" "$primary" 1
check_step dependencies "$deps_step" 0 "$registered" "$registered" 1
for change in \
  '. = {"enabled":false,"status":"not_configured"}' \
  '. = null' '.status = "down"' '.enabled = "true"' '.enabled = false' \
  'del(.upstream_tool_count)' '.upstream_tool_count = 0' \
  '.upstream_tool_count = 1.5' '.upstream_tool_count = "1"' \
  '.upstream_tool_count = 9007199254740992' \
  '.demo_echo = null' '.demo_echo = {}' '.demo_echo = []' \
  '.demo_echo.status = "unavailable"' '.demo_echo.status = "Registered"'; do
  bad="$(jq ".dependencies.upstream_mcp |= ($change)" <<< "$registered")"
  check_step dependencies "$deps_step" 1 "$bad" "$bad" 2
done
unavailable="$(jq '.dependencies.upstream_mcp.demo_echo.status = "unavailable"' <<< "$registered")"
check_step dependencies "$deps_step" 0 "$unavailable" "$registered" 2
check_step dependencies "$deps_step" 1 "$primary$primary" '{"status":"healthy","runtime_degradation":{"degraded":false}}' 2
degraded="$(jq '.runtime_degradation.degraded = true' <<< "$registered")"
check_step dependencies "$deps_step" 1 "$degraded" "$degraded" 2

failures=0

put() {
  printf '%s' "$2" > "$TMP/$1"
}

one_object() {
  jq -e -s "$SINGLE_OBJECT_FILTER" "$1" >/dev/null 2>&1 || return 1
}

health_fields() {
  jq -e "$HEALTH_STATUS_FILTER" "$1" >/dev/null 2>&1 || return 1
}

deps_fields() {
  jq -e "$HEALTH_STATUS_FILTER" "$1" >/dev/null 2>&1 || return 1
  jq -e "$DEGRADED_FILTER" "$1" >/dev/null 2>&1 || return 1
}

# kind: shape | health | deps
# want: pass | fail
check() {
  local name="$1"
  local kind="$2"
  local want="$3"
  local path="$TMP/$name"
  local got=fail

  case "$kind" in
    shape)
      if one_object "$path"; then
        got=pass
      fi
      ;;
    health)
      if one_object "$path" && health_fields "$path"; then
        got=pass
      fi
      ;;
    deps)
      if one_object "$path" && deps_fields "$path"; then
        got=pass
      fi
      ;;
    *)
      echo "unknown kind: $kind" >&2
      exit 1
      ;;
  esac

  if [[ "$got" == "$want" ]]; then
    printf 'ok   %s %s -> %s\n' "$kind" "$name" "$got"
  else
    printf 'FAIL %s %s -> %s (want %s)\n' "$kind" "$name" "$got" "$want" >&2
    failures=$((failures + 1))
  fi
}

put health-object '{"status":"healthy"}'
put deps-object '{"status":"healthy","runtime_degradation":{"degraded":false}}'
put pretty-deps $'{\n  "status": "healthy",\n  "runtime_degradation": {\n    "degraded": false\n  }\n}'
put multi-empty-then-healthy $'{}\n{"status":"healthy"}'
put multi-last-fully-healthy $'{}\n{"status":"healthy","runtime_degradation":{"degraded":false}}'
put multi-same-line '{}{"status":"healthy"}'
put multi-first-healthy $'{"status":"healthy","runtime_degradation":{"degraded":false}}\n{}'
put truncated '{"status":"healthy"'
put truncated-prefix '{"status":"heal'
put missing-fields '{}'
put missing-status '{"runtime_degradation":{"degraded":false}}'
put wrong-status '{"status":"unhealthy"}'
put degraded-true '{"status":"healthy","runtime_degradation":{"degraded":true}}'
put degraded-string '{"status":"healthy","runtime_degradation":{"degraded":"false"}}'
put array '[{"status":"healthy","runtime_degradation":{"degraded":false}}]'
put empty-array '[]'
put scalar-string '"healthy"'
put scalar-number '0'
put scalar-true 'true'
put scalar-null 'null'
put invalid '{"status":"healthy",}'
printf '' > "$TMP/empty"
printf ' \n\t\n' > "$TMP/whitespace"

# One healthy object passes the shape gate and the /health field check.
check health-object shape pass
check health-object health pass
check health-object deps fail

# Generic dependency fields only. The production step above also checks the upstream.
check deps-object shape pass
check deps-object health pass
check deps-object deps pass
check pretty-deps shape pass
check pretty-deps deps pass

# Codex P2: several top-level values must fail even when the last value is healthy.
check multi-empty-then-healthy shape fail
check multi-empty-then-healthy health fail
check multi-last-fully-healthy shape fail
check multi-last-fully-healthy health fail
check multi-last-fully-healthy deps fail
check multi-same-line shape fail
check multi-first-healthy shape fail
check multi-first-healthy deps fail

# Field checks alone still read the last value. The shape gate is what rejects these.
if jq -e . "$TMP/multi-last-fully-healthy" >/dev/null \
  && health_fields "$TMP/multi-last-fully-healthy" \
  && deps_fields "$TMP/multi-last-fully-healthy"; then
  echo 'ok   witness jq -e . and field checks accept the last of a multi-value body'
else
  echo 'FAIL witness: multi-value fixture no longer shows the jq -e . last-value bug' >&2
  failures=$((failures + 1))
fi

# Truncated or invalid JSON, missing fields, arrays, and scalars.
check truncated shape fail
check truncated health fail
check truncated-prefix shape fail
check invalid shape fail
check missing-fields shape pass
check missing-fields health fail
check missing-fields deps fail
check missing-status shape pass
check missing-status health fail
check missing-status deps fail
check wrong-status shape pass
check wrong-status health fail
check degraded-true shape pass
check degraded-true health pass
check degraded-true deps fail
check degraded-string shape pass
check degraded-string deps fail
check array shape fail
check array health fail
check array deps fail
check empty-array shape fail
check scalar-string shape fail
check scalar-number shape fail
check scalar-true shape fail
check scalar-null shape fail
check empty shape fail
check whitespace shape fail

if [[ "$failures" -ne 0 ]]; then
  echo "${failures} check(s) failed" >&2
  exit 1
fi

echo 'all uptime JSON acceptance checks passed'
