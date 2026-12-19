# Schema 063 for upstream tool capability snapshots

`063_tool_capability_snapshot` follows `062_intents`. It adds nullable
contract columns on `mcp_dispatch_attempts` so prepare can record the
declared `honors_idempotency_key` and `status_endpoint` for that attempt.
It also adds additive optional receipt columns
`upstream_honors_idempotency_key` and `upstream_status_check_supported`.
Those receipt fields are Preview: they are signed only when known. Null
means unknown. Null or omitted fields do not claim that a forwarded
idempotency key makes remote effects once-only. See Linear SEL-863.

## Compatibility release

A 062 image cannot restart against 063. Qualify the candidate on disposable
PostgreSQL first. Follow the [coordinated upgrade](schema-059-rollout.md)
through `062_intents`, then apply `063_tool_capability_snapshot`. Verify that
`alembic current` and the image's single `alembic heads` result both identify
`063_tool_capability_snapshot`. Existing attempt and receipt rows remain
NULL for the new columns. Operators who declare tool contracts should review
[request keys](concepts/request-keys.md) before relying on cross-key
duplicate-guard escalation for tools that set `honors_idempotency_key` to
false.

## Rollback boundary

Quiesce writers that issue new receipts with non-null capability fields.
Downgrade to 062 refuses while any receipt stores a non-null
`upstream_honors_idempotency_key` or `upstream_status_check_supported`,
because those values are part of signed receipts that a 062 image cannot
store. When every receipt capability column is null, downgrade may drop the
new attempt and receipt columns. Prefer rolling forward with a
063-compatible image when any signed capability field has been issued.
Never invent True for unknown tool contracts during recovery.
