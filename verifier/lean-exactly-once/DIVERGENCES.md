# ExactlyOnce v2: two classification divergences — decisions for the owner

Status: OPEN. Both divergences were found by the v2 conformance probes
(`conformance/run_conformance_v2.py`, probes P1 and P2) when the model
was built on Dec 21, 2026, and re-confirmed on Dec 23, 2026. In both
cases the exactly-once safety effect holds — no second dispatch, no
second debit — so neither is a double-charge risk. What differs is the
*classification* of one retry shape: what the model says the retry is,
versus what the gateway does with it. Each one is a genuine fork:

- **Policy call:** the gateway's behavior is the intended contract;
  the model is amended to match and re-proved.
- **Defect fix:** the model states the intended contract; the gateway
  is changed to match.

The 67 conformance vectors avoid both shapes by construction (each key
is bound to one fixed (permit, scope) pair and only retried
identically), so the vectors pass either way. These two decisions are
about the shapes the vectors deliberately leave out.

## P1 — Key denied under a real permit, retried under a fresh permit

**Shape.** Key K is invoked under a real permit whose budget an
earlier key already consumed, so the invoke is denied
(`permit_budget_exceeded`). The client obtains a fresh, valid permit
and retries the same key K under it.

**Model says: accepted.** A denial writes no entry; the key is still
unused, so the retry is a first use and dispatches.

**Gateway does: error `idempotency_key_reused`.** The gateway binds an
idempotency key to its first attempt under a real permit, whatever the
outcome. (A denial under a permit that does not exist does *not* bind
the key — the binding is created by attempts under a real permit.)

**Safety.** No second dispatch, no second debit. Fail-closed: the
client's key is stranded, but nothing is charged twice.

**Options.**
- **A. Policy — gateway is right.** First attempt under any real
  permit owns the key, whatever the outcome. Amend the model to record
  denied-under-a-real-permit bindings, re-prove, regenerate vectors.
  Clients must mint a fresh key after a budget denial.
- **B. Defect — gateway should release the key on a pre-dispatch
  denial.** A budget denial happens before any dispatch; releasing the
  binding makes the fresh-permit retry a true first use. Touches the
  idempotency record lifecycle; must preserve binding for any denial
  that occurs after dispatch ambiguity (a burned key stays burned).

**Recommendation: B (defect), landed as its own gateway change.** A
budget denial is a pre-dispatch refusal, and stranding the key punishes
exactly the recovery the permit system invites — get a fresh permit,
retry. But it is a record-lifecycle change, so it should ship as a
separate gateway PR with probe P1 promoted to a gated vector, not ride
along with this landing. Until then the divergence is safe.

## P2 — Key accepted under one permit, retried under a different permit

**Shape.** Key K is accepted under permit P_a (one dispatch, one
debit, one success receipt). The same key K is retried under a
different valid permit P_b.

**Model says: replayed.** The key has an entry; a repeat returns the
stored result. The model does not condition replay on which permit
accompanies the retry.

**Gateway does: error `idempotency_key_reused`.** Replay requires the
original (permit, scope) binding; a different permit is a different
binding, so the retry is refused.

**Safety.** No second dispatch, no second debit. Fail-closed.

**Options.**
- **A. Policy — gateway is right.** A receipt is bound to the permit
  that paid for it. Replaying under a different permit would blur
  whose budget the original charge belongs to. Amend the model so
  entries record their permit and replay is defined only under the
  same permit; re-prove, regenerate vectors.
- **B. Defect — gateway should replay under any valid permit.** The
  stored result is the answer to the key; the retry's permit is
  incidental. Touches the replay path and raises cross-permit spend
  attribution questions the current design deliberately avoids.

**Recommendation: A (policy).** The permit is the payer. The gateway's
refusal is fail-closed, loses no safety, and keeps spend attribution
exact. The model's replay definition is the thing that is too loose;
tighten the model, keep the gateway.

## What is not being decided here

- The toolchain pin (`leanprover/lean4:v4.37.0`, Mathlib `v4.37.0`).
- The v1 claim layer (PR #587, merged) — untouched by v2.
- Whether this landing merges at all. That is the owner's separate,
  exact approval.
