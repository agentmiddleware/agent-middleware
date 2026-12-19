# Schema 064 for caller intent_id binding

`064_caller_intent_id` follows `063_tool_capability_snapshot`. It adds a
nullable `intent_id` column on `mcp_dispatch_attempts` and a partial unique
index on `(wallet_id, permit_id, intent_id)` where `intent_id` is not null.
Callers may supply `intent_id` to bind one intent across request keys on the
same wallet and permit. Omitting it leaves at most one dispatch per request
key unchanged. Local tools refuse a supplied `intent_id`. This is distinct
from the schema-062 signed intent pilot (`intent_bindings` / `intent_ref`).

## Compatibility release

A 063 image cannot restart against 064. Qualify the candidate on disposable
PostgreSQL first. Follow the [coordinated upgrade](schema-059-rollout.md)
through `063_tool_capability_snapshot`, then apply `064_caller_intent_id`.
Verify that `alembic current` and the image's single `alembic heads` result
both identify `064_caller_intent_id`. Existing attempt rows remain NULL for
`intent_id`. Review [request keys](concepts/request-keys.md) before relying
on cross-key intent binding.

## Rollback boundary

Quiesce writers that issue new attempts with a non-null `intent_id`.
Downgrade to 063 refuses while any row stores a non-null `intent_id`. Clear
those bindings only when operators accept losing that history, then downgrade.
Prefer rolling forward with a 064-compatible image when callers already depend
on intent binding. Never invent an `intent_id` during recovery.

The upgrade duplicate-group check runs after `add_column` under a table lock.
New rows cannot set a non-null `intent_id` until the lock drops, so the check
is belt-and-suspenders for a partial re-run rather than a live data scan.
