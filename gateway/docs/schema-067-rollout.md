# Schema 067: forwarded idempotency key provenance

Migration `067_receipt_forwarded_key_hash` revises `066_wire_send_started_at`.
It adds nullable `receipts.forwarded_idempotency_key_hash` (String(64)),
nullable `mcp_dispatch_attempts.forwarded_idempotency_key` (String(69)), and
nullable `mcp_dispatch_attempts.upstream_send_started_at` (DateTime).
Existing rows stay NULL. Signatures do not cover the receipt field when it is
absent, so receipts issued before 067 keep verifying. There is no backfill.

The attempt key column stores the exact `fwd1-` or `act1-` digest the claim
intends to place in `_meta["io.agentmiddleware/idempotency_key"]`. It is
written in the same update as the dispatch claim, before the upstream send,
so status lookup can reuse it after a crash. Claim storage is not proof the
worker reached `session.call_tool`. The raw caller key is never stored there.

`upstream_send_started_at` is written after a successful claim and immediately
before `session.call_tool`. Crash recovery that only has claim evidence
(manufactured `delivery_uncertain` with a NULL send-started marker) omits the
receipt hash. Recovery after the send boundary was crossed keeps the hash even
when the terminal state is manufactured `delivery_uncertain`. Recovery of a
NULL attempt key (a send from before this column existed) also omits the hash.

New receipts for calls that crossed the send boundary store the lowercase hex
SHA-256 of that exact forwarded string. The raw caller key and the forwarded
key itself are never stored on the receipt. A crash after the send-started
marker commit and before `session.call_tool` can still sign the hash.

## Compatibility release

Production boot requires the database revision to match the packaged head, so
a 066-packaged image cannot restart after 067 is applied. Qualify a
067-capable image against a disposable PostgreSQL upgrade from 066 first.
These release checks have not been run against staging or production.

Stop and drain all running 066 API processes and background workers before any
067 process signs receipts. An already-running 066 API can load a receipt that
contains `forwarded_idempotency_key_hash`, but it reconstructs the signing bytes
without that member and reports an invalid signature. If this happens, route
verification to a 067-capable process. The stored signed receipt remains intact.

## Reference Status Lookup

For new action-permit attempts, Reference Status Lookup checks an optional
`idempotency_key` echo against the exact `act1-` native key stored by the claim.
Before enabling 067, make sure status endpoints either omit this echo or return
that native key. A different echo prevents the response from proving completion,
even when the invocation and tool match. Existing action-permit attempts with a
NULL forwarded key continue to match on the invocation without checking the
idempotency echo.

## Rollback boundary

Downgrade drops the new columns only when every receipt hash, every attempt
forwarded key, and every send-started marker is still NULL. If any receipt
signed the new member, any attempt stored the digest it forwarded, or any
attempt recorded send-started, downgrade refuses so that evidence is not
destroyed.

Clearing a signed receipt hash changes its verification payload. Clearing an
attempt key also activates legacy status-lookup behavior. Reapplying 067 only
recreates the nullable columns; it does not restore removed values.

Once any provenance exists, retain the 067-capable schema and image and roll
forward. Do not clear provenance to force a downgrade past 067 onto
`066_wire_send_started_at`.

If an older image is required and every hash, attempt key, and send-started
marker is still NULL, downgrade to `066_wire_send_started_at` is a schema
reversal only. Prefer a database backup taken before the first non-NULL
provenance write when you must recover those values later.
