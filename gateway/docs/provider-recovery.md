# Provider recovery checks

Run `make -C gateway failure-lab-recovery` from the repository root in an
isolated development environment. Use the disposable test database and no
provider credentials. These tests use simulated endpoints. Their results
describe the chosen histories, with no estimate of production frequency.

## Before enabling a tool

Document the following contract for each versioned adapter. An unspecified
answer supplies no permission to send, compensate or claim completion.

| Property | Required evidence |
| --- | --- |
| Identity | Record the principal, provider account and target namespace, tool aliases, business operation ID and projection of authorized arguments. Preserve the original request key. Bind signed intent on all participating routes in the same AMW deployment. |
| Replay | Establish the provider's key scope, payload comparison, handling of concurrent and pending operations, guaranteed retention period and start time. Verify that the original send actually carried the key. Never extend provider retention based on AMW's observation deadline. |
| Lookup | Document the trusted source and credential scope, immutable invocation reference, propagation lag, pagination and completeness limits. Identify any authoritative result ruling out both an existing effect and a future commit. |
| Verification | Check the intended fields, unique correlation, multiplicity, status and observation time. Record whether verification covers current visible objects or a complete event history. Treat unsupported or incomplete results as inconclusive. |
| Compensation | Require explicit authority, known original effect, provider-specific reversibility and a separate durable operation for any corrective action. An internal AMW credit adjustment supplies none of those guarantees. |

### Current limits

| Contract | Positive evidence | Evidence limits |
| --- | --- | --- |
| `stripe:test-refund@1` | Correlated succeeded refund on the intended test payment, matching amount and currency. | Test-mode reads only. The list must be complete within the adapter bounds. Missing records, pending status or a truncated list cannot establish non-execution. |
| `nalvis:calendar-create@1` | Matching event for the operation and invocation, with the intended calendar, time and summary. | Provisional mock transport only. Counts active correlated events. A cancelled duplicate can disappear from this count. |

Neither observer authorizes a new write. Both require an invocation match
to attribute a result. A fresh gateway key can start a new operation.
With the [signed intent pilot](intent-pilot.md), another authorization of
the same consumed intent is refused even if the first effect never arrived.
A provider's own safe retry contract does not cause AMW to resend a
finalized gateway call. Keep ambiguous work under review.

## What the tests measure

1. **Identity after a restart.** Rebuild the SDK and recover the same request
   key. Assert receipt replay and rejection of changed arguments. Vary the
   wallet, permit and key while preserving the operation. Compare signed
   intent on and off, with and without native provider deduplication.
   Independently count provider effects, dispatches and wallet debits.
   A distinct authorized operation with identical arguments must still work.
2. **Indistinguishable negative reads.** Start with the same empty provider
   response after an absent, delayed or already committed action. Check the
   original invocation against the settled view. An unrelated invocation's
   effect cannot resolve it.
3. **An error after execution.** Preserve the original receipt on replay.
   Check the opt-in diagnostics across all three transports and compare the
   five duplicate guard policies on a fresh key. The recommendation to
   reconcile is advisory.
4. **Delayed disagreement.** Compare duplicates visible initially with
   duplicates visible after the first confirmation. Verify each signed
   revision against the original portable receipt and check the digest
   link. A concurrent sweep cannot append another copy. Check the
   [aggregate counts](outcome-metrics.md) separately from the signed evidence.

## Limit on workflows spanning multiple tools

The release decision here applies to one operation. Each separately
authorized target has its own identity. A verified receipt for one step
cannot prove that a later step completed, and reversing the first step
can itself have external consequences. A workflow owner must define
prerequisite evidence, dependency order, who can authorize compensation
and how to handle partial completion. Pause dependent irreversible steps
when required evidence is missing or contradictory. Cross-tool atomicity
and automatic rollback remain outside this pilot.
