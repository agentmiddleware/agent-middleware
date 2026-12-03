# Slack hub read only task and audit view

Status: **Preview**. Design only. Not implemented in this package. No create, approve, revoke, or retry controls.

Purpose: an operator inspects hub tasks and the gateway audit trail using live gateway data. Empty lists render an empty state. Never invent sample rows.

## Data sources

Live gateway only:

- Hub task index: Gateway-owned store, not present today. Until it exists, the view may resolve known permit requests via `GET /v1/permit-requests/{request_id}` (there is no operator list route except `GET /v1/me/permit-requests`) and must say when a field is unavailable rather than filling gaps.
- Task detail joins, when IDs are present: `GET /v1/permits/{permit_id}`, `GET /v1/receipts?permit_id=...`, `GET /v1/receipts/{receipt_id}`.
- Audit pane: `GET /v1/audit/events` and `GET /v1/audit/summary`.

Use unscoped operator list routes, not `/v1/me/*`.

## Columns / fields

- Task list: `task_id` (hub), `status`, `turn`, `approver`, `permit_id`, `request_id`, `nonce`, linked receipt IDs, `expires_at`.
- Permit pane: `permit_id`, `status`, `subject_wallet_id`, `scopes`, `allowed_tools`, `expires_at`, `requires_human_approval`.
- Receipt pane: `receipt_id`, `tool`, `outcome`, `reason_code`, `approval_id`, `created_at`. Label the id column "Receipt ID".
- Audit pane: `event_id`, `created_at`, `event`, `wallet_id`, `tool`, `endpoint`, `key_id`, `request_id`, `ok`, `error`.

## Filters

Query names must match the gateway:

- Receipt: `permit_id`, `wallet_id`, `tool`, `outcome`
- Audit: `event`, `wallet_id`, `key_id`, `tool`, `endpoint`, `request_id`, `ok`, `created_after`, `created_before`
- Paging: `limit`, `offset`
- Optional hub-local: Slack `team_id` (company)

Do not invent a `status` filter on receipts; receipt status is `outcome`.

## Accessibility

- `lang=en`, skip link
- "Preview" as `role="status"`
- Labeled inputs
- Tables with `caption` and `th`
- Status not by color alone
- Contrast >= 4.5:1
- `:focus-visible`
- Copy controls named "Copy receipt ID" (or the specific field)
- No information only in hover

## Host

Unspecified. Today's only operator HTML is `gateway/static/dashboard.html` ("Private experiment", not Preview). Placement is a Gateway decision.

## Copy rules

Same as Slack message copy: say "receipt ID"; never "signed receipt", "exactly once", or "tamper-proof"; never imply agent origin is verified before permit evaluation; no dash characters in user facing copy.
