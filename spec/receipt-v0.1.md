# Receipt format v0.1 (draft)

A receipt is the gateway's signed record of one governed tool call under a
permit and an idempotency key.

## Portable bundle

```json
{
  "receipt_id": "rcpt_...",
  "kid": "sk_...",
  "alg": "Ed25519",
  "canonicalization": "awi-canonical-json/1",
  "signing_input": "{...canonical JSON of the signed payload...}",
  "signature": "<base64 Ed25519 signature over signing_input>"
}
```

Everything outside `signing_input` and `signature` is an unauthenticated
envelope. A verifier reads every claim from the signed payload and treats any
envelope value that disagrees with it as a `mismatch`.

The reference gateway always includes `canonicalization`. A verifier treats a
missing value as `awi-canonical-json/1`. A value that disagrees with the signed
payload, or with that default when the signed payload has no `canonicalization`
of its own, is a `mismatch`.

## Signed payload

| Member | Meaning |
|---|---|
| `receipt_id` | Unique receipt id |
| `permit_id` | The permit the call ran under |
| `wallet_id`, `key_id` | The agent account and API key that made the call |
| `tool` | Tool name |
| `idempotency_record_id` | The gateway's record for the idempotency key (the raw key is not signed; the hash of the forwarded upstream key may be signed as `forwarded_idempotency_key_hash`). Omitted unless this signature included linkage |
| `dispatch_attempt_id` | The one-shot dispatch claim. Omitted unless this signature included linkage, including older receipts of calls that did dispatch |
| `request_hash`, `response_hash` | Lowercase hex SHA-256 of the request and response values. `response_hash` is JSON `null` when there is no response |
| `outcome` | See below |
| `credits_authorized`, `credits_charged` | Decimal strings |
| `ledger_entry_id` | The debit. JSON `null` when there is no debit. The member is still present |
| `audit_event_id` | Link into the hash-chained audit log |
| `created_at` | ISO-8601 UTC |
| `alg`, `kid`, `payload_hash` | See [`README.md`](README.md) |

Additional members (approval ids, digests, chain links, action bindings,
constraint denials, enforcement posture) are additive, as for permits.
`enforcement_mode` is `"enforce"` or `"permissive"`, the trust posture the
issuing gateway enforced. `gateway_build` is the commit SHA of the issuing
gateway build. `reason_code`, `approval_id`, `constraints_evaluated`,
`enforcement_mode`, `gateway_build`, and the action-binding members are
omitted when they have no value. `idempotency_record_id` and
`dispatch_attempt_id` are omitted unless that signature included linkage, so
an older success receipt can omit both. `response_hash` and `ledger_entry_id`
are not omitted: they are JSON `null` instead. Dropping a null changes the
signed bytes.

### Permit binding, counterparty, and per-permit chain

These members are signed only when set, so receipts issued before they existed
keep verifying:

| Member | Meaning |
|---|---|
| `permit_digest` | Lowercase hex SHA-256 of the permit's exact `signing_input` UTF-8 bytes (same digest rule as `receipt_hash` in [`resolution-v0.1.md`](resolution-v0.1.md)). Identifies which signed permit limits applied, not only `permit_id` |
| `approval_digest` | Lowercase hex SHA-256 of the signed approval's exact `signing_input` UTF-8 bytes the executor verified. Omitted when no signed approval was used (or when only an `approval_id` exists without signed approval bytes) |
| `counterparty` | The other party of the call (hostname or domain) so a checker can compare it to the permit's `recipient_domain` |
| `sequence` | Per-permit sequence number starting at `0` for the first receipt under that permit |
| `prev_receipt_digest` | Lowercase hex SHA-256 of the previous receipt's exact `signing_input` UTF-8 bytes under the same permit. **Omitted when `sequence` is `0`** (there is no previous receipt). Present if and only if `sequence` is greater than 0 |
| `forwarded_idempotency_key_hash` | Lowercase hex SHA-256 of the UTF-8 bytes of the exact forwarded key string. Signed only when set. The raw caller key and the forwarded key itself are never stored in the receipt. The gateway writes `upstream_send_started_at` after the claim and immediately before `session.call_tool`. The live path signs the hash when that send boundary is crossed. The member is omitted for denials, pre-dispatch failures, claim-only crash recovery (the send-started marker was never written), recoveries whose stored forwarded key is NULL, and receipts issued before this member existed. Manufactured `delivery_uncertain` after the send-started marker is written still signs the hash. A crash after that marker commit and before the upstream write can still include the member. Presence of the member is send-boundary evidence. Absence of the member does not prove the call was not sent upstream |

A gap in `sequence` values under one permit shows a missing middle receipt.
`permit_digest` and `approval_digest` never invent values: each is computed
with the same SHA-256-over-`signing_input` tooling used for golden
`signing_input_sha256` fields.

### Upstream tool capability (Preview, additive)

Preview additive members from the prepare-time tool contract snapshot (RFC
[SEL-863](https://linear.app/sellers01/issue/SEL-863/rfc-upstream-tool-capability-record-on-receipts-and-gateway-use)).
Signed only when known so older receipts keep verifying. The gateway never
invents `True` when the operator left the contract unknown.

| Member | Meaning |
|---|---|
| `upstream_honors_idempotency_key` | Declared bool: whether the upstream tool honors forwarded idempotency keys. Omitted when unknown |
| `upstream_status_check_supported` | `true` when a non-empty `status_endpoint` was declared for the tool. Omitted when unknown. Does not by itself prove a status lookup ran |

Presence of these fields does not claim remote at-most-once delivery. A
forwarded key makes remote effects once-only only when the tool actually
honors keys (`upstream_honors_idempotency_key` is `true`).

## Outcomes

| `outcome` | Meaning |
|---|---|
| `success` | The tool returned a valid result; charged |
| `denied` | Refused before any money moved (permit, policy, approval); not charged |
| `insufficient_funds` | The charge itself was refused; not charged |
| `failed_refunded` | Confirmed failure; the debit was refunded |
| `failed_unrefunded` | A refund was owed and failed; an operator work item exists |
| `delivery_uncertain` | The dispatch was sent but no trustworthy result came back. The debit is kept, the gateway **never** re-sends on its own, and the operator must reconcile with the downstream system |
| `response_rejected` | The downstream responded with something unusable |

Full trigger table: [`../gateway/docs/failure-semantics.md`](../gateway/docs/failure-semantics.md).

## Replay rules

- Same idempotency key, same request: the gateway returns the **original**
  receipt. No second dispatch, no second debit.
- Same idempotency key, different request: fails closed with an idempotency
  conflict. No new receipt, no dispatch, no debit.
- New idempotency key: a new call. An agent that restarts and generates a new
  key can still cause a second effect; the receipt format cannot prevent that.

## Verifier statuses

| Status | Meaning | Accept? |
|---|---|---|
| `verified` | Signature holds over the signed bytes and the envelope agrees | yes |
| `invalid` | Signature does not verify | reject (tampered) |
| `mismatch` | Signature verified, but the bundle disagrees with the signed payload. Covers a different envelope `receipt_id`, `kid`, `alg`, or `canonicalization`. A `payload_hash` that does not match a recomputation is not a mismatch: verifiers never recompute it (see `payload_hash` in [`README.md`](README.md)) | reject |
| `unknown_key` | Verifier does not hold the signed `kid`, including when that key is present but `disabled` | cannot judge; refresh keys |
| `malformed` | Bundle cannot be parsed, or the signature or published key is malformed for its algorithm | cannot judge |
| `unsupported` | The signature over `signing_input` checked out under the published key, but the signed payload's `alg` or `canonicalization` is not accepted by receipt v0.1. A genuine `ECDSA-P256-SHA256` receipt reaches this status; an envelope claim alone cannot produce it | cannot judge |

The key document's per-key `alg` selects Ed25519 or P-256/SHA-256 signature
verification. Receipt v0.1 accepts Ed25519 receipts only. P-256 verification
exists to distinguish a genuine future-algorithm receipt from altered bytes;
it does not enable the dormant KMS signing path.

Reference verifiers: Python (`sdk/python`, CLI `b2a-verify-receipt`) and
TypeScript (`sdk/typescript`). Both pass [`test-vectors/`](test-vectors/).
