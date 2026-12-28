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

## Transcript delivery

Before posting to Slack, a dispatcher marks the first outstanding post for
that task with a unique `posting_` token in `last_error` and increments
`attempts`. Only that token can record the Slack response. Known rejections
can retry up to five attempts. A `pending` row with a token may still be in
flight or may have lost its response. It blocks later replies for the same
task so they cannot start a second root thread.

When Slack returns HTTP 429, the worker stores the next eligible time in
`retry_at`. It accepts a `Retry-After` delay or HTTP date and uses 30 seconds
when the header is missing or invalid. This delay applies to the rejected
post. Later replies on that task must wait, including after a restart.
Waiting does not consume attempts. After five rejected attempts, reconcile
the failed post before continuing that thread.

Check Slack for the message and preserve its timestamp before intervening.
Never retry an unresolved row solely because it is old. Other tasks can
continue posting independently. The first committed thread binding wins.
