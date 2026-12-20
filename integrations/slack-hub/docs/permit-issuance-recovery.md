# Production permit issuance and recovery

A permit intent is an authorization handoff, not a permit or a receipt. The
gateway is the permit authority. The hub records the intent in the task or
approval transaction, commits an exclusive claim before gateway I/O, and
queues a task only after recording its returned permit and revalidating the
task, installation, policy, approval, deadline and request binding.

## States and operator action

| Intent state | Interpretation | Safe action |
| --- | --- | --- |
| pending | No issuing claim has been committed | A worker may claim after revalidation |
| issuing | A claim was committed; the request may have reached the gateway | Wait for the owner; never assume lease expiry proves non-delivery |
| issued | The hub durably accepted a bound gateway permit | Normal task dispatch checks still apply |
| held | Issuance or its result is uncertain, or ownership expired | Reconcile with authoritative gateway evidence; do not reissue |
| cancelled | The intent was abandoned before it could authorize dispatch | Do not dispatch |
| quarantined | An issued or possibly issued result cannot authorize the current task | Preserve evidence; reconcile or revoke through verified gateway procedures |

Production creation and approval can return the existing `received` or
`pending_approval` task state while issuance is unresolved. Use the task and
audit endpoints to inspect progress. The task response alone cannot distinguish
an approval awaiting human action from an approval granted with issuance pending.
Use `GET /v1/tasks/{task_id}/audit` and its reason codes for that distinction.
A success response to a task-create or
approve request is not evidence that the permit or provider execution
succeeded. The direct Grok adapter does not call the AMW gateway; its result
does not establish a gateway receipt. The hub matches the authenticated gateway
response to the persisted request and requires signature metadata, but does
not independently verify the permit signature or query live gateway revocation
on each direct Grok call. The gateway enforces permits on governed calls. Local
revalidation checks the current installation, task, worker, policy and approval.
Slack-only workers may omit the HTTP worker tenant binding; their Slack bot and
member identities and allowed workspace/channel remain fixed in the intent.
An omitted HTTP tenant is not a wildcard credential.

## Uncertain delivery

The gateway uses a wallet/endpoint-scoped idempotency key and a request hash.
The persisted request makes the gateway's existing implicit `billing:charge`
scope explicit, so the returned effective scope can be checked exactly. This
does not change billing settings or introduce a billed action. A task-specific
nonce binds the signed response to the immutable issuance request.
Current gateway retry tests demonstrate that a completed response can be
replayed and that faults after minting but before idempotency completion can
leave the owner in progress. A stuck owner does not prove that a permit was
never minted; automatic retry or a different key would be unsafe. The hub
holds ambiguous issuance rather than trying to synthesize, retry, or replace
the result.

Authorization and claim-expiry checks refresh the clock after task, intent,
installation and approval locks. The worker also checks the remaining task
and claim time after the claim commit, before sending a gateway request. A
dispatch refreshes its task deadline check following authorization locks and
before reserving local limits.

A malformed or mismatched issuance response may contain a shape-valid permit
reference. The hub preserves only the gateway's bounded permit-ID format in a
quarantined row with reason `permit_response_mismatch`. It is not proof of
issuance, is never attached to the task, and must not by itself authorize
reconciliation or revocation. An invalid/missing reference leaves the intent
held. Raw gateway response bodies and exception strings are not persisted.
A normal HTTP-client cleanup error does not hide a received result; process
cancellation remains conservative and leaves the previously committed claim
for the existing hold/expiry recovery procedure.

When investigating a held or quarantined row:

1. Stop affected dispatch work and preserve the task, intent, audit trail,
   gateway key and request hash.
2. Inspect authoritative gateway records for the original immutable request;
   do not guess from model output, task title, or a shape-valid identifier.
3. If a permit exists, verify its issuer, subject, scopes, allowed tools,
   budget, expiry, and current status. Reconcile with the original task and
   current authorization (including cancellation and revocation).
4. If the original task is no longer authorized, leave it undispatchable and
   use the supported gateway revocation procedure when appropriate.
5. If the gateway cannot establish the outcome, keep the intent held.
   Lease expiry, an HTTP error, or absence of a local permit ID is not proof
   that the gateway did not mint a permit.

This change does not add an automatic orphan-permit release or a generic
operator override. Do not edit database rows to fabricate issuance, mark a
held intent pending, substitute keys, or drop the history to unblock work.

## Upgrade procedure

Use a coordinated non-rolling cutover. Stop and drain all old API and dispatcher
writers, including workers on other replicas; preserve a snapshot and reconcile
pre-upgrade work before restart. Rehearse migration on a disposable database.
The current container entry point runs Alembic on startup; do not start a new
replica against the shared database while an older writer can still mint a
permit. The migration is additive and does not fence older processes. Verify
that no older writer can resume before allowing the new replicas to serve work.
The additive migration creates the intent table but does not silently
backfill authority from historical task IDs or provider responses.
Do not downgrade a database with intent history. The migration refuses that
operation because it could destroy replay evidence. Deployments and production
migrations require separate approval.
