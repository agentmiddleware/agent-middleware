import Mathlib.Data.Finset.Card

/-!
# Exactly-once authorization, as a first model

A minimal model of AMW's wedge: one accepted idempotency key produces at
most one debit, no matter how many times the request is retried.

This proves properties of the model below. It does not by itself prove
anything about the production gateway; that would require the model to be
tied to the implementation (refinement / conformance testing).
-/

namespace ExactlyOnce

/-- Ledger state: the idempotency keys accepted so far, and how many
debits have been made. -/
structure Ledger where
  /-- Idempotency keys already accepted. -/
  seen : Finset Nat
  /-- Number of debits made. -/
  debits : Nat

/-- Authorize one request under key `k`. A fresh key is recorded and
debits once (`true`); a repeated key changes nothing (`false`). -/
def authorize (s : Ledger) (k : Nat) : Ledger × Bool :=
  if k ∈ s.seen then
    (s, false)
  else
    ({ s with seen := insert k s.seen, debits := s.debits + 1 }, true)

/-- After authorizing key `k`, that key is recorded as seen. -/
theorem mem_seen_authorize (s : Ledger) (k : Nat) :
    k ∈ (authorize s k).1.seen := by
  unfold authorize
  by_cases h : k ∈ s.seen <;> simp [h]

/-- The core exactly-once property: authorizing the same key a second
time is a no-op — same ledger, no second debit. -/
theorem authorize_repeat (s : Ledger) (k : Nat) :
    authorize (authorize s k).1 k = ((authorize s k).1, false) := by
  unfold authorize
  by_cases h : k ∈ s.seen <;> simp [h]

/-- One authorization step preserves "debits equals distinct keys seen". -/
theorem authorize_preserves (s : Ledger) (k : Nat)
    (h : s.debits = s.seen.card) :
    (authorize s k).1.debits = (authorize s k).1.seen.card := by
  unfold authorize
  by_cases hk : k ∈ s.seen
  · simp [hk, h]
  · simp [hk, Finset.card_insert_of_notMem hk, h]

/-- Run a sequence of authorization requests (retries included) from an
empty ledger. -/
def run (keys : List Nat) : Ledger :=
  keys.foldl (fun s k => (authorize s k).1) ⟨∅, 0⟩

/-- Folding authorization steps preserves the invariant for any start
state satisfying it. -/
theorem foldl_preserves (keys : List Nat) (s : Ledger)
    (h : s.debits = s.seen.card) :
    (keys.foldl (fun s k => (authorize s k).1) s).debits =
      (keys.foldl (fun s k => (authorize s k).1) s).seen.card := by
  induction keys generalizing s with
  | nil => exact h
  | cons k rest ih =>
      simp only [List.foldl_cons]
      exact ih _ (authorize_preserves s k h)

/-- Exactly-once, globally: after any sequence of requests, retries and
all, the number of debits equals the number of *distinct* keys accepted.
No key can ever debit twice. -/
theorem run_debits_eq_seen_card (keys : List Nat) :
    (run keys).debits = (run keys).seen.card :=
  foldl_preserves keys ⟨∅, 0⟩ rfl

/-- Sanity check with a retry: keys 7, 7, 9 debit exactly twice. -/
example : (run [7, 7, 9]).debits = 2 := by decide

end ExactlyOnce
