# Permit cap and wallet debit formal model (SEL-1015)

Formal-methods pass on the gateway's permit spend-cap and wallet-debit state
machines, following the model → counter-example → concurrent repro → fix loop
([Boris Cherny, Sep 2026](https://x.com/bcherny/status/2102898067133595992);
research catalog item C3).

**Status:** draft analysis against `main`. Executable model and tests live in
[`../tests/test_permit_wallet_formal_pass.py`](../tests/test_permit_wallet_formal_pass.py).

**Disjoint scope:** this document and that test module only. Open PR #635
(SEL-1000) owns `gateway/app/services/permits.py` and
`gateway/app/routers/mcp.py`. This pass does not edit those files. Open PR #625
owns Lean conformance; this pass does not touch Lean.

## What was modeled

One permit, one wallet, two idempotency keys, one request hash. Transitions:

| Transition | Main code (read-only citations) | Model step |
| --- | --- | --- |
| Reserve budget + call slot | `PermitService.authorize_and_reserve` guarded UPDATE (`spent_credits` / `tool_call_counts_json`, status active, `expires_at > now`) | `step_reserve` |
| Release budget / call slot | `release_budget`, `release_tool_call` | `step_release`, `step_release_call` |
| Revoke | `revoke_permit` → `status=revoked` | `step_revoke` |
| Expire | predicate on `expires_at` (status stays `active` in storage) | `step_expire` |
| Idempotency begin | `(wallet, endpoint, key)` unique; hash conflict | `step_begin_idem` |
| Debit | `BillingEngine._apply_charge_to_locked_wallet`: velocity then soft daily check; guarded UPDATE on `balance` / child `max_spend` / spendable status | `step_debit` |
| Refund | `refund_charge` (deterministic entry id) | `step_refund` |
| Governed success | begin → reserve → debit (unwind reserve on debit refuse) | `step_governed_success` |

Bounds: amounts `{1}`, `max_credits=2`, `balance=5`, `max_calls=2`,
`daily_limit=3`, depth ≤ 8, two keys (`k1`,`k2`), one hash (`hA`).

## Invariants checked

1. `spent_le_max` — `spent_credits ≤ max_credits`
2. `calls_le_max` — per-tool call count ≤ `max_calls`
3. `balance_nonnegative` — wallet balance ≥ 0 after every committed debit
4. `one_debit_per_op_key` — at most one debit per `operation_key`
5. `daily_spent_le_limit` — after velocity-before-check, `daily_spent ≤ daily_limit`
6. `cross_key_at_most_one_debit_per_hash` — at most one successful debit per
   logical request hash **across distinct idempotency keys**

## Results (honest)

### Holds on main (model + concurrent repro)

Running the BFS with `cross_key_guard=False` (local-path semantics on main):

- Invariants 1–5 hold across the explored state space.
- Concurrent SQLite interleaves in the test module confirm:
  - two barriered reserves against `max_credits=1` admit exactly one;
  - two interleaved charges against balance `1` debit at most `1` and keep
    balance non-negative;
  - two interleaved charges against `daily_limit=1` debit at most `1`;
  - same idempotency key replay does not double-debit;
  - reserve → insufficient debit → `release_budget` + `release_tool_call`
    returns `spent` to 0.

These match the earlier budget-race fix documented in
[`invariant-attack-report.md`](invariant-attack-report.md) (guarded
`spent_credits` UPDATE) and the wallet ledger integrity suite (balance and
child `max_spend` in the debit WHERE).

### Counter-example: cross-key double debit on the local path

Invariant 6 **fails** when `cross_key_guard=False`.

Concrete path found by BFS (shape):

1. `governed(key=k1,hash=hA,amt=1,guard=False)` — reserves and debits.
2. `governed(key=k2,hash=hA,amt=1,guard=False)` — reserves and debits again.

End state: two completed keys, two ledger debits, same request hash.

This matches the problem statement of open PR #635: the upstream MCP duplicate
guard never covered local-backend tools, so an identical operation under a
fresh idempotency key dispatches and debits a second time.

With `cross_key_guard=True` (post-#635 local semantics), the same BFS finds
**no** counter-examples for any of the six invariants.

### Residual asymmetry (not an overspend bug)

`daily_limit` is enforced in Python after the velocity increment
(`billing_engine.py`, soft check on `daily_spent > daily_limit`) and is **not**
repeated inside the debit UPDATE WHERE. Balance, child `max_spend`, and
spendable status are. Under the modeled velocity-before-check order, daily
spend still fails closed (no overspend in BFS or the forced interleave). This
pass does **not** change `billing_engine.py`: there is no failing overspend
repro to fix. Hardening daily into the WHERE (parity with `max_spend`) is a
follow-up, not a SEL-1015 root-cause fix.

## Proposed minimal fix (sequenced after #635)

Do **not** land in this PR (disjoint file ownership):

1. In `PermitService.authorize_and_reserve`, accept the caller's effective
   request hash and, after validation and before reservation, refuse repeats
   of the same permit/tool/hash under a new idempotency key
   (`duplicate_request_new_key`, zero debit), mirroring the upstream guard.
2. Pass that hash from the MCP router on local governed invokes.

Tracked by PR #635 / SEL-1000. This PR keeps
`test_distinct_idempotency_keys_same_payload_must_not_double_debit` as
`xfail(strict=True)` so CI stays green while preserving the exact failing
repro. When #635 merges, that xfail should start failing the suite (strict)
until the marker is removed.

## How to re-run

```bash
uv run --directory gateway --no-project --isolated --python 3.12 \
  --with-requirements requirements.txt \
  --with-editable '../sdk/python[verify]' \
  python -m pytest tests/test_permit_wallet_formal_pass.py -q -rs --tb=short
```

The pure model tests need no database. Concurrent repros use the suite's
SQLite fixtures; barriered permit/wallet races skip when the row lock is real
(PostgreSQL).
