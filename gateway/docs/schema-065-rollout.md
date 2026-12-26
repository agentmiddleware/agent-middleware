# Schema 065 for resolution probe rotation

`065_resolution_probe_count` follows `064_caller_intent_id`. It adds a
non-null `resolution_probe_count` column on `mcp_dispatch_attempts` with
server default `0`. Uncertain receipt-resolution sweeps rotate on this
counter so they do not advance `reconcile_probe_count`, which the outcomes
pilot uses for provider read-back backoff. Existing rows keep probe count 0.
The change is additive and defaulted.

## Compatibility release

A 064 image cannot restart against 065. Qualify the candidate on disposable
PostgreSQL first. Follow the [coordinated upgrade](schema-059-rollout.md)
through `064_caller_intent_id`, then apply `065_resolution_probe_count`.
Verify that `alembic current` and the image's single `alembic heads` result
both identify `065_resolution_probe_count`. Existing attempt rows remain at
probe count 0 until a resolution sweep touches them.

## Rollback boundary

Quiesce writers that run uncertain-resolution sweeps. Downgrade drops
`resolution_probe_count` and loses rotation progress for the resolution
queue. Prefer rolling forward with a 065-compatible image when operators
already depend on that rotation. Never invent probe counts during recovery.
