# Forwarded idempotency key v1

Non-action MCP upstream calls forward a derived, wallet-scoped,
payload-bound key instead of the caller's raw `Idempotency-Key` (or the
derived `mcp-retry-` key). Action-permit calls keep forwarding their
existing `act1-` native key unchanged.

## Construction

Input object (all members required; `v` is the fixed integer `1`;
all remaining values are nonblank strings;
`request_hash` must be 64 lowercase hex):

```json
{
  "v": 1,
  "owner_namespace": "io.agentmiddleware/forwarded-idempotency-key",
  "wallet_id": "...",
  "endpoint": "...",
  "idempotency_key": "...",
  "request_hash": "..."
}
```

- `idempotency_key` is the key stored on the gateway idempotency record
  (caller key, or the derived `mcp-retry-` key for unkeyed calls).
- `endpoint` is the idempotency endpoint used for that record.
- `request_hash` is the request hash already bound to the idempotency
  record. The gateway hashes the canonical request object with SHA-256.
  That object always includes `tool_name`, `arguments`, `wallet_id`, and
  `permit_id`. When a verified intent is present it also includes
  `intent_ref`. When the caller supplies `intent_id` it also includes
  `intent_id`. That makes the forwarded key payload bound and independent
  of JSON key order or whitespace in the arguments. The vectors pin the
  four-member case with no intent members.

Serialize with the `amw-action-json-v1` byte rule: `json.dumps` with
`sort_keys=True`, `separators=(",", ":")`, `ensure_ascii=False`,
`allow_nan=False`, then UTF-8. The key is `fwd1-` plus the lowercase
hex SHA-256 of those bytes (69 characters total).

The function is pure: no clock, no randomness, no process state. Same
inputs always produce the same key across processes and restarts.

## Receipt member

When a dispatch crosses the send boundary, the receipt signs additive
`forwarded_idempotency_key_hash`: lowercase hex SHA-256 of the UTF-8
bytes of the exact forwarded string the gateway sends in
`_meta["io.agentmiddleware/idempotency_key"]`. The gateway writes
`upstream_send_started_at` after the claim and immediately before
`session.call_tool`. The raw caller key and the forwarded key themselves
are never stored in the receipt or signed. Receipts without a forwarded
value omit the member, so receipts issued before this version keep
verifying. Claim-only crash recovery also omits the member. A crash after
the send-started marker commit and before the upstream write can still
sign the member. Presence of the member is send-boundary evidence.
Absence of the member does not prove the call was not sent.

## Action permits

Action-permit calls continue to forward the existing `act1-` native key
byte for byte. Their receipts still sign `forwarded_idempotency_key_hash`
of that native key when the send boundary is crossed.

## Limit

A remote effect is deduplicated only if the upstream tool honors the
forwarded key. The receipt ID names one governed call under a permit; it
is not a guarantee that the remote side effect ran once.

See [`vectors.json`](vectors.json) for pinned inputs, canonical bytes,
keys, and hashes. Wallet IDs, permit IDs, request hashes, and the basic
forwarded key in that file come from governed calls on the test gateway.
The governed idempotency endpoint pinned there is `/mcp/invoke`.

Apache 2.0 (gateway is Fair Source, FSL-1.1)
