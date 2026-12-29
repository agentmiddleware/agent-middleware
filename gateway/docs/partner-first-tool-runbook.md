# Partner First-Tool Runbook

One-pager for replacing the local demo tool with one real Streamable HTTP MCP
tool.

## Goal

Prove this loop for **one** partner tool — nothing else:

```text
permit → governed MCP invoke → wallet charge → signed receipt
→ audit → replay (no double charge) → out-of-scope deny
```

Reference demo tool: `trust-plane-echo` (`make prove-trust-plane`).

## Placeholders

Fill these before the walkthrough:

| Placeholder | Example | Partner value |
|-------------|---------|---------------|
| `YOUR_TOOL_ID` | `internal.crm.search` | |
| `UPSTREAM_TOOL_NAME` | `crm_search` | |
| `UPSTREAM_MCP_URL` | `https://mcp.partner.example/mcp` | |
| `CREDITS_PER_CALL` | `3.0` | |
| `MAX_CREDITS` | `50` | |

## Environment

```bash
export TRUST_MODE_ENABLED=true
export ALLOW_LEGACY_UNPERMITTED_MCP=false
export ENABLE_PROOF_SURFACES=false
export TRUST_SIGNING_PRIVATE_KEY_B64=...   # from secret manager
export VALID_API_KEYS=...                  # bootstrap admin only
export DATABASE_URL=...
export MCP_UPSTREAM_ENABLED=true
export MCP_UPSTREAM_URL="UPSTREAM_MCP_URL"
export MCP_UPSTREAM_TOOL_NAME="UPSTREAM_TOOL_NAME"
export MCP_UPSTREAM_PUBLIC_TOOL_ID="YOUR_TOOL_ID"
export MCP_UPSTREAM_BEARER_TOKEN=...       # from secret manager
export MCP_UPSTREAM_CREDITS_PER_CALL="CREDITS_PER_CALL"
```

Do not put the bearer token in the URL, logs, manifests, or partner artifacts.
Do not mount AWI/media/oracle for this session.

## Rolling deployment safety

Run `alembic heads` inside the selected gateway image. Require a single head.
Compare it with `alembic current` on the intended database. Follow the
[backup and restore runbook](backup-restore-runbook.md) before applying
migrations. Bring the database to the image's head before routing traffic.
Historical revisions below describe individual compatibility constraints.

Revision `027_governed_mcp_identity` adds a rolling-compatible unique index
that serializes pre-026 physical MCP endpoint keys with the current
`/mcp/invoke` identity. Revision 028 revokes historical refresh tokens that
cannot be safely bound to their originating API key. Revisions 029-032 add
permit v2 constraints, permit requests, signed quotes, and the machine-readable
receipt reason code; a worker running current code against a database stopped
at 028 fails on those columns. Revision 033 drops `optimizer_telemetry`, a
table no code reads, so it adds no column requirement — but a database stopped
at 032 still fails startup, because `app/db/database.py` refuses to boot on any
revision behind the packaged head, not only on missing columns.

Revision 027 stops with only an aggregate conflict count if historical rows
already reuse one wallet/key across MCP endpoint generations. Do not pick or
delete one automatically; adjudicate those operations from their receipts,
ledger entries, and audit evidence, then rerun the migration.

For an emergency code rollback, keep migration 027 in place. Old workers remain
compatible and fail closed if they collide with a canonical row. Dropping the
index after canonical rows exist reopens the duplicate debit/dispatch race.

## Configure the partner tool

The gateway performs `initialize` and `tools/list` during startup, selects the
exact `MCP_UPSTREAM_TOOL_NAME`, and exposes it as
`MCP_UPSTREAM_PUBLIC_TOOL_ID`. Configuration fails closed if the endpoint is
unreachable or that tool is absent. No database service registration is
required.

With `MCP_UPSTREAM_REQUIRED=false`, the gateway starts even if that tool is
absent or listed twice. The tool stays unregistered and calls to it are
refused. `/health/ready` still returns 200, so watch the status in
`/health/dependencies`, which reports degraded. Other configuration errors
still stop startup.

Multi tool upstream discovery is a Preview feature. To expose multiple tools
from the same upstream server, set
`MCP_UPSTREAM_MULTI_TOOL_ENABLED=true`, leave `MCP_UPSTREAM_TOOL_NAME` empty,
and use `MCP_UPSTREAM_PUBLIC_TOOL_ID` as the public ID prefix. Every discovered
tool is registered as `<prefix>.<sha256 of upstream tool name>` (lowercase hex).
The full digest keeps IDs stable across restarts and distinct even when tool
names have similar spelling. Set `MCP_UPSTREAM_TOOL_ALLOWLIST` to a comma-separated
list of exact upstream tool names to expose only those tools. An absent listed
tool, duplicate name, or invalid schema fails startup. When the allowlist is
empty, all discovered tools are exposed. Each public ID needs its own permit
scope; each call costs `MCP_UPSTREAM_CREDITS_PER_CALL` and has its own dispatch
attempt. Reusing an idempotency key with another tool or request body is refused.
Existing single-tool settings remain the default.

Keep a second tool id out of the permit (e.g. `YOUR_TOOL_ID.admin`) for the
out-of-scope denial step.

### Operator-controlled live smoke server

Before a partner endpoint is available, deploy the repository's isolated
stateless smoke server as a separate service. It proves real TLS, bearer auth,
MCP discovery, metadata forwarding, and gateway dispatch; it is not a partner
integration and performs no persistent side effect.

```bash
export APP_MODULE=app.partner_mcp:app
export RUN_MIGRATIONS_ON_START=false
export PARTNER_MCP_BEARER_TOKEN=...       # generated secret, 32+ characters
export PARTNER_MCP_ALLOWED_HOSTS=exact-service-host.example
```

The service exposes public `GET /health` and authenticated Streamable HTTP at
`/mcp`, with one tool named `partner.echo`. Configure the gateway's
`MCP_UPSTREAM_URL`, tool names, and bearer token from this service, complete the
live checklist below, then replace it with the real partner endpoint. Never
describe the smoke server as evidence of partner adoption or remote
exactly-once side effects.

### Keep the demo alongside the primary tool

First choose a coherent [demo configuration mode](deployment-configuration.md#demo-echo-configuration).
For an advertised demo with a non-echo primary, validate the separate binding in
staging. Disabling dedicated registration alone does not disable the public demo.

Leave the primary `MCP_UPSTREAM_*` settings intact. For a separate echo
service, use the following settings on a staging gateway first.

* Enable the primary upstream and `ENABLE_DEMO_TENANT`. Set
  `DEMO_ALLOWED_TOOLS=partner.echo` as the only demo scope.
* Set `MCP_DEMO_ECHO_URL` to the separate server's HTTPS MCP endpoint on a
  different origin. Reference its dedicated bearer secret through
  `MCP_DEMO_ECHO_BEARER_TOKEN`. Never reuse the primary token.
* Set `MCP_DEMO_ECHO_CREDITS_PER_CALL` to a positive amount within the
  funded wallet and all permit and daily limits. Check the demo client's
  requested permit against those limits before the walkthrough.
* Set `MCP_DEMO_ECHO_ENABLED=true` and restart. The public ID and selected
  remote name are both `partner.echo`. Existing permit, key scope, billing
  and replay rules still apply. Authorized non-demo clients can also request
  this tool.

Check `dependencies.upstream_mcp.demo_echo.status` in
`GET /health/dependencies` on each worker. Dedicated registration reports
`enabled: false` and `status: not_configured` when `MCP_DEMO_ECHO_ENABLED`
is false. When enabled, `registered` confirms startup discovery.
`demo_availability` separately reports whether an advertised demo has a valid
echo registration, including an echo supplied by the primary integration.
Neither field guarantees that the next call will succeed. An enabled but
unavailable registration includes a fixed `reason` code. Optional startup
warnings include a sanitized `reason_code`, without endpoints or credentials.
Check the primary ID and count separately. An unavailable demo can coexist
with a healthy primary.

For the staging release, run this check from `gateway/` against each
worker. Take the full lowercase commit SHA from the release record and
the primary ID and count from the approved primary configuration.

```bash
API_URL="${STAGING_GATEWAY_URL:?}" \
AMW_EXPECTED_COMMIT="${RELEASE_SHA:?}" \
AMW_DEMO_EXPECTED_PRIMARY_ID="${PRIMARY_PUBLIC_ID:?}" \
AMW_DEMO_EXPECTED_PRIMARY_COUNT="${PRIMARY_TOOL_COUNT:?}" \
bash scripts/human_preflight.sh
```

Setting either `AMW_DEMO_EXPECTED_PRIMARY_*` variable requires both
and `AMW_EXPECTED_COMMIT`. This check uses public GETs and verifies
the reported primary ID, positive tool count and echo registration on
the stamped production-like gateway. The demo client calls `POST /mcp`,
so the same preflight requires `endpoints.mcp` to equal `/mcp` in
`/.well-known/agent.json`. Check `ENABLE_STANDARD_MCP_ENDPOINT` if the
route is missing. The preflight also requires `GET /v1/demo/keys` to
advertise `POST /v1/demo/keys`. If that check fails, verify the demo
tenant flag and proxy routing. These checks do not issue a key or invoke
a tool. Rehearse issuance and replay separately in staging.

For a single tool, use its public
ID and count `1`. A single primary with public ID `partner.echo` cannot pass.
For multiple tools, use the configured public prefix and the number of
primary tools, excluding the dedicated echo. Confirm the actual catalog
separately. The check cannot verify tool membership or current reachability.

With the dedicated binding enabled, issuance also repeats MCP discovery
against the registered echo server. The probe lists tools without invoking
them. Concurrent requests on one worker share a single discovery. Its
deadline is two seconds, with up to 250 ms extra for queueing. The worker
caches both positive and negative results for five seconds. A very recent
outage or recovery may take that long to affect issuance. If startup
registration failed, restore the dependency and restart the worker. A
changed input or output schema requires review and fresh registration.

Allow ten seconds for optional echo discovery during startup. Normal
sessions send a termination request. A cancelled dedicated echo session
skips a new termination request so a slow server cannot extend the deadline.
Configure the echo server to expire abandoned sessions.

Before switching to echo-only mode, save any outstanding request keys and
permit IDs. After the switch, verify that a caller with the same credentials
and original permit can recover an authorized, completed result with its
original request key. A new non-echo request from a demo credential must
remain blocked. For local walkthroughs, check the registered price against
the funded wallet and the demo caps before issuing a key.

When the gateway cannot serve the advertised echo scope,
`POST /v1/demo/keys` returns 503 before consuming issuance quota.
Offer the published receipt or local walkthrough during an outage. Preserve
existing operation files and reconcile any uncertain call before starting
another operation.

Verify one permitted echo and a same-key replay in staging. Expect a
single dispatch, debit and signed receipt. Check that the demo key cannot
invoke the primary. To remove the extra registration, disable
`MCP_DEMO_ECHO_ENABLED` and restart. Leave issuance unavailable until
the advertised echo tool is ready. For rollback, omit both
`AMW_DEMO_EXPECTED_PRIMARY_*` variables, pin `AMW_EXPECTED_COMMIT` to
the rollback revision and repeat the standard preflight. Verify the
primary is still available before resuming traffic.

## Live checklist

1. `GET /.well-known/agent.json` and `GET /mcp/tools.json` — confirm `YOUR_TOOL_ID` and `requirePermit`.
2. Create sponsor wallet → agent wallet → agent API key.
3. Create permit:
   - `allowed_tools: ["YOUR_TOOL_ID"]`
   - `scopes: ["tool:YOUR_TOOL_ID:invoke", "billing:charge"]`
   - `max_credits: MAX_CREDITS`
   - `Idempotency-Key` on permit create
4. Governed invoke via `POST /mcp/messages`. `mcpContext` carrying `wallet_id`,
   `permit_id`, and `idempotency_key` goes directly in `params` rather than
   `_meta`.
5. Show ledger debit + `POST /v1/receipts/verify` with the receipt ID and the
   authorized agent credential:

   ```bash
   curl -s -X POST "$API_URL/v1/receipts/verify" \
     -H "X-API-Key: $AGENT_API_KEY" \
     -H "Content-Type: application/json" \
     -d "{\"receipt_id\": \"$RECEIPT_ID\"}"
   ```
6. Verify that a retry with the same key returns the original receipt instead of dispatching again. Confirm that the ledger shows exactly one debit for that request key after the retry.
7. Call the out-of-scope tool under the same permit → deny (`permit_tool_not_allowed`).
8. Call `YOUR_TOOL_ID` with no permit → deny (`permit_required`).
9. Force a post-dispatch timeout → signed `delivery_uncertain`, charge retained,
   and no automatic retry. Use the [operator resolution runbook](operator-resolution-runbook.md)
   if authoritative upstream evidence later becomes available.
10. **Partner verifies the receipt offline, in their own environment.** Export
    the portable bundle and the public key set, then verify with no gateway
    access and no credentials:

    ```bash
    curl -s "$API_URL/v1/receipts/$RECEIPT_ID/portable" \
      -H "X-API-Key: $AGENT_API_KEY" > receipt-bundle.json
    curl -s "$API_URL/.well-known/trust-keys.json" > trust-keys.json

    # Install the Agent Middleware (AMW) Python SDK from this checkout
    # or a built SDK wheel:
    pip install "../sdk/python[verify]"  # or: pip install "./amw_sdk-<version>-py3-none-any.whl[verify]"
    amw verify --bundle receipt-bundle.json --keys trust-keys.json
    ```

    Expect `VERIFIED` with the permit, tool, outcome, and credits. Exit code 0
    verified, 1 invalid, 2 undetermined. Tampering with any field in
    `signing_input` must produce `INVALID`. This step must run on the partner's
    machine, by the partner's engineer — it is the one that demonstrates the
    evidence does not depend on trusting the issuer at read time.

Request bodies for steps 1-8 are in
[`docs/golden-path.md`](golden-path.md); the offline verification path is also
covered in [`docs/quickstart.md`](quickstart.md).

## Pass / fail

**Technical pass:** the partner-owned agent and staging tool complete the loop,
the partner engineer verifies the receipt in the partner environment, and the
measured integration burden is recorded.

**Commercial signal:** the partner says what unacceptable risk would return if
the boundary were removed and commits an owner, next action, and decision date.
A follow-up meeting or "cool demo" response alone is not validation. The
pass and fail rules in this section are the gate. There is no separate
validation document in this repository.

**Fail / stop:** partner asks for settlement, KMS, multi-framework policy, or
broad migration before the single-tool loop is trusted. Point to
`SECURITY_LIMITATIONS.md` and freeze proof surfaces.

## Talk track

- Permit = bounded authority (wallet, tool, budget, expiry, signature).
- MCP invoke is authorized, not only authenticated.
- Receipt is the durable proof of charge + outcome.
- Replay and out-of-scope deny are the product, not edge cases.
- The gateway permits at most one dispatch and debit per accepted idempotency
  key. The remote side effect is deduplicated only if the partner tool honors
  the forwarded idempotency metadata.

## Commands

```bash
make dogfood-trust-plane        # partner.notes.write playground (real side effect)
make prove-trust-plane          # local echo proof
make agent-ops-war-room         # narrated operator timeline
make red-team-trust-plane       # adversarial deny battery
```

See also: [`docs/golden-path.md`](golden-path.md) (copy-pasteable requests for
every step above), [`docs/quickstart.md`](quickstart.md) (offline receipt
verification), [`DESIGN_PARTNER_GUIDE.md`](../DESIGN_PARTNER_GUIDE.md),
[`DEMO_SCRIPT.md`](../DEMO_SCRIPT.md), [`WEDGE.md`](../WEDGE.md).
