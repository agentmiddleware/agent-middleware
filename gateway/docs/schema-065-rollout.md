# Schema 065 for the receipt Langfuse trace link

`065_receipt_langfuse_trace_id` follows `064_caller_intent_id`. It adds a
nullable `langfuse_trace_id` column (String(64)) on `receipts`. The receipt
service stores the current invoke's Langfuse trace id on the receipt row at
persistence time, and `ReceiptResponse` exposes it as a reverse link from a
receipt to its execution trace. The column is deliberately outside the signed
receipt payload, so existing receipt signatures keep verifying byte-for-byte
and replay/idempotency matching is unchanged. Receipts written while tracing
was unconfigured, and all pre-065 receipts, remain NULL.

## Compatibility release

A 064 image can restart against 065: the new column is nullable and the 064
code never reads it. Follow the [coordinated upgrade](schema-059-rollout.md)
through `064_caller_intent_id`, then apply `065_receipt_langfuse_trace_id`.
Verify that `alembic current` and the image's single `alembic heads` result
both identify `065_receipt_langfuse_trace_id`.

## Rollback boundary

Downgrade to 064 drops the column. Any trace ids stored since the upgrade are
lost with it; receipts themselves, their signatures, and the audit chain are
unaffected because the column never enters the signed payload. Prefer rolling
forward with a 065-compatible image once operators rely on the receipt-to-
trace link for dispute or audit lookups.
