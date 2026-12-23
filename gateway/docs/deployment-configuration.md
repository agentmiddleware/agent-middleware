# Deployment Configuration

This document covers configuration for production and production-like deployments of the Agent Middleware gateway, including reverse proxy integration and database migration settings.

## Demo echo configuration

Choose whether the deployment serves the public demo before changing its flags.
Keep the primary `MCP_UPSTREAM_*` binding unchanged. A healthy primary does not
prove that the demo can serve echo.

Production configuration edits, service restarts, deployments, and monitoring
host changes require separate approval. This procedure does not authorize them.
Use approved staging resources before any production rollout.

### Restore an advertised demo

Use this mode when the demo should remain available alongside a non-echo
primary tool.

1. Confirm the project, service, environment, and running commit. Read only the
   relevant nonsecret settings. Do not dump environment variables or log tokens.
2. Keep `MCP_UPSTREAM_ENABLED=true` and preserve the existing primary URL,
   public tool ID, remote tool name, and credential.
3. Require an approved, nonempty `REDIS_URL` before enabling the demo.
   Verify Redis reachability independently for each approved staging and
   production target, without printing credential-bearing URLs. A
   production-like worker with the demo enabled and no `REDIS_URL` fails its
   startup guard before primary tool registration; do not bypass shared
   issuance limits with an in-memory fallback. After confirming this
   prerequisite, set `ENABLE_DEMO_TENANT=true` and
   `DEMO_ALLOWED_TOOLS=partner.echo` in the approved staging configuration.
4. Configure `MCP_DEMO_ECHO_URL` for a separate HTTPS Streamable HTTP endpoint.
   Store its dedicated credential in the host secret store through
   `MCP_DEMO_ECHO_BEARER_TOKEN`. Both the origin and credential must differ
   from the primary binding. A different path on the same origin is not enough.
5. Set a finite, positive `MCP_DEMO_ECHO_CREDITS_PER_CALL` that fits
   `NUMERIC(20,8)`, with at most eight decimal places, within
   `DEMO_WALLET_CREDITS`, `DEMO_AUTO_PERMIT_MAX_CREDITS`,
   `DEMO_MAX_PERMIT_CREDITS`, and `DEMO_WALLET_DAILY_LIMIT` where configured.
   Check actual wallet funding and the client's requested permit separately.
   A blank endpoint, missing dedicated credential, or zero price blocks
   activation. Obtain approval for the selected echo service and its per-call
   price rather than guessing either value. Keep dedicated echo disabled until
   the application accepts the complete binding.
6. After validating those inputs, set `MCP_DEMO_ECHO_ENABLED=true` and restart
   the approved staging worker. The flag defaults to false. Setting only the
   demo-tenant flag does not start dedicated echo discovery.
7. Verify the release SHA on every worker and require `production_like: true`.
   Require the expected primary ID and count. On the split health schema,
   require both `demo_echo` and `demo_availability` to report `enabled: true`
   and `status: registered`. Legacy releases expose only `demo_echo.status`,
   which must be `registered`. An overall `healthy` or `ready` verdict alone
   is insufficient.
8. Complete the [staging preflight and governed echo and replay checks](partner-first-tool-runbook.md#keep-the-demo-alongside-the-primary-tool).
   Registration is not a live connectivity guarantee. Record the tested SHA,
   actual results, and any skipped checks before requesting production approval.

Upgrade independently installed probes before the gateway health-schema change.
Follow the [probe-first rollout order](../../docs/ops/uptime.md#roll-out-the-demo-echo-health-contract).
After staging succeeds, obtain approval for the exact production configuration
and release. Then repeat the worker identity, registration, readiness, and
monitoring checks on the approved production target.

Do not repoint the primary tool to echo, reuse its bearer secret, raise budgets
without approval, or relax the monitor to hide an unavailable demo.

### Intentionally disable the public demo

Use this mode only when the product owner intends the demo to be unavailable.
Set `ENABLE_DEMO_TENANT=false` and `MCP_DEMO_ECHO_ENABLED=false` together in
the approved target configuration before its controlled restart. Preserve the
primary binding. Remove or disable public demo entry points as part of the
approved product change; do not assume a flag removes static marketing links.

On the split schema, both demo entries must report `enabled: false` and
`status: not_configured`. Legacy health omits `demo_echo` when neither demo
condition is enabled. Verify that new demo-key issuance is unavailable and the
primary remains usable. Keep existing receipts, request keys, and operation
records. This procedure does not revoke credentials or delete data.

### Diagnose an advertised but unregistered echo

`ENABLE_DEMO_TENANT=true` with `partner.echo` in `DEMO_ALLOWED_TOOLS` advertises
the demo even when `MCP_DEMO_ECHO_ENABLED=false`. If the primary is not an echo
binding, normal startup supplies no production-valid echo registration.
Production-like workers reject local echo fallback.

Dedicated registration is skipped in this state, not attempted and timed out.
The dependency endpoint can return HTTP 200 and overall `healthy` while its
demo registration remains unavailable. The uptime assertion then fails.
Deploying the split health-reporting code does not create a missing binding.
Choose one of the two modes above rather than disabling the assertion.

## Reverse Proxy and Client IP

The gateway uses the client IP address for per-client rate limiting (`gateway/app/core/rate_limiter.py`, the `_client_id` function). Behind a reverse proxy, load balancer, or Kubernetes ingress, every client shares the proxy's address unless you configure the gateway to read the real client IP from forwarding headers.

### FORWARDED_ALLOW_IPS

The gateway runs uvicorn, which reads the client IP from `X-Forwarded-For` headers only when the connection comes from a trusted address. You configure that trust with the `FORWARDED_ALLOW_IPS` environment variable (read by uvicorn, not by the gateway application itself).

**Default behavior** (when `FORWARDED_ALLOW_IPS` is unset):

Uvicorn trusts only loopback addresses (`127.0.0.1` and `::1`). Behind a reverse proxy that is not on loopback, every client shares the proxy's address, and:

- Per-client rate limit buckets become deployment-wide (all clients share one bucket)
- A flood of invalid keys from one client can lock out valid keys from other clients at the same address

**What it does**:

When `FORWARDED_ALLOW_IPS` names an exact address or CIDR range, uvicorn trusts `X-Forwarded-For` headers from connections whose peer address matches that value. Uvicorn then uses the right-most entry in `X-Forwarded-For` that is not itself a trusted address as the client IP.

This only works correctly if your reverse proxy either:
- Overwrites the inbound `X-Forwarded-For` header with the client address it observed, or
- Appends the client address to the inbound chain

A proxy that forwards the inbound header unchanged lets the caller choose the address even when `FORWARDED_ALLOW_IPS` names that exact proxy.

**Recommended values**:

- **Direct to the internet** (no reverse proxy): leave `FORWARDED_ALLOW_IPS` unset.
- **Railway deployments**: leave `FORWARDED_ALLOW_IPS` unset. The gateway reads Railway's canonical `X-Real-IP` header under the platform marker (`RAILWAY_ENVIRONMENT_ID`), as implemented in `gateway/app/core/rate_limiter.py` (`_client_id`).
- **Single reverse proxy or load balancer**: set `FORWARDED_ALLOW_IPS` to the exact IP address of the proxy (for example, `FORWARDED_ALLOW_IPS=10.0.0.50`).
- **Multiple proxy hops or a CIDR range**: set `FORWARDED_ALLOW_IPS` to the narrowest CIDR that covers only your ingress peers (for example, `FORWARDED_ALLOW_IPS=10.0.0.0/24` for proxies in that range).

**Never use `*` or catch-all CIDRs** (`0.0.0.0/0`, `::/0`):

These values trust every connection and take the left-most entry in `X-Forwarded-For`. When your proxy appends to the header (the common behavior), a caller controls that entry and can send a fresh value on every request to receive a fresh rate limit bucket per request. This breaks per-client rate limiting and allows a single client to bypass limits.

**How to set it**:

On the standard container launch path (`gateway/scripts/docker_entrypoint.sh`, line 27), the uvicorn command does not pass `--forwarded-allow-ips`, so uvicorn reads the value from the process environment. Set `FORWARDED_ALLOW_IPS` in the environment where uvicorn runs:

- **Docker Compose**: the provided `docker-compose.yml` loads `.env` via `env_file: .env`, so a value in `.env` applies. The `.env.example` file documents this at lines 63-68.
- **Kubernetes**: set it in your Pod or Deployment spec under `env`.
- **Systemd or direct launch**: export it in the shell or service unit before running `docker_entrypoint.sh` or uvicorn.

A command override that passes uvicorn's `--forwarded-allow-ips` option takes precedence over the environment variable. The uvicorn command line also reads `UVICORN_FORWARDED_ALLOW_IPS` (the prefixed form) as the value of that option, so it has the same effect and the same precedence.

The gateway does not read `FORWARDED_ALLOW_IPS` from a `.env` file itself. That file reaches uvicorn only when the launcher (such as Docker Compose) loads it into the process environment.

**Verification**:

The forwarded address contract is tested in `gateway/tests/test_forwarded_address_contract.py`. Those tests pin the uvicorn behavior described above: the default trusts only loopback, an exact address or CIDR takes the right-most untrusted entry, and `*` or a catch-all CIDR takes the left-most entry.

**Related documentation**:

- `gateway/SECURITY_LIMITATIONS.md` (lines 307-353) documents the forwarded address contract in the context of rate limiting.
- `gateway/DESIGN_PARTNER_GUIDE.md` (lines 88-93 and 106-107) summarizes the setting for design partners.
- `gateway/.env.example` (lines 63-68) documents it as a comment in the example environment file.

## Database Migrations on Container Start

Leave `RUN_MIGRATIONS_ON_START` unset or set it to `false` to skip startup migrations. Set it to `true` to run `alembic upgrade head` before uvicorn or any command override. The entrypoint rejects every other value, including `TRUE`.

Startup migrations require an explicit `DATABASE_URL` with a database name. Production-like deployments and the PostgreSQL state backend require PostgreSQL. Local development also supports an on-disk SQLite file. If the URL is missing, blank, or incompatible, startup stops before Alembic can select its fallback database.

**When to use it**:

- Enable this on deployments where the gateway owns the database schema (single-tenant or per-service database).
- Do not enable it on shared databases where schema changes are controlled separately, or where multiple replicas starting concurrently would conflict.

**Alternatives**:

- Run migrations manually before deployment (`alembic upgrade head` in CI or an init container).
- Use a separate migration job or database provisioning step.

The shipped `.env.example` has this commented out with a note: "Required for production schema (create_all is disabled in production-like environments)."

## Optional Langfuse Tracing

Langfuse tracing is disabled by default. To enable it, inject all three variables into the gateway process environment:

* `LANGFUSE_PUBLIC_KEY`
* `LANGFUSE_SECRET_KEY`
* `LANGFUSE_HOST` (use HTTPS; HTTP is allowed only for local loopback)

Invocation attempts are recorded as `governed_invoke` spans. When no receipt exists, spans use `mcp.invoke` and omit caller supplied tool and permit fields. Replays may share a receipt with an earlier attempt, so use the gateway receipt and ledger to confirm actual effects.

Rollback note: remove any active Langfuse entries from `.env` before rolling back to an older gateway release, because older releases reject even blank entries.

## Optional Demo Echo Upstream

Operators running the anonymous demo alongside a primary MCP upstream can register `partner.echo` on a separate Streamable HTTP origin so the primary tool and normal discovery stay available. Requires `MCP_UPSTREAM_ENABLED`, `ENABLE_DEMO_TENANT`, and `DEMO_ALLOWED_TOOLS=partner.echo`. Follow the [complete setup](#restore-an-advertised-demo), including the Redis prerequisite for each production-like target.

* `MCP_DEMO_ECHO_ENABLED` (default `false`)
* `MCP_DEMO_ECHO_URL` (separate HTTPS origin)
* `MCP_DEMO_ECHO_BEARER_TOKEN` (dedicated bearer secret)
* `MCP_DEMO_ECHO_CREDITS_PER_CALL` (finite, positive amount fitting `NUMERIC(20,8)`, at most eight decimal places, and within demo caps)

Anonymous demo key issuance checks executable `partner.echo` registration before consuming issuance quota. Discovery failure leaves the primary upstream running; check `upstream_mcp.demo_echo` in `/health/dependencies` for startup registration status.
