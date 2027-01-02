# Outcome pilot

A governed call retains its original signed gateway receipt, debit and replay
response. An outcome is a separate signed account of a provider observation.
Observation has no authority to retry the action, release a budget or refund a
charge. The pilot is off by default.

## Enable selected tools

1. Upgrade the gateway database to its current Alembic head. Revision
   `059_business_operations` adds the dispatch binding. `060_outcomes` adds
   immutable observation revisions and refuses downgrade while any exist.
2. Set `OUTCOMES_ENABLED=true` and map each opted-in public tool name to its
   contract in the JSON object `OUTCOME_TOOLS`. The supported contracts are
   `stripe:test-refund@1` and the provisional `nalvis:calendar-create@1`.
3. Choose the evidence sources below. Scope each provider connection to the
   wallet and provider account that own the action. Restart the gateway after
   configuration changes.
4. At issuance, include `business_operation_id` and the matching
   `outcome_contract` on a single-tool permit. Use a fresh operation ID for
   each distinct operation. The signed permit allows one call. The receipt's
   signed `constraints_evaluated` binds the ID, contract and SHA-256 digest of
   the projected intended effect.

The Stripe test observer needs `OUTCOME_STRIPE_TEST_WALLET_ID` and
`OUTCOME_STRIPE_TEST_KEY`. Use a test-mode key with read access to payment
intents and refunds on the intended account. The built-in reader observes
only the configured wallet. Before issuing permits to another wallet, arrange
independent evidence from a trusted signer scoped to that wallet, tool and
contract. Adding a tool to `OUTCOME_TOOLS` alone does not provide a reader.

The upstream Stripe tool must copy `io.agentmiddleware/business_operation_id`
and `io.agentmiddleware/invocation_id` from AMW dispatch metadata into
`metadata.business_operation_id` and `metadata.amw_invocation_id` on the
refund. The latter must match the original receipt's `idempotency_record_id`.
For a Stripe outcome permit, preflight and invocation reject caller-provided
`metadata.amw_invocation_id`, including null, with `operation_binding_invalid`.
Other metadata may pass through subject to permit restrictions. The observer
checks the payment's test mode before reading refunds and looks for the exact
correlated effect.

Calendar read-back is restricted to an injected test transport pending
partner agreement. The draft preserves the marker at
`extendedProperties.private.business_operation_id` and queries it through
`privateExtendedProperty`. The permit's forbidden-field rules cover the
complete outgoing payload, including that marker. For signed intents,
action permits, required human approval or enforced JEV checks, include
the marker in the original arguments so the authorized payload stays unchanged.

The upstream Calendar tool must copy AMW's dispatch metadata
`io.agentmiddleware/invocation_id` into the event's private
`amw_invocation_id` field. That field is reserved for the tool. Callers
cannot supply it. The observer checks the stored value on `events.get`.
An event for the same business operation under another invocation cannot
confirm this receipt. Multiple events for the operation can establish a
mismatch only when one belongs to this invocation.

The draft assertion names, digest inputs, signing conventions, timestamp
precision, nullable evidence reference and calendar identity are local
test choices. Confirm the contract and marker round trip with the partner
before live integration.

## Correlate a refund with the original invocation

Start from the [approved installment](refund-operation-contract.md) and its
original receipt. Check the wallet and provider account, then match the
test-mode payment, amount in minor units and currency. The refund's
`metadata.business_operation_id` must identify that installment and
`metadata.amw_invocation_id` must equal the receipt's `idempotency_record_id`.
The request key, permit ID and receipt ID cannot substitute for the invocation
ID. Only the upstream tool stamps that reserved field.

Another invocation alone cannot confirm this receipt. Multiple successful
refunds for the operation, including one for this invocation, indicate a
mismatch. If the receipt is missing, reconcile the original dispatch first.
Keep an uncertain installment on hold when a provider read is unavailable
or inconclusive.

## Submit provider evidence

Use `POST /v1/receipts/{receipt_id}/evidence` or the Python SDK's
`submit_evidence`. Reads and submissions require the invoking wallet and
credential, or bootstrap administrator access. The payload is a UTF-8 JSON
object up to 16 KiB. Duplicate names and duplicate assertion IDs are refused.

- Set `schema_version` to `amw-evidence-v0.1`. Copy `business_operation_id`,
  `intended_effect_digest`, `invocation_id` and `effect_contract_ref` from the
  verified receipt binding. The contract reference is the permit's
  `outcome_contract`. Compute `receipt_digest` over the exact UTF-8 bytes of
  the portable receipt's `signing_input` with SHA-256.
- Set `observation_source` to `stripe:refunds.list` or
  `google-calendar:events.get` for its corresponding contract. Use UTC
  `observed_at` in RFC 3339 form with `Z` or `+00:00` and up to six fractional
  digits. The observation must be at or after dispatch, allowing second
  precision, with at most five minutes of future clock skew.
- Include `verdict`, `assertion_results`, `evidence_ref` and
  `observed_effect_digest`. Each assertion has an `assertion_id` and a
  `result` of `satisfied`, `contradicted` or `unestablished`. The exact sets
  are `STRIPE_ASSERTIONS` and `CALENDAR_ASSERTIONS` in
  `app.services.outcome_adapters`. Digests are lowercase SHA-256 hex.
  For `NO_EVIDENCE` use null for both reference and digest.
- Include `signer`, `alg` set to `Ed25519`, and `kid`. Sign the RFC 8785
  canonical UTF-8 bytes of the object excluding only `signature`, then add
  `signature` as unpadded base64url. Configure `OUTCOME_TRUSTED_SIGNERS` as
  a JSON array. Each object must identify one exact `wallet_id`, `tool`,
  `effect_contract_ref`, `signer`, `kid` and `public_key_b64` (standard
  base64 of the raw Ed25519 public key). Missing or ambiguous matches fail.
  Only enable a key after independently establishing its source and scope.

An unsigned submission must use `agent_self_report` and omit all four signing
fields. No self-report can confirm an effect. Identical submissions return
the same revision. Conflicting new submissions after confirmation return 409.
A configured direct provider read can supersede a signed provider statement
in a new revision.

## Read and interpret

`GET /v1/receipts/{receipt_id}/outcome` or `get_outcome` returns the latest
verified revision. Select an earlier revision with the one-based `sequence`
parameter, up to 2147483647. Before the first observation the route returns 404. Python
`verify_outcome` checks the gateway's signed outcome against the original
portable receipt and an independently trusted key set. Its result authenticates
the gateway's statement. Assess provider truth separately through
`observation_trust` and the evidence signature status in `artifact_integrity`.

The signed outcome also carries the receipt's `intent_ref` and
`execution_ref` when available. On direct read-back, `execution_ref_matches`
compares the upstream reference with the observed object ID. Null means no
comparison was possible. Investigate discrepancies independently. An upstream
reference alone cannot confirm delivery.

Only a correlated, trusted `PASS` with matching digest and complete satisfied
assertions yields `confirmed_success`. Trusted evidence of a wrong effect
yields `confirmed_effect_mismatch`. A bare `FAIL`, a missing record or an
unreachable provider leaves delivery uncertain. The leased worker polls
eligible dispatches, including successful gateway calls, with exponential
backoff up to one hour. At 24 hours from receipt issuance the next sweep
ends inconclusive polling with `operator_review`. Later trusted evidence can
still resolve the case. Missing evidence never proves non-delivery.

### Recheck a direct confirmation

A direct success describes the matching records visible at `observed_at`.
For a bounded follow-up, enable `OUTCOME_RECHECK_SUCCESSES=true` on every
worker before testing. It is off by default. It only affects new direct
confirmations on outcome-enabled tools. It never reopens closed attempts.
Budget for additional provider reads on the existing backoff schedule.
The original 24-hour deadline stays fixed, including across restarts.

The internal `rechecking` state counts as open and resolved. A strictly
later direct read before the deadline can establish a mismatch, including
a second correlated effect. AMW appends one signed
`confirmed_effect_mismatch` revision linked by `previous_outcome_digest`
and stops polling. Unchanged success, inconclusive evidence and older reads
leave the current signed observation intact. Manual submissions cannot
override it. The receipt, debit, replay response and authorization are unchanged.

If a temporary failure interrupts a recheck at the deadline, the worker
verifies the binding, lease and signed direct confirmation again before
closing the schedule. It sends missing or invalid evidence to operator
review. A contradiction observed before the deadline that cannot be
recorded also requires review, even if the earlier success is still signed.

If a worker stops before it can release a recheck lease, the next sweep
after lease expiry sends the attempt to operator review. This also covers
a database outage that prevents both the observation and its fallback
from being saved. The next worker cannot tell whether its predecessor
saw a contradiction, even if a new read would show a single refund.
It preserves the last signed observation and stops polling. This can
require review even when the interruption happened before the read.
Initial probes without a confirmed effect can still resume after expiry.

While the outcome worker is enabled, changing or removing the tool mapping
does not prevent this handoff. Even with no active mappings, the worker
can send an expired, interrupted follow-up to review. It cannot start a
provider read for a retired mapping. Other probes for that mapping stay
paused until it is restored.

### Drain follow-ups before retiring a mapping or rolling back

1. Keep the current worker version, `OUTCOMES_ENABLED=true` and the original
   tool-to-contract mappings. Set `OUTCOME_RECHECK_SUCCESSES=false` on every
   worker. Wait for all workers using the old setting to stop.
2. Let each clean follow-up reach its next due sweep. The worker closes it
   without another provider read. An interrupted follow-up goes to review
   after lease expiry. First observations can still call the provider.
3. Check each pilot database with read-only access. Wait for zero before
   removing or changing mappings, stopping the worker or reverting to a
   version that cannot process `rechecking`. The aggregate open count also
   includes first observations, so use the specific count below.

   ```sql
   SELECT count(*) AS remaining_rechecks
   FROM mcp_dispatch_attempts
   WHERE reconcile_status = 'rechecking';
   ```

If a mapping is already gone or changed, disabling rechecks alone leaves
clean follow-ups paused. Restore the original mapping with rechecks off
and repeat the drain. If restoration is unsafe, keep the compatible worker
version and refer the remaining rows for operator review. Restoring the
mapping cannot recover missed observation time.

If you retire the last Stripe mapping after the drain, unset
`OUTCOME_STRIPE_TEST_KEY` and `OUTCOME_STRIPE_TEST_WALLET_ID` before
restarting. A configured Stripe observer with no matching tool prevents
worker startup.

### Observation limits

A cutoff limits the cost of polling. It cannot establish historical
uniqueness or catch effects
that become visible after the last read. See the
[provider contract checklist](provider-recovery.md) and
[aggregate report](outcome-metrics.md).

The worker prioritizes expired cases, then takes the oldest due checks
across new dispatches and retries. Each sweep checks at most 100 rows by
default with up to four concurrent probes. It starts checks for 18 seconds,
reserving another 12 seconds for the final provider reads. Individual reads
stop after 12 seconds or when the receipt reaches 24 hours, whichever comes
first. Database and signing work can add time. Unstarted checks stay due and
unleased for the next sweep. The worker waits one minute between sweeps.

If the gateway cannot authenticate a
receipt, binding or prior revision, it flags the attempt for operator
review without signing a new outcome. Check key history and record integrity
before investigating the provider effect.

Protect the dispatch projection, signed observations and backups as tenant
data. A projection can contain provider identifiers, times and calendar
summaries. Use opaque evidence references and keep secrets, access tokens
and personal content out of identifiers and references. Provider credentials
stay with the observer. Disabling the pilot stops the worker and closes
the outcome endpoints while preserving recorded evidence.

## Choose the receipt API

For new integrations tracking a permit's intended effect, use
`GET /v1/receipts/{receipt_id}/outcome`. The contract and operation must be
bound when the permit is issued. Both apparent successes and uncertain
dispatches can have signed outcome revisions. Each receipt has its own
sequence starting at one.

Older verifiers can keep reading the separate
[resolution chain](../../spec/resolution-v0.1.md). A
`GET /v1/receipts/{receipt_id}/resolution` record applies only to an original
`delivery_uncertain` receipt. It states `confirmed_success` or
`confirmed_not_delivered`. Its sequence is the position in that wallet's
chain, retrieved with `GET /v1/receipts/resolutions/wallet/{wallet_id}`.

Writing an outcome never creates a resolution. Reading a resolution never
substitutes for checking the pilot evidence. A `resolution_not_found` response
can accompany a confirmed outcome. Likewise an `outcome_not_found` response
can accompany a signed resolution. A missing record is no basis to replay an
action or issue a refund.

When migrating clients, retain the original receipt and each signed record
under its own version. Verify each format separately and flag conflicting
statements for review. Keep resolution readers available to historical
clients. Before retiring either read path, inventory deployed consumers and
check that they can still verify their historical records offline.

## Read dispatch alerts

Review dispatch backlog and outcome mismatches in `GET /v1/pilot/status`.
It requires bootstrap-admin authentication and is available when at least
one governance pilot feature is enabled. It reports overdue dispatches, stale
active work, outcome totals, confirmed mismatches, and review-required records.
For supplemental dispatch monitoring, watch `mcp_dispatch_operator_alert` in
periodic cleanup logs. That warning reports unresolved deliveries and backlog,
not outcome mismatches. The public `/health/dependencies` response reports
whether the upstream tool is registered, not call or dispatch counters. A
trusted confirmation clears delivery uncertainty even while an independent API
check is pending. A mismatch still needs investigation. Operator review alone
does not establish delivery.

These counts check the latest revision's identity, evidence digest, trust
label and key availability. Use the authenticated outcome endpoint for
signature verification. An unreadable revision cannot clear an alert.
On PostgreSQL versions before 16, one invalid JSON document can prevent
the aggregate from identifying any confirmations. In that case the
affected query reports all uncertain deliveries as unresolved or omits
confirmations from pilot totals until the data is repaired.
