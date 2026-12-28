---
description: Gateway trust-plane rules for permits, idempotency, receipts, and release gates
applyTo: "gateway/**"
---

# Gateway (`gateway/`)

License: FSL-1.1-ALv2. Contributions here are Fair Source, not Apache-2.0.

## Trust plane

The gateway sells governed tool calls: scoped **permits**, client **idempotency keys**, durable **debits**, and signed **receipts**. Preserve these invariants:

- A permit binds subject, tools/scopes, budget, and expiry. Reject missing wallet fields, expired or forged permits, and calls outside `allowed_tools` / scopes.
- At most one gateway dispatch and at most one debit per accepted idempotency key. Retries with the same key must not double-charge or double-dispatch. A changed payload with the same key is a conflict, not a new admission.
- Receipts are signed records of governed calls. Do not invent receipt, ledger, wallet, or signature bytes in fixtures or docs; obtain them from the product under test.
- Tenant and key boundaries stay closed: no cross-wallet reads, no forged receipt acceptance, no replay that bypasses key identity.

Failure semantics are "at most once" at the gateway boundary, not exactly-once for remote side effects. See `gateway/docs/failure-semantics.md` and `gateway/SECURITY_LIMITATIONS.md`.

## How to verify gateway changes

Prefer real verification over a green unit suite alone:

1. Focused trust tests and the release gate, from the repository root:

   ```bash
   make -C gateway trust-release-gate
   ```

   That target runs the focused trust-plane pytest set, coverage gate, and trust-plane demo proof (`gateway/scripts/trust_release_gate.sh`).

2. For HTTP-surface proof of a code change under `gateway/app`, follow `.claude/skills/verify/SKILL.md` (quickstart on loopback, self-provision, permit, invoke, ledger/receipts). Do not treat the full pytest suite as that evidence.

3. Wrap commands for the PR Validation section, also from the repository root:

   ```bash
   python3 scripts/correction_loop/evidence.py -- make -C gateway trust-release-gate
   ```

## Change discipline

- Add or update tests for behavior changes, including denial and replay paths.
- Never skip, xfail, or weaken trust tests. Never edit CI gate workflows to hide a failure.
- Confirm a single Alembic head before migration changes.
- Keep synthetic data out of product records; tests may inject faults and client-chosen keys only.
