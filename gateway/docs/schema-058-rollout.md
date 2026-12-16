# Schema 058: seal pre-seq audit chains with a head row

Migration `058_seal_legacy_audit_chains` revises `057_receipt_permit_seq_unique`.
It adds no table and no column. It inserts one `audit_chain_heads` row, with
`last_seq = 0` and the chain hash of the last legacy event, for each wallet
chain that has audit events, no head row and no event with `seq > 0`. Those are
the chains that migration 017 stamped with `seq = 0` and that never received a
head, because the writer only creates a head on its first append.

The blank wallet id and `NULL` are one chain under the key `""`, as in the
writer and the verifier. A chain that already has a head is left as it is. A
chain with a `seq > 0` event and no head (a deleted head) is also left as it
is, so verification still reports it.

## What changes in behavior

- Verification reports `audit_chain_head_missing` for any chain that has stored
  events and no head row. Before, a chain made only of `seq = 0` events with no
  head verified clean, so deleting every later event and the head row of such a
  wallet verified clean.
- The writer refuses to append to a chain that has events and no head, with the
  same reason, instead of continuing a legacy chain from its last event.
- The writer continues a sealed chain at `seq = 1` from the sealed head, with the
  same `previous_hash` as before.

## What this does not detect

- A database writer who rewrites the head row to match a shorter chain. The head
  row is not signed.
- A database writer who deletes every event of a wallet and its head row. Nothing
  is left to verify. A receipt that points at a deleted audit event still fails
  with `audit_event_not_found`.

Closing those needs a checkpoint stored outside the database. See issue 277.

## Compatibility release

Production boot requires the database revision to match the packaged head, so
a 057-packaged image cannot restart after 058 is applied. The 057 image reads a
sealed head correctly and continues the chain from it, so it can serve until it
restarts. Qualify a 058-capable image against a disposable PostgreSQL upgrade
from 057 first. These release checks have not been run against staging or
production.

On PostgreSQL the migration takes `SHARE ROW EXCLUSIVE` on `audit_chain_heads`
for its duration, so a writer on the previous release cannot create a head
between the read and the insert. Audit writes wait for it and do not fail.

Run the migration before any 058 image serves traffic. A 058 image against a
database that has legacy chains and no sealed heads refuses audit appends and
fails verification for those chains.

## Rollback boundary

Downgrade does nothing. A sealed head is a normal head row, the 057 image reads
it, and removing it would put the legacy chain back into the state this
migration closes. After downgrade the 057 image keeps appending to sealed chains
from their heads. Re-upgrade finds a head for each chain and changes nothing.
