# Recovering an uncertain provider dispatch

Drain **all** old dispatcher processes before switching versions. Earlier workers
can still write a job without checking its lease. A worker name can be shared
by many processes. Each lease now carries an independent token.

The dispatcher commits the task's `dispatched` transition and exchanges the
expiring queue lease for a single provider claim before sending. The claim
holds the dispatch through a slow call, a lost response or a failed database
commit. Only a confirmed failure before sending is safe to retry automatically.

A row with status `leased`, no `lease_expires_at` and
`last_error_code = 'provider_outcome_unknown'` can be active or unresolved.
This state also covers a crash after claiming but before calling the provider.

1. Check the dispatch ID, task and audit history. Stop the original sender
   before any intervention. Expiration of the initial lease proves nothing
   about delivery after the claim.
2. Reconcile any response, charge or receipt with the provider. Keep the claim
   held if the result is unknown. Do not clear the lease or send the job again.
3. For confirmed outcomes, use the operator's reviewed recovery process.
   Preserve any cancellation or deadline change that won during the call.
   This version has no automatic recovery for uncertain deliveries.
