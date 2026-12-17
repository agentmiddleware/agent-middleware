# Schema 061 for wallet transparency checkpoints

`061_transparency` follows `060_outcomes`. It creates `transparency_heads`,
`transparency_leaves` and `transparency_checkpoints`. A leaf is unique by
wallet, kind and record ID. A checkpoint covers one wallet and period and
can later receive a witness signature and timestamp response. Historical
events are not backfilled.

## Compatibility release

A 060 image cannot restart against 061. Qualify the candidate on disposable
PostgreSQL and follow the [coordinated upgrade](schema-059-rollout.md)
through `063_slack_hub_limiter_state` before starting this image. The migration returns early
if the heads table exists. Check all three tables and both the next-period
and batch indexes before enabling writes.

Activate `TRANSPARENCY_ENABLED` consistently across writers. Record the
coverage start. Check that a receipt and its leaf commit together and that
the next completed ten-minute interval seals. Track outstanding attestations
separately. A local seal alone cannot establish independently witnessed
completeness. See the [verification guide](TRANSPARENCY.md).

## Rollback boundary

Stop writers and sealers and reverse 062 first. Use the guarded revision
061 downgrade that checks all three tables before dropping any. Earlier
images checked only the heads table. The downgrade to 060 requires the
heads, leaves and checkpoints tables to exist and all three to be empty.
PostgreSQL refuses immediately when it cannot lock them. Check for active
sessions before retrying. Preserve any populated or inconsistent log and
roll forward. If logging must be interrupted, record the coverage gap and
exclude it from absence claims.
