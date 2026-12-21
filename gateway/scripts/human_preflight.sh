#!/usr/bin/env bash
# Human preflight: verify discovery URLs and the public dependency report.
# Usage: API_URL=http://localhost:8000 bash scripts/human_preflight.sh
# Requires: curl, python3.
#
# Sends only unauthenticated GETs. Production-like services lock their tool
# catalogs behind the same credentials as invoke (#444), so there the catalog
# routes must answer 401 and the /v1/discover comparison needs an operator key.

set -uo pipefail

API_URL="${API_URL:-http://127.0.0.1:8000}"
API_URL="${API_URL%/}"

# Do not send a loopback probe through an ambient proxy. Hosted deployments
# use the caller's proxy and bypass settings, including for agent_first.
if ! scope="$(python3 -c '
import ipaddress, sys
from urllib.parse import urlsplit

url = urlsplit(sys.stdin.read().strip())
if (url.scheme not in {"http", "https"} or not url.hostname or
        url.username is not None or url.query or url.fragment):
    sys.exit(1)
host = url.hostname.rstrip(".")
try:
    loopback = ipaddress.ip_address(host).is_loopback
except ValueError:
    loopback = host == "localhost"
print("loopback" if loopback else "remote")
' <<<"$API_URL" 2>/dev/null)"; then
  echo "Invalid API_URL. Use an HTTP or HTTPS base URL without credentials, query or fragment."
  exit 1
fi
if [[ "$scope" == "loopback" ]]; then
  export no_proxy='*' NO_PROXY='*'
fi

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

probe() {
  # Ignore curlrc so a local config cannot attach credentials or follow
  # redirects. Keep error bodies and proxy diagnostics out of the output.
  curl -q -gsS --connect-timeout 3 --max-time 15 "$@" 2>/dev/null
}

fetch_json() {
  probe -w '\n%{http_code}' "${API_URL}$1" | python3 -c '
import json, sys
body, _, code = sys.stdin.buffer.read().rpartition(b"\n")
if code != b"200":
    sys.exit(1)
report = json.loads(body)
if not isinstance(report, dict):
    sys.exit(1)
print(json.dumps(report))
' 2>/dev/null
}

echo "Human preflight"
echo ""

fail=0
check_http() {
  local name="$1"
  local path="$2"
  local want="${3:-200}"
  local code
  code="$(probe -o /dev/null -w "%{http_code}" "${API_URL}${path}")" || code=000
  if [[ "$code" == "$want" ]]; then
    echo -e "${GREEN}OK${NC}  ${code}  ${name}  ${path}"
  else
    echo -e "${RED}BAD${NC} ${code} (expected ${want})  ${name}  ${path}"
    fail=1
  fi
}

if ! deps_json="$(fetch_json /health/dependencies)"; then
  echo -e "${RED}FAILED${NC} /health/dependencies requires HTTP 200 and a JSON object"
  exit 1
fi

# Tool catalogs answer 401 without a key on production-like services and 200
# on local-compatible ones. An unreadable posture fails and expects the lock.
production_like="$(printf '%s' "$deps_json" | python3 -c '
import json, sys
value = json.load(sys.stdin).get("production_like")
print("true" if value is True else "false" if value is False else "unknown")
' 2>/dev/null || true)"
case "$production_like" in
  true) catalog_want="401" ;;
  false) catalog_want="200" ;;
  *)
    echo -e "${RED}BAD${NC} /health/dependencies does not report production_like as true or false"
    fail=1
    catalog_want="401"
    ;;
esac

if [[ ${AMW_EXPECTED_COMMIT+x} ]]; then
  # A hosted release cannot opt out of its checks by reporting local posture.
  if [[ "$production_like" == "true" && "$AMW_EXPECTED_COMMIT" =~ ^[0-9a-f]{40}$ ]] &&
      live_json="$(fetch_json /health)" &&
      printf '%s\n' "$deps_json" "$live_json" | python3 -c '
import json, os, sys
for line in sys.stdin:
    report = json.loads(line)
    if (report.get("commit_sha") != os.environ["AMW_EXPECTED_COMMIT"]
            or report.get("build_provenance") != "stamped"
            or report.get("status") != "healthy"):
        sys.exit(1)
' 2>/dev/null; then
    echo -e "${GREEN}OK${NC}  200  Liveness and expected release  /health"
  else
    echo -e "${RED}BAD${NC} expected a healthy production-like release with the exact stamped commit"
    fail=1
  fi
else
  check_http "Liveness" "/health" "200"
fi

# The optional demo may be missing while the primary is healthy. For a dual
# release, check the same public report whose build stamp we verified above.
if [[ ${AMW_DEMO_EXPECTED_PRIMARY_ID+x} || ${AMW_DEMO_EXPECTED_PRIMARY_COUNT+x} ]]; then
  if [[ "$fail" -eq 0 && ${AMW_EXPECTED_COMMIT+x} ]] &&
      printf '%s' "$deps_json" | python3 -c '
import json, os, re, sys
primary = json.load(sys.stdin)["dependencies"]["upstream_mcp"]
expected = os.environ["AMW_DEMO_EXPECTED_PRIMARY_ID"]
count = primary["upstream_tool_count"]
mode = primary["upstream_tool_mode"]
# A legacy single primary echo can itself report registered.
if not (
    primary["enabled"] is True and primary["status"] == "up"
    and re.fullmatch(r"[A-Za-z0-9._-]{1,128}", expected)
    and primary["public_tool_id"] == expected
    and type(count) is int and count > 0
    and str(count) == os.environ["AMW_DEMO_EXPECTED_PRIMARY_COUNT"]
    and ((mode == "single_tool" and count == 1 and expected != "partner.echo")
         or (mode == "multi_tool_preview" and len(expected) <= 63))
    and primary["demo_echo"]["status"] == "registered"
):
    sys.exit(1)
' 2>/dev/null; then
    echo -e "${GREEN}OK${NC}   Demo registration and expected primary  /health/dependencies"
  else
    echo -e "${RED}BAD${NC}  Demo registration requires a pinned release, expected primary ID and count, and registered echo"
    exit 1
  fi
fi
if [[ "$production_like" == "true" ]]; then
  if fetch_json /health/ready | python3 -c '
import json, sys
report = json.load(sys.stdin)
checks = report["checks"]
if report.get("status") != "ready":
    sys.exit(1)
for name in ("database", "state_store", "signing_key"):
    if checks[name]["status"] != "up":
        sys.exit(1)
if checks["mqtt"]["status"] not in ("up", "not_used", "not_configured"):
    sys.exit(1)
' 2>/dev/null; then
    echo -e "${GREEN}OK${NC}  200  Readiness  /health/ready"
  else
    echo -e "${RED}BAD${NC} /health/ready requires HTTP 200 and ready status"
    fail=1
  fi
fi
check_http "OpenAPI" "/openapi.json" "200"
if [[ ${AMW_DEMO_EXPECTED_PRIMARY_ID+x} ]]; then
  # Demo clients use standard MCP. A healthy primary and registered echo
  # alone do not imply that the gateway serves this transport.
  if fetch_json /.well-known/agent.json | python3 -c '
import json, sys
if json.load(sys.stdin)["endpoints"]["mcp"] != "/mcp":
    sys.exit(1)
' 2>/dev/null; then
    echo -e "${GREEN}OK${NC}  200  Standard MCP advertised  /.well-known/agent.json"
  else
    echo -e "${RED}BAD${NC} /.well-known/agent.json must advertise /mcp at endpoints.mcp for the demo"
    fail=1
  fi
  # A proxy can serve discovery while omitting the demo issuance route.
  # GET returns instructions without creating a key or consuming quota.
  if fetch_json /v1/demo/keys | python3 -c '
import json, sys
post = json.load(sys.stdin)["post"]
if post["method"] != "POST" or post["path"] != "/v1/demo/keys":
    sys.exit(1)
' 2>/dev/null; then
    echo -e "${GREEN}OK${NC}  200  Demo key instructions  /v1/demo/keys"
  else
    echo -e "${RED}BAD${NC} GET /v1/demo/keys must advertise POST /v1/demo/keys"
    fail=1
  fi
else
  check_http "Agent manifest" "/.well-known/agent.json" "200"
fi
check_http "Discover index" "/v1/discover" "$catalog_want"
check_http "LLM docs" "/llm.txt" "200"
check_http "MCP tools manifest" "/mcp/tools.json" "$catalog_want"
check_http "MCP tools list" "/mcp/tools" "$catalog_want"
check_http "Well-known MCP (alternate route)" "/.well-known/mcp/tools.json" "$catalog_want"
if [[ "$catalog_want" == "401" ]]; then
  echo "    (production_like=${production_like}: tool catalogs require an API key)"
fi

echo ""

dependency_shape="$(printf '%s' "$deps_json" | python3 -c '
import json, sys
d = json.load(sys.stdin)
proof = d.get("enable_proof_surfaces")
has_modes = isinstance(d.get("simulation_modes"), dict)
if proof is True and has_modes:
    print("full")
elif proof is False and "simulation_modes" not in d:
    print("public")
else:
    print("invalid")
' 2>/dev/null || true)"
if [[ "$dependency_shape" == "invalid" || -z "$dependency_shape" ]]; then
  echo -e "${RED}FAIL${NC} dependency report proof-surface fields are inconsistent"
  fail=1
fi

# Only print a summary, including on hosts without jq. Never echo a raw
# dependency response or any diagnostic fields from individual checks.
echo "Dependency report summary:"
if ! printf '%s' "$deps_json" | python3 -c '
import json, sys
report = json.load(sys.stdin)
status = report.get("status")
if report.get("production_like") is True:
    if status != "healthy" or report.get("unhealthy") != []:
        sys.exit(1)
    dependencies = report["dependencies"]
    if not {"postgres", "signing_key", "redis", "upstream_mcp"} <= dependencies.keys():
        sys.exit(1)
    for dependency in dependencies.values():
        if dependency["status"] not in ("up", "not_configured", "not_used"):
            sys.exit(1)
    if report["runtime_degradation"]["degraded"] is not False:
        sys.exit(1)
elif status == "degraded":
    print("Warning: status is degraded. Inspect the unhealthy dependencies below.")
summary = {k: report.get(k) for k in ("status", "version", "unhealthy")}
if report.get("enable_proof_surfaces") is True:
    summary["simulation_modes"] = report.get("simulation_modes")
print(json.dumps(summary, indent=2))
' 2>/dev/null; then
  echo -e "${RED}BAD${NC} /health/dependencies requires healthy status and no unhealthy dependencies in production"
  fail=1
fi

if [[ "$fail" -eq 0 && "$catalog_want" != "200" ]]; then
  echo ""
  echo "agent_first alignment:"
  echo -e "${YELLOW}SKIP${NC} /v1/discover requires an API key on this production-like service; compare its agent_first block with /.well-known/agent.json using an operator key"
elif [[ "$fail" -eq 0 ]]; then
  echo ""
  echo "agent_first alignment:"
  if manifest="$(fetch_json /.well-known/agent.json)" &&
     discovery="$(fetch_json /v1/discover)" &&
     printf '%s\n%s\n' "$manifest" "$discovery" | python3 -c '
import json, sys
manifest, discovery = map(json.loads, sys.stdin)
sys.exit(manifest.get("agent_first") != discovery.get("agent_first"))
' 2>/dev/null; then
    echo -e "${GREEN}OK${NC}   /.well-known/agent.json and /v1/discover agree on agent_first"
  else
    echo -e "${RED}BAD${NC}   could not verify agent_first alignment"
    fail=1
  fi
fi

echo ""
echo "Next steps for humans:"
echo "  - Read docs/human-onboarding.md"
echo "  - If simulation_modes are present and true, those domains are simulated unless you wired real backends."
echo "  - With proof surfaces disabled, inspect the startup runtime_posture log and deployed SIMULATION_MODE_* values."
echo "  - Run through docs/golden-path.md for wallet-scoped keys and billing rehearsal."

exit "$fail"
