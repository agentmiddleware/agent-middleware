# Schema 058: receipt forwarded idempotency key hash

Migration `058_receipt_forwarded_key_hash` revises `057_receipt_permit_seq_unique`.
It adds nullable `receipts.forwarded_idempotency_key_hash` (String(64)). Existing
receipts stay NULL. Signatures do not cover the field when it is absent, so
receipts issued before 058 keep verifying. There is no backfill.

New receipts for calls that actually placed a key in
`_meta["io.agentmiddleware/idempotency_key"]` store the lowercase hex SHA-256
of that exact forwarded string. The raw caller key and the forwarded key
itself are never stored on the receipt.

## Compatibility release

Production boot requires the database revision to match the packaged head, so
a 057-packaged image cannot restart after 058 is applied. Qualify a
058-capable image against a disposable PostgreSQL upgrade from 057 first.
These release checks have not been run against staging or production.

## Rollback boundary

Downgrade drops `forwarded_idempotency_key_hash` only when no receipt still
carries a non-NULL value. If any receipt signed the new member, downgrade
refuses so signed evidence is not destroyed. Clear or retain those receipts
before rolling back the schema, then re-apply 058 to restore the column.
