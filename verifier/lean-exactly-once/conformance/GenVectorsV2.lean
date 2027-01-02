import MyProofProject.ExactlyOnceV2

/-!
Conformance vector generator for the v2 governed-invoke model. Runs
`ExactlyOnceV2` over a fixed set of operation sequences and prints one
JSON object per sequence: the operations, the model's per-invoke
outcomes, and the final state summary (entries, receipts, denials,
consumed permits). The Python harness in this folder
(`run_conformance_v2.py`) replays the same sequences against the AMW
gateway's governed MCP invoke path and compares, step by step and in
final state.

Design rule for the sequences (gateway mapping): the systematic
alphabet binds each key to one fixed (permit, scope) pair and retries
it identically. Two handcrafted scenarios at the end exercise P2: an
accepted key retried under a different permit for the same scope,
which the amended model denies exactly as the gateway errors
`idempotency_key_reused` (the permit is the payer). The P1 shape (a
key denied under a real permit, retried under a fresh permit) is
still avoided: the model accepts it while the gateway denies it, so
it remains a probe, not a vector.
-/

open ExactlyOnceV2

/-- Per-invoke outcomes, accepted entries (in acceptance order), and
final state for one operation sequence, computed by the model itself.
Entries and consumed permits are rebuilt from the trace because
`Finset.toList` is noncomputable. -/
def trace (ops : List Op) : State × List Outcome × List Entry :=
  ops.foldl
    (fun (acc : State × List Outcome × List Entry) op =>
      let r := applyOp acc.1 op
      match op, r.2 with
      | .invoke k p sc, some .accepted =>
          (r.1, acc.2.1 ++ [.accepted], acc.2.2 ++ [⟨k, p, sc⟩])
      | _, some o => (r.1, acc.2.1 ++ [o], acc.2.2)
      | _, none => (r.1, acc.2.1, acc.2.2))
    (empty, [], [])

def outcomeStr : Outcome → String
  | .accepted => "\"accepted\""
  | .replayed => "\"replayed\""
  | .denied => "\"denied\""

def opJson : Op → String
  | .issue p sc =>
      "{\"op\":\"issue\",\"permit\":" ++ toString p
        ++ ",\"scope\":" ++ toString sc ++ "}"
  | .invoke k p sc =>
      "{\"op\":\"invoke\",\"key\":" ++ toString k
        ++ ",\"permit\":" ++ toString p
        ++ ",\"scope\":" ++ toString sc ++ "}"

def entryJson (e : Entry) : String :=
  "[" ++ toString e.key ++ "," ++ toString e.permit ++ ","
    ++ toString e.scope ++ "]"

def jsonList (xs : List String) : String :=
  "[" ++ String.intercalate "," xs ++ "]"

def vectorJson (ops : List Op) : String :=
  let (final, outcomes, entriesInOrder) := trace ops
  -- Consumed permits are exactly the accepted entries' permits
  -- (Theorem: `Inv.consumedEq`); rebuilt here in acceptance order.
  let consumed :=
    entriesInOrder.foldl
      (fun (acc : List Nat) e =>
        if e.permit ∈ acc then acc else acc ++ [e.permit])
      []
  "{\"ops\":" ++ jsonList (ops.map opJson)
    ++ ",\"outcomes\":" ++ jsonList (outcomes.map outcomeStr)
    ++ ",\"entries\":" ++ jsonList (entriesInOrder.map entryJson)
    ++ ",\"entriesCard\":" ++ toString final.entries.card
    ++ ",\"receiptsCard\":" ++ toString final.receipts.card
    ++ ",\"denials\":" ++ toString final.denials
    ++ ",\"consumed\":" ++ jsonList (consumed.map toString)
    ++ "}"

/-- All sequences over `alphabet` of length at most `n`. -/
def seqsUpTo (alphabet : List Op) : Nat → List (List Op)
  | 0 => [[]]
  | n + 1 =>
      let shorter := seqsUpTo alphabet n
      shorter ++ (shorter.filter (fun s => s.length == n)).flatMap
        (fun s => alphabet.map (fun op => s ++ [op]))

/-- The systematic alphabet. Keys are bound to fixed (permit, scope)
pairs: A = key 1 under permit 1, B = key 2 under permit 2,
C = key 3 sharing permit 1, D = key 4 under never-issued permit 3,
E = key 5 under permit 1 but scope 2 (scope mismatch). -/
def alphabet : List Op :=
  [ .issue 1 1
  , .issue 2 2
  , .invoke 1 1 1
  , .invoke 2 2 2
  , .invoke 3 1 1
  , .invoke 4 3 1
  , .invoke 5 1 2
  ]

/-- Longer handcrafted scenarios: retries, consumption races between
keys sharing one permit, re-issue, mixed finales, and the two P2
shapes (accepted key retried under a different permit). -/
def scenarios : List (List Op) :=
  [ [.issue 1 1, .invoke 1 1 1, .invoke 1 1 1, .invoke 2 1 1]
  , [.issue 1 1, .issue 2 2, .invoke 1 1 1, .invoke 2 2 2,
     .invoke 1 1 1, .invoke 2 2 2]
  , [.invoke 1 1 1, .invoke 1 1 1]
  , [.issue 1 2, .invoke 1 1 1, .invoke 1 1 1]
  , [.issue 1 1, .invoke 5 1 2, .invoke 1 1 1, .invoke 1 1 1]
  , [.issue 1 1, .issue 1 2, .invoke 1 1 1]
  , [.issue 1 1, .invoke 3 1 1, .invoke 1 1 1, .invoke 1 1 1]
  , [.issue 2 1, .invoke 1 2 1, .invoke 2 2 2]
  , [.issue 1 1, .issue 2 2, .invoke 2 2 2, .invoke 1 1 1,
     .invoke 3 1 1, .invoke 4 3 1, .invoke 5 1 2]
  , [.invoke 1 0 1, .invoke 1 0 1]
  , [.issue 1 1, .issue 2 1, .invoke 1 1 1, .invoke 1 2 1]
  , [.issue 1 1, .issue 2 1, .invoke 1 1 1, .invoke 1 1 1,
     .invoke 1 2 1]
  ]

def sequences : List (List Op) :=
  seqsUpTo alphabet 2 ++ scenarios

def main : IO Unit := do
  IO.println "["
  let lines := sequences.map vectorJson
  for i in List.range lines.length do
    let comma := if i + 1 < lines.length then "," else ""
    IO.println ("  " ++ lines[i]! ++ comma)
  IO.println "]"
