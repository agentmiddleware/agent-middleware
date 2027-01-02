import Mathlib.Data.Finset.Card

/-!
# Exactly-once, v2: permits, ledger entries, and receipts

Extends the v1 claim-layer model (`ExactlyOnce.lean`) to the governed
invoke: an action is charged only under a valid, unconsumed permit for
the action's scope; a successful invoke consumes the permit, appends
exactly one ledger entry, and issues exactly one receipt; a retry of an
accepted key under the same permit and scope replays, while a retry
under a different permit or scope is denied (the permit is the payer:
an accepted key is bound to its permit); anything else is a denial that
changes nothing but the denial count.

This proves properties of the model below. The tie to the production
gateway is empirical, via the conformance harness in `conformance/`
(`GenVectorsV2.lean` / `run_conformance_v2.py`).
-/

namespace ExactlyOnceV2

/-- One ledger entry: the idempotency key that was charged, the permit
that authorized it, and the scope it was charged under. A receipt is
issued for exactly this triple, so receipts are modeled as entries. -/
structure Entry where
  key : Nat
  permit : Nat
  scope : Nat
deriving DecidableEq, Repr

/-- Governed-invoke state.

* `permits`: issued permits as `(permitId, scope)` pairs. A permit id
  is issued at most once (re-issue is a no-op), so an id has one scope.
* `consumed`: permit ids already consumed by a successful invoke.
* `entries`: ledger entries, one per successful invoke.
* `receipts`: receipts issued, one per successful invoke.
* `denials`: how many invokes have been denied. -/
structure State where
  permits : Finset (Nat × Nat)
  consumed : Finset Nat
  entries : Finset Entry
  receipts : Finset Entry
  denials : Nat

/-- The empty state: nothing issued, nothing charged. -/
def empty : State :=
  ⟨∅, ∅, ∅, ∅, 0⟩

/-- Idempotency keys accepted so far, derived from the entries. -/
def seen (s : State) : Finset Nat :=
  s.entries.image Entry.key

/-- Issue a permit `p` for scope `sc`. Issuing an id that already
exists (under any scope) is a no-op: a permit id has exactly one
scope for its whole life. -/
def issuePermit (s : State) (p sc : Nat) : State :=
  if ∃ q ∈ s.permits, q.1 = p then s
  else { s with permits := insert (p, sc) s.permits }

inductive Outcome where
  | accepted
  | replayed
  | denied
deriving DecidableEq, Repr

/-- Invoke key `k` under permit `p` for scope `sc`.

* If `k` was already accepted under exactly this `(p, sc)`, this is a
  replay: no state change.
* Else, if `k` was already accepted under a different `(p, sc)`, the
  invoke is denied: only the denial count changes. An accepted key is
  bound to the permit that paid for it (the permit is the payer); the
  gateway errors `idempotency_key_reused` for this shape.
* Else, if `(p, sc)` is an issued permit and `p` is unconsumed, the
  invoke is accepted: the permit is consumed, one entry is appended,
  one receipt is issued.
* Otherwise the invoke is denied: only the denial count changes. -/
def invoke (s : State) (k p sc : Nat) : State × Outcome :=
  if (⟨k, p, sc⟩ : Entry) ∈ s.entries then
    (s, .replayed)
  else if k ∈ seen s then
    ({ s with denials := s.denials + 1 }, .denied)
  else if (p, sc) ∈ s.permits then
    if p ∈ s.consumed then
      ({ s with denials := s.denials + 1 }, .denied)
    else
      let e : Entry := ⟨k, p, sc⟩
      ({ s with consumed := insert p s.consumed,
                entries := insert e s.entries,
                receipts := insert e s.receipts }, .accepted)
  else
    ({ s with denials := s.denials + 1 }, .denied)

/-- Structural invariants the theorems rest on. Every operation
preserves them, and the empty state satisfies them. -/
structure Inv (s : State) : Prop where
  /-- No two entries share a key. -/
  keyFun : ∀ e1 ∈ s.entries, ∀ e2 ∈ s.entries, e1.key = e2.key → e1 = e2
  /-- No two entries share a permit. -/
  permitFun : ∀ e1 ∈ s.entries, ∀ e2 ∈ s.entries,
    e1.permit = e2.permit → e1 = e2
  /-- Receipts are exactly the entries: one receipt per entry. -/
  receiptsEq : s.receipts = s.entries
  /-- The consumed permits are exactly the permits of the entries. -/
  consumedEq : s.consumed = s.entries.image Entry.permit
  /-- Every entry was authorized by an issued permit for its scope. -/
  entryPermit : ∀ e ∈ s.entries, (e.permit, e.scope) ∈ s.permits

theorem inv_empty : Inv empty where
  keyFun := by simp [empty]
  permitFun := by simp [empty]
  receiptsEq := rfl
  consumedEq := rfl
  entryPermit := by simp [empty]

/-- Issuing a permit preserves the invariants: entries, receipts, and
consumed permits are untouched, and the permit set only grows. -/
theorem inv_issuePermit {s : State} (h : Inv s) (p sc : Nat) :
    Inv (issuePermit s p sc) := by
  unfold issuePermit
  split_ifs with hi
  · exact h
  · refine
      { keyFun := h.keyFun, permitFun := h.permitFun,
        receiptsEq := h.receiptsEq, consumedEq := h.consumedEq,
        entryPermit := ?_ }
    intro e he
    exact Finset.mem_insert_of_mem (h.entryPermit e he)

/-- One invoke step preserves the invariants. -/
theorem inv_invoke {s : State} (h : Inv s) (k p sc : Nat) :
    Inv (invoke s k p sc).1 := by
  unfold invoke
  split_ifs with hexact hk hperm hcons
  · exact h
  · exact
      { keyFun := h.keyFun, permitFun := h.permitFun,
        receiptsEq := h.receiptsEq, consumedEq := h.consumedEq,
        entryPermit := h.entryPermit }
  · exact
      { keyFun := h.keyFun, permitFun := h.permitFun,
        receiptsEq := h.receiptsEq, consumedEq := h.consumedEq,
        entryPermit := h.entryPermit }
  · -- Accepted: insert the new entry `⟨k, p, sc⟩` everywhere.
    refine
      { keyFun := ?_, permitFun := ?_, receiptsEq := ?_,
        consumedEq := ?_, entryPermit := ?_ }
    · intro e1 he1 e2 he2 hkey
      simp only [Finset.mem_insert] at he1 he2
      rcases he1 with rfl | he1 <;> rcases he2 with rfl | he2
      · rfl
      · exfalso
        exact hk (Finset.mem_image.mpr ⟨e2, he2, hkey.symm⟩)
      · exfalso
        exact hk (Finset.mem_image.mpr ⟨e1, he1, hkey⟩)
      · exact h.keyFun e1 he1 e2 he2 hkey
    · intro e1 he1 e2 he2 hperm'
      simp only [Finset.mem_insert] at he1 he2
      rcases he1 with rfl | he1 <;> rcases he2 with rfl | he2
      · rfl
      · exfalso
        apply hcons
        rw [h.consumedEq]
        exact Finset.mem_image.mpr ⟨e2, he2, hperm'.symm⟩
      · exfalso
        apply hcons
        rw [h.consumedEq]
        exact Finset.mem_image.mpr ⟨e1, he1, hperm'⟩
      · exact h.permitFun e1 he1 e2 he2 hperm'
    · simp only [h.receiptsEq]
    · simp only [Finset.image_insert, h.consumedEq]
    · intro e he
      simp only [Finset.mem_insert] at he
      rcases he with rfl | he
      · exact hperm
      · exact h.entryPermit e he
  · exact
      { keyFun := h.keyFun, permitFun := h.permitFun,
        receiptsEq := h.receiptsEq, consumedEq := h.consumedEq,
        entryPermit := h.entryPermit }

/-- Operations on the state: issue a permit, or invoke under one. -/
inductive Op where
  | issue (p sc : Nat)
  | invoke (k p sc : Nat)
deriving DecidableEq, Repr

/-- Apply one operation. Issues have no invoke outcome. -/
def applyOp (s : State) (op : Op) : State × Option Outcome :=
  match op with
  | .issue p sc => (issuePermit s p sc, none)
  | .invoke k p sc =>
      let r := invoke s k p sc
      (r.1, some r.2)

/-- Run a sequence of operations from the empty state. -/
def runOps (ops : List Op) : State :=
  ops.foldl (fun s op => (applyOp s op).1) empty

theorem inv_foldl (ops : List Op) (s : State) (h : Inv s) :
    Inv (ops.foldl (fun s op => (applyOp s op).1) s) := by
  induction ops generalizing s with
  | nil => exact h
  | cons op rest ih =>
      simp only [List.foldl_cons]
      apply ih
      cases op with
      | issue p sc => exact inv_issuePermit h p sc
      | invoke k p sc => exact inv_invoke h k p sc

/-- Any reachable state satisfies the invariants. -/
theorem inv_runOps (ops : List Op) : Inv (runOps ops) :=
  inv_foldl ops empty inv_empty

/-! ## The five theorems -/

/-- **Theorem 1a (exactly-once charge, per key).** No key is ever
charged twice: at most one ledger entry carries any given key. -/
theorem entries_per_key_le_one {s : State} (h : Inv s) (k : Nat) :
    (s.entries.filter (fun e => e.key = k)).card ≤ 1 := by
  rw [Finset.card_le_one]
  intro e1 he1 e2 he2
  simp only [Finset.mem_filter] at he1 he2
  exact h.keyFun e1 he1.1 e2 he2.1 (he1.2.trans he2.2.symm)

/-- **Theorem 1b (exactly-once charge, globally).** The number of
ledger entries equals the number of distinct accepted keys. -/
theorem entries_card_eq_seen_card {s : State} (h : Inv s) :
    s.entries.card = (seen s).card := by
  unfold seen
  rw [Finset.card_image_of_injOn]
  intro e1 he1 e2 he2 hkey
  exact h.keyFun e1 he1 e2 he2 hkey

/-- **Theorem 2 (no charge without a permit).** Every ledger entry
traces to a permit that was issued for the entry's scope, and that
permit stands consumed. (That it was unconsumed *before* the invoke
follows from Theorem 3: no other entry carries it, and consumption is
exactly the entries' permits.) -/
theorem no_charge_without_permit {s : State} (h : Inv s) :
    ∀ e ∈ s.entries, (e.permit, e.scope) ∈ s.permits ∧ e.permit ∈ s.consumed := by
  intro e he
  refine ⟨h.entryPermit e he, ?_⟩
  rw [h.consumedEq]
  exact Finset.mem_image.mpr ⟨e, he, rfl⟩

/-- **Theorem 3 (permit single-use).** No permit ever authorizes two
charges: at most one ledger entry carries any given permit. -/
theorem entries_per_permit_le_one {s : State} (h : Inv s) (p : Nat) :
    (s.entries.filter (fun e => e.permit = p)).card ≤ 1 := by
  rw [Finset.card_le_one]
  intro e1 he1 e2 he2
  simp only [Finset.mem_filter] at he1 he2
  exact h.permitFun e1 he1.1 e2 he2.1 (he1.2.trans he2.2.symm)

/-- **Theorem 4 (receipt soundness).** The receipts are exactly the
ledger entries, so every receipt corresponds to exactly one entry
(and every entry has its receipt); in particular at most one receipt
carries any given key. Denials issue no receipt, by Theorem 5 plus
the fact that a denied step leaves `receipts` unchanged. -/
theorem receipts_eq_entries {s : State} (h : Inv s) :
    s.receipts = s.entries :=
  h.receiptsEq

theorem receipts_per_key_le_one {s : State} (h : Inv s) (k : Nat) :
    (s.receipts.filter (fun e => e.key = k)).card ≤ 1 := by
  rw [h.receiptsEq]
  exact entries_per_key_le_one h k

/-- **Theorem 5 (denial cleanliness).** A denied invoke changes
nothing but the denial count: permits, consumed permits, entries,
and receipts are all exactly as they were. -/
theorem invoke_denied_clean {s : State} {k p sc : Nat}
    (h : (invoke s k p sc).2 = .denied) :
    (invoke s k p sc).1 = { s with denials := s.denials + 1 } := by
  by_cases hexact : (⟨k, p, sc⟩ : Entry) ∈ s.entries
  · simp [invoke, hexact] at h
  · by_cases hk : k ∈ seen s
    · simp [invoke, hexact, hk]
    · by_cases hperm : (p, sc) ∈ s.permits
      · by_cases hcons : p ∈ s.consumed
        · simp [invoke, hexact, hk, hperm, hcons]
        · simp [invoke, hexact, hk, hperm, hcons] at h
      · simp [invoke, hexact, hk, hperm]

/-- A retry of an accepted key under the same permit and scope that
paid for it is a pure replay: no state change at all. -/
theorem invoke_replay_clean {s : State} {k p sc : Nat}
    (h : (⟨k, p, sc⟩ : Entry) ∈ s.entries) :
    invoke s k p sc = (s, .replayed) := by
  simp [invoke, h]

/-- P2 (permit is the payer): a retry of an accepted key under a
different permit or scope is denied, changing only the denial count.
The gateway errors `idempotency_key_reused` for this shape; there is
no second entry, receipt, or consumption. -/
theorem invoke_key_reused_denied {s : State} {k p sc : Nat}
    (hk : k ∈ seen s)
    (hneq : (⟨k, p, sc⟩ : Entry) ∉ s.entries) :
    invoke s k p sc = ({ s with denials := s.denials + 1 }, .denied) := by
  simp [invoke, hneq, hk]

/-- An accepted invoke has exactly the advertised effects: one new
entry, one new receipt, the permit newly consumed, and the key was
fresh with a valid unconsumed permit. -/
theorem invoke_accepted_effects {s : State} {k p sc : Nat}
    (h : (invoke s k p sc).2 = .accepted) :
    (invoke s k p sc).1.entries = insert ⟨k, p, sc⟩ s.entries
      ∧ (invoke s k p sc).1.receipts = insert ⟨k, p, sc⟩ s.receipts
      ∧ (invoke s k p sc).1.consumed = insert p s.consumed
      ∧ k ∉ seen s ∧ (p, sc) ∈ s.permits ∧ p ∉ s.consumed := by
  by_cases hexact : (⟨k, p, sc⟩ : Entry) ∈ s.entries
  · simp [invoke, hexact] at h
  · by_cases hk : k ∈ seen s
    · simp [invoke, hexact, hk] at h
    · by_cases hperm : (p, sc) ∈ s.permits
      · by_cases hcons : p ∈ s.consumed
        · simp [invoke, hexact, hk, hperm, hcons] at h
        · simp [invoke, hexact, hk, hperm, hcons]
      · simp [invoke, hexact, hk, hperm] at h

/-- Sanity checks: a basic governed flow, executed by the model. -/
example : (runOps [.issue 1 1, .invoke 1 1 1]).entries.card = 1 := by
  native_decide
example : (runOps [.issue 1 1, .invoke 1 1 1, .invoke 1 1 1]).denials = 0 := by
  native_decide
example :
    (runOps [.issue 1 1, .invoke 1 1 1, .invoke 2 1 1]).denials = 1 := by
  native_decide
example : (runOps [.invoke 1 1 1]).receipts.card = 0 := by native_decide
-- P2: an accepted key retried under a different permit is denied, with
-- no second entry; the same-permit retry above still replays.
example :
    (runOps [.issue 1 1, .issue 2 1, .invoke 1 1 1, .invoke 1 2 1]).denials = 1 := by
  native_decide
example :
    (runOps [.issue 1 1, .issue 2 1, .invoke 1 1 1, .invoke 1 2 1]).entries.card = 1 := by
  native_decide

end ExactlyOnceV2
