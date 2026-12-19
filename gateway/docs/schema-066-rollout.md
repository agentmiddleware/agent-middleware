# Schema 066: forwarded idempotency key provenance

Migration `066_receipt_forwarded_key_hash` revises `065_resolution_evidence`.
It adds nullable `receipts.forwarded_idempotency_key_hash` (String(64)) and
nullable `mcp_dispatch_attempts.forwarded_idempotency_key` (String(69)).
Existing rows stay NULL. Signatures do not cover the receipt field when it is
absent, so receipts issued before 066 keep verifying. There is no backfill.

The attempt column stores the exact `fwd1-` or `act1-` digest the claim
intends to place in `_meta["io.agentmiddleware/idempotency_key"]`. It is
written in the same update as the dispatch claim, before the upstream send,
so status lookup can reuse it after a crash. Claim storage is not proof the
worker reached `session.call_tool`. The raw caller key is never stored there.

New receipts for calls that actually placed a key in that meta field store the
lowercase hex SHA-256 of that exact forwarded string. The raw caller key and
the forwarded key itself are never stored on the receipt. Crash recovery that
only has claim evidence (manufactured `delivery_uncertain`) omits the hash.
Recovery of a NULL attempt (a send from before this column existed) also
omits the hash.

## Compatibility release

Production boot requires the database revision to match the packaged head, so
a 065-packaged image cannot restart after 066 is applied. Qualify a
066-capable image against a disposable PostgreSQL upgrade from 065 first.
These release checks have not been run against staging or production.

## Rollback boundary

Downgrade drops both columns only when every receipt hash and every attempt
forwarded key is still NULL. If any receipt signed the new member, or any
attempt stored the digest it forwarded, downgrade refuses so that evidence is
not destroyed.

Clearing a signed receipt hash changes its verification payload. Clearing an
attempt key also activates legacy status-lookup behavior. Reapplying 066 only
recreates the nullable columns; it does not restore removed values.

Once any provenance exists, retain the 066-capable schema and image and roll
forward. Do not clear provenance to force a downgrade past 066 onto
`065_resolution_evidence`.

If an older image is required and every hash and attempt key is still NULL,
downgrade to `065_resolution_evidence` is a schema reversal only. Prefer a
database backup taken before the first non-NULL provenance write when you
must recover those values later.
