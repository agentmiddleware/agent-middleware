# Schema 058: forwarded idempotency key provenance

Migration `058_receipt_forwarded_key_hash` revises `057_receipt_permit_seq_unique`.
It adds nullable `receipts.forwarded_idempotency_key_hash` (String(64)) and
nullable `mcp_dispatch_attempts.forwarded_idempotency_key` (String(69)).
Existing rows stay NULL. Signatures do not cover the receipt field when it is
absent, so receipts issued before 058 keep verifying. There is no backfill.

The attempt column stores the exact `fwd1-` or `act1-` digest the claim will
place in `_meta["io.agentmiddleware/idempotency_key"]`. It is written in the
same update as the dispatch claim, before the upstream send. The raw caller
key is never stored there.

New receipts for calls that actually placed a key in that meta field store the
lowercase hex SHA-256 of that exact forwarded string. The raw caller key and
the forwarded key itself are never stored on the receipt. Recovery of a NULL
attempt (a send from before this column existed) omits the hash.

## Compatibility release

Production boot requires the database revision to match the packaged head, so
a 057-packaged image cannot restart after 058 is applied. Qualify a
058-capable image against a disposable PostgreSQL upgrade from 057 first.
These release checks have not been run against staging or production.

## Rollback boundary

Downgrade drops both columns only when every receipt hash and every attempt
forwarded key is still NULL. If any receipt signed the new member, or any
attempt stored the digest it forwarded, downgrade refuses so that evidence is
not destroyed. Clear or retain those rows before rolling back the schema, then
re-apply 058 to restore the columns.
