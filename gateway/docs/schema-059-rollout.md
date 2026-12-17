# Schema 059 for business operations and wallet freeze reasons

`059_business_operations` follows `058_seal_legacy_audit_chains`. It adds
nullable `freeze_reason` to wallets, and `business_operation_id` and
`outcome_contract` to permits and dispatch attempts. Attempts also gain
`intended_effect_json`, `intent_ref` and `execution_ref`. Existing rows keep
null values. The migration leaves historical signatures and balances intact.

## Compatibility release

Production boot requires the packaged Alembic head to match the database.
A 058 image cannot restart once 059 is applied. Before migration, qualify
the candidate image on a disposable PostgreSQL copy upgraded from 058.
Check for partially applied columns first because 059 adds them unconditionally.

Follow the [recovery checks](backup-restore-runbook.md#railway-recovery-checks)
before stopping any writers on Railway. For the release containing 059
through 063, drain old writers, back up the
database, run `alembic upgrade head` once and verify the sole head is
`063_slack_hub_limiter_state` before starting the matching image. Keep pilots
off initially.
Verify an existing permit signature and receipt, then check that ordinary
calls still replay without another debit.

## Rollback boundary

Stop writers and reverse later revisions first. Downgrade to 058 refuses
if **any** new field contains a non-null value, including a freeze reason
written independently of the outcome pilot. If all are null, downgrade
drops the columns and the 058 image can restart after the revision check.
Otherwise retain the schema and roll forward with a compatible image.
Clearing fields would lose operational evidence or invalidate signatures.
