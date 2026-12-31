import MyProofProject.ExactlyOnce

/-!
Conformance vector generator. Runs the Lean model (`ExactlyOnce.authorize`)
over a fixed set of key sequences and prints one JSON object per sequence:
the per-step accept flags, the final debit count, and the final seen set.
The Python harness in this folder replays the same sequences against the
AMW gateway's IdempotencyService and compares, field by field.
-/

open ExactlyOnce

/-- Per-step accept flags and final ledger for one sequence, computed by
the model itself. -/
def trace (keys : List Nat) : Ledger × List Bool :=
  keys.foldl
    (fun (acc : Ledger × List Bool) k =>
      let (s, accepted) := authorize acc.1 k
      (s, acc.2 ++ [accepted]))
    (⟨∅, 0⟩, [])

def jsonNatList (xs : List Nat) : String :=
  "[" ++ String.intercalate "," (xs.map toString) ++ "]"

def jsonBoolList (xs : List Bool) : String :=
  "[" ++ String.intercalate "," (xs.map (fun b => if b then "true" else "false")) ++ "]"

def vectorJson (keys : List Nat) : String :=
  let (final, flags) := trace keys
  -- The seen set, listed in first-acceptance order (rebuilt from the flags).
  let seenInOrder :=
    (keys.zip flags).filterMap (fun p => if p.2 then some p.1 else none)
  "{\"keys\":" ++ jsonNatList keys
    ++ ",\"accepts\":" ++ jsonBoolList flags
    ++ ",\"debits\":" ++ toString final.debits
    ++ ",\"seenCard\":" ++ toString final.seen.card
    ++ ",\"seenInOrder\":" ++ jsonNatList seenInOrder
    ++ "}"

/-- All sequences over `alphabet` of length at most `n`. -/
def seqsUpTo (alphabet : List Nat) : Nat → List (List Nat)
  | 0 => [[]]
  | n + 1 =>
      let shorter := seqsUpTo alphabet n
      shorter ++ (shorter.filter (fun s => s.length == n)).flatMap
        (fun s => alphabet.map (fun k => s ++ [k]))

def sequences : List (List Nat) :=
  seqsUpTo [7, 9] 4 ++ seqsUpTo [1, 2, 3] 3 ++
    [ [7, 7, 9]
    , [9, 7, 9, 7, 9]
    , [1, 2, 3, 1, 2, 3, 1]
    , [5, 5, 5, 5, 5]
    , [3, 1, 4, 1, 5, 9, 2, 6, 5, 3]
    , [42]
    ]

def main : IO Unit := do
  IO.println "["
  let lines := sequences.map vectorJson
  for i in List.range lines.length do
    let comma := if i + 1 < lines.length then "," else ""
    IO.println ("  " ++ lines[i]! ++ comma)
  IO.println "]"
