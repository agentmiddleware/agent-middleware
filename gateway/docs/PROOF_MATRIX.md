# Proof Matrix

Which command proves which invariant, and what each one does **not** prove.

The trust plane's differentiator is that its claims are executable: a reviewer
can run one command and watch an invariant hold or fail. This document is the
index of those commands. It is descriptive, not aspirational — every row below
maps to a target in the [`Makefile`](../Makefile) or a job in
[`.github/workflows/ci.yml`](../../.github/workflows/ci.yml) that exists today.

For the product thesis these proofs defend, see [`WEDGE.md`](../WEDGE.md). For
the claims the project deliberately does not make, see
[`SECURITY_LIMITATIONS.md`](../SECURITY_LIMITATIONS.md).

## Local proofs (no credentials, no external services)

| Command | Proves | Backend |
|---|---|---|
| `make test-innovation-pilot` | [Staged pilots](innovation-pilot.md) covering refusal retries, independent read-back, signed revisions, log verification and cross-wallet duplicate prevention | Throwaway SQLite, simulated providers, local witness and TSA |
| `make prove-trust-plane` | The full trust loop plus replay and tamper detection — see the breakdown below | Throwaway SQLite |
| `make prove-trust-plane-postgres` | Alias for the guarded process/crash proof below | Dedicated, migrated PostgreSQL |
| `make red-team-trust-plane` | Ten distinct attacks are each denied with a specific reason code and none produces a debit | Throwaway SQLite |
| `make dogfood-trust-plane` | One write per key against a **real durable side effect** (a file on disk), not just a ledger row | Throwaway SQLite |
| `make failure-lab` | The lost-response fault (downstream executed, response lost) measured across the existing integration, a **correctly used native idempotency baseline**, and the gateway at both hops, through the real upstream adapter against an in-process MCP server: effects counted by an independent record, one dispatch and one debit per key, `delivery_uncertain` receipted and never redispatched, the baseline's own success reported, and the agent-restart limitation every configuration shares — see [failure-lab.md](failure-lab.md) | Throwaway SQLite, in-process MCP server |
| `make agent-ops-war-room` | The operator narrative: discovery, provisioning, invoke, replay, self-inspection, denial | Temp SQLite |

### PostgreSQL proof selection

`make prove-trust-plane-postgres` runs `make prove-crash-recovery`: the
multi-process harness below, against a dedicated, empty PostgreSQL database.
It does not run the SQLite demo. The demo intentionally controls its own
throwaway database and signing seed, including destructive tamper checks;
passing it a deployment database is not a supported proof mode.

CI's `postgres-proofs` job migrates disposable PostgreSQL databases, then
runs the checks the default SQLite suite skips: `TestPostgresTrustLoop`
with `TEST_POSTGRES_URL` (asyncpg driver proof) and
`test_rapid_fire_invokes_all_accounted` with `DATABASE_URL` and
`RUN_POSTGRES_CONCURRENCY_TESTS=1` (concurrent-invoke accounting proof).
It also runs `test_refund_reconciliation_unsigned.py` and
`test_unsigned_pending_refund_followups.py` against a separate migrated
database. Those suites exercise signing failures, ownership races and
refund recovery with PostgreSQL row locks. Both pytest-asyncio loop scopes
use the session so asyncpg connections stay on the loop that opened them.
The job sets `CI_STRICT=1` and its final step fails if any proof logged a
skip. `postgres-concurrency` is the row-lock job
(`RUN_POSTGRES_CONCURRENCY_TESTS=1`). Neither job is the multi-process
crash harness, and neither runs the rest of the trust-primitive suites
on PostgreSQL.

Before this correction, the named Make target migrated PostgreSQL then
silently ran the SQLite demo; most CI trust primitive tests also used SQLite
because `TEST_POSTGRES_URL` only selects the datetime fixture. Historical green
runs therefore do not establish PostgreSQL coverage for those primitives.

### What `make prove-trust-plane` asserts

One run, in order: sponsor wallet, agent wallet, and wallet-bound key
provisioning; MCP tool discovery; signed permit issuance and verification; active
signing-key metadata exposed without leaking private material; a governed
invoke producing a success receipt linked to a ledger entry; receipt signature
verification; exactly one ledger debit; audit-chain verification and event
linkage; **replay returning the identical receipt with no second debit**;
out-of-scope denial (`permit_tool_not_allowed`) with a signed denial receipt
and no charge; **denial replay returning the same denial receipt**; fail-closed
`permit_required` denial when no permit is supplied; cross-wallet read denied
with 403; a valid evidence bundle; **offline verification of the exported
receipt against the unauthenticated key document, through the SDK verifier
that imports none of the application** — including detection of edited signed
bytes and the separation of a missing key (`unknown_key`) from tampering; and
detection of both a tampered receipt and a tampered audit event.

Replay is therefore already a proven invariant, not a gap — it is asserted here
on both the success and denial paths, again in the dogfood proof against a real
side effect, again across two OS processes by the crash proof, and again under
15 identical concurrent requests by the live conformance suite. During the
in-progress window, overlapping local-tool requests may receive the explicit
`idempotency_in_progress` response; after completion, replay returns the one
receipt.

### The ten attacks in `make red-team-trust-plane`

`permit_required`, `permit_not_found`, `permit_tool_not_allowed`,
`permit_scope_missing`, `permit_budget_exceeded`, `permit_wallet_mismatch`,
`permit_key_mismatch`, `permit_expired`, `permit_revoked`, and
`permit_signature_invalid`. The battery also asserts that no attack debited
either wallet, that a positive-control call afterwards still charges exactly
once, and that the audit chain remains valid throughout.

## Crash-consistency proof

```bash
export DATABASE_URL=postgresql+asyncpg://...   # dedicated, EMPTY database
make prove-crash-recovery
```

This starts two independent Uvicorn worker processes against one shared
PostgreSQL database and injects faults at durable commit boundaries. The
established harness covers six scenarios — the first three on the local
execution path, the last three on the governed *remote* dispatch path. The
claim-before-send release changes the boundary exercised by remote scenarios 4
and 5 from `dispatched` to `dispatch_claimed`. The harness also exercises a
claim committed before any send and an acknowledged remote response lost before
the terminal gateway commit.

1. **Concurrent invokes serialize.** While worker A is paused mid-side-effect,
   an identical invoke on worker B receives `idempotency_in_progress`. After
   release, the original succeeds, replay returns the identical result, and the
   database shows exactly one tool execution, one debit, and one receipt.
2. **A committed receipt survives worker death.** The worker is killed after
   the receipt commit; replay is blocked until reconciliation repairs the
   record, then returns the *same* receipt id — still exactly one execution,
   debit, and receipt.
3. **An ambiguous side effect fails closed.** The worker is killed after the
   tool side effect but before the receipt. Reconciliation leaves the record
   untouched and reports it in its `needs_review` count rather than repairing
   it, replay stays `idempotency_in_progress`, and nothing is redispatched
   automatically.
4. **A kill past the one-shot dispatch claim is charged and signed
   ambiguous.** The worker is killed after the durable `prepared ->
   dispatch_claimed` transition but before the network send. A test observer
   may know no effect landed; a restarted gateway cannot prove that fact, so
   reconciliation must terminalize the attempt as `delivery_uncertain`, retain
   the charge, and never redispatch it.
5. **A kill after the remote effect never causes a gateway redispatch.** The worker is
   killed once the remote effect is durable but before any terminal result is
   recorded. Reconciliation terminalizes the attempt as `delivery_uncertain`
   and the upstream side-effect count stays at exactly one — the effects table
   permits duplicates on purpose, so a redispatch would be visible as a second
   row rather than hidden by a constraint. This harness observation does not
   turn the gateway's claim record into general proof of the downstream effect.
6. **A kill before the claim is refunded, not held.** The worker is killed
   immediately after the debit commits, while the attempt is still `prepared`
   and does not yet name the ledger entry that paid for it. Nothing crossed the
   dispatch boundary, so this is the one post-charge crash the plane can resolve
   in the caller's favour: recovery finds the orphaned debit by its operation
   identity rather than by the attempt's null pointer, refunds it, releases the
   reservation, signs `failed_refunded`, and never contacts the upstream server.
   A second sweep issues no second refund.

Note that (3) is deliberately *not* a recovery. The correct behavior for an
ambiguous post-side-effect crash on the local path is fail-closed manual
review, because the gateway cannot know whether the effect landed. Describing
this proof as "crash recovery" without that qualifier overstates it; the
accurate framing is **crash consistency with reconciliation, and fail-closed
review for ambiguous outcomes**. (4), (5), and (6) are the governed remote path's
   answer to the same question: there the durable dispatch state machine can tell
   the cases apart. A crash before the claim is provably non-delivered and is
   refunded; a crash after it is unknowable and terminalizes into
   `delivery_uncertain` instead of waiting for a human — and neither redispatches.

Alongside those six narrative scenarios, a table-driven boundary suite kills a
worker at each of the seven remaining instrumented commit boundaries and pins
the disposition it must leave. Its value is mostly negative: it records that
the local path is deliberately *more* conservative than the remote one. A
provably effect-free local crash is still not released for retry, because the
effect-free sweep is scoped to `operation_kind == "upstream_mcp"`; and a
reservation stranded before any charge stays stranded on a live permit, because
reclaiming it early could let a concurrent request over-spend. Both were
verified against the code rather than inferred from the observed behaviour.

The established remote-path proofs additionally rebuild the full evidence bundle for the
recovered receipt and require every check to pass, so the claim is that the
recovered evidence *verifies*, not merely that a receipt row exists. Each also
re-runs reconciliation and asserts the second sweep is a no-op, and replays the
call to confirm a client retry gets the ambiguous disposition back rather than a
fresh execution.

The harness refuses to run unless it is safe: it fails closed on a
non-PostgreSQL URL, a production-like `ENVIRONMENT`, a stale Alembic revision,
or any application table that already holds rows, and it takes an advisory lock
so two runs cannot overlap. Without the opt-in environment variables it skips,
so it never interferes with `make test`.

CI runs these in two jobs of `.github/workflows/ci.yml`, `postgres-concurrency`
and `postgres-proofs`, each against its own disposable PostgreSQL service. The
**18** crash/reconciliation cases plus **one** fixture-saturation guard in
`tests/test_mcp_postgres_multiprocess.py` (19 tests) run in the `postgres-proofs`
step "Run multiprocess crash proofs". The **21** row-lock concurrency tests in
`tests/test_permit_postgres_concurrency.py` run in both jobs. Both jobs install
dependencies with `uv pip install`; the Make target is the operator-facing
equivalent, not a literal copy of the CI steps. On pull requests both jobs run
only when the change touches any path under `gateway/`, a project gateway
depends on, or a shared path, and are skipped for docs-only pull requests, where
every changed file in the whole pull request is documentation (see
[TESTING_TIERS.md](TESTING_TIERS.md)); on every push to `main`, merge-group run
and manual run they always run.

### Signed intent across a worker crash

Two wallets hold separate credentials and ordinary single-call tool permits.
The parent signs different grants for the same logical operation. Each worker
checks the public policy against the remote tool discovered on the independent
loopback MCP partner. Typed-action issuance is off. The harness pauses the owner
at the named marker, submits the competing wallet's request, then kills the
owner before it can finalize the dispatch.

| Marker | Partner effects at pause and after retries | Owner debit / refund | Other wallet spend / slots used |
| --- | ---: | --- | --- |
| `after_dispatch_claim` | 0 | 2 credits / 0 | 0 / 0 |
| `after_upstream_ack_before_terminal` | 1 | 2 credits / 0 | 0 / 0 |

Both cases require one consumed binding owned by the original grant, one
claimed attempt and one retained debit across both wallet ledgers. Only the
test observer can see whether the partner executed. After reconciliation and
replacement of both workers, a retry on the original key must replay the exact
signed `delivery_uncertain` receipt. The proof checks its permit, intent,
dispatch, idempotency record, audit event and debit. The competing wallet
must receive `intent_already_used` both while the owner is paused and with a
fresh valid grant and invocation key after restart.

To claim this result, retain a redacted test summary for the tested commit
showing both parameter rows of
`test_signed_intent_survives_cross_wallet_worker_death` passing with no
skipped proofs. A missing marker, mismatched route or changed partner record
fails the proof. The scope is one isolated, empty, migrated PostgreSQL
database shared by the workers and one simulated partner with its own
execution log. This does not establish behavior across separate gateway
databases or at a live provider.

### Claim-fence evidence

The remote fence adds one nullable `dispatch_claim_hash`, the
`dispatch_claimed` state, lost-commit-ack ownership by the still-live claiming
activation, and a reconciliation idle threshold derived from the globally
supported connection and tool-call timeout ceilings. The fixed 11,430-second
window does not shrink across workers with different local settings. Focused
claim-contention, stale-boundary, migration, and PostgreSQL process-kill cases
exercise those gateway invariants. Normal release gates remain mandatory for
every proposed merge.

The durable claim and send-state transitions are limited to the configured
remote upstream path. The supporting operation-keyed billing transaction fence
is shared by other callers, but this delta does not change local reservations,
per-tool call slots, quotes, human approvals, API-key/JWT authentication, or
rate limiting.

## Release gates

| Command | Enforces |
|---|---|
| `make trust-coverage-gate` | 43 focused trust test files at an **80% coverage floor** across 38 named trust-plane control modules |
| `make trust-release-gate` | The in-repo Railway deploy contract first (`Dockerfile`, `requirements.txt`, and an executable `scripts/docker_entrypoint.sh`; the hosted `.railway/railway.ts` graph is not in this repository), followed by the 20-file trust suite including the focused claim/migration/debit, schema-boot, Standard MCP, and `tests/test_adversarial_five_claims.py` regressions, coverage, demo, discovery-drift, committed-OpenAPI, and simulation-inventory gates |

From `gateway/`, run `make trust-release-gate` for the full local release gate.
CI runs `scripts/trust_release_gate.sh` as part of `CI result`.
On pull requests, gateway or shared changes trigger the gate. An unrelated
pull request can skip it. A gate failure or cancellation fails `CI result`. The [active main ruleset](https://github.com/agentmiddleware/agent-middleware/rules/24444399)
requires `CI result` and `gitleaks` with strict status checks, linear history,
and resolved review threads.
The [stranger test](stranger-test.md) is the human milestone that checks the
same five claims are reachable and checkable from the published docs alone.

## Live suites (against a deployment you operate)

`trust_plane_conformance.py` and `stress_test_live.py` write persistent test
data to the selected target and have no cleanup. Point them at staging unless
you intend to retain those wallets, permits, receipts, and keys. Neither script
has a default target: pass `--api-url` or explicitly set
`AGENT_MIDDLEWARE_API_URL`. The canonical production origin additionally
requires `--confirm-production`.

| Command | Proves | Requires |
|---|---|---|
| `make trust-conformance-live` | Golden path; sequential replay; 15 identical concurrent requests exposing one receipt identity or explicit `idempotency_in_progress`, followed by a completed replay and one charge; a changed payload under a reused key conflicting rather than replaying; budget denial; expired and forged permit rejection; receipt and audit-chain verification; tenant isolation against a directly-supplied foreign wallet and permit id | Environment-only `AGENT_MIDDLEWARE_API_KEY`; explicit `AGENT_MIDDLEWARE_API_URL` or `TRUST_CONFORMANCE_ARGS="--api-url https://..."`; add `--confirm-production` to the args for the canonical production origin |
| `python scripts/constant_test_loop.py` | Scoped permit sized from the tool's advertised `creditsPerCall`; governed invoke; signed success receipt with a ledger entry; replay returning the same `receipt_id` with no second debit; an out-of-scope but genuinely registered tool refused with `permit_tool_not_allowed` and charged nothing | `CI_SMOKE_AGENT_KEY` holding a **wallet-scoped** key (self-provisions on loopback when absent); `--tool` and `--tool-args` required off loopback |
| `make adversarial-battery-live` | Wallet isolation, invalid-key rejection, forged-receipt rejection, permit key binding, expired permits, revoked keys, replay idempotency; always revokes keys it minted | `API_URL` (no default, by design) and `BOOTSTRAP_KEY` |

`constant_test_loop.py` is the one built to run continuously: it needs no
admin credential, so the key it runs on cannot mint keys or read another
tenant's audit trail if the runner holding it is compromised. That is also its
limit — tenant isolation, audit-chain verification, and refund reconciliation
are absent from it precisely because a scoped key must not reach them, and
they stay in `trust-conformance-live` for an operator to run deliberately.

It skips rather than false-passes the out-of-scope denial when the deployment
registers only one tool, since invoking an unregistered name proves "tool not
found" rather than "the permit refused it". Off loopback it refuses to start
without `--tool` and `--tool-args`: arguments derived from a schema satisfy a
tool's declared shape but not its semantics, and the derivation picks the
first enum member, which for a consequential tool could be `delete`.

The battery reports SKIP — never a false PASS — for MCP-invocation checks when
the deployment exposes no invokable `golden-path-echo` tool. It does not
exercise over-spend containment.

## What is not proven

Being explicit about the boundary is what makes the proofs worth anything.

- **Deduplication is gateway-scoped; this is not exactly-once.** A remote
  tool's side effect is deduplicated only if that tool honors the forwarded idempotency key. A missing
  trustworthy result after the durable send claim is signed
  `delivery_uncertain`, stays charged, and is never
  automatically retried or refunded. The gateway-scoped half of that — no
  redispatch after ambiguity, charge retained, evidence verifiable — is covered
  by the process-kill suite, including the `dispatch_claimed` boundaries. The
  downstream half remains the tool's responsibility and is not proved here.
- **A durable claim is not downstream-effect proof.** `dispatch_claimed`
  establishes that one gateway activation owns the one-shot send boundary. It
  does not establish that a request reached the upstream, that an effect
  occurred, or that the upstream applied the effect only once.
- **Audit chains are tamper-evident, not immutable.** An administrator who can
  alter both the database and its chain metadata is inside the trust boundary.
  External verification requires a separate witnessed checkpoint.
- **Receipt signatures are independently verifiable.** A receipt exported via
  `GET /v1/receipts/{receipt_id}/portable` can be checked by anyone against the
  unauthenticated `/.well-known/trust-keys.json`, using
  the Agent Middleware (AMW) `amw` verifier, which imports none of this
  application and needs no network. That closes the "no independent offline
  verifier" gap for signatures. Three limits remain, and they are not small:
  - **Key distribution is first-party.** Keys are fetched over TLS from the
    issuing origin, so an attacker controlling that origin can serve a key set
    that validates forged receipts. Out-of-band key pinning is not
    implemented.
  - **Listings can omit receipts.** The [wallet log](TRANSPARENCY.md) is
    disabled by default. Its local tests cover independent signatures, RFC
    3161 timestamps and tampering with a batch. They establish no live
    witness deployment or guarantee of external non-delivery.
  - **`/v1/audit/verify-chain` and the evidence bundle remain first-party.**
    The operator computes these checks over its own database.

  See [agent-accountability.md](agent-accountability.md) for the full list of
  what a receipt does and does not prove.
- **There is no Byzantine fault tolerance, and the term does not apply.** The
  architecture is one API server, one database, and one operator-held signing
  key. BFT addresses arbitrary faults among mutually distrusting replicas;
  there are no replicas and no consensus here. The honest goal is
  single-operator tamper-evidence today, with independent verification as the
  named next step.
- **The crash proof covers instrumented boundaries, not arbitrary failure.**
  Faults are injected at specific durable commit points. It does not prove
  survival of a kill at an arbitrary instruction, database crash or failover,
  or multi-node high availability. The harness exposes fourteen instrumented
  fault points and maps each to a targeted case, including two PostgreSQL
  claim-boundary cases. What is still not proven is a kill at an *arbitrary*
  instruction — only at the instrumented boundaries.
- **`make prove-trust-plane` runs on SQLite with a hardcoded demo signing
  seed.** It proves the logic, not the production posture. PostgreSQL behavior
  is covered by the process/crash proof and the CI trust primitive, datetime,
  wallet-status, and row-lock suites described above; production configuration
  is enforced separately by the `production_trust` CI job. Local execution of
  those checks does not establish hosted deployment readiness.
- **Tenant isolation is application-layer.** Migration 048 creates row-level
  security policies and `TENANT_RLS_MODE` exists, but it defaults to `off`, the
  gateway does not yet set the per-transaction wallet scope that `enforce` mode
  needs ([schema-048-rollout.md](schema-048-rollout.md)), and the proof that
  `enforce` forces RLS (`tests/test_tenant_rls_migration.py`) does not run in
  CI. No public multi-tenant isolation guarantee is made.

## Where provability goes next

These would strengthen claims. They are not a build queue under Narrow.

1. **A receipt-style permit envelope, and a portable audit-chain verifier.**
   Receipts are done. The `amw` verifier checks an exported receipt
   against the published key document with no running server, and
   `make prove-trust-plane` asserts it. Permits are already independently
   verifiable: `GET /v1/permits/{id}` returns every signed field plus
   `signature` and `key_id`, and `LocalPermitValidator` reconstructs those
   bytes without importing the application; the signing goldens pin that
   match. Audit-chain events are still first-party
   (`/v1/audit/verify-chain`). What is frozen is a convenience permit
   envelope around the shipped verifier, plus a public audit-chain export
   and an SDK verifier that imports none of the application. That is a new
   API, not a debit-wedge fix.
2. **Out-of-band key distribution.** Offline signature verification is only as
   strong as the key set it runs against, and today that is fetched from the
   origin being audited. Key pinning, or publication through an independent
   channel, is what makes the verifier meaningful against a compromised
   issuer.
3. **Exercise the remaining crash fault points.** The harness already
   instrumented boundaries are all covered as of 2026-08-15; what remains is
   coverage of failure modes the harness cannot inject at all — database crash
   or failover, and multi-node high availability.
4. **External anchoring or append-only storage**, which is what would let the
   project retire the "tamper-evident, not immutable" caveat.
5. **KMS-backed signing custody**, designed in
   [`docs/key-management.md`](key-management.md) but not implemented.

Items 1, 2, 4, and 5 are frozen by [`WEDGE.md`](../WEDGE.md) until a named
partner is blocked without them. Item 2 also requires naming a trust root
that is not this origin. They belong on a roadmap, not in product copy.
Stay on the one-tool economic loop.

Unfreeze the permit envelope in item 1 only when a named partner cannot
use the shipped `GET /v1/permits/{id}` + `LocalPermitValidator` path.
Unfreeze the audit export only when that partner cannot trust this
origin's first-party audit verification. That slice is not wrap-and-anchor
(item 4), not out-of-band keys (item 2), and not an audit-log product.

If a partner unfreezes item 4 (external anchoring), the intended composition
is wrap-and-anchor: existing receipt claims as an in-toto/DSSE predicate,
with the statement hash submitted to Rekor or a SCITT transparency service.
That is independently timestamped publication of one statement in one log
tree. It is not item 2. Wrapping origin-signed claims under a Sigstore or
SPIFFE identity does not provision independently trusted issuer keys; item 2
still requires naming a trust root that is not this origin (Fulcio/TUF,
pinned SPIFFE, or an out-of-band pin) and verifying the receipt against it.
Unfreeze item 4 when a named partner needs that independent timestamp.
Unfreeze item 2 only when that partner cannot trust this origin for keys and
that key source is named. This freeze does not specify `receipt_id` as a
log subject, conflict detection, or trusted-checkpoint consistency/witness
evidence, so it does not claim non-equivocation. Do not treat the log as
the ledger.
