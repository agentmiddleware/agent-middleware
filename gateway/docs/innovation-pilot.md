# Staging the AMW pilots

AMW signs an invocation receipt when the gateway records its decision.
A separately signed outcome describes what a trusted source observed.
A sealed wallet log lets a reviewer check the records AMW committed for a
particular interval. Each artifact answers a different question.

## Prepare a deployment

Upgrade all replicas and clients from the same checkout. From the gateway
directory, check `alembic heads`, back up the database and apply
`alembic upgrade head` before serving requests. Revisions 059 through 062
add nullable operation fields, outcome history, wallet log tables and intent
reservations. Review the rollback boundaries for [operation bindings](schema-059-rollout.md),
[outcomes](schema-060-rollout.md), [transparency](schema-061-rollout.md)
and [intent bindings](schema-062-rollout.md) before upgrading.
The gateway verifies their presence during schema checks.
Use PostgreSQL for concurrent workers. Drain older workers before starting
any pilot. Use consistent settings and pinned key material across replicas.

The missing-permit retry fix applies to ordinary governed requests. The
other retry behavior, provider observers, transparency writes and signed
intents are independently opt-in. The duplicate guard defaults to `auto`.
It logs duplicates for operator-declared read-only tools and enforces all
other tools unless a per-tool override applies. Keep production on its
deployed settings during staging validation.

## Rollout order

1. **Verify retries on staging.** Set `MCP_UPSTREAM_DUPLICATE_GUARD=enforce`
   and `MCP_RELEASE_EFFECT_FREE_DENIALS=true` on staging. Use a scoped test
   wallet. Try an unknown permit, then the correct permit with the original
   key. Repeat with an expired and a replacement permit. Verify that only the
   corrected call ran and the original signed denial is retrievable. A
   dispatch claim, debit, spent approval or ambiguous prior effect keeps
   replay protection. See [failure semantics](failure-semantics.md).
2. **Observe a single tool.** Follow [the outcome pilot](outcome-pilot.md)
   to bind the operation at issuance. Start with a Stripe test account and
   the matching test tool. Check both an apparent success and a dropped reply
   against provider records. A confirmed outcome leaves the original charge
   and receipt unchanged. Inconclusive observations move to operator review
   after 24 hours. Later trusted evidence can resolve them. The draft
   Calendar observer only accepts a mock transport. Calendar issuance and
   dispatch bindings are restricted to local, development and test environments.
3. **Verify caller visibility.** Check `annotations.replay` in
   `GET /mcp/tools.json`. Use [preflight and diagnostics](denial-details.md#per-call-diagnostics)
   for a scope denial, a provider HTTP error and a success. Reconcile receipts
   with `GET /v1/audit/invocations/{receipt_id}` using the original credential.
   Compare one concurrent same-key burst and a new-key duplicate. Expect one
   dispatch claim and one debit for the original operation. A claim identifies
   an attempted send. Provider evidence establishes what happened downstream.
4. **Enable the wallet log.** Follow [the verification guide](TRANSPARENCY.md).
   Collect complete ten-minute batches. Have an independent witness verify and
   countersign them, then attach trusted RFC 3161 timestamp responses. Verify
   inclusion and interval completeness offline. Deletion, reordering, missing
   intervals and absent attestations must prevent a successful proof. A
   verified absence applies only to that wallet's committed log for the
   requested interval.
5. **Enforce signed intent on selected tools.** Follow [the intent guide](intent-pilot.md).
   Configure all aliases of the same provider target. Present two separately
   signed grants from different wallets for the same principal, provider target
   and business operation. Only one may reach dispatch. Verify that a forged
   origin is rejected before the gateway reads a permit. The built-in verifier
   accepts pinned AMW grants. External identity and authorization services
   require separately agreed contracts.

## Observe and recover

Bootstrap administrators can read `GET /v1/pilot/status` with any pilot
switch enabled or with either duplicate enforcement mode (`enforce` or
`protect_pending`) alone.
The default `auto` mode, `log` and `off` alone leave this endpoint disabled. The report
contains deployment totals without customer identifiers.

Investigate overdue dispatches and observations past their deadline.
`outcomes.confirmed_mismatches` counts receipts whose latest observation
confirmed a different effect. `outcomes.unresolved` counts open observations
where the effect is still unknown. Review confirmed mismatches and
`operator_review` cases against provider records. Submit independently
trusted evidence when available.
Never resend or refund a call solely because observation timed out.

Duplicate counts include persisted denials for new keys and used intents.
For log health, check overdue batches, the oldest outstanding interval,
latest checkpoint age and unattested checkpoints. A missing checkpoint or
an unverified time range cannot support an absence claim. The gateway's
signing keys, provider trust keys and independent witness keys have separate
trust roots. Pin them independently of downloaded artifacts.

To pause, stop new pilot issuance, drain requests and allow outstanding
observations to finish or record them for manual review. Disable the relevant
switches consistently. Record any gap in log coverage. Disable protected tool
routes before removing their intent policies. Keep the migrated schema,
signed history and consumed operation bindings. Removing populated tables
would discard replay protection or evidence. Restoring a database requires
restoring the corresponding keys and reconciling the witness head.

## Reproduce the local checks

Use the [repository test environment](../../AGENTS.md) with the editable
Python SDK and its verify and MCP extras. Run these commands serially from
the repository root. The provider tests use local transports and require no
provider credentials.

```sh
make -C gateway test-innovation-pilot
python -m pytest -q sdk/python/tests
python -m pytest -q examples/tests/test_permit_stripe_refund_retry.py
python verifier/check_vectors.py
```

For isolated database and process-kill tests, see [the proof matrix](PROOF_MATRIX.md).
The [Stripe proof](../../examples/permit_stripe_refund_retry.py) accepts
`AMW_STRIPE_OUTCOME_PROOF=success` or `drop`. With an authorized
`STRIPE_SECRET_KEY` for a test account it creates or uses a test payment and
issues a test refund. Each run needs a refundable test payment. A simulated
provider run cannot establish that a deployed gateway or external provider
has passed the pilot.
