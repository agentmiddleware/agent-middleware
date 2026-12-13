# Schema 060 for signed outcome revisions

`060_outcomes` follows `059_business_operations`. It adds
`receipt_outcomes` with a foreign key to the original receipt. Revision
numbers start at one. Each receipt has unique sequences and unique evidence
digests. The migration leaves original receipts and resolutions unchanged.

## Compatibility release

A 059 image cannot restart against 060. Qualify the image on a disposable
PostgreSQL upgrade before changing the serving database. This release ships
through `063_slack_hub_limiter_state`, so complete the coordinated upgrade described in
[schema 059](schema-059-rollout.md) before starting the new image. Verify
the foreign key, sequence check and both unique constraints, especially
if the table already existed. The migration skips an existing table.

Enable `OUTCOMES_ENABLED` only after configuring the scoped tools and
observers in the [outcome pilot guide](outcome-pilot.md). In an isolated
test, submit identical evidence twice and confirm the same signed revision
returns with no change to the original receipt, replay or ledger.

## Rollback boundary

Stop observation workers and evidence submissions. Reverse later revisions
first. Downgrade to 059 drops the table only if it is empty. Once a signed
revision exists, keep the schema and use a head-compatible image. Disabling
the outcome pilot suspends new observations and hides the outcome routes
while preserving the signed records.
