# Schema 062 for single-use intent bindings

`062_intents` follows `061_transparency`. It creates `intent_bindings`
with the intent hash as the primary key and a unique foreign key to the
dispatch attempt. Each binding retains the authorization hash, policy
fingerprint, expiry and reservation time. Consumption records a timestamp.
The uniqueness boundary spans permits and wallets in this database.

## Compatibility release

A 061 image cannot restart against 062. Qualify the candidate on disposable
PostgreSQL first. Check for an existing registry because the migration
creates this table unconditionally. Follow the [coordinated upgrade](schema-059-rollout.md),
then verify that `alembic current` and the image's single `alembic heads`
result both identify `063_slack_hub_limiter_state`.

Configure the same `MCP_INTENT_POLICIES` on all serving replicas before
opening protected tools. In isolation, check rejection of an invalid origin
before permit lookup and race two authorizations for one operation. Verify
one dispatch and one debit. See the [intent pilot guide](intent-pilot.md).

## Rollback boundary

Quiesce protected calls and workers. Downgrade to 061 refuses if the registry
contains any row, including an unconsumed reservation or expired binding.
An empty registry can be dropped before starting an image matching 061.
With existing bindings, keep the registry and roll forward. Keep affected
tools unavailable if their policy cannot be enforced. Removing a policy or
discarding a consumed binding can allow a second execution.
