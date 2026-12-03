# Permit format v0.1 (draft)

A permit is a signed grant of authority for one agent wallet. In the reference
gateway the signer is the gateway's signing key. The agent does not sign the
permit, and the gateway does not verify a signed agent origin before permit
evaluation. The caller is authenticated as an API key. An enterprise bearer,
when one is present, is checked after permit validation. That check is not an
agent-origin signature.

## Issuance in the reference gateway

Operators (and other callers authorized for `POST /v1/permits`) can ask the
gateway to create a permit. The gateway signs that permit. That is not the
only issuance path.

`POST /mcp` auto-mints when a wallet-scoped API key calls `tools/call` and
does not supply a permit id
(`gateway/app/routers/mcp_standard.py`, `_governed_tools_call` and
`_mint_auto_permit`). The gateway is the issuer of that permit: it builds the
row and signs it with the gateway signing key
(`PermitService.create_permit`, then `SigningKeyService.sign_payload`). The
agent does not choose the signature. On this path the signed
`issuer_wallet_id` is the calling key's wallet, the same value as
`subject_wallet_id`. It is not a separate operator wallet.

The auto-minted permit binds that wallet, that API key (`subject_key_id`),
and one tool (`allowed_tools` is the single tool named on the call). Its
`max_credits` is that tool's per-call budget, or one credit when the tool
cost is not positive, because a permit budget must be positive. Expiry is the
standard MCP permit TTL, extended by the human-approval window when wallet
policy requires approval, and capped further for a demo tenant.

Auto-mint runs only when all of the following hold:

- The API key has a wallet. A key with no wallet is refused
  (`wallet_scoped_key_required`) and nothing is minted.
- The call does not send a permit id. A permit id in
  `params._meta["io.agentmiddleware/permit_id"]` or in legacy
  `params.mcpContext.permit_id` is used as given. This path does not mint a
  second permit. A non-string, blank, or conflicting permit id is refused
  before minting.
- The tool name is present and `get_local` resolves it. An unknown tool with
  no permit id is `Tool not found` and nothing is minted.
- That registry record has no action binding. An action-bound tool with no
  permit id is `action_permit_required` and nothing is minted.
- If wallet policy requires human approval, the caller sent a usable
  idempotency key. Otherwise the call is
  `idempotency_key_required_for_human_approval` and nothing is minted.
- The caller sent a usable idempotency key, or the unkeyed retry slot applies
  (the tool is not read-only, the retry window is greater than zero after the
  permit TTL cap, and an enterprise bearer if present verifies). Otherwise
  the call is `idempotency_key_required` before any permit, dispatch, or
  charge.

A demo tenant (`auth.tenant == "demo"`) is narrower inside the mint: the tool
must be `partner.echo`, it must be on the demo allowlist and the key
allowlist, human approval must not be required, and the budget must fit the
demo credit cap. A miss refuses the mint and stores no permit.

`POST /mcp/messages` and `POST /mcp/tools/{service_id}/invoke` do not use that
`POST /mcp` mint for ordinary tenants. They call `_maybe_mint_demo_permit`,
which auto-mints only when the caller is a demo tenant and the request has
no permit id, through the same `_mint_auto_permit` helper.

Planned, not shipped: branch `amw/security-automint-optin` makes auto-mint
opt-in for non-demo tenants. This document describes the tree as it is.
Until that change ships, a non-demo wallet-scoped key on `POST /mcp` still
receives an auto-minted permit when the conditions above hold.

## What a refusal before permit validation leaves behind

Permit validation is `PermitService.validate_for_action` (and the
action-permit checks that verify the permit before they trust its fields).
A denial that reaches validation with a stored permit row can produce a
denied receipt and does not debit. A request rejected before that validation
does not follow the same rule.

No such refusal issues a portable receipt unless a receipt row was stored.
`GET /v1/receipts/{receipt_id}/portable` reads a stored receipt and returns
404 when the receipt ID does not exist. Callers receive a receipt ID only
when the error or result carries that stored receipt.

- Classified refusals on `POST /mcp` that return before the governed pipeline
  (unusable idempotency key, missing wallet, unknown tool with no permit id,
  action-bound tool with no permit id, missing idempotency key, bad permit
  reference, and the transport's nesting, UTF-8, and JSON-RPC shape refusals)
  do not call the audit writer and do not call `create_receipt`. Nothing is
  written to the hash-chained audit log. No receipt ID is returned, and no
  portable receipt can be fetched. The application code does not log those
  classified refusals. An unclassified exception on this surface is different:
  `_internal_error` logs `mcp_unclassified_error` with a correlation id and
  still stores no receipt.
- `wallet_access_denied` (the authenticated key does not own the wallet named
  on the call, and the key is not a bootstrap admin) is written before the
  permit is read and before the idempotency store is touched. The gateway
  logs one JSON line on the `agent_middleware.audit` logger (`record_audit`,
  event `mcp.invoke`, `ok` false) and appends one hash-chained audit row
  (`record_audit_event`, same event). No receipt is created. The caller gets
  no receipt ID, and no portable receipt exists.
- `key_tool_not_allowed`, and a demo wallet calling a tool outside the demo
  list, raise before permit validation with no audit write and no receipt.
  If that call also carried a permit id, the wrapper may still store a
  denial receipt, but only when the caller owns the wallet and the stored
  permit is an action permit (`action_contract_version` 1) whose subject
  wallet and key match and whose signature verifies
  (`_action_request_denial_receipt`). That path then writes the same
  `mcp.invoke` audit pair and a `denied` receipt. The caller receives that
  receipt ID. A later portable export is the bundle for that receipt ID.
  If those conditions fail, the function returns without a receipt and
  without that audit write.
- A quote refusal before permit validation writes the same audit pair and
  raises `PermissionError`. It does not create a receipt, so no receipt ID
  is returned and no portable receipt exists.
- An unknown tool on the governed pipeline with an idempotency key and no
  permit id completes a terminal idempotency record holding the error
  envelope. It does not write an audit event and does not create a receipt.
  `POST /mcp` never reaches that branch for an unknown tool with no permit
  id: it refuses earlier, and that earlier refusal stores neither the
  idempotency record nor a receipt.
- `permit_required` on a resolved tool, still before `validate_for_action`,
  writes the `mcp.invoke` audit pair and does not create a receipt. No
  receipt ID is returned.

## Signed payload

Required members:

| Member | Type | Meaning |
|---|---|---|
| `permit_id` | string | Unique permit id |
| `issuer_wallet_id` | string | Wallet recorded as the issuer. On `POST /v1/permits` this is the operator (sponsor) account that granted the permit. On `POST /mcp` auto-mint it is the calling key's wallet, the same value as `subject_wallet_id`. The signature is the gateway signing key either way |
| `subject_wallet_id` | string | The agent account the permit is for |
| `subject_key_id` | string or null | Agent API key this permit is bound to. JSON `null` when it is not bound to one key, and that null is part of the signed bytes |
| `scopes` | string[] | Granted scopes, for example `tool:<tool>:invoke`, `billing:charge` |
| `allowed_tools` | string[] | Tools this permit may invoke |
| `max_credits` | decimal string | Budget ceiling for the permit's lifetime |
| `issued_at`, `expires_at` | ISO-8601 UTC string | Validity window |
| `nonce` | string | Issuance nonce |
| `status` | string | Always `"active"` in the signed bytes; revocation is enforced at validation time, not by changing the signature |
| `alg` | string | `"Ed25519"` |
| `kid` | string | Signing key id |
| `payload_hash` | hex string | See conventions in [`README.md`](README.md) |

Optional members are **additive**: each appears only when set, so permits
signed before a member existed keep verifying.

| Member | Meaning |
|---|---|
| `requires_human_approval` | `true` when each call needs a human approval first |
| `max_calls_per_tool` | Map of tool to maximum accepted calls |
| `aggregate_value_cap` | Decimal string cap on a declared value field |
| `forbidden_fields` | Argument names the agent may not send |
| `recipient_domain` | Restricts a recipient argument to one domain |
| `allow_identical_repeats`, `repeat_window_seconds` | Repeat-call policy |
| `action_*` | Binding of the permit to one typed action contract (all six members present together, or none) |

Mutable server state (credits spent, per-tool counters) is deliberately **not**
signed; it is enforced by the gateway's atomic budget update.

## Validation (gateway side)

A call is accepted only if the permit signature verifies, the permit is not
revoked or expired, the tool is in `allowed_tools`, the calling key matches
`subject_key_id` when bound, and the call fits the remaining budget and per-tool
caps. All of this is evaluated **before** any debit or dispatch. A denial of a
stored permit row does not debit. The reference gateway mints a `denied`
receipt for that denial when the call has an idempotency key, and for a
signature-valid action permit it can also mint one through the denial-receipt
wrapper. `permit_not_found` has no permit row: the `mcp.invoke` audit pair is
written, and no receipt ID is issued. A request rejected before this
validation is a different case, described above.

Portable permit bundles verify offline beside the receipt verifiers:
`b2a_sdk.receipt_verifier.verify_permit_bundle` (Python) and
`verifyPermitBundle` (TypeScript), checked against
[`test-vectors/permits.json`](test-vectors/permits.json). The Python SDK can
also rebuild and check a cached permit's signing payload locally:
`b2a_sdk.edge_client` (`permit_signing_payload`, `verify_permit`).
Offline signature verification does not see revocation: a revoked permit
still carries a valid signature, so an exported permit must be rechecked
against live gateway status (for example `POST /v1/permits/verify`) before it
is treated as authority to act.

## Example (signed bytes from a test fixture)

```json
{"alg":"Ed25519","allowed_tools":["golden-path-echo"],"expires_at":"2026-09-16T13:00:00+00:00","issued_at":"2026-09-16T12:00:00+00:00","issuer_wallet_id":"agt-golden-issuer","kid":"sk_golden_0001","max_credits":"50","nonce":"nonce_golden_0001","payload_hash":"dbc43d163c80c2472a87cba4ae844e3a811e60e9ce068bedbebbcb950bf1eb90","permit_id":"pmt_golden_0001","scopes":["tool:golden-path-echo:invoke","billing:charge"],"status":"active","subject_key_id":"key_golden_0001","subject_wallet_id":"agt-golden-subject"}
```
