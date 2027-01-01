# Self-Improving Loop: Dataset v1 (Seed)

**Dataset:** v1, seed batch (2 cases) · **Status:** APPROVED and materialized 2026-12-21
**Approval record:** Christopher, 2026-12-21 ~00:26 PT: per-batch approval per PRD §10.1 (approval covers the listed items only: S1 + S2, nothing else in this file is approved by it).
**Source cycle:** Phase 1, Cycle 1 mining report (`~/workspace/your_files/amw-self-improving-loop-cycle1-mining-2026-12-21.md`). Supporting evidence: PR #593 close-out (`~/workspace/your_files/amw-pr593-closeout-2026-12-20.md`).
**Field verification:** at build time (2026-12-21), every id, outcome, credit figure, and build string below was re-read live from the Langfuse v2 observations API (project "AMW Staging") and the staging gateway `GET /v1/receipts`, and cross-checked against the two reports above. Keys were read from the key desk and never printed.
**Emitter scope:** the **deployed staging gateway only** (trace metadata service `amw-gateway`, scope `amw.langfuse_tracing`), per mining anomaly A1 and standing rule E1 below. Foreign-emitter traces in the same Langfuse project are out of scope for this dataset.
**Build under test (both cases):** `04131628cb63e39bb0621e7167ed8bab98a5489b` (PR #593 squash-merge commit; the staging deployment build at case creation).
**Environment:** staging gateway `api-service-staging-staging-fb2e.up.railway.app`, Langfuse project "AMW Staging".

**Honest provenance:** both cases are Ruby's own PR #593 close-out smoke invokes (2026-12-21 ~07:47Z), not organic traffic. They are in the dataset because they are the only two **traced + joined** cases in existence, one per emit path (success / failure), and they pin the case format end-to-end before organic volume arrives. The mining report's caveat stands: the emit-path behavior they pin is already covered by the port's 49-test suite; their marginal value is the joined trace+receipt shape, which the offline suite cannot see.

**Case format (pinned by this seed):** each case carries trace id, receipt id, tool, invoke envelope + inputs as recorded, outcome class, the stored receipt's money/build facts, and a numbered evaluator-assertion list. Every assertion is labeled **EVALUABLE** (the stored data decides it today) or **NOT-YET-EVALUABLE** (with the reason). No assertion in this dataset depends on a value that was not in a record Ruby read.

**Common invoke envelope (both cases):** JSON-RPC `tools/call`, POST `/mcp/messages`, `X-API-Key` auth (key id `key_841e054b4e01`, finance-echo staging key), permit `permit-525710f52a3f4130`, subject wallet `agt-7e3de4c6b0be`, governed tool `finance.e89d6b4a4f741ee8774ad05cddea15bbc9b730aac58cff0a161955d0b14faa01` (upstream `partner.echo`, counterparty `amw-financial-tools-staging.up.railway.app`). Both traces have the same two-span shape: root span named for the tool, child span `governed_invoke`.

**Trace-only case format (added by Amendment batch 1, 2026-12-21):** a trace-only case covers an invoke whose outcome is recorded only in its trace, with no receipt. The defining instance is the receipt-less cancellation: a mid-tool cancellation emits a `cancelled` trace from the invoke scope before and independently of any receipt being minted, so the joined shape above can never describe it. The case record is the exported raw trace, retained under the same export-on-approval rule as joined cases. Required fields: trace id; outcome class (`cancelled`); tool, as recorded in the trace; invoke window (trace start and end timestamps); the trace metadata as recorded (outcome, plus the scope-minted trace id where the trace records it, plus any cancellation descriptor fields present); the export file reference for the raw trace JSON; the emitter attestation result under E1 legs 1 and 3 (leg 2, receipt resolution, does not apply to this shape); and the negative receipt check result (the receipt store query performed for the invoke and its empty result). A trace-only case carries this assertion list, labeled like the joined-case assertions:
- **T-A, trace existence and outcome:** the exported raw trace exists for the invoke and records outcome `cancelled`. EVALUABLE.
- **T-B, trace-internal consistency:** the trace is internally consistent: span outcomes agree with the recorded outcome class, span timestamps are ordered, and the trace id recorded in the case equals the id of the exported trace. EVALUABLE.
- **T-C, negative receipt check (correlated):** the mining procedure queries the target environment's receipt store for any receipt belonging to the invoke, correlated on the invoke window (the trace start and end timestamps, widened by 60 seconds on each side) and on every governed identifier independently known for the invoke: the governed tool id, the subject wallet, and the permit id. The trace's own recorded tool value is never a correlation element: a receipt-less trace records the generic span name `mcp.invoke` and omits wallet and permit (the trace is scheduled from the receipt fields only, and a receipt-less invoke has none; gateway/app/trust/adapters.py), while receipts are stored under the governed tool id, so a query keyed on the trace's tool value returns zero receipts by construction and proves nothing. The window is a pre-filter, not the check: reconciliation can mint the receipt for a dispatched invoke after the window closes (gateway/app/services/mcp_dispatch_reconciliation.py, `_finalize_terminal`), so the query must also follow the invoke's dispatch and idempotency linkage to its terminal state, and while any correlated dispatch is non-terminal, T-C is NOT-YET-EVALUABLE and the case is held out of the batch. The check passes only if that correlated query returns zero receipts, and specifically zero receipts recording a charge. The case records the identifier values used and the query's empty result. EVALUABLE at mining time when the governed tool id and a usable window are independently known for the invoke; otherwise NOT-YET-EVALUABLE, and the case is held out of the batch until a correlation exists.
- **T-D, emitter attestation:** E1 legs 1 and 3 pass for the trace, with leg 3 established from the deployment record covering the trace window (the trace itself carries no build string; see the E1 note on trace-only attestation). If leg 3 is inconclusive, the case is marked IDENTITY-UNRESOLVED and held out of the batch, per the amended E1. EVALUABLE when deployment history for the window is available.

A trace-only case enters the dataset by the same per-batch approval as any case (PRD R10).

---

## Case S1: success

| Field | Value |
|---|---|
| Trace id | `2014ce715e204c8d89e4b126a5b67ce7` |
| Receipt id | `rcpt-74960764ac924374` |
| Outcome class | `success` |
| Tool | `finance.e89d6b4a4f741ee8774ad05cddea15bbc9b730aac58cff0a161955d0b14faa01` |
| Invoke window | 2026-12-21T07:47:19.37Z → 07:47:21.69Z (HTTP 200; echo returned the message) |
| Invoke inputs (as recorded) | arguments `{"message": "pr593-closeout-smoke-2026-12-20"}` (close-out report, Step 3, attempt 2) |
| Trace | start 2026-12-21T07:47:21.614Z, end 07:47:22.339Z; root-span metadata: `receipt_id` = `rcpt-74960764ac924374`, `permit_id` = `permit-525710f52a3f4130`, `outcome` = `success`, `latency_ms` = 724 |
| Receipt (stored) | created 2026-12-21T07:47:22.256778Z; `outcome` = `success`, `reason_code` = null; `credits_authorized` = 1.00000000, `credits_charged` = 1.00000000; `gateway_build` = `04131628cb63e39bb0621e7167ed8bab98a5489b`; idempotency record `idm-0a1e81b8d2b34140`; dispatch `dsp-4f8f47a0312241a2`; `request_hash` = `e9c89c251fdc4d88cf48578670dab5915b4b8cea5ff33cfd2b16147ecd6251e2`; signed, `signature_key_id` = `amw-staging-ed25519-2026-10` |

**Evaluator assertions: S1**

| # | Assertion | Status |
|---|---|---|
| S1-A | **Join exact:** a trace exists for the invoke, and its root-span metadata `receipt_id` equals the stored receipt's `receipt_id` (`rcpt-74960764ac924374`). | EVALUABLE: holds on current data |
| S1-B | **Outcome agreement:** trace metadata `outcome` equals the receipt's stored `outcome` (`success` = `success`). | EVALUABLE: holds |
| S1-C | **Build pin:** the receipt's `gateway_build` equals the build under test (`04131628cb63e39bb0621e7167ed8bab98a5489b`). | EVALUABLE: holds |
| S1-D | **Success-class money consistency:** `credits_charged` equals `credits_authorized` (1.0 = 1.0) on a success outcome. | EVALUABLE: holds |
| S1-E | **Scope-minted trace id:** the trace's id equals the trace id minted in the invoke scope at invoke time. | **NOT-YET-EVALUABLE**: no independent record of the minted id exists in stored data: receipts carry no `trace_id` field (PRD R2 deliberately keeps the receipt-row column out of scope; the receipt schema re-read at build time confirms no such field), and no archived invoke response records the minted id separately from the emitted trace itself. Comparing the trace to itself would be tautological. Becomes evaluable only if a future cycle captures the minted id at invoke time (invoke response or gateway log) as a second source. |

---

## Case S2: failed_refunded

| Field | Value |
|---|---|
| Trace id | `f63823078e374398a4baa53ddb915aa0` |
| Receipt id | `rcpt-6585e5efcef8425c` |
| Outcome class | `failed_refunded`: `reason_code` = `upstream_returned_error`, trace `error_type` = `GovernedToolError` |
| Tool | `finance.e89d6b4a4f741ee8774ad05cddea15bbc9b730aac58cff0a161955d0b14faa01` |
| Invoke window | 2026-12-21T07:47:05.99Z → 07:47:08.18Z (HTTP 200 with JSON-RPC error `-32006 upstream_returned_error`: the upstream echo tool requires a `message` argument; the harness default sent `reference`) |
| Invoke inputs (as recorded) | harness-default argument shape: a `reference` argument instead of the required `message` (close-out report, Step 3, attempt 1). The literal argument value was not retained in any record; the stored receipt binds the request by `request_hash` = `564dd83aa08a3c5da5593cc00e6ec017ce4d7353117f69ca53fdfaf950cb161d`. No value is invented here to fill that gap. |
| Trace | start 2026-12-21T07:47:07.670Z, end 07:47:08.895Z; root-span metadata: `receipt_id` = `rcpt-6585e5efcef8425c`, `permit_id` = `permit-525710f52a3f4130`, `outcome` = `failed_refunded`, `error_type` = `GovernedToolError`, `latency_ms` = 1224 |
| Receipt (stored) | created 2026-12-21T07:47:08.712333Z; `outcome` = `failed_refunded`, `reason_code` = `upstream_returned_error`; `credits_authorized` = 1.00000000, `credits_charged` = 0 (stored as `0E-8`); `gateway_build` = `04131628cb63e39bb0621e7167ed8bab98a5489b`; idempotency record `idm-bd9d7b37851d424c`; dispatch `dsp-ff5ac41ac00a40fa`; signed, `signature_key_id` = `amw-staging-ed25519-2026-10` |

**Evaluator assertions: S2**

| # | Assertion | Status |
|---|---|---|
| S2-A | **Join exact:** a trace exists for the invoke, and its root-span metadata `receipt_id` equals the stored receipt's `receipt_id` (`rcpt-6585e5efcef8425c`). | EVALUABLE: holds on current data |
| S2-B | **Outcome agreement:** trace metadata `outcome` equals the receipt's stored `outcome` (`failed_refunded` = `failed_refunded`), and the failure descriptors are consistent across the join (receipt `reason_code` = `upstream_returned_error`; trace `error_type` = `GovernedToolError`). | EVALUABLE: holds |
| S2-C | **Refund invariant (money):** on a `failed_refunded` outcome the receipt carries no net charge: `credits_charged` = 0 against `credits_authorized` = 1.0. | EVALUABLE: holds (charged stored as `0E-8`) |
| S2-D | **Build pin:** the receipt's `gateway_build` equals the build under test (`04131628cb63e39bb0621e7167ed8bab98a5489b`). | EVALUABLE: holds |
| S2-E | **Scope-minted trace id:** the trace's id equals the trace id minted in the invoke scope at invoke time. | **NOT-YET-EVALUABLE**: same reason as S1-E: no independent stored record of the minted id exists (no `trace_id` on the receipt; no archived invoke response), so there is nothing to compare the emitted trace id against. |

---

## Standing dataset-construction rule: E1 (emitter filter before joining)

From mining anomaly A1 / evaluator candidate E1. This is a **dataset-construction rule for the mining procedure**, adopted for all future cycles; it is not a gateway check and has not gone through rule graduation.

> Before any trace may enter a proposed batch, the mining procedure verifies the trace's emitter on three legs. **Leg 1, service identity:** the trace's service/build identity must match the target deployment (for staging cycles: service `amw-gateway`, and the receipt's `gateway_build` must be a build of the deployed staging gateway). **Leg 2, receipt resolution:** the trace metadata's `receipt_id` must resolve in the target environment's receipt store. **Leg 3, deployed-build attestation:** the receipt's `gateway_build` must match a build present in Railway's staging deployment history for the service, covering the invoke window. A trace failing any leg is flagged in the cycle report: never silently dropped, never joined. A trace whose leg 3 cannot be decided, because the deployment history for the window is unavailable or inconclusive, is marked **IDENTITY-UNRESOLVED** and held out of the proposed batch pending resolution; it is never silently passed on the strength of legs 1 and 2 alone. (Leg 2 does not apply to trace-only cases under the cancellation path; those cases are attested on legs 1 and 3, with the negative receipt check standing in for resolution. For a trace-only case, leg 1 is service identity only (service `amw-gateway`): the leg's receipt `gateway_build` clause has no subject without a receipt, and the trace carries no build string, so build attestation for the trace-only shape rests entirely on leg 3. For a trace-only case, leg 3 is established from the deployment record, not from the trace: the build is the build of the staging deployment whose active window covers the trace's start timestamp, read from Railway's staging deployment history, and the case records that deployment's build and window. If no single deployment covers the trace window, or the deployment history for the window is unavailable, leg 3 is inconclusive for that case and the IDENTITY-UNRESOLVED holdout applies.)

**Known limitation (recorded by Amendment batch 2, 2026-12-21):** E1 attests the emitting build and the receipt store, not the emitting instance. A gateway process running the deployed build outside the deployment, pointed at the target environment's database and keys, would pass all three legs. E1 therefore proves that a case's records are consistent with emission by the deployed build into the target store; it does not prove which process emitted them. The v1 cases (S1, S2, L1) are unaffected: their provenance is independently known, because the close-out and harness invokes ran against the deployed staging gateway and were verified at the time. For future mined cycles, every E1 result is read with this limitation attached. The remedy is gateway-emitted instance identity: an instance identifier minted by the deployment and carried in trace metadata and, where a receipt exists, in the receipt. That is a gateway change outside this dataset's scope; a separate proposal is in flight. Until it lands, no cycle report may describe E1 as instance attestation.

*Why:* the Langfuse "AMW Staging" project also contains traces from a local-run gateway instance using the same keys (mining §3, A1: traces `a48359481953445ba129214a63c671f7` and `110af037d88c46809318976045ce409a`, the latter carrying receipt `rcpt-3f3f245838844e09`, which does not exist in staging's receipt store). A legitimately traced invoke on the joined path always carries a resolvable receipt id (proven 2/2 in the cycle-1 window, and pinned by S1-A/S2-A), so a non-resolving joined-path trace is foreign or a genuine tracing defect; either way it is flagged, not absorbed. The trace-only cancellation shape defined in the case-format section is the standing exception: its trace legitimately carries no receipt id, leg 2 does not apply to it, and it is attested on legs 1 and 3 with the negative receipt check standing in for resolution. Legs 1 and 2 alone do not prove deployment identity: the service name is a constant in the tracing module, the build string is self-reported by the emitting process, and receipt resolution proves only that the invoke wrote to the target receipt store, so a local gateway instance sharing staging's database and keys could satisfy both legs while remaining a foreign emitter. Identity therefore rests on leg 3, an external record (Railway's deployment history for the staging service), not on self-reported fields alone. All three v1 cases sit on build `04131628cb63e39bb0621e7167ed8bab98a5489b`, which was deployed to the staging service across their invoke windows (the PR #593 close-out redeploy), so all three pass the amended rule.

---

## Held candidates: not in v1; each enters only via a future approved batch

Entry condition for all: **a traced instance exists** (a staging-gateway trace, E1-clean, joined to its receipt, or trace-only under the cancellation path defined in the case-format section above). Expected first eligibility: the cycle-2 re-run (**2026-12-28** backstop), or earlier on ≥20 traced joined non-smoke invokes, or immediately after the next staging battery/deploy (per the cycle-1 re-run trigger).

| # | Candidate | Source pattern | Entry condition | Evaluator shape (proposed, unapproved) |
|---|---|---|---|---|
| H1 | First traced `permit_tool_not_allowed` denial | Mining P1 (6 untraced instances) | First traced denial of this class | Join checks + `credits_charged` = 0 + denial reason preserved in trace metadata |
| H2 | First traced `permit_budget_exceeded` denial | Mining P3 (2 untraced instances) | First traced denial of this class | Same shape as H1 |
| H3 | First traced `duplicate_request_new_key` outcome | Mining P4 (1 untraced instance: the corpus's only idempotency-boundary outcome) | First traced instance | Exactly one receipt minted for the idempotency record; outcome class as recorded |
| H4 | First traced `insufficient_funds` failed_refunded | Mining P5 (1 untraced instance) | First traced instance | Money-invariant check as in S2-C |
| H5a | First traced `delivery_uncertain` outcome | Mining A2 (zero instances anywhere yet) | First occurrence of the class, whenever it happens | Joined shape (the invoke was dispatched, so a receipt exists): join checks + outcome agreement + money state as recorded; full assertion set specified with the instance, in that cycle's batch |
| H5b | First traced cancellation (receipt-less) | Mining A2 (zero instances anywhere yet) | First occurrence of the class, whenever it happens; highest priority when it appears; closes the dataset's biggest coverage hole | Trace-only shape (case-format section above): the exported raw trace is the record; trace-internal assertions + negative receipt check (no receipt exists for the invoke, and no charge); same per-batch approval |
| H5c | First traced cancellation (with receipt) | Mining A2 (zero instances anywhere yet) | First occurrence of the class, whenever it happens | Joined shape (the cancellation is recorded on a receipt that exists): join checks + the cancellation outcome pairing (the trace outcome is `cancelled`; the receipt's outcome stands exactly as recorded, including `success` where the receipt was minted before the cancellation: the adapter deliberately preserves that difference, gateway/app/trust/adapters.py lines 298-305, so the joined outcome-agreement rule does not apply to this shape) + money state exactly as recorded (any charge and any refund state as stored); full assertion set specified with the instance, in that cycle's batch |

---

## How cycle 2 grows this dataset

- **Append, never silently edit.** New cases are added as new entries with their source cycle cited. An existing case's expected values are never changed in place; if gateway behavior legitimately changes, the case is re-triaged in the cycle report (PRD §9, dataset rot) and its disposition recorded.
- **Every change is a per-batch approval.** Additions, edits, retirements, and any change to an evaluator assertion are boundary changes: they arrive in the cycle's batch summary and take effect only with Christopher's explicit approval (PRD R10). Rejected candidates stay on record with their reason (R11) so the loop does not re-propose them.
- **This file is the human-readable record.** Landing the approved cases in the deployed repo (`gateway/tests/fixtures/loop-dataset/`, PRD R7) and wiring evaluator execution are Phase 1-exit / Phase 2 work, done through the ordinary PR path, not by this artifact, and no backtest or evaluator run has been performed against these cases yet.
- **Cycle-2 inputs already fixed:** same staging key union for receipt comparability (mining A4), E1 emitter filter before joining, and the re-run trigger above with the 2026-12-28 hard stop.

---

## Retention note (added 2026-12-21, export-on-approval)

Raw trace JSON for both seed cases was exported from Langfuse at approval time to `~/workspace/self-improving-loop/exports/` (`trace-2014ce715e204c8d89e4b126a5b67ce7.json`, `trace-f63823078e374398a4baa53ddb915aa0.json`; v2 observations API, verified: each parses and contains its trace id + receipt metadata). **Re-decision trigger:** revisit the Langfuse retention plan when traced volume approaches ~5,000 traced invokes/month, or when any approved-but-unexported trace nears the free-tier retention expiry, whichever comes first. Every future approved case is exported the same way at batch approval, so the dataset's source material never depends solely on the free-tier window.

---

## Approved addition: Case L1, success (live-capture)

**Approval record:** Christopher, 2026-12-21 01:30 PT: per-batch approval per PRD §10.1, covering this case (L1) only. This section is an append-only addition; nothing above it was edited.
**Source:** Phase 2 evaluator harness, Run 2 (Mode L live-capture), 2026-12-21 (`~/workspace/your_files/amw-phase2-harness-run-2026-12-21.md`); machine record `~/workspace/self-improving-loop/harness/runs/run-20261221T084923Z.json`. L1 entered the harness as a candidate in that run and enters the dataset now, on this approval.
**Field verification:** at entry time (2026-12-21), every id, outcome, credit figure, and build string below was re-read live from the Langfuse v2 observations API (project "AMW Staging") and the staging gateway `GET /v1/receipts`, and cross-checked against the harness run report. Keys were read from the key desk and never printed.
**Provenance:** L1 is Ruby's own Phase 2 harness live-capture invoke (2026-12-21 08:49Z), not organic traffic: the same honest caveat as the seed cases. It is the dataset's first **live-capture** case: the harness issued the invoke itself and attempted to capture the scope-minted trace id from the invoke response at invoke time (see L1-E).
**Invoke envelope:** same as the seed cases: JSON-RPC `tools/call`, POST `/mcp/messages`, `X-API-Key` auth (key id `key_841e054b4e01`, finance-echo staging key), permit `permit-525710f52a3f4130` (re-verified **active**, expires 2026-12-28, immediately before the invoke), subject wallet `agt-7e3de4c6b0be`, governed tool `finance.e89d6b4a4f741ee8774ad05cddea15bbc9b730aac58cff0a161955d0b14faa01` (upstream `partner.echo`). The harness supplied a freshly generated idempotency key for this invoke (value not retained in the run record; the stored receipt binds it as idempotency record `idm-eae79a81f9224cc8`). Same two-span trace shape as the seed cases.
**Build under test:** `04131628cb63e39bb0621e7167ed8bab98a5489b`, the same staging build as the seed cases.
**Export-on-approval:** raw trace JSON exported 2026-12-21 to `~/workspace/self-improving-loop/exports/trace-99e2204d19414b1f826b432db7e969a6.json` (v2 observations API, `fields=core,io,metadata,metrics`; verified at export: parses, 2 observations, contains the trace id and root-span `receipt_id` metadata = `rcpt-23b690859f3d4d4e`), per the retention note above.

| Field | Value |
|---|---|
| Trace id | `99e2204d19414b1f826b432db7e969a6` |
| Receipt id | `rcpt-23b690859f3d4d4e` |
| Outcome class | `success` |
| Tool | `finance.e89d6b4a4f741ee8774ad05cddea15bbc9b730aac58cff0a161955d0b14faa01` |
| Invoke window | 2026-12-21T08:49:06.17Z → 08:49:08.79Z (HTTP 200; echo returned the message) |
| Invoke inputs (as recorded) | arguments `{"message": "phase2-harness-mode-l-2026-12-21"}` (harness run report, Run 2) |
| Trace | start 2026-12-21T08:49:08.225Z, end 08:49:08.791Z; root-span metadata: `receipt_id` = `rcpt-23b690859f3d4d4e`, `permit_id` = `permit-525710f52a3f4130`, `outcome` = `success`, `latency_ms` = 566 |
| Receipt (stored) | created 2026-12-21T08:49:08.736479Z; `outcome` = `success`, `reason_code` = null; `credits_authorized` = 1.00000000, `credits_charged` = 1.00000000; `gateway_build` = `04131628cb63e39bb0621e7167ed8bab98a5489b`; idempotency record `idm-eae79a81f9224cc8`; dispatch `dsp-6cc36f2448dd4a2e`; `request_hash` = `0775ed44469ccfc39024ee624ae92151c80246795cc3017d8987e6fe9d4eb03b`; signed, `signature_key_id` = `amw-staging-ed25519-2026-10` |

**Evaluator assertions: L1**

| # | Assertion | Status |
|---|---|---|
| L1-A | **Join exact:** a trace exists for the invoke, and its root-span metadata `receipt_id` equals the stored receipt's `receipt_id` (`rcpt-23b690859f3d4d4e`). | EVALUABLE: holds (harness Run 2; re-confirmed in Mode S on dataset entry) |
| L1-B | **Outcome agreement:** trace metadata `outcome` equals the receipt's stored `outcome` (`success` = `success`). | EVALUABLE: holds |
| L1-C | **Build pin:** the receipt's `gateway_build` equals the build under test (`04131628cb63e39bb0621e7167ed8bab98a5489b`). | EVALUABLE: holds |
| L1-D | **Success-class money consistency:** `credits_charged` equals `credits_authorized` (1.0 = 1.0) on a success outcome. | EVALUABLE: holds |
| L1-E | **Scope-minted trace id:** the trace's id equals the trace id minted in the invoke scope at invoke time. | **NOT-YET-EVALUABLE**: unlike S1/S2, capture **was** attempted at invoke time: the harness searched the invoke response body and every response header exhaustively, before any Langfuse read, and build `04131628` exposes **no trace id in either place** (proven live in Run 2, not assumed). There is therefore no captured minted id to compare the emitted trace id against, and per the Phase 2 design the value is reported as not-exposed, never worked around (no log scraping as a capture source). The unblocking change: expose the scope-minted trace id in the invoke response, is **PR #621** (agentmiddleware/agent-middleware, branch `ruby/trace-id-invoke-response`); L1-E itself can never become evaluable: L1's invoke is complete and its response was captured exhaustively at invoke time, so no later build can supply a second source for this case. The assertion becomes evaluable only for future live-capture cases run against a build that carries PR #621, each under its own assertion id. |

---

## Amendment batch 1 (2026-12-21)

**Approval record:** Christopher, 2026-12-21 01:52 PT: amendment options 1A, 2C, and 3A approved as one batch, per PRD R10. Source package: `~/workspace/your_files/amw-pr620-thread-amendments-2026-12-21.md`. This section records the batch. The three changes below are the only edits this batch makes to the text above, and no case evidence (S1, S2, or L1 fields or verdicts) was changed by it.

- **1A, em-dash reformat.** Answers PR #620 review thread `PRRT_kwDOU665M87G5MFq` (Codex, P1). Em dashes and en dashes in authored prose were replaced with permitted punctuation, per the repo rule in AGENTS.md: "Do not use em dashes or en dashes in user facing copy." Recorded values, tables, code spans, and quoted material are byte-identical; the reformat touched prose punctuation outside tables only.
- **2C, E1 deployed-build attestation with unresolved-identity fallback.** Answers PR #620 review thread `PRRT_kwDOU665M87G5WOy` (CodeRabbit). The E1 rule above now runs on three legs: service identity, receipt resolution, and deployed-build attestation against Railway's staging deployment history for the invoke window. When the deployment history is inconclusive, the case is marked IDENTITY-UNRESOLVED and held out of the batch, never silently passed.
- **3A, trace-only case shape.** Answers PR #620 review thread `PRRT_kwDOU665M87G5WO6` (CodeRabbit). The case-format section above now defines a trace-only shape for receipt-less outcomes, and held candidate H5 is split into H5a (`delivery_uncertain`, joined path) and H5b (cancellation, trace-only path).

**Follow-up, noted and not done by this amendment:** the harness E1 checker must gain the leg 3 attestation check and the IDENTITY-UNRESOLVED state before cycle 2 runs. Until that lands, no cycle report may claim harness-verified E1 attestation.

---

## Amendment batch 2 (2026-12-21)

**Approval record:** Christopher, 2026-12-21 02:31 PT: amendment options 1A, 2A, 3A, and 4A approved as one batch, per PRD R10. Source package: `~/workspace/your_files/amw-pr620-amendment-batch2-2026-12-21.md`. This section records the batch. The four changes below are the only edits this batch makes to the text above, and no case evidence (S1, S2, or L1 fields or verdicts) was changed by it.

- **1A, T-C correlation rule.** Answers PR #620 review thread `PRRT_kwDOU665M87G66F9` (CodeRabbit). Assertion T-C in the trace-only case format now runs on a defined correlation: the receipt store is queried on the tuple the trace records (tool; subject wallet and permit id where recorded; receipt creation window equal to the trace window, widened by 60 seconds on each side), and the case records the tuple values used and the query's empty result. A trace that cannot form the tuple has T-C marked NOT-YET-EVALUABLE and is held out of the batch.
- **2A, leg 3 build source for trace-only cases.** Answers PR #620 review thread `PRRT_kwDOU665M87G66GG` (CodeRabbit). For a trace-only case, E1 leg 3 is established from the deployment record: the build of the staging deployment whose active window covers the trace's start timestamp, read from Railway's staging deployment history, and the case records that deployment's build and window. If no single deployment covers the trace window, or the deployment history for the window is unavailable, leg 3 is inconclusive for that case and the IDENTITY-UNRESOLVED holdout applies. The T-D bullet in the trace-only case format now names that source.
- **3A, E1 known limitation recorded.** Answers PR #620 review thread `PRRT_kwDOU665M87G66GI` (CodeRabbit). A known-limitation paragraph now stands immediately after the E1 rule: E1 attests the emitting build and the receipt store, not the emitting instance, and a gateway process running the deployed build outside the deployment against the target environment's database and keys would pass all three legs. The remedy, gateway-emitted instance identity, is named there as a separate proposal in flight. No leg of E1 was changed by this item.
- **4A, H5c joined cancellation candidate.** Answers PR #620 review thread `PRRT_kwDOU665M87G66GT` (CodeRabbit). Held candidate H5c is added to the held-candidates table immediately after H5b, covering cancellations that carry a receipt on the joined shape: join checks, outcome agreement, and money state exactly as recorded.

---

## Approved addition: Case D1, denied (cycle 2)

**Approval record:** Christopher, 2026-12-21 04:16 PT: per-batch approval per PRD §10.1 (R10), covering this case (D1) only, as a batch of 1. This section is an append-only addition; nothing above it was edited.
**Source:** Phase 1, Cycle 2 mining report (`~/workspace/goals/amw-self-improving-loop-phase-1-mining-cycles/hidden_files/cycle2-report-2026-12-21.md`). D1 is held candidate **H2**, the first traced `permit_budget_exceeded` denial: its entry condition (a traced instance exists) was met in the cycle-2 window. The same window held 17 further traced instances of the class; none of them is in this batch, and the cycle-2 report records why a larger batch was not proposed (the remaining new signal was near-duplicate instances of classes already covered).
**Field verification:** at entry time (2026-12-21), every id, outcome, credit figure, and build string below was re-read live from the Langfuse v2 observations API (project "AMW Staging") and the staging gateway `GET /v1/receipts`, and cross-checked against the cycle-2 report. Keys were read from the key desk and never printed.
**Provenance:** D1 is traced staging battery traffic from the cycle-2 window, not one of Ruby's close-out or harness smoke invokes and not organic customer traffic. It is the dataset's first **denied** case and its first case on a permit other than the echo permit: the denial was decided against permit `permit-90be448258f84224` and its budget, which is the behavior the case pins.
**Invoke envelope (as recorded):** `X-API-Key` auth (key id `key_99fe885ff754`), permit `permit-90be448258f84224`, subject wallet `agt-aafbe2f4b322`, governed tool `finance.e89d6b4a4f741ee8774ad05cddea15bbc9b730aac58cff0a161955d0b14faa01` (upstream `partner.echo`), enforcement mode `enforce`. The gateway denied the invoke before dispatch: the receipt carries no dispatch record and no counterparty. Same two-span trace shape as the seed cases (root span named for the tool, child span `governed_invoke`).
**Build under test:** `04131628cb63e39bb0621e7167ed8bab98a5489b`, the same staging build as the seed cases and L1. Cycle 2 attested this case under E1 legs 1 to 3 (deployment `057cb9e9`, Railway-live history) before proposing it.
**Export-on-approval:** raw trace JSON exported 2026-12-21 to `~/workspace/self-improving-loop/exports/trace-acf4b865469f40ec84eff9bb0055911e.json` (v2 observations API, `fields=core,io,metadata,metrics`; verified at export: parses, 2 observations, contains the trace id and root-span `receipt_id` metadata = `rcpt-c6c1a27dfd784903`), per the retention note above.

| Field | Value |
|---|---|
| Trace id | `acf4b865469f40ec84eff9bb0055911e` |
| Receipt id | `rcpt-c6c1a27dfd784903` |
| Outcome class | `denied`: `reason_code` = `permit_budget_exceeded`, trace `error_type` = `ToolPermissionDenied` |
| Tool | `finance.e89d6b4a4f741ee8774ad05cddea15bbc9b730aac58cff0a161955d0b14faa01` |
| Invoke window | 2026-12-21T11:59:44.323Z → 11:59:44.496Z (trace window as recorded; the gateway returned the denial without dispatching) |
| Invoke inputs (as recorded) | the literal arguments were not retained in any record read at entry time; the stored receipt binds the request by `request_hash` = `8a80be908c66dc6aae663b376655bd950456dc764d4b90a02ad23f18cad283bb`. No value is invented here to fill that gap. |
| Trace | start 2026-12-21T11:59:44.323Z, end 11:59:44.496Z; root-span metadata: `receipt_id` = `rcpt-c6c1a27dfd784903`, `permit_id` = `permit-90be448258f84224`, `outcome` = `denied`, `error_type` = `ToolPermissionDenied`, `latency_ms` = 172 |
| Receipt (stored) | created 2026-12-21T11:59:44.447149Z; `outcome` = `denied`, `reason_code` = `permit_budget_exceeded`; `credits_authorized` = 1.00000000, `credits_charged` = 0 (stored as `0E-8`); `gateway_build` = `04131628cb63e39bb0621e7167ed8bab98a5489b`; idempotency record `idm-fb9834edc0094d7a`; no dispatch record (`dispatch_attempt_id` = null); audit event `audit-eec49d0cee1a456e`; signed, `signature_key_id` = `amw-staging-ed25519-2026-10` |

**Evaluator assertions: D1**

| # | Assertion | Status |
|---|---|---|
| D1-A | **Join exact:** a trace exists for the invoke, and its root-span metadata `receipt_id` equals the stored receipt's `receipt_id` (`rcpt-c6c1a27dfd784903`). | EVALUABLE: holds on current data |
| D1-B | **Outcome agreement:** trace metadata `outcome` equals the receipt's stored `outcome` (`denied` = `denied`), and the denial descriptors are consistent across the join (receipt `reason_code` = `permit_budget_exceeded`; trace `error_type` = `ToolPermissionDenied`). | EVALUABLE: holds |
| D1-C | **Build pin:** the receipt's `gateway_build` equals the build under test (`04131628cb63e39bb0621e7167ed8bab98a5489b`). | EVALUABLE: holds |
| D1-D | **Denied-class money invariant:** on a `denied` outcome the receipt carries no charge: `credits_charged` = 0 against `credits_authorized` = 1.0. | EVALUABLE: holds (charged stored as `0E-8`) |
| D1-E | **Scope-minted trace id:** the trace's id equals the trace id minted in the invoke scope at invoke time. | **NOT-YET-EVALUABLE**: same reason as S1-E and S2-E: this is a mined case, so no minted id was captured at invoke time, and no independent stored record of the minted id exists (no `trace_id` on the receipt; no archived invoke response), so there is nothing to compare the emitted trace id against. |
