# Failure lab: independent read back

A receipt says what the gateway saw. `success` means a valid response reached
the gateway; `delivery_uncertain` means it cannot know. Neither proves the
downstream effect ([failure semantics](failure-semantics.md)). The read back
checks the effect from outside the gateway, the way a separate party with read
access to the system of record would, and records what it found next to each
receipt.

```bash
uv run --with-requirements requirements.txt --with-editable "../sdk/python[verify]" python -m failure_lab run \
  --test T03 --test T05 --test T15 --test T16 --readback --output data/readback
```

`--readback` runs after every gateway configuration of every selected
scenario. It never changes a scenario verdict, a charge, a receipt or a
ledger row. Its report is in each gateway configuration's `extra.readback`
in `results.json`. The code is [`failure_lab/readback.py`](../failure_lab/readback.py).

## What it reads, and what it does not

| Input | Source | Not from |
|---|---|---|
| What was asked for | The calling agent's own journal of each governed call (`Tenant.call_journal`) | The gateway |
| Which receipts | The same journal: the receipt id each call returned | The gateway's receipt tables |
| Each receipt | `GET /v1/receipts/{id}/portable`, signature checked by the lab's own verifier ([`failure_lab/verifier.py`](../failure_lab/verifier.py)) | The gateway's or the SDK's verification code |
| Binding | The receipt's signed `request_hash`, recomputed from the journal entry | Trust in the journal alone |
| What landed | `GET /refunds?operation_id=...` on the tool, behind the tool's own bearer credential | `/__lab/effects` or the control token |

`GET /refunds` is a route on the simulated tool itself
([`failure_lab/refund_tool.py`](../failure_lab/refund_tool.py)), not only in the
lab harness. It is read only. It never calls the tool body, it answers 503 while
the simulated downstream is down, and it leaves out the lab's grading fields
(`execution_ordinal`, `worker_pid`, `configuration`). `/__lab/effects` stays
ground truth for grading only: the ledger is read after every verdict is
decided.

## Verdicts

Two lookups are taken `settle_seconds` apart (0.25 by default). Disagreeing
lookups are `unverified`. Otherwise, for the refunds recorded for the receipt's
`operation_id`, the verdict is one of these. It is about the operation: a
refund row names no dispatch.

| Verdict | Rule |
|---|---|
| `effect_confirmed` | Exactly one refund, and amount, currency, customer and payment all match the signed arguments |
| `effect_absent` | No refund |
| `effect_mismatch` | Exactly one refund, and a compared field differs |
| `effect_duplicated` | More than one refund |
| `unverified` | The receipt signature, the `request_hash` binding or the lookup could not be established, or the call got no receipt back |

A journaled call that got no receipt back has nothing signed to bind it to. It is reported as its own `unverified` entry with `receipt_id: null`, and
`calls_without_receipt` counts them, so they are not left out of the totals.

Each entry also carries the lab verifier's `DOWNSTREAM_EXECUTION_ESTABLISHED`
claim, fed with this read as its independent observation, and
`agrees_with_receipt` for `success` and `failed_refunded` receipts. When more
than one receipt shares an operation, such as a failed attempt and its retry
in T04, the verdict cannot be pinned on one of them: `receipts_for_operation`
says how many, the read is not fed to the lab verifier (so that claim stays
`NOT_ESTABLISHED`), `agrees_with_receipt` is `null` and nothing is signed.

`grade` then applies the same rule to the effect ledger. `correct` is true or
false per decided verdict; `unverified` is counted separately and never
scored.

`correct` is not an accuracy figure. The lookup and the grading read the same
ledger with the same rule (`decide`), so a correct verdict shows the read back
found and bound the right rows, not that it would be right against an
independent source. The report says so in `grading.note`.

At the end of a run the terminal summary totals the verdicts over every
gateway configuration, the calls with no receipt, the grading counts and any
read back error (a failed lookup, or a check that raised).

## Signed resolutions

For a `delivery_uncertain` receipt that is the only receipt for its operation
and whose verdict is `effect_confirmed` or `effect_absent`, the checker signs a
[resolution-v0.1](../../spec/resolution-v0.1.md) record, `confirmed_success` or
`confirmed_not_delivered`, with its own Ed25519 key. The key is generated per
run and never written out; its public half is in the report as a key set. The
records form a chain per wallet from sequence 1, and each one is checked with
the SDK's `verify_resolution` against the gateway keys plus the checker key;
that result is in `resolution_verification`. The tests also confirm a record
is `UNKNOWN_KEY` against the gateway keys alone.

No record is signed when resolution-v0.1 cannot express the result:

* `effect_mismatch`, `effect_duplicated` and `unverified` have no outcome in
  the format;
* the format applies only to `delivery_uncertain` receipts, so a verdict about
  a `success` receipt (T15, T16) is reported but cannot be signed.

## What the spec does not cover yet

These are findings, not changes. The spec is normative, so any change starts
as an RFC.

1. `spec/resolution-v0.1.md` says the gateway signs a resolution. A record
   signed by a separate party is accepted by `verify_resolution` when its key
   is in the key set. The signed `kid` names the key, but no signed field says
   what role the resolver had, `issuer` is outside the signature, and the key
   set format has no field that ties a key to the gateway or to a checker.
   Telling the two apart depends on knowing which `kid` belongs to whom.
2. There is no signed way to say that a `success` receipt has no effect behind
   it. T15 and T16 produce exactly that, and the read back finds it, but the
   only signed format for a resolution excludes `success` receipts.
3. resolution-v0.1 cannot carry a mismatch or a duplicate. outcome-v1, from
   the [outcome pilot](outcome-pilot.md), has `confirmed_effect_mismatch` and
   no absence, and is signed by the gateway. That is a stated choice: the pilot
   says missing evidence never proves non-delivery. The read back reports
   `effect_absent` only for a terminal receipt read twice in a lab where every
   effect commits before a fault fires (see Limitations), which is why it can
   sign absence here and why that does not carry over to a live provider.

The outcome pilot already polls successful and uncertain gateway dispatches
against a provider, inside the gateway. It is not enabled in the lab
configurations. The read back differs in who runs it: a separate party with
its own key and its own read access, outside the gateway.

## Limitations

* In the lab, `GET /refunds` reads the same SQLite file as `/__lab/effects`. It
  is a separate, credential scoped API over the system of record, not a
  separate store. The read back's independence is in what it does not use,
  not in different data.
* The gateway's verification keys are read from the gateway under test
  (`/.well-known/trust-keys.json`) at check time and copied into the report.
  A real checker would pin them through a channel it trusts, as
  resolution-v0.1 requires.
* Only calls made through `GatewayAgent.submit` are journaled, so only their
  receipts are read back. T14's calls through a standard MCP client session
  are not; for T14 the report covers only its one compatibility call. T21's
  and T22's calls are made the same way and are not read back either, and
  T23 makes its gateway calls itself on three routes, so they are not read
  back.
* The lookup uses the tool's bearer credential, which in the lab is the same
  one the gateway holds. A real deployment would give the checker its own
  read only credential.
* `effect_absent` rests on a signed terminal receipt, the gateway's documented
  rule that it never redispatches, and two agreeing lookups. A request still
  on the wire that lands later would turn it wrong; the lab commits every
  effect before any injected fault fires, so it cannot produce that case.
* Arguments are bound to a receipt only through `request_hash`. A call whose
  hashed request includes fields the journal does not record (an `intent_id`,
  for example) is `unverified`, not guessed.
* Only the simulated refund tool is covered.
