# Changelog

This repository starts with a fresh history. Releases are listed here once tagged.

## [Unreleased]

- Operator receipt resolution (SEL-351 follow-up): add a bootstrap-admin-only
  resolution endpoint and operator CLI for
  delivery_uncertain receipt IDs, with bounded evidence and explicit refunds.
  Add schema 067 evidence columns and resolution-v0.2 evidence-hash signatures;
  preserve offline verification of resolution-v0.1 and original receipt bytes.
  Keep original replays unchanged; repeat requests finish interrupted refunds
  through separate ledger entries. Optional fixture lookups remain unregistered
  by default and refuse unfenced negative answers.

- Upstream MCP: non-action calls forward a derived wallet-scoped
  `fwd1-` idempotency key in `_meta["io.agentmiddleware/idempotency_key"]`
  instead of the caller's raw key (or `mcp-retry-` key). Action-permit
  calls still forward their `act1-` native key unchanged. Receipts for
  dispatched calls sign additive `forwarded_idempotency_key_hash` (SHA-256
  of the exact forwarded string); the raw and forwarded keys are never
  stored on the receipt. Spec: `spec/forwarded-key-v1/`. Migration
  `066_receipt_forwarded_key_hash`.
- Gateway: `/health/dependencies` no longer reports the upstream MCP origin, the
  upstream's own tool name, or call and dispatch counters. The upstream entry
  keeps its status, public tool ID, mode, tool count, demo state, error and
  latency. Dispatch backlog is available to bootstrap administrators at
  `/v1/pilot/status` when a governance pilot feature is enabled, and in periodic
  `mcp_dispatch_operator_alert` cleanup warnings.
- Gateway: a gateway running on SQLite no longer hangs at shutdown when
  uvicorn's `--timeout-graceful-shutdown` cancels a request that is waiting
  for a database lock. It exits once SQLite stops waiting, within the 30 second
  lock timeout. Gateways on PostgreSQL were not affected.
- MCP: optional caller `intent_id` binds at most one dispatch for
  `(wallet, permit, intent_id)` across request keys on upstream MCP tools.
  Pass it as `mcpContext.intent_id` or
  `params._meta["io.agentmiddleware/intent_id"]`. Same intent and same request
  under a new key returns the prior receipt (or `idempotency_in_progress`
  while flying), including after the first call exhausted permit budget or
  call slots. Same intent with a different request is refused with
  `intent_id_reused`. A same-key retry that changes or newly supplies
  `intent_id` is refused (`intent_id_conflict` or `idempotency_key_reused`)
  so a silent key replay cannot leave a second key free to dispatch that
  intent. Local tools refuse a supplied `intent_id` with
  `intent_id_unsupported_for_backend`. Omitting `intent_id` leaves today's
  per-key behavior unchanged. Distinct from the signed intent pilot
  (`intent_ref` / `intent_bindings`). Migration `064_caller_intent_id`.
- Docs: site pages for permits and receipts describe reference gateway
  auto-mint on `POST /mcp`. An unkeyed retry verifies an enterprise bearer
  before a permit is minted, and a failed check is `idempotency_key_required`.
  A demo wallet mismatch on `/mcp/messages` and
  `/mcp/tools/{service_id}/invoke` writes no `mcp.invoke` audit. The normative
  permit draft is unchanged because no RFC decision is linked.
- Audit: `wallet_access_denied` events are appended to the authenticated
  caller's audit chain, or to the gateway stream when the caller has no
  wallet. The wallet named in the request is stored only as
  `requested_wallet_id`. `permit_required` stores `idempotency_key_hmac`
  (HMAC-SHA256 with the API-key pepper, domain label
  `amw-audit-idempotency-key-v1`; SHA-256 of that same message only when no
  pepper is available) instead of the raw idempotency key. Existing rows are
  not rewritten.
- Gateway: arguments to a local tool are checked against its advertised
  `inputSchema` before any reservation or debit. Arguments that do not match
  now answer JSON-RPC `-32602` (REST `400`) with `invalid_arguments` and a
  `violations` list, with no ledger entry and no receipt. They used to reach
  the tool and answer `tool_execution_failed` (REST `500`) with a debit, a
  refund and a `failed_refunded` receipt. An explicit `null` for a parameter
  whose schema type is not nullable is now refused. Action-permit calls and
  upstream tools are unchanged. Two advertised schemas are corrected so they
  match their handlers: a handler that takes `**kwargs` no longer advertises
  `additionalProperties: false`, and `awi_dom_state` now declares the
  `session_id` its handler requires. A derived schema now declares an
  unannotated parameter as an unconstrained property, so a handler with no
  annotations advertises a closed object that lists its parameters where it
  used to advertise an open one. A parameter that defaults to `None` now
  advertises that it accepts `null`, and a union with a member that has no
  schema (a `Literal`, a `datetime`, an `Enum`) is advertised as unconstrained
  where it used to narrow to its other members. Arguments nested deeper than
  64 levels are refused with the keyword `maxDepth`, and, only for a schema
  that mentions `uniqueItems: true`, oversized arguments are refused with
  `maxSize`. No regular expression from a schema is run, because a
  backtracking pattern cannot be interrupted: when validation would reach one
  it stops, violations found before that point are still reported, and
  otherwise the check for that call is skipped. `partner.notes.write` now declares its 2,000
  character limit as `maxLength`, so an oversized note is refused before the
  debit and without a receipt; `gateway/scripts/stress_test_live.py` accepts
  that refusal as well as the older zero-credit receipt. `jsonschema` is now
  a declared dependency (it was already installed through `mcp`).
- Rate limiting: requests whose credentials the app does not accept are now
  also counted against a deployment-wide ceiling, `RATE_LIMIT_REJECTED_GLOBAL_MULTIPLIER`
  (default 10) times the per-client pre-auth ceiling. Before, a flood of
  invalid keys spread over many addresses was bounded per address only. The
  ceiling never refuses a request before authentication: over it, a valid key
  is still served, a route that never authenticates and a scope denial are
  answered as before, and only a refused credential is answered `429` instead
  of `401` or `403`, with `X-RateLimit-Limit` set to the ceiling. A client that
  treats `403 invalid_api_key` as final can see `429` for the same bad key
  during a flood. The ceiling caps refusals, not the work of checking a key,
  and it is deployment-wide only with `REDIS_URL` set. Discovery publishes
  `rejected_credentials_global_multiplier`. Part (c) of issue 276.
- Upstream duplicate guard (breaking for callers that repeat an identical
  action under a new idempotency key): `MCP_UPSTREAM_DUPLICATE_GUARD` now
  defaults to `auto`. A tool the operator registry marks `read_only` is
  still only logged. Every other tool, including a tool with no registry
  record or no `read_only` flag, is enforced: the duplicate is refused with
  `duplicate_request_new_key`, no credit is charged, and the upstream is not
  called. The refusal still writes the denial receipt and audit event.
  Same-key replay is unchanged. Set the global mode to `log` or `off` to
  restore the old blanket behavior, or set
  `MCP_UPSTREAM_DUPLICATE_GUARD_OVERRIDES` to a JSON object of public tool
  id to `log` or `enforce` for one tool. The classification does not use an
  upstream `readOnlyHint`. A permit with `allow_identical_repeats` still
  opts out.
- Duplicate guard on local tools (breaking for callers that repeat an
  identical local action under a new idempotency key): the cross-key guard
  that `MCP_UPSTREAM_DUPLICATE_GUARD` controls now also runs for local tools,
  with the same modes, overrides, window and permit opt-out. A prior local
  call matches from its idempotency record once its debit is linked and
  until its receipt exists, and from its receipt after that. The refusal is
  `duplicate_request_new_key` with no debit and no second run. Its details
  carry `prior_receipt_id` and `prior_outcome`, or
  `prior_idempotency_record_id` and `prior_state` (`in_progress` or
  `receipt_pending`) when the earlier call has no receipt yet. A failed
  receipt does not match when the call was never charged or its dispatch
  attempt returned its error before dispatch. See
  `gateway/docs/POLICY_ENFORCEMENT.md` for the limits.
- Local tools: a receipt and its audit event carry the request hash taken at
  admission. Before, a handler that changed a nested argument in place
  changed the request hash on both.
- Local permit reservation: a fault raised inside the reservation before its
  commit releases the governed idempotency claim, so the same key can be
  retried and no longer answers `idempotency_in_progress`. After a consumed
  human approval the retry is refused with a signed `human_approval_consumed`
  denial. A fault reported by the commit keeps the claim. See
  `gateway/docs/failure-semantics.md`.
- Upstream MCP: optional reference status lookup (`register_reference_status_lookup`)
  performs a read-only `GET {origin}/amw/dispatch-status/{invocation_id}`. It is
  opt-in and registers nothing on import. The request sends `Accept-Encoding:
  identity` and refuses any other `Content-Encoding`. The byte cap applies to
  the raw body. A completed result whose serialized JSON contains the status
  bearer token is refused. The lookup is asked only about a stale
  `dispatch_claimed` attempt, before `delivery_uncertain` is written, so a
  signed `delivery_uncertain` receipt that already exists is never rewritten.
  `completed` supplies the MCP result; HTTP 404 or `not_found` stays
  `delivery_uncertain` with no refund. The partner must honor the forwarded
  idempotency key.
- Breaking: `POST /mcp` no longer mints a self-issued single-tool permit for
  non-demo tenants unless the caller opts in. The default
  `MCP_AUTO_MINT_SELF_ISSUED_PERMIT` is false. Opt in for the whole gateway
  with `MCP_AUTO_MINT_SELF_ISSUED_PERMIT=true`, for specific tenants with
  `MCP_AUTO_MINT_SELF_ISSUED_PERMIT_TENANTS` (comma-separated tenant labels),
  or for specific keys with `MCP_AUTO_MINT_SELF_ISSUED_PERMIT_KEY_IDS`
  (comma-separated key ids). The demo tenant still auto-mints. A call that
  used to auto-mint and now has no permit fails before any permit, dispatch,
  or charge with JSON-RPC `-32003` and reason
  `self_issued_permit_auto_mint_disabled`. Migration: send `permit_id` from
  `POST /v1/permits`, or set one of the flags above and restart. The key
  `allowed_tools` list is now enforced for every tenant before that mint,
  not only for the demo tenant. An explicit `permit_id` is unchanged.
- Audit chain: a wallet chain with stored events and no head row now reports
  `audit_chain_head_missing`, and the writer refuses to append to it. Before,
  a chain made only of pre-seq (`seq = 0`) events was excused, so deleting every
  later event and the head row of such a wallet verified clean. Migration 058
  gives each existing pre-seq chain a head row (`last_seq = 0`) so real chains
  keep verifying and appending. See `gateway/docs/schema-058-rollout.md` for the
  compatibility release and for what this still does not detect.
- MCP errors: when a local tool fails and its refund also fails, the audit
  event now stores the stable `refund_failed` code. The refund store's and the
  tool's own error text stay in the server log, because the wallet's key can
  read its audit events. The upstream refund failure is logged too. Docs now
  state that `error.data.upstream_result` is sent by `POST /mcp` and
  `POST /mcp/messages` and omitted by the REST invoke route.
- Tool registry / receipts (Preview, SEL-863): operators can declare
  `honors_idempotency_key` and `status_endpoint` via `register_local` /
  `register_upstream`. The gateway snapshots the declaration onto each
  upstream dispatch attempt at prepare time and, when known, signs additive
  receipt fields `upstream_honors_idempotency_key` and
  `upstream_status_check_supported` (omitted when unknown; never invents
  True). When `honors_idempotency_key` is `False`, soft global duplicate-guard
  modes (`off` / `log`) escalate to `enforce` for that tool only. When
  `status_endpoint` is declared and a status lookup is registered for the
  origin, reconciliation prefers that lookup; the declaration alone stays
  non-magical. Migration 063 adds the columns.
- Receipts: additive signed fields `permit_digest`, `approval_digest`,
  `counterparty`, `sequence` (per-permit, from 0 when a caller opts in; left
  unset otherwise), and `prev_receipt_digest` (omitted at sequence 0). Digests
  are lowercase hex SHA-256 of the exact
  signed artifact `signing_input` UTF-8 bytes. Sample receipts are re-dated
  inside `pmt_golden_0001`'s validity window and use its subject wallet.
  Migration 056 adds the columns. Item 5 from the Provared review (P-256 /
  RFC 8785 float acceptance) is out of scope here.
- Receipts / audit: signing input uses RFC 8785 (JCS). Gateway verify
  tries JCS then the pre-cutover `json.dumps` form so historical float
  and non-ASCII signatures keep verifying; new signatures are JCS-only.

- Changed: the AutoGen (`autogen-agent-middleware`) and CrewAI (`crewai-agent-middleware`) integrations now default `base_url` to `https://api.agentmiddleware.dev` instead of `https://api.thisisatest.tech`. Pass `base_url` explicitly to keep the old host.
- Partner bootstrap CLI (breaking): `gateway/scripts/partner_api_key_bootstrap.py`
  never prints the minted agent API key. Operators must pass `--key-file`
  (created mode 0600, refused if the path exists); human, `--json`, and
  `--key-only` modes print only non-secret identifiers or the key-file path.
  Pipelines that read the key from stdout must switch to `--key-file`.
- API keys (breaking): keys are stored as salted, peppered scrypt hashes
  (`API_KEY_HASH_PEPPER`) and found by a non-secret indexed lookup id
  (migration 054). A bounded 60 s cache of recent verifications keeps repeat
  requests cheap. The plain SHA-256 lookup is removed, so all existing keys
  stop working at deploy and must be reissued. Agent-comms owner digests use
  peppered scrypt too. Production-like environments refuse to boot without
  the pepper; local and test use a public dev pepper. See
  docs/api-key-hashing.md.
- Optional PostHog product tracking (`POSTHOG_API_KEY`, `POSTHOG_HOST`; off when
  unset): identify with email and `signup` on account creation, `activation` once
  per account on first key use. Fail-safe and non-blocking. Adds migration 055: run
  `alembic upgrade head` before starting the image, or set
  `RUN_MIGRATIONS_ON_START=true` so the entrypoint migrates on boot.
- Upstream MCP (Preview): optional multi-tool discovery and exact-name allowlist with
  stable public IDs, per-tool permit scope, and unchanged per-call credits.
  Health reports `upstream_tool_mode: multi_tool_preview` while it is on.
- Initial import of the gateway (Fair Source, FSL-1.1-ALv2), the Python SDK and
  framework integrations (Apache-2.0), and examples (Apache-2.0).
- New: permit, receipt, and key-set format draft (`spec/`, v0.1) with test vectors.
- New: TypeScript offline receipt verifier (`sdk/typescript/`).
- Replay: recorded `approval_id` must be missing, `null`, or a non-empty string, else
  loading the calls file raises `ReplayError` naming the record.
- Replay: new `amw-replay --require-verified` flag exits 2 unless every
  recorded receipt verified against `--recorded-keys`.
- Receipts: new optional signed fields `enforcement_mode` ("enforce" or
  "permissive") and `gateway_build` (build commit). Each is signed only when set,
  so older receipts still verify. Migration 052 adds the columns.
- Ops: the startup `runtime_posture` log line and `GET /health` now report
  `tenant_rls_mode` (`off` or `enforce`). The default stays `off`.
- Boot: the schema check now requires `receipts.enforcement_mode` and
  `receipts.gateway_build` (migration 052), so a database missing them fails at
  startup instead of on the first receipt write.
- CI: the Postgres proofs job sets `TENANT_RLS_OFF_MIGRATION_DATABASE_URL`, so the
  048 default-off migration proof runs instead of skipping.
- Build: the image commit stamp now resolves `RELEASE_COMMIT_SHA` (explicit
  override), then `RAILWAY_GIT_COMMIT_SHA`, then a CI `GIT_COMMIT_SHA` build arg,
  then the staged `.build_commit_sha`. Each set value must be a 7-40 hex SHA and
  all set values must agree, so a stale pin fails the build instead of stamping it.
- Migrations: 053 recreates `receipt_resolutions`, `resolution_chain_heads`,
  `approval_gate_approvals`, `api_key_usage_events` and the `api_key_usage_daily`
  view on databases built by the archived api chain, only when missing.
- Replay: whitespace-only recorded `approval_id` now raises `ReplayError` like the
  empty string, and `amw-replay` writes `receipts.jsonl`, `summary.json`, and
  `keys.json` atomically (temp file in the output dir, then rename), leaving no
  partial outputs or temp files when a write fails.

### Gateway (Preview)

**ACP checkout: less work around payment, and safer payment writes under contention** ([#546](https://github.com/agentmiddleware/agent-middleware/pull/546))

* Checkout no longer refreshes the permit at issue time. It reads the permit ID, then loads the permit once for authorization, and reuses the result of the guarded reservation update as the validated permit. ([#546](https://github.com/agentmiddleware/agent-middleware/pull/546))
* The charge checkpoint, completion and cleanup are now bound to the request that acquired the payment intent, and ownership is checked inside the write itself. A delayed request can no longer change a record that a replacement request now owns. ([#546](https://github.com/agentmiddleware/agent-middleware/pull/546))
* If a charge settles after its request lost ownership, the gateway makes a best effort audit entry so the charge can be reconciled. ([#546](https://github.com/agentmiddleware/agent-middleware/pull/546))
* Unchanged: the tenant check, the fresh funding check, locked permit validation, budget predicates, and separate commits all still run. No change to normative spec behavior. ([#546](https://github.com/agentmiddleware/agent-middleware/pull/546))

* Docs and discovery: published five developer guides on `agentmiddleware.dev` covering idempotent tool calls (`/guides/idempotent-agent-tool-calls/`), preventing double refunds after timeouts (`/guides/agent-refunded-twice-after-timeout/`), spending caps and expiry for one tool (`/guides/ai-agent-spending-cap-and-expiry/`), proving an agent refund ran with offline receipt verification (`/guides/prove-ai-agent-refund-ran/`), and timeout retry rules including LangGraph interrupt restarts and regenerated arguments (`/guides/ai-agent-tool-call-timeout-retry/`). Added `/what-is-agent-middleware/` and `/compare/mcp-gateways-retry-safety/`, updated `/llms.txt`, `/llm.txt`, `/llms-full.txt`, homepage JSON-LD, and docs search indexing for external nav entries ([agent-middleware#619](https://github.com/agentmiddleware/agent-middleware/pull/619), [agent-middleware#630](https://github.com/agentmiddleware/agent-middleware/pull/630)).
* MCP registry and Python SDK metadata: updated `server.json` with title `AMW`, a 99 character description, and `websiteUrl` set to `https://www.agentmiddleware.dev/` ([agent-middleware#619](https://github.com/agentmiddleware/agent-middleware/pull/619)). Updated `sdk/python/pyproject.toml` and `sdk/python/README.md` in the repository with AMW naming, disambiguation, keywords, and `agentmiddleware.dev` project URLs ([agent-middleware#630](https://github.com/agentmiddleware/agent-middleware/pull/630)).
