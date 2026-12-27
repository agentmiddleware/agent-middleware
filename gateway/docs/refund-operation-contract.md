# Refund identity across retries

Use one `business_operation_id` per **approved installment**. An agent resuming
a refund needs the original approval record, even if the model generates a new
tool call. Two equal partial refunds against one payment can be separate
operations. Only the issuer knows which case applies.

This advisory profile combines the [signed intent pilot](intent-pilot.md)
with the optional [Stripe test outcome pilot](outcome-pilot.md). It adds no
wire fields or defaults. AMW cannot infer that two different operation IDs
describe the same approval. The issuer owns that decision.

## Record the approval before the first request

1. In the trusted application, commit the source approval and its opaque ID
   before requesting a permit. Use one atomic get-or-create per approved
   installment, unique across workers. Allocate IDs uniquely across all
   principals sharing a provider account. Stripe read-back matches the
   operation marker on the payment without a principal field. The permit
   accepts up to 128 characters matching `^[A-Za-z0-9][A-Za-z0-9_.:-]*$`.
2. Bind the ID immutably to the accountable principal, canonical provider
   account and environment, payment, positive amount in minor units, currency
   and approved installment sequence. Resolve aliases through issuer-controlled
   configuration. Compare all fields on recovery before signing. Reject a
   mismatch even if AMW has never seen the original request.
3. Persist the permit issuance key and exact request before issuance. Once
   issued, save the permit ID, wallet and credential identifiers, public tool,
   complete arguments, invocation key and any caller `intent_id` or `quote_id`
   before calling the gateway. A resumed process reads that snapshot. Keep
   secrets and signed headers out of this record.
4. Keep the provider's own idempotency key with the installment at the
   component that submits the refund. Reuse it under the provider's account,
   payload and retention rules. A wallet-scoped transport key cannot provide
   that guarantee across wallets. Check how the connector maps keys before
   relying on it.

## Bind the request

Issue a single-tool permit with the recorded `business_operation_id`. For
Stripe test read-back, set `outcome_contract` to `stripe:test-refund@1`.
This contract accepts integer amounts from 1 through 99,999,999 minor units.
Sign the same ID into `X-AMW-Intent` with the actual wallet, key, permit and
route. Submit the exact approved arguments, including `payment_intent`,
`amount` and lowercase `currency`. The issuer's installment sequence stays in
the source record. It is not an extra field in the grant.

The [intent service](../app/services/intents.py) computes
`logical_intent_hash(principal, provider_target, business_operation_id)`.
A new grant, nonce, permit or wallet leaves that identity unchanged. Every
protected alias must map to the same principal and target and share the
binding database. A different principal or target creates a separate namespace.
A different operation ID creates a separate operation even with identical
arguments.

The grant's `effect_hash` covers **all** submitted arguments. The outcome
digest covers the contract's projection. Neither digest selects the installment.
Before a reservation, the issuer must refuse to sign a changed effect. Once
reserved, a competing grant with the same principal, provider target and
`business_operation_id` cannot dispatch while the binding is held. A claim
consumes the binding. Preserve it even if the provider response is missing.

## Decide what to do next

| Observation | Decision and responsible layer |
|---|---|
| Missing or ambiguous source ID, conflicting records or changed destination | The issuer stops before signing. A human reconciles the approval and provider records. Never generate a substitute ID from the payment, arguments or model call. |
| Amount, currency, payment or other signed argument changes | The issuer refuses the change. Reusing the old grant fails gateway verification with `intent_binding_mismatch`. A fresh grant cannot override a spent binding. |
| Permit response lost | Retry the exact issuance request with the original issuance key. If `idempotency_in_progress` persists, stop. The permit may have committed before the replay record was completed. Have an operator reconcile the issuance record and any committed permit. Do not invoke or issue a replacement while unresolved. |
| Human approval pending or temporarily unavailable | The [approval gate](human-approval-gate.md) leaves the key reusable. Back off and repeat the identical invoke with the original key. Stop on rejection or expiry of the approval. |
| Invoke acknowledgement lost before finalization | Recover the exact authorized request. Retry only under its original key and permit. On `idempotency_in_progress`, back off. If a send may have occurred and replay is unavailable, reconcile the original invocation. |
| Acknowledgement lost after finalization | The gateway can replay the stored receipt for the same request after admission checks. Keep the original wallet and bound credential. The original permit may have expired, but the signed grant must still verify. A refreshed grant must cover the same request. |
| A [signed quote](signed-quotes.md) blocks replay | For ordinary permits the gateway checks the quote before replay. On `quote_expired` or `quote_already_consumed`, obtain a valid quote for the same wallet and tool. Confirm the new price is authorized. An unaccepted request could execute at that price. Change only `quote_id` and keep the original invocation key. The quote ID is outside the request hash. A finalized replay returns the stored result without dispatching or consuming the fresh quote. Action permits reject quotes. |
| Wallet or permit changes after acceptance | The original receipt belongs to the original request. Changing its permit can cause `idempotency_key_reused`. A different wallet or key cannot use a fresh grant to bypass a held binding (`intent_already_used`). Recover through the original authorized caller. |
| Verified pre-dispatch denial | Only gateway denial rules can release the key. For example, an eligible stored `permit_expired` denial can be re-evaluated with an active permit if there was no debit, dispatch or consumed approval. This does not renew a permit or release an accepted operation. |
| AMW credits refunded | A `failed_refunded` receipt can follow an upstream error after dispatch. Keep the binding and check the provider. A credit refund does not establish that the payment was untouched. |
| Delivery uncertain, status unavailable, missing result or conflicting evidence | Hold the installment for read-only reconciliation and human review. No new send, credit release or replacement refund follows from a timeout or an absent record. |
| Another installment independently approved | The issuer commits a new sequence and opaque ID. Use new keys, permit and grant even for an equal amount against the same payment. |

## Verify the effect

Save the original receipt and its `idempotency_record_id` when available.
Correlate the provider observation with both the installment and that
invocation as described in [outcome read-back](outcome-pilot.md). A successful
gateway response alone does not establish provider settlement. Retain the
original evidence alongside subsequent observations. If the issuer cannot
recover the mapping, suspend new authorizations and preserve existing bindings.

[Executable cases](../tests/test_refund_identity_contract.py) use gateway-issued
permits, signed test grants and a local upstream fixture. They exercise gateway
behavior without making a provider payment or testing an issuer's storage.
