# Lean ExactlyOnce model and conformance vectors

This folder holds the Lean 4 model behind the gateway conformance tests
in `gateway/tests/test_lean_exactly_once_conformance.py`, so the fixture
those tests consume has its full provenance in this repository.

## Contents

- `MyProofProject/ExactlyOnce.lean`: the model. A ledger of seen
  idempotency keys plus a debit count. It proves that a repeated key is a
  no-op (`authorize_repeat`) and that after any request sequence the
  debits equal the number of distinct keys accepted
  (`run_debits_eq_seen_card`).
- `conformance/GenVectors.lean`: the generator. It executes the model
  over a fixed set of key sequences and prints the conformance vectors
  (per-step accept flags, final debits, final seen set) as JSON.
- `gateway/tests/fixtures/lean_exactly_once_vectors.json` (in the gateway
  tree): the generated vectors, committed so the gateway test suite does
  not need a Lean toolchain.

The model proves properties of the model. The conformance tests are what
tie it to the gateway implementation: they replay every vector against
the real `IdempotencyService` and compare the per-step fresh-claim vs
replay behavior, the stored product response, the debit count in the
product ledger, and the stored record count. The claim covers the
idempotency claim layer only, in a single wallet and endpoint scope with
a fixed payload per key. Gateway-only behaviors (changed-payload
conflict, repeat-before-completion, wallet-scope split) are tested
separately in the same test file and are not model claims.

## Toolchain pin

Do not change the pin without checking that Mathlib has a matching tag:

- `lean-toolchain`: `leanprover/lean4:v4.37.0`
- Mathlib `rev = "v4.37.0"` in `lakefile.toml`

Lean stable 4.37.1 has no matching Mathlib tag; that mismatch is why the
pin is 4.37.0.

## Regenerate the vectors

Requires elan and a full Mathlib cache (several GB, one-time):

```bash
export PATH="$HOME/.elan/bin:$PATH"
cd verifier/lean-exactly-once
lake update
lake exe cache get
lake build
lake env lean --run conformance/GenVectors.lean \
  > ../../gateway/tests/fixtures/lean_exactly_once_vectors.json
```

The original proof project also contains Lean template files
(`Basic.lean`, a factorial smoke test) that are not part of this claim
and are not copied here; the root module in this folder imports only
`MyProofProject.ExactlyOnce`.
