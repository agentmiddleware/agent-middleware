# Signed intent pilot

This opt-in gateway extension covers explicitly configured upstream MCP tools.
One operation can reach dispatch at most once across authorizations, keys,
permits and wallets sharing the same AMW database. A matching replay still
uses AMW's normal request-key lookup.

## Issuing refund grants

Follow the [refund operation contract](refund-operation-contract.md) when a
refund can move between agents. Load the approved installment from durable
storage before signing. Preserve its principal, provider account, payment,
amount, currency and sequence. A missing or conflicting source record needs
human review. Never let a model assign a replacement ID.

Configure every public alias for the same account and resource namespace
with the same `provider_target` and principal. Keep test and live accounts
separate. Each grant still names the exact tool and upstream route. Changing
the namespace changes the logical hash, so check the alias mapping before
issuing a new grant. The gateway cannot discover equivalent accounts.

## Configuration

Apply the Alembic migrations on every replica before enabling policies. Keep
one deployment-wide policy set. Drain old workers before turning enforcement
on. Older workers do not participate in the reservation protocol.

Set `MCP_INTENT_POLICIES` to a JSON object indexed by public tool ID.
The default empty object keeps the pilot off. Each enabled tool currently
accepts one pinned authorizer and one pinned executor. Use the following
string fields.

| Fields | Values |
|---|---|
| `principal`, `authorizer`, `executor` | Accountable owner, delegated grant issuer and calling agent identifiers |
| `audience` | Deployment-specific audience |
| `provider_target` | Stable provider account and resource namespace shared by all aliases for the same destination |
| `upstream_origin`, `upstream_tool_name` | Exact registered upstream origin and tool |
| `policy_hash` | Lowercase SHA-256 hex digest of the policy approved by the operator |
| `kid`, `executor_kid` | Grant and origin signing key identifiers |
| `public_key`, `executor_public_key` | Distinct raw 32-byte Ed25519 public keys in unpadded base64url |

Provision the two public keys through a trusted administrative channel.
Private keys stay with the issuing and executing parties. Configure every
alias for protected tools. The gateway trusts the operator's mapping from
a tool to a provider namespace. An unconfigured alias cannot enforce it.

Issue a permit for one tool with `business_operation_id`. An outcome-enabled
permit can use both features together. Use the authenticated wallet's API key
for the governed call.

## Build the request header

Use RFC 8785 JSON canonicalization (JCS) for every signature input and
digest. Encode signatures and the entire header in unpadded base64url.
All hashes below use lowercase SHA-256 hex.

1. Copy the configured string fields except `public_key` and
   `executor_public_key` into a grant object.
2. Add `version` equal to `amw-intent-v1`, `alg` equal to `Ed25519`, the
   authenticated `wallet_id` and `key_id`, `permit_id`, the public tool ID in
   `tool`, and the permit's `business_operation_id`.
3. Set `effect_hash` to the hash of the tool arguments as submitted to AMW.
   Set `intent_hash` to the hash of the array
   `["amw-intent-v1", principal, provider_target, business_operation_id]`.
   This stable identity also blocks changed arguments under a second grant
   for the same operation. For action-bound tools include every schema
   default explicitly in the arguments before signing. A grant that omits
   defaults cannot authorize a different materialized payload.
4. Add integer UTC epoch seconds `nbf` (inclusive) and `exp` (exclusive),
   a fresh nonempty `nonce` and an integer `maxUses` of 1.
5. The authorizer signs the grant object. The executor countersigns the
   array `["amw-origin-v1", grant, signature]` using the base64url grant
   signature. The countersignature proves possession of the configured
   executor key when the grant was signed.
6. Send one `X-AMW-Intent` header containing the encoded JSON object
   with exactly `grant`, `signature`, and `origin_signature`. Keep the
   header under 8192 characters. Treat it as sensitive and redact it from logs.

In the synchronous or asynchronous Python SDK, pass the encoded header value
as the `intent` keyword to `preflight_tool` and `invoke_tool`. The optional
`business_id` helper argument only influences automatic request-key generation.
The operation must still be signed into the permit and the grant.

The header is independent of the caller's request key. Preserve the original
key when retrying. A fresh authorization for a spent operation cannot create
another dispatch. Changing the operation ID names a new operation. Use the
same identity across retries.

The Python SDK's `request_key.for_operation` derives a stable caller key
from those three logical identity fields. Use the SDK from this checkout
until 0.6.1 is released. Persist the identity before
dispatch. Retain the original key for in-flight calls made with another
derivation. A replacement grant cannot restore a consumed intent. A
different wallet needs its own authority and cannot use the derived key
to retrieve the first wallet's receipt. See [provider recovery](provider-recovery.md).

## Dispatch and recovery

AMW checks authorization and origin before permit evaluation. It rechecks the
grant against the locked permit and actual route when preparing the attempt.
The database reserves the logical hash in the same transaction as the budget
and call slot. A competing grant receives `intent_already_used` without
identifying the first caller. AMW consumes the reservation with its exclusive
dispatch claim. A policy change or expiry before the claim stops the send.
If this happens after debit, the gateway refunds only after atomically
closing the unsent attempt. A concurrent dispatch claim prevents that refund.
A missing provider response after dispatch never takes this path.

The binding is retained when execution is possible, a debit occurred, an
approval was consumed, or the result is uncertain. An abandoned, uncharged
ordinary attempt can release the reservation under the dispatch write fence.
Keep the binding table and dispatch history consistent across backup and
restore. Schema downgrade refuses to discard existing bindings.

The gateway forwards the operation reference to the provider and records a
bounded `io.agentmiddleware/execution_ref` from result metadata where available.
The reference is a correlation hint. Observation trust still requires an
independently verified evidence source.

This pilot implements an AMW-local trust boundary. Pruuvn and PriorSeal
credentials require separately agreed adapters. It does not coordinate
across isolated AMW deployments.
