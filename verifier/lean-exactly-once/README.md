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

## v2: governed invoke (permits, entries, receipts)

- `MyProofProject/ExactlyOnceV2.lean`: the v2 model. It extends the v1
  state with issued permits as (permit id, scope) pairs, a consumed
  permit set, ledger entries and receipts as (key, permit, scope)
  triples, and a denial count. `invoke` replays a seen key under the
  same permit and scope with zero state change, denies a seen key
  under a different permit or scope (the permit is the payer),
  accepts under a valid unconsumed permit for the scope
  (consuming the permit, appending exactly one entry and one receipt),
  and otherwise denies, touching only the denial count. It proves, over
  any operation sequence: entries per key at most one and entries equal
  to the distinct accepted keys, no charge without a permit (every
  entry's permit was issued and stands consumed), permit single-use,
  receipts exactly equal to the entries, and denial cleanliness.
- `conformance/GenVectorsV2.lean`: the v2 generator. It executes the
  model over all operation sequences up to length 2 over a 7-operation
  alphabet (issues, accepts, retries, a shared-permit race, a
  never-issued permit, a scope mismatch) plus 12 longer scenarios
  (including two P2 shapes), and
  prints the vectors (per-step accepted/replayed/denied outcomes, final
  entries, receipts, and consumed permits) as JSON.
- `gateway/tests/fixtures/lean_exactly_once_vectors_v2.json` and
  `gateway/tests/test_lean_exactly_once_conformance_v2.py` (in the
  gateway tree): the 69 generated vectors and the test that replays
  them against the real governed invoke route (POST /mcp/messages with
  real permits from POST /v1/permits), comparing per-step classification
  and final product state (ledger debits, success receipts, (key,
  permit) entry pairs, per-permit spent credits), all read from the
  product's own rows.

Mapping: each vector runs under its own product-provisioned wallet
pair. Model scopes 1 and 2 map to two registered upstream tools; model
key n is sent as the client-chosen idempotency key "v2-key-<n>". A
permit's budget is exactly one call's price (2 credits), so one success
consumes it: the gateway's permit-consumed state is spent_credits
reaching max_credits, not a boolean flag.

Claim boundary for v2: the model is sequential and abstracts amounts to
the fixed per-call price. The gateway also writes signed denial
receipts; the model's receipts are success receipts only, so denial
receipts are not compared.

Divergence status (probes in the gateway test file): the gateway
binds an idempotency key to its first attempt under a real permit.
P2 is decided as policy (the permit is the payer): a key accepted
under one permit and retried under a different permit now denies in
the model exactly as the gateway errors `idempotency_key_reused`, and
the two P2 shapes are gated vectors. P1 still diverges: a key denied
under a real permit and retried under a fresh valid permit is
accepted by the model but errors `idempotency_key_reused` in the
gateway; it remains a probe, not a vector, for its own gateway-side
track. In both shapes the exactly-once safety effect holds: no
second dispatch, no second debit. A denial for a permit that does
not exist does not bind the key; the binding is created only by
denials under a real permit. Apart from the two P2 scenarios, each
key is bound to one fixed (permit, scope) pair and only retried
identically, so the P1 shape stays avoided by construction.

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

## Regenerate the v2 vectors

```bash
export PATH="$HOME/.elan/bin:$PATH"
cd verifier/lean-exactly-once
lake build
lake env lean --run conformance/GenVectorsV2.lean \
  > ../../gateway/tests/fixtures/lean_exactly_once_vectors_v2.json
```
