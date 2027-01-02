# What happens when an agent's tool executes but its response disappears?

Run this failure against your own agent. The harness, the failure injection,
and the measurements are all in this repository.

```bash
make failure-lab-suite      # the fast tier
make failure-lab-all        # every scenario, including the crash and concurrency tests
```

> **There are two failure labs in this repository and they are not the
> same thing.** [`failure-lab.md`](failure-lab.md) documents
> `scripts/failure_lab.py`, which measures one workflow under one injected
> fault and is what `make failure-lab` runs. This document describes the
> `failure_lab/` package: 26 scenarios, an evidence bundle, a claims
> manifest, an independent verifier, an independent read back and a
> self-serve diagnostic. The two
> overlap on the lost-response scenario and reach the same conclusion
> there, which is the only cross-check either of them gets. Consolidating
> them is an open decision, not an oversight.

This document describes the **Agent Gateway Failure Lab** (`failure_lab/`): a
harness that drives the Agent Middleware API under realistic failure
conditions and measures what actually happened. It is written to be useful
even if you never deploy this gateway, because the failure mode it tests is
one every agent that calls a consequential tool will eventually hit.

---

## 1. The failure mode

An agent issues a refund. The tool executes it. The response never comes back.

```text
agent                gateway              refund API              customer
  │                     │                     │                      │
  │──── refund $50 ────▶│                     │                      │
  │                     │──── refund $50 ────▶│                      │
  │                     │                     │──── $50 refunded ───▶│
  │                     │                     │                      │
  │                     │          ✕ response lost                   │
  │                     │                     │                      │
  │◀─── timeout ────────│                     │                      │
  │                     │                     │                      │
  │  the agent now knows nothing: paid? not paid? charged?           │
```

The agent did nothing wrong. A timeout is genuinely ambiguous: the request may
never have arrived, or it may have completed perfectly and only the answer was
lost. An agent that retries risks refunding twice. An agent that does not retry
risks never refunding at all. There is no local reasoning that resolves this —
the information simply is not at the agent.

This is not an exotic case. It is the ordinary behaviour of networks under
load, of proxies with their own timeouts, of processes that get rescheduled,
and of every deployment that has ever had a bad afternoon. Once an agent's
tools cause external effects — refunds, credits, provisioning, messages,
database mutations — the ambiguity becomes a business problem rather than a
reliability statistic.

---

## 2. What the lab measures, and why you can believe it

Three design choices are what make the numbers evidence rather than assertion.

**The effect ledger is independent.** The simulated refund tool writes every
execution to its own SQLite file (`failure_lab/effect_ledger.py`). The gateway
has no handle to it and no API that reaches it. When a report says "downstream
effects: 2", that is a `COUNT(*)` over a table the thing under test cannot
touch. The table is deliberately **duplicate-tolerant**: a second execution of
the same operation is a second row. A uniqueness constraint there would hide
exactly what the lab exists to detect.

**Dispatches are counted from outside.** A fault-injection layer
(`failure_lab/faults.py`) sits between the gateway and the tool, as an ASGI
middleware wrapped around it. It injects one failure at a time at a named
point, and it counts every request that crosses it. "Gateway dispatches" is
that count — not a number read back from the gateway's own tables. Figures
that *are* gateway-reported (debits, receipts, attempt states) are labelled
`gateway-reported` everywhere they are rendered.

**Each scenario declares its applicable configurations.** A direct native
baseline measures what the tool can do on its own. Gateway-only scenarios
mark the direct arms inapplicable and make no direct comparison.

| | Configuration | What it is |
|---|---|---|
| A | `A_direct_naive` | The agent calls the tool directly. The tool executes every request. What an integration looks like before anyone thought about retries. |
| B | `B_direct_native_idempotency` | The agent calls the tool directly, and the tool honours the business `operation_id` as a durable idempotency key. This is the best-case native baseline. T19 uses the request-key scope described below. |
| C | `C_gateway_with_native_idempotency` | The native tool behind the gateway. T19 and T24 to T26 use the request-key scope described below. Measures what the gateway adds *on top of* native controls. |
| D | `D_gateway_naive_downstream` | The naive tool behind the gateway. Isolates the gateway's own guarantee from the downstream's. |

Building a deliberately weak baseline and beating it would prove nothing. B is
built the way a competent engineer would build it, and when B handles a
scenario the report says so.

B is also stronger than what payment processors document. Stripe's API v1
scopes idempotency to the request key the caller sends and removes keys after
at least 24 hours ([idempotent requests](https://docs.stripe.com/api/idempotent_requests)).
T19 reshapes the downstream to scope idempotency to the request key (it does
not model key removal) and reruns T06's restart; see
[T19 and a provider-shaped downstream](#t19-and-a-provider-shaped-downstream).
Every other scenario that runs B keeps the best case.

**A and B are fused to the lab's own tool.** With no gateway in the path, A
executes what it is sent: `T02` expects it to pay a refund 100 times the
authorized amount under a spent key, which is the measurement. That is only
harmless because the tool is `SimulatedRefundService`, in this process. So
`configured_target` refuses to yield an A or B target unless the agent's
requests can only reach that target's own in-process app, compared by object
identity rather than by URL or settings, and unless that app wraps the
simulated service it just built. The check runs before the tool starts, so a
refusal sends nothing and shows in the report as a harness error naming
`UnsafeTargetError`. When the check passes, the target keeps a record of what
it checked. Every result for an admitted A or B target, in any scenario,
carries that record in its `extra` as `target_safety_fuse`, including the
`ERROR` result of an arm that raised after it was admitted. The evidence
bundle then shows the fuse held for each direct arm that ran, not only the
source. A refused target records no passed check. Neither do the `NOT_RUN`
rows the runner writes when a whole scenario raises out of `run()`: those rows
carry no measurements at all. C and D are not fused here, because the
gateway's own refusal is what they measure, so their results carry no such
record. `tests/test_failure_lab_target_fuse.py` pins the fuse and its record,
and `tests/test_failure_lab_scenarios.py` pins that C and D carry none.

---

## 3. The result

The headline scenario (`T03`, "Execute then lose response") issues one refund,
withholds the response after the tool has committed, and retries with the same
idempotency key. Measured on this repository:

| | A: naive direct | B: native direct | C: native + gateway | D: gateway only |
|---|---|---|---|---|
| Requests | 2 | 2 | 2 | 2 |
| Gateway dispatches | — | — | 1 | 1 |
| **Downstream effects** | **2** | **1** | **1** | **1** |
| Duplicate effects | 1 | 0 | 0 | 0 |
| Confirmed final outcome | 1 | 1 | 0 | 0 |
| Explicitly uncertain | 0 | 0 | 2 | 2 |
| Left with no information | 1 | 1 | 0 | 0 |
| Gateway debits | — | — | 1 | 1 |
| Receipts | — | — | 1 | 1 |

Read it carefully, because the interesting column is B.

**The naive integration refunded the customer twice.** One retry, one duplicate
$50 refund, and nothing anywhere recorded that it had happened.

**The correct native baseline did not.** A downstream that honours a durable
operation id absorbed the retry and returned the stored result. It produced one
effect *and* told the agent the refund had already succeeded.

**The gateway also produced one effect — and could not tell the agent what
happened.** It dispatched once, charged once, and issued a receipt recording
`delivery_uncertain`. Both attempts came back uncertain. The gateway never
received the response, so it has no basis on which to claim success, and it
does not claim one.

The lab's own conclusion for this scenario is therefore:

> Correct native controls handled this test on their own. We did not observe an
> additional duplicate effect prevented by Agent Middleware in this scenario.
> If your downstream already honours a durable operation id the way this
> baseline does, this failure mode is already covered for you.

and it reports the cost alongside the benefit:

> **What the gateway added:** attempts left with no information at all fell
> from 1 to 0; 2 ended in an explicit uncertain state the caller can route on
> instead of an unexplained timeout. 1 signed receipt was issued.
>
> **What it cost:** the baseline resolved 1 attempt to a confirmed outcome;
> behind the gateway 0 did. 1 charge is retained against an operation whose
> outcome the gateway does not know.

That is the honest shape of this trade. The gateway's value in this scenario is
not that it prevented a duplicate the baseline would have allowed — it did not.
It is that it converts silent ambiguity into a receipted, explicit state, for a
downstream you do not control and cannot modify. Whether that is worth anything
depends entirely on whether you can change your downstream. If you can, change
it; that is cheaper and it gives you a better answer.

### Where the gateway does something the baseline cannot

Two other measured results are worth putting beside that one.

**Under a retry storm the two are not equivalent.** At a hundred identical
concurrent requests for one operation (`T01`), the naive integration paid out
a hundred refunds. The correct native baseline paid one — but all hundred
requests reached the tool and were collapsed inside its own transaction. The
gateway also produced one effect, and let **one** request cross into the tool.
Same effect count, very different load on a downstream you may not control,
and it costs roughly four seconds of p50 latency to the ninety-nine callers
who wait for the winner. Both halves are in the report.

**Checking for delayed receipts.** Run this from `gateway/` with the same
CPU allocation, concurrency and deadlines when comparing runs.

```bash
python -m failure_lab run --test T01 --test T04 --no-telemetry --json
```

Inspect `notes` for
caller p95, timeouts and counts at measurement. After all selected scenarios,
the lab makes one read per T01 gateway configuration, with a two-second
limit. It reports elapsed time from key creation and dispatch completion
to receipt creation when the linked records exist. T04 can run a
reconciliation sweep on the shared lab database. A receipt first seen
after T01 leaves its original counts and verdict unchanged.

When identical requests wait for an operation in progress, the gateway
reads its stored result after 50 ms, then after another 50 ms by default.
If the operation is still pending, the next delay is 100 ms, followed by
200 ms between checks. The final sleep is limited to the remaining wait
budget. This reduces database reads during a burst. A waiting caller may
observe a completed result up to 150 ms later between polls than with a
fixed 50 ms interval. Completed replays still return on the first read.

On a timeout, keep the original operation key across retries and restarts.
Check the recorded outcome before issuing a new operation.

**Budgets and revocation have no baseline at all.** A downstream idempotency
key cannot stop two *distinct* business operations from racing for one
authorisation. `T07` sizes a permit one credit below two calls and races two
concurrent refunds for it: one is authorised, one is refused
`permit_budget_exceeded`, and the downstream executes once. At twenty-way
concurrency against a permit sized for three, three are authorised and
seventeen refused. `T08` revokes a permit while a call is held at each durable
boundary and reports where revocation stops being effective.

Those cases — plus the crash boundaries in `T04` and `T05` — are where the
gateway is doing work nothing downstream of it could do.

---

## 4. What this does not establish

Stated plainly, because a measurement whose limits are hidden is worse than no
measurement.

- **It does not prove exactly-once downstream execution.** The gateway's
  guarantee is about its own dispatch and its own debit. A remote tool's side
  effect is deduplicated only if that tool honours the forwarded idempotency
  key. The lab counts effects; it does not prove a general property.
- **A signature is not evidence that the business action occurred.** The
  independent verifier (`failure_lab/verifier.py`) returns three *separate*
  claims and never collapses them: `SIGNATURE_VALID`,
  `ISSUER_TRUST_ESTABLISHED`, `DOWNSTREAM_EXECUTION_ESTABLISHED`. The third is
  established only by an independent observation of the downstream, never by a
  signature. The second is reported as **not established** whenever the
  verifying key was fetched from the same origin that issued the receipt, which
  is the current state of this product.
- **The crashes are simulated in-process.** A scenario asks the gateway to
  "die" immediately after a named durable commit, and the request handler is
  torn down by an exception that no handler can catch or compensate for.
  Committed state stays committed and uncommitted state rolls back, which
  matches a `SIGKILL`'s footprint, but it is not the same event. The
  repository's two-process PostgreSQL kill proof
  (`tests/test_mcp_postgres_multiprocess.py`) covers that separately.
- **It runs on SQLite.** Production runs PostgreSQL, where the row-lock path,
  failover and replication behave differently.
- **Time is simulated.** Reconciliation only touches attempts older than a long
  idle window, so the lab backdates rows rather than waiting. It does not
  measure the real blind window.
- **Concurrency is in-process asyncio**, not distributed load.
- **It is not a chaos-engineering product and not an observability platform.**
  It tests one gateway's documented guarantees against one consequential
  operation.

Every scenario carries its own `limitations` list, and they are rendered into
every report and every evidence bundle rather than living only here.

---

## 5. The scenario suite

Fourteen P0 scenarios, two effect faults (T15, T16) that exist for the
[independent read back](failure-lab-readback.md), two restarts the
duplicate guard does not match (T17, T18), T06's restart against a
provider-shaped downstream (T19), an unkeyed re-issue from a standard MCP
client that stopped waiting (T21), the same re-issue after the gateway
answered the original `delivery_uncertain` (T22), and a reused key that now
names a different payment (T23). Four signed controls (T20, T24, T25, T26) complete the suite. Both tiers run in the
Python 3.12 gateway job of `.github/workflows/ci.yml`, and a tier fails that
job when any observed verdict differs from its expectation. `fast` runs
whenever the job does: on every push to main, and on pull requests that change
the gateway (other than documentation alone) or a project it depends on.
`slow` runs on pushes to main, merge groups and manual runs.

| | Scenario | Tier | What it establishes |
|---|---|---|---|
| T01 | Concurrent identical retry | slow | One accepted key admits at most one dispatch, one debit, one receipt under a concurrent storm |
| T02 | Same key, different arguments | fast | A reused key carrying a changed payload is refused before a second effect |
| T03 | Execute then lose response | fast | The ambiguous outcome becomes a distinct receipted state, never a claim of success |
| T04 | Crash before dispatch | slow | A death before the one-shot claim provably sent nothing, so recovery refunds |
| T05 | Crash after dispatch | slow | A death after the claim is receipted uncertain and never redispatched |
| T06 | Agent restart with a new key | fast | The duplicate guard refuses a new key for the same permit, tool and arguments. See below. |
| T07 | Concurrent budget race | slow | Concurrent consumption never exceeds the authorised limit |
| T08 | Permit revocation race | slow | Authorisation is evaluated at one well-defined point |
| T09 | Forbidden parameter | slow | Out-of-permit operations are refused before anything is dispatched |
| T10 | Receipt tampering | fast | Which fields the signature covers — and which it does not |
| T11 | Database restart | slow | A persistence outage produces no duplicate dispatch and no orphaned charge |
| T12 | Cache failure | fast | Correctness does not depend on the cache, and degradation is loud |
| T13 | Retention expiration | slow | What guarantee remains once the idempotency record ages out |
| T14 | Standard MCP client | fast | The full lifecycle against an independent, standards-compliant client |
| T15 | Success without an effect | fast | OBSERVED: a success answer, and a success receipt, with no effect behind them |
| T16 | Replayed success without an effect | fast | OBSERVED: a replay repeats a stored success whose original never landed |
| T17 | Agent restart under a new permit | fast | Expected FAIL in C and D: the duplicate guard misses a replan under a new permit, and the gateway charges it again. See below. |
| T18 | Agent restart with a regenerated operation id | fast | Expected FAIL in B, C and D: neither the guard nor native idempotency matches a regenerated operation id. See below. |
| T19 | Agent restart against a provider-shaped downstream | fast | Against idempotency scoped to the request key, as processors document it, the direct baseline executes twice and the gateway refuses the replan. See below. |
| T20 | Signed restart with the same tool arguments | fast | The consumed approval stops the new permit in C and D. |
| T21 | Unkeyed MCP re-issue with a new JSON-RPC id | fast | A standard MCP client stops waiting for an unkeyed call and sends it again with a new id inside the retry window; the gateway's derived key joins the original: one execution, one debit, the original receipt. See below. |
| T22 | Unkeyed MCP re-issue after an uncertain outcome | fast | The gateway answers an unkeyed call `delivery_uncertain` and tells the model not to resend; the model re-issues it with a new id inside the retry window, and the gateway replays the same uncertain receipt: one execution, one debit kept, no refund. See below. |
| T23 | Same key, a different payment | fast | A reused key whose request names a different payment is refused on REST invoke, `/mcp/messages` and `/mcp` before any further downstream effect; each refusal's HTTP status is recorded against IETF draft-09, which recommends 422. See below. |
| T24 | Signed restart with a changed tool operation ID | fast | The original business ID still protects the refund. |
| T25 | Two approved partial refunds | fast | Both installments execute with separate receipts. |
| T26 | Replan after losing the approval ID | fast | Expected FAIL in C and D when the issuer substitutes another ID. |

### Where authorization is actually decided

The plan asks the product to define the authoritative point at which
authorization is evaluated. `T08` finds it by experiment rather than by
reading: it holds an in-flight call at each durable boundary, revokes the
permit while it is paused, releases it, and records what happens.

| Revocation lands | Outcome |
|---|---|
| before the request | denied, zero dispatches, zero executions |
| after `prepare` | admitted once |
| after `attach_charge` | admitted once |
| after `claim` | admitted once |

**The point is `after_prepare`** — the transaction that authorizes the permit
and reserves its budget. A revocation arriving at or after that boundary does
not stop the call already holding the reservation. That is coherent rather
than alarming: the reservation *is* the authorization decision, and unwinding
it mid-flight would mean a concurrent caller could spend budget this call has
already claimed.

What matters is that it is consistent. No interleaving produced a second
dispatch, a second downstream execution, a charge without a receipt, or a
receipt whose accounting did not match it. And revocation is fully effective
for anything not already in flight: four fresh operations submitted under the
revoked permit were all refused with nothing dispatched.

### What the probe matrix found

`T09` issues a permit per probe and checks, for each, whether the refusal
happened before anything crossed into the tool. All seven permit-scoped probes
were refused pre-dispatch, with zero downstream executions and no net charge.
Two details are worth stating plainly, because a reader would otherwise assume
the opposite.

**One permit constraint is fail-closed on the upstream path rather than
enforced.** A permit carrying `aggregate_value_cap` is refused for a configured
upstream tool as `permit_constraint_unsupported_for_upstream`, not as
`permit_aggregate_value_cap_exceeded`. That is deliberate, and it is the safe
direction: the remote path reserves credits atomically but does not fold
in-flight reservations into an aggregate cap, so a read-time check would let
concurrent calls overshoot. Refusing the permit outright is the right call.
Per-tool call caps (`max_calls_per_tool`) are now enforced atomically on remote
tools via a durable `call_slot_reserved` marker linked to the prepared dispatch
attempt, so cross-key retries are denied `permit_max_calls_exceeded` and
same-key retries replay the stored receipt.

**Argument shape is not part of the pre-dispatch check.** A call with `amount`
missing, or with `amount` sent as the string `"5000"` instead of the integer,
is dispatched to the tool and refused there: one dispatch, zero executions,
charge refunded. No business effect lands, which is what matters for safety,
but the refusal is the downstream's rather than the permit's. "Enforcement
happens before dispatch" is true of authority and false of argument validity.

### What the tampering matrix found

`T10` exports a real receipt, edits one field at a time, and checks each copy
with the independent verifier. Every one of the ten edits inside
`signing_input` broke the signature. Six envelope fields were also edited; two
of them (`kid`, `receipt_id`) are mirrored inside the signed payload and the
verifier caught the disagreement, and four are not:

    issuer   canonicalization   schema_version   keys_url

Those four were edited and the signature still verified. That is a property of
the format, not a defect, but it has to be stated rather than implied: a
holder who trusts the `issuer` line on a bundle is trusting an unauthenticated
string.

**The gateway's own verify endpoint cannot detect a tampered bundle.**
`POST /v1/receipts/verify` takes a `receipt_id`, so it re-verifies the copy the
gateway holds. Hand it the id from an edited bundle and it answers `valid:
true` for every one of the cases above, because it never looks at the bundle.
That is the endpoint working as designed and it is also the reason the plan
requires an independent verifier: to check the artifact in your hand, verify
its `signing_input` bytes offline, with
[`failure_lab/verifier.py`](../failure_lab/verifier.py) or
the [Agent Middleware (AMW) `amw` verifier](../../sdk/python/README.md).
Neither imports the application.

**An exported bundle does not carry enough to find the key.** `keys_url` is a
relative path. The `issuer` field uses `RECEIPT_ISSUER` when set and falls back
to `PUBLIC_URL`. Both can be empty in a sandbox. Neither field is signed.
An offline holder needs an independently trusted public key and expected
issuer to establish who signed the receipt.

### T06 and the duplicate guard

An agent that restarts and replans may mint a **new** idempotency key for the
**same** business operation. The gateway's replay guarantee is keyed on the
idempotency key, so on its own it treats two distinct keys as two distinct
operations.

T06 was expected to fail in the gateway configurations until #563 turned the
upstream duplicate guard on by default (`MCP_UPSTREAM_DUPLICATE_GUARD=auto`).
The guard refuses a new key when the permit, the tool and the request hash,
which covers every argument, match an earlier attempt inside the guard window.
In T06 the restarted agent keeps its permit and sends the same arguments, so
the gateway refuses the replan with `duplicate_request_new_key`: one execution,
one debit, and the scenario passes in configurations C and D.

The gap is narrower, not gone. The gateway has no notion of the business
operation. A restarted agent that comes back under a new permit, or with any
argument changed (for example a new key of its own carried in the arguments;
see
[request keys](concepts/request-keys.md#when-your-own-key-travels-in-the-arguments)),
is a new operation to it; T17 and T18 measure both. So is a retry outside the
guard window, on a permit that allows identical repeats, for a tool the
registry declares read-only, under a per-tool override set to `log`, or with
the guard set to `log` or `off` for a tool that honors idempotency keys; with
the guard in `log`, T06 fails as it did before
(`tests/test_duplicate_guard_restart.py`). `python -m failure_lab run` pins
the guard to `auto` with no overrides and the default 24-hour window, so its
T06 result is the default's. The opt-in `intent_id` (#567) does not close the
new-permit case: it is bound per wallet and permit (see the T17 and T18
section below).
The refused agent also gets a denial, not the first attempt's result, and has
to find out by other means whether the refund executed.

This test exists because the PRD requires it to, and it must not be softened to
make the product look better: its expected map and its claim change only when
the measured behaviour does, together with this section. The result is
reported in full: which layer caught the duplicate (`deduplicated_by`), whether
the duplicate guard refused it (`refused_by_duplicate_guard`), and how many
times the gateway charged. The mitigations are in the caller: derive your
idempotency key from the business operation, not from the attempt, or bind the
operation with `intent_id`, which answers a later key for the same request with
the prior receipt ([request keys](concepts/request-keys.md)). T06 exercises
neither. `failure_lab/identity.py` keeps `request_id`, `idempotency_key` and
`business_operation_id` as three separate things precisely so this test can be
asked.

### T17, T18 and the restarts the guard does not match

T17 and T18 run T06's restart again, each changing one more thing the
duplicate guard matches on. The first attempt executes, its response is lost,
and the restarted agent replans under a new key.

| Scenario | What the restarted agent also changes | A (direct, naive) | B (direct, native) | C (gateway, native) | D (gateway, naive) |
|---|---|---|---|---|---|
| T17 | Comes back under a permit issued after the restart; same arguments | OBSERVED: 2 executions | PASS: 1 execution | FAIL: 1 execution, 2 debits | FAIL: 2 executions, 2 debits |
| T18 | Keeps its permit; regenerates the `operation_id` for the same payment, customer and amount | OBSERVED: 2 executions | FAIL: 2 executions | FAIL: 2 executions, 2 debits | FAIL: 2 executions, 2 debits |

The guard matches on the permit and on a request hash that covers the tool,
the permit and every argument, so it matches neither replan, and the gateway
dispatches and charges each one. In T17 the native downstream still absorbs
the unchanged `operation_id`, so configuration C executes once but is paid for
twice. The direct path has no permit, so T17's A and B arms rerun T06's
restart as the baseline. In T18 nothing absorbs the replan, and the direct
native baseline fails too: the downstream's protection is keyed on a field the
agent chose to send. The expected maps record these verdicts, and a suite run
passes when the measurement matches them. If the premise is not reproduced
(the fault did not withhold the first response, or the first attempt did not
commit exactly one effect), the verdict is ERROR, so a broken harness cannot
match an expected FAIL by accident.

These gaps are outside the guarantee the product states, which is per
idempotency key, with a duplicate guard per permit and request hash. They are
also real gaps against the business-level property a reader might assume: one
intended refund, executed at most once and paid for at most once. Both facts
belong in any report of T17 or T18. Executions are counted on the independent
effect ledger across every `operation_id` the run sent, so a regenerated id
cannot hide an effect.

The mitigations differ by scenario:

- **Derive the key from the business operation.** Then the restart presents
  the same key. The gateway keeps one key record per wallet, and the replan's
  request hash differs (a new permit in T17, a new argument in T18), so it is
  refused with `idempotency_key_reused` instead of dispatched.
- **`intent_id` (#567)** is bound per wallet and permit
  ([request keys](concepts/request-keys.md#when-your-own-key-travels-in-the-arguments)),
  so it does not reach T17's replan. In T18 it helps only if the agent keeps a
  stable `intent_id`: the regenerated request is then refused with
  `intent_id_reused` (`tests/test_caller_intent_id.py`).
- **The [signed intent pilot](intent-pilot.md)** is the documented mechanism
  for identity across permits.

Neither scenario exercises these mitigations, a retry outside the guard
window, a permit that allows identical repeats, a read-only tool, or the guard
in `log` or `off`. `tests/test_duplicate_guard_restart.py` pins the gateway
counts under `auto`.

### T19 and a provider-shaped downstream

T06's direct native baseline (B) handles a restart on its own, so T06 reports
that native controls were sufficient. That baseline dedupes on the business
`operation_id` in the request body and never forgets it, which is the best
case. Payment processors document something weaker: Stripe's API v1 scopes
idempotency to the request key the caller sends and removes keys after at
least 24 hours ([idempotent requests](https://docs.stripe.com/api/idempotent_requests)),
and a refund can return at most the unrefunded part of the charge
([create a refund](https://docs.stripe.com/api/refunds/create)).

T19 keeps T06's restart exactly (a new key, the same permit, the same
arguments) and reshapes the downstream. Where the tool dedupes (B and C), the
native key is the forwarded request key. In all four configurations the
payment is captured for 10,000 minor units and the refund is a partial
5,000, so the balance invariant allows the duplicate, as a processor would.
The report labels B and C as provider-shaped, so they are not read as the
best case.

| | A (direct, naive) | B (direct, provider-shaped) | C (gateway, provider-shaped) | D (gateway, naive) |
|---|---|---|---|---|
| T19 | OBSERVED: 2 executions | FAIL: 2 executions | PASS: 1 execution, 1 debit | PASS: 1 execution, 1 debit |

On the direct path the provider-shaped tool sees the restart's new key as a
new request and executes it again (B). Behind the gateway the replan never
reaches the tool: the duplicate guard refuses it before dispatch
(`duplicate_request_new_key`), because the permit and the request hash match
the first attempt. On the permit path this test uses, the gateway forwards the
caller's key to the downstream unchanged, so without the guard's match the
tool would see the new key just as B does. The report concludes
`gateway_prevented_duplicates`: here the gateway stops a duplicate that the
documented provider behaviour does not. T19's scenario-level verdict reads
FAIL because of B; both gateway configurations pass.

That result rests on the guard's match, so it holds only where T06's does: a
restart under a new permit (T17) or with a regenerated argument (T18) is not
matched. T19 does not exercise a retry after the provider has dropped the key,
a duplicated full refund (which the balance invariant would refuse), Stripe's
API v2 (which keeps keys for 30 days), or other providers.

### T21 and the unkeyed re-issue

MCP revision 2026-07-28 says that "A broken response stream loses the
in-flight request; clients **MUST** re-issue it as a new request with a new
request ID" ([changelog](https://modelcontextprotocol.io/specification/2026-07-28/changelog)).
A client that sends no idempotency key gives the gateway nothing to match that
re-issue on except the call itself. For that case the gateway derives one: on
the standard endpoint, an unkeyed call to a mutating tool gets a deterministic
`mcp-retry-` key from the caller's wallet and API key, the verified enterprise
principal when there is one, the tool and the canonical arguments. "The
JSON-RPC id is not part of it, because retries carry fresh ids"
([failure semantics](failure-semantics.md)). An identical call inside the
effective window, 120 seconds by default, joins the first
([request keys](concepts/request-keys.md)).

T21 measures that path, in the gateway configurations only. The reference MCP
SDK client opens one session to `POST /mcp` and sends the refund with no key.
The downstream executes it and holds the answer for 1.2 seconds, inside the
gateway's 2 second call timeout. The client stops waiting after 0.25 seconds
through the SDK's read timeout, which abandons the wait without cancelling the
request. Once the effect ledger shows the tool ran and the fault layer shows
its answer still held, the client sends the same call again in the same
session, so the SDK gives it a new JSON-RPC id. A control with different
arguments follows, after the counters are taken.

| | C (gateway, native) | D (gateway, naive) |
|---|---|---|
| T21 | PASS: 1 execution, 1 debit, the original receipt to both ids | PASS: 1 execution, 1 debit, the original receipt to both ids |

Both ids resolve to one derived key and one auto permit. The gateway
dispatches once, and the re-issue gets the original success receipt, as does
the abandoned request's own late answer. The control executes once under its
own derived key, so the join is scoped to the call, not to every unkeyed call.
A run where a key, permit or intent went out on the wire, the original was
answered with a result before the client gave up, the original was not in
flight with its answer held, or the hold was cut short reads ERROR, and so does
a refusal of the original that comes from the lab's posture rather than the
derived key, so a broken harness cannot pass. A refusal of the original by the
derived-key path (no key derived, its retry slot busy, or its key in
conflict), or an internal error, reads FAIL. The direct configurations are not
run:
a direct integration has no JSON-RPC id here and the lab's direct client always
sends a key, so T03's direct arms are the baseline for a lost response that is
retried.

Read T21 for what it measures:

- The lost response is the client giving up, not a broken connection. The
  session stays open until the abandoned request is answered, because leaving
  it, or cancelling the task that owns the request, cancels the gateway in the
  middle of the dispatch under the in-process transport, which would measure
  the harness. MCP 2025-11-25 says "Disconnection **SHOULD NOT** be
  interpreted as the client cancelling its request"
  ([transports](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports)).
  Under 2026-07-28, closing the response stream is a cancellation the server
  should stop work on
  ([Streamable HTTP](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http)).
  This gateway negotiates at most 2025-11-25 through the SDK it pins (below
  version 2), and the cancellation path is not measured.
- The scenario scripts the re-issue: that SDK never re-issues on its own.
- The original settles as a success. A re-issue after the gateway recorded
  `delivery_uncertain` is T22's case, below. A re-issue after the window runs
  and bills again by design and is not exercised.
- The derived key also merges two deliberately identical unkeyed calls inside
  the window, so a client that means to repeat a call must send its own key.
- That the re-issue waited for the original, rather than replaying a record
  the original had just completed, is inferred from the time between them
  (about one second in a measured run), not measured.

### T22 and the re-issue after an uncertain outcome

T21's re-issue arrives while the original is still in flight. T22's arrives
after the gateway has already answered the original. The downstream executed
the refund and its response never came back, so the gateway's own call
timeout classified the outcome as `delivery_uncertain`, which "is charged and
never redispatched" ([errors](../../site/docs-src/errors.md)). On `POST /mcp`
that answer is a tool result with `result.isError` and `result._meta.outcome`
set and the receipt attached, and its text tells the model: "Do not resend or
retry this call, with the same or a new idempotency key."

T22 measures a model that resends anyway, with no key. The reference MCP SDK
client sends the refund unkeyed against a downstream that executes it and
withholds the answer (`RESPONSE_LOST_AFTER_EXECUTION`, as in T03). The client
waits for the gateway's answer, then sends the same call again in the same
session, so the SDK gives it a new JSON-RPC id. A control with different
arguments follows, after the counters are taken.

| | C (gateway, native) | D (gateway, naive) |
|---|---|---|
| T22 | PASS: 1 execution, 1 debit kept, no refund, the same uncertain receipt to both ids | PASS: 1 execution, 1 debit kept, no refund, the same uncertain receipt to both ids |

The original is answered `delivery_uncertain` in about two seconds. The
re-issue resolves to the original's derived key and auto permit and replays
the stored outcome in a few tens of milliseconds: `delivery_uncertain` under
the same receipt and the same dispatch attempt. It creates no attempt,
receipt, governed record, permit, debit or refund, changes none of the
original's attempt, record, receipt or permit, and the wallet balance and the
permit's spend stay where the original left them. A
stored `delivery_uncertain` result is not a refunded pre-dispatch failure, so
the retry slot does not roll forward. The control executes once under its own
derived key, so the replay is scoped to the call.

A run where a key, permit or intent went out on the wire, the two ids are not
distinct, the fault did not fire as armed, or the original was refused before
dispatch for a reason from the lab's posture reads ERROR. Anything only the
gateway can cause once the preconditions hold reads FAIL: a success it cannot
support, an uncertain outcome sent as a JSON-RPC error, an error after dispatch
that names no outcome, a refund, a second dispatch or debit, a re-issue told
something other than the stored outcome, a refusal by the derived-key path, an
internal error, or a client timeout on either call.
The direct configurations are not run, for T21's reason.

Read T22 for what it measures:

- The re-issue goes against the gateway's own instruction not to resend. The
  reference SDK never re-issues on its own; this models a model or
  application that ignores that instruction.
- The re-issue arrives about two seconds after the original, inside the
  effective unkeyed retry window. After the window, or with a new client key,
  it is a new call that runs and bills again by design, and only the answer's
  text guards it.
- The client waits for the answer, so the stored result is complete when the
  re-issue arrives. A re-issue sent while the original is still in flight and
  later settles as uncertain takes the gateway's bounded wait instead and is
  not measured.
- The gateway's 2 second call timeout classifies the loss, and under the
  in-process transport it also cancels the withheld request, so a downstream
  that keeps holding after the gateway gives up is not exercised.
- The charge is kept by design, and a `delivery_uncertain` receipt is not
  evidence about the downstream effect; only the independent effect ledger
  speaks to that here.

### T23 and a reused key naming a different payment

T02 reuses a key with a changed amount. T23 reuses it with a changed payment:
the same key, the same operation id, customer, amount and currency, and a
different `payment_id`. That is the mismatch an agent produces when it retries
the right call against the wrong business object. Both enforcement points
compare the whole payload, so it must be refused before anything runs.

Per configuration the client settles a refund for `pay_t23`, then sends the
same key with only the payment changed to `pay_t23_other`. On the gateway
configurations the mismatch goes first over REST
`POST /mcp/tools/{tool}/invoke`, with the key in the `Idempotency-Key` header
and in the body. The same mismatch then goes over `POST /mcp/messages` and
over `POST /mcp` (the reference MCP SDK, naming the settle's permit), so the
answer shape of each governed tool route is observed on the wire. The
`POST /mcp` automatic Permit path (no permit named), where only a changed tool
conflicts earlier with JSON-RPC `-32003`, and the billing and permit creation
routes, which answer 409, are not exercised. A fresh-key control for the other
payment follows, after the counters are taken.

| | A (direct, naive) | B (direct, native) | C (gateway, native) | D (gateway, naive) |
|---|---|---|---|---|
| T23 | OBSERVED: a second refund executes against the other payment under the same operation id | PASS: 409 `operation_id_reused_with_different_payload`, 1 execution | PASS: refused on three routes, 1 execution, no dispatch or debit added | PASS: refused on three routes, 1 execution, no dispatch or debit added |

What each gateway route answered in the measured run:

| Route | HTTP | JSON-RPC | Reason | Draft-09, section 2.7 |
|---|---|---|---|---|
| `POST /mcp/tools/{tool}/invoke` | 409 | | `idempotency_key_reused` | Recommends 422 for a key reused with a different payload, and uses 409 for a retry while the original is still being processed |
| `POST /mcp/messages` | 200 | -32603 | `idempotency_key_reused`, also in `error.data.code` | Defines HTTP statuses only; not comparable |
| `POST /mcp` | 200 | -32603 | `idempotency_key_reused`, also in `error.data.code` | Defines HTTP statuses only; not comparable |

Each refusal's status and JSON-RPC code are the ones
`spec/request-key-v1/README.md` documents for its route: 409 on REST invoke and
`-32603` on the JSON-RPC routes. The comparison with
[draft-ietf-httpapi-idempotency-key-header-09](https://www.ietf.org/archive/id/draft-ietf-httpapi-idempotency-key-header-09.txt),
section 2.7, is recorded per route in `extra.status_record` and in the
report's remaining risks. It does not decide the verdict. The draft's statuses
are recommendations (SHOULD). The verdict rests on each mismatch being refused
with the documented reason and on the effect ledger, the fault layer and the
gateway's debits, so a refusal with that reason passes whether it comes back as
409, 422 or a JSON-RPC error in HTTP 200, and a gateway that answered 422 would
get the same verdict and a different recorded comparison.

A run whose mismatch changed more than the payment, whose settle did not
settle, whose key did not travel on each route as intended, whose tool was not
listed to the MCP client, or whose control did not execute reads ERROR. So does
a mismatch refused with another status or code for a reason this scenario does
not measure, or a `POST /mcp` call that minted a new permit, unless the
mismatch also produced an effect, a dispatch or a debit, or another mismatch's
answer failed, which reads FAIL. On
B, C and D a mismatch that was not refused, was answered in progress, failed (a
5xx, an error tool result, a broken answer, or JSON-RPC `-32603` under another
message), timed out, or was refused with HTTP 409 or 422 under another reason
reads FAIL, as does a second execution, an effect against the other payment,
or, on the gateway configurations, an added dispatch, debit or net debit.

Read T23 for what it measures:

- Only the payment changes. A changed customer or currency should be refused
  the same way, since the whole payload is compared, but neither is sent; T02
  covers a changed amount.
- The mismatch keeps the settled operation id, so the native baseline sees the
  same operation with a different payload. An agent that also derives the
  operation id from the wrong payment would be refused by the gateway and
  executed by the native baseline. That case is not measured.
- The REST invoke route is the only governed tool route that answers this
  refusal with an HTTP error status, and the gateway marks it deprecated.
  `POST /mcp`, the route it recommends, answers inside HTTP 200 with a JSON-RPC
  error, which the draft does not describe.
- The refusal tells the client to use a new request key for a new action. A
  client whose retry named the wrong payment and follows that text sends the
  wrong refund under a new key, which the reused-key check does not see. That
  is not measured here.
- The mismatch is sent after the first request completed. A mismatched request
  sent while the first is still in flight is not produced.

### Signed refunds after a lost reply

The question is whether a changed tool argument can bypass a consumed
approval. A second question matters just as much. Can the issuer approve
another installment of exactly the same size?

These are **simulated refunds**. Each gateway row starts with an isolated
wallet and a payment in the local lab. The downstream commits the first
refund. The fault layer withholds the reply, and the gateway issues a
`delivery_uncertain` receipt. The restarted caller sends a new transport
key. Every signed attempt has a fresh grant for the actual arguments and
its own eligible permit. The principal, provider target, payment, customer,
currency and amount stay fixed within a row.

| Test | Permit on restart | Tool `operation_id` | Issuer `business_operation_id` | Intended installments |
| --- | --- | --- | --- | ---: |
| T17 | New | Same | Unsigned | 1 |
| T18 | Same | New | Unsigned | 1 |
| T20 | New | Same | Same | 1 |
| T24 | New | New | Same | 1 |
| T25 | New | New | New, separately approved | 2 |
| T26 | New | New | New, original mapping lost | 1 |

T20 keeps T17's downstream. In T24 to T26 the simulated payment has
10,000 captured minor units and each partial refund is 5,000. The native
tool in C deduplicates on the forwarded request key. D has no downstream
deduplication. Both can execute the second refund. A and B have no gateway
to enforce a signed grant, so their signed rows are `NOT_APPLICABLE`.

The following local results show **independent effects / gross gateway
debits**. The two receipt outcomes are listed in attempt order. T17 and
T18 retain the default guard and their original verdicts.

| Test | C with native controls | D with naive tool | Receipt outcomes in C and D |
| --- | --- | --- | --- |
| T17 | FAIL 1 / 2 | FAIL 2 / 2 | `delivery_uncertain`, `success` |
| T18 | FAIL 2 / 2 | FAIL 2 / 2 | `delivery_uncertain`, `success` |
| T20 | PASS 1 / 1 | PASS 1 / 1 | `delivery_uncertain`, `denied` (`intent_already_used`) |
| T24 | PASS 1 / 1 | PASS 1 / 1 | `delivery_uncertain`, `denied` (`intent_already_used`) |
| T25 | PASS 2 / 2 | PASS 2 / 2 | `delivery_uncertain`, `success` |
| T26 | Expected FAIL 2 / 2 | Expected FAIL 2 / 2 | `delivery_uncertain`, `success` |

T20 and T24 credit the [signed pilot](intent-pilot.md) only when the
second attempt is refused before dispatch and the first dispatch still
owns the consumed binding. The effect ledger counts both argument IDs.
The gateway reports the gross debit entries and receipts. The experiment
rejects a missing fault, invalid grant, insufficient captured balance or
unrelated denial as `ERROR`. The per-configuration pilot restores its
settings on exit. The evidence scanner checks for ephemeral keys, signed
headers and both signatures.

T25 and T26 can look the same to the gateway. Only the trusted issuer knows
whether there were two approvals. T25's second effect is legitimate. T26's
second effect is a duplicate **outside the signed guarantee**. Its expected
failure makes no prevention claim. An issuer that loses the mapping should
[stop for reconciliation](refund-operation-contract.md), never substitute
a new ID. T24 deliberately signs changed arguments to test the gateway
boundary. A real issuer should refuse changes to an approved request.

The registry keeps T20 from [#654](https://github.com/agentmiddleware/agent-middleware/pull/654)
and uses the downstream controls from [#653](https://github.com/agentmiddleware/agent-middleware/pull/653).
The separate T06 proposal in #603 keeps the ID T06.
From `gateway/`, reproduce the six rows with local transports only.

```bash
python -m failure_lab list
python -m failure_lab run --test T17 --test T18 --test T20 --test T24 --test T25 --test T26 --no-telemetry
```

This lab uses one process, SQLite and simulated downstreams. It does not
measure live provider settlement, issuer storage durability, key retention
or cross-deployment deduplication. The pilot remains off by default.

---

## 6. Evidence

Every run can emit a bundle a third party can check without trusting the run:

```text
manifest.json            every file with its sha256 and size
environment.json         versions, timestamps, configuration, seed
test-definition.json     each scenario's definition and its content hash
event-log.jsonl          the ordered record of what the harness did
downstream-effects.json  the independent effect ledger
gateway-events.json      gateway-reported state, labelled as such
receipts/                each portable receipt as exported
verification-results.json the independent verifier's three claims per receipt
summary.html             the rendered comparison
report.txt               the same, as text
results.json             the raw scenario results
```

Secrets never reach it: the builder redacts credential-shaped keys and values
throughout the tree and **fails the build** if any known secret from the run
appears in the written bytes.

```bash
make failure-lab-evidence                     # produce a bundle
make failure-lab-verify-bundle BUNDLE=...     # re-hash it and re-verify its receipts
```

A machine-readable claims manifest (`python -m failure_lab claims`) ties each
public claim to the test id, definition hash, observed status and limitations
that back it, so a claim with no passing test behind it can be refused
mechanically rather than by review.

---

## 7. Security posture

The lab is sandboxed by default and is not a tool for pointing at things you do
not own.

- Loopback only. The diagnostic server refuses to start in a production-like
  environment.
- No production credentials, ever. Each run mints its own throwaway wallet, key
  and signing seed in a temporary directory.
- No external network requests. Any external-target mode requires an explicit
  opt-in that is off by default.
- Deterministic cleanup: run directories are removed on exit, including on
  failure.
- Secrets are redacted from everything written to disk or served over HTTP.
- Rate limits and a single-in-flight-run cap on the diagnostic server.
- Test definitions are content-addressed, so a published claim cannot silently
  come to refer to a different test.
- Synthetic and agent traffic is structurally incapable of counting toward any
  customer-conversion metric — the traffic source is part of the event model,
  not a convention.

---

## 8. Running it yourself

```bash
make failure-lab-list                        # the suite, with claims and expectations
make failure-lab-suite                       # fast tier
make failure-lab-all                         # everything
make failure-lab-explore SEED=7              # seeded state-machine exploration
make failure-lab-diagnostic                  # the self-serve diagnostic, on loopback
make failure-lab-integration-check           # the clean-room integration judge
python -m failure_lab.dev_run T03 --full     # one scenario, whole result document
```

The suite's exit status is non-zero when any scenario errors, **or** when an
observed verdict differs from the expectation the product documents. An
undocumented improvement fails the build too, because it means the tests and
the documentation disagree and one of them needs changing.

---

## 9. Related

- [`failure-semantics.md`](failure-semantics.md) — the authoritative
  description of what each terminal outcome means and which test proves it.
- [`PROOF_MATRIX.md`](PROOF_MATRIX.md) — which command proves which invariant,
  and what each one does not prove.
- [`../WEDGE.md`](../WEDGE.md) — the product thesis these proofs defend.
- [`../SECURITY_LIMITATIONS.md`](../SECURITY_LIMITATIONS.md) — the claims this
  project deliberately does not make.
