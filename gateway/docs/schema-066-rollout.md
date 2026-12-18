# Schema 066 for wire send fence

`066_wire_send_started_at` follows `065_resolution_probe_count`. It adds a
nullable `wire_send_started_at` column on `mcp_dispatch_attempts`. The
pre-`call_tool` fence stamps this under a row lock so
`confirmed_not_delivered` settlement cannot refund while a claimed worker
is about to deliver. Terminal completion (including `delivery_uncertain`)
clears the stamp. The change is additive and nullable.

## Compatibility release

A 065 image cannot restart against 066. Qualify the candidate on disposable
PostgreSQL first. Follow the [coordinated upgrade](schema-059-rollout.md)
through `065_resolution_probe_count`, then apply `066_wire_send_started_at`.
Verify that `alembic current` and the image's single `alembic heads` result
both identify `066_wire_send_started_at`. Existing attempt rows keep a NULL
stamp until a fence runs.

## Rollback boundary

Quiesce governed upstream dispatch and settlement. Downgrade drops
`wire_send_started_at` and loses in-flight fence stamps. Prefer rolling
forward with a 066-compatible image when operators already depend on that
fence. Never invent stamps during recovery.
