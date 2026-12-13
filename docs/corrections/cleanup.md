# Cleanup work per correction rule (FR6)

Do **not** mass-fix grandfathered hits in the PR that introduces a rule.
Each cleanup is a later PR, one rule at a time, after the owner is ready to
drive the baseline down and eventually flip the rule to required.

Baselines: [`baselines.json`](baselines.json).

## Proposed cleanup order

1. **`amw-layer-boundary` (baseline 1)**  
   Move `_auto_permit_ttl_seconds` (or the shared helper) out of
   `gateway/app/routers/mcp_standard.py` into `app.services` / `app.core`, then
   change `gateway/app/services/demo_tenant.py` to import from that module.
   After that hit is gone, re-baseline to 0 and flip to required (cheapest win).

2. **`amw-proof-section` (baseline 0 for the tree)**  
   No tree cleanup. Adoption is process: agents fill the PR template Proof section.
   Flip to required after a short warn-only soak on agent PRs.

3. **`amw-no-em-dash` (baseline ~442)**  
   Sweep user-facing markdown under `gateway/docs/`, then guides (`DESIGN_PARTNER_GUIDE.md`,
   `TRUST_MODEL.md`, `SECURITY_LIMITATIONS.md`, `site/docs-src/`). Replace em/en dashes
   with commas, colons, or parentheses. Split by directory if the diff is large.
   Suggested follow-up PRs:
   - cleanup(docs): em dashes in `gateway/docs/` (highest count)
   - cleanup(docs): em dashes in gateway top-level guides
   - cleanup(docs): em dashes in `site/docs-src/`

4. **`amw-comment-justification` (baseline ~273)**  
   Prefer fixing the underlying lint/type issue. Where a suppression must stay,
   add an issue or PR link on the same line (`# noqa: …  # issue #N`).
   Suggested follow-up PRs:
   - cleanup(gateway): link or remove bare `type: ignore` in `app/services/`
   - cleanup(gateway): link or remove bare `# noqa` in `app/` and tests
   - cleanup(gateway): replace `for now` / bare `TODO` comments with issue-linked TODOs or real fixes

## Out of scope for lint cleanup

Themes such as `permit-release-once` and `idempotency-early-refuse` already landed
as product fixes with regression tests. Do not open drive-by cleanup PRs for them
unless a new regression appears.
