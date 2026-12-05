# Schema 059: head rows for pre-sequence audit chains

Migration `059_audit_chain_legacy_heads` revises
`057_receipt_permit_seq_unique`. It changes no tables or columns. It inserts
rows into `audit_chain_heads`.

Audit rows stored before migration 017 all carry `seq = 0`, and migration 019
created `audit_chain_heads` without rows for them. A chain of only such rows
was therefore valid without a head. That hid one deletion: remove every
seq-signed event of a wallet and its head row, and what is left looks exactly
like an untouched pre-sequence chain (issue #277).

The upgrade inserts one head for each chain that has events, has no head, and
stores only `seq = 0` rows. The head carries `last_seq = 0` and the chain hash
of the last row in the verifier's walk order (`created_at`, then `event_id`).
NULL and blank wallet ids are one chain under the head key `""`. The insert is
one statement and running it again inserts nothing. On PostgreSQL the upgrade
first locks `control_plane_audit_events` and `audit_chain_heads` in
`SHARE ROW EXCLUSIVE` mode so no append lands between the read and the write.

Chains that hold a seq-signed row and no head are left alone. That state is
already reported as `audit_chain_head_missing` and stays reported.

## What changes in the application

With the heads in place, a chain that has events and no head is never clean,
whatever its sequence numbers:

- `verify_audit_chain` reports `audit_chain_head_missing` for it, on a full
  walk and on a walk resumed from a `seq = 0` cursor.
- `append_chained_audit_event` raises `AuditChainHeadMissingError` for it
  instead of continuing the chain and writing a new head. Callers of
  `record_audit_event` see that error, as they already do for a seq-signed
  chain whose head is gone.

## Compatibility release

Production boot requires the database revision to match the packaged head, so
a 057-packaged image cannot restart after 059 is applied, and a 059-packaged
image does not start against a 057 database. Apply the migration with the
release that carries this code. Running this code against a database where the
backfill has not run would report every pre-sequence chain as
`audit_chain_head_missing` and refuse appends to it.

The backfill records the end of each pre-sequence chain as it is stored when
the upgrade runs. A seq-signed tail and head deleted before the upgrade cannot
be told from an untouched chain, before or after it. Detection starts with the
upgrade.

The backfill is covered on SQLite by `tests/test_audit_chain_legacy_head.py`.
On a disposable local PostgreSQL 17 the full upgrade ran on an empty schema,
and the backfill ran against chains written by the application. An upgrade of
a populated 057 database has not been run on PostgreSQL, and nothing has been
run against staging or production. Qualify it on a disposable PostgreSQL copy
of real data first.

## Limits

The head row is not signed. Someone who can rewrite a head, and not only delete
it, can still point it at an earlier event. Detecting that needs a signed
checkpoint or an anchor kept outside this database, which this migration does
not add.

## Rollback boundary

Downgrade is a no-op and removes nothing. The inserted heads are valid for
057-packaged code, which appends after a `last_seq = 0` head exactly as this
code does. Rolling the application back to a 057-packaged image brings back
the old behavior: a chain of only `seq = 0` rows with no head verifies clean
again, and the next append writes a new head for it.
