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
`MyProofProject.ExactlyOnce` and `MyProofProject.ExactlyOnceV2`.

## v2: the governed invoke layer (permits, entries, receipts)

`MyProofProject/ExactlyOnceV2.lean` extends the model one layer up:
permit issuance, the governed invoke (accept / replay / deny), ledger
entries, and success receipts. Five theorems, all proved, no `sorry`:

- `entries_per_key_le_one` — at most one ledger entry per key;
- `entries_card_eq_seen_card` — entries are exactly the accepted keys;
- `no_charge_without_permit` — no entry exists under an unissued permit;
- `entries_per_permit_le_one` — at most one entry per permit;
- `receipts_eq_entries` — success receipts correspond one-to-one with
  entries.

`conformance/GenVectorsV2.lean` executes the v2 model over all
operation sequences up to length 2 over a 7-op alphabet (issues,
accepts, retries, a shared-permit race, a never-issued permit, a scope
mismatch) plus 10 longer scenarios, and prints `conformance/vectors_v2.json`
(67 vectors). `conformance/run_conformance_v2.py` replays every vector
against the gateway's real governed MCP invoke route (POST
/mcp/messages, tools/call) with real permits issued through POST
/v1/permits, and compares the per-step classification, dispatch counts,
ledger debits, success receipts, (key, permit) entry pairs, and
per-permit spent credits, all read from the product's own rows.
`conformance/test_gateway_conformance_v2.py` is a pytest wrapper for
the same harness. Verified result (Dec 21, 2026; re-verified Dec 23,
2026): the gateway matches the Lean v2 model on all 67 vectors.

Mapping: a permit's budget is exactly one call's price (2 credits), so
one success consumes it and further use is denied with
`permit_budget_exceeded`. The gateway also writes signed denial
receipts; the model's receipts are success receipts only, so denial
receipts are counted and reported, not compared.

Two classification divergences between the model and the gateway are
documented as probes in the runner (not vector failures) and written
up as open owner decisions in `DIVERGENCES.md`: a key denied under a
real permit and retried under a fresh permit (P1), and a key accepted
under one permit and retried under a different permit (P2). In both
probes the safety effect holds: no second dispatch, no second debit.

Regenerate and run the v2 conformance:

```bash
export PATH="$HOME/.elan/bin:$PATH"
cd verifier/lean-exactly-once
lake env lean --run conformance/GenVectorsV2.lean \
  > conformance/vectors_v2.json

export PATH="$HOME/.local/bin:$PATH"
uv run --directory <gateway checkout> --no-project --isolated \
  --python 3.12 --with-requirements requirements.txt \
  --with-editable '../sdk/python[verify]' \
  python conformance/run_conformance_v2.py
```

Expected: `PASS: gateway matches the Lean v2 model on every vector`.
