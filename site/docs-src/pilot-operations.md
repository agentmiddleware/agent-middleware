---
title: Pilot operational handbook
section: Guides
order: 8
description: Readiness checklist, monitoring, incident response, and reconciliation templates for a bounded one-tool pilot.
---

# Agent Middleware Pilot: Operational Handbook

## Document control
- **Status:** Draft for operational approval. Documentation compiled; deployment readiness is not established.
- **Prepared:** 2026-12-07
- **Scope:** One configured remote MCP tool in a dedicated, vendor-managed, single-tenant pilot using synthetic or redacted, low-sensitivity data.
- **Reviewed source commit:** `f4f5124e7fd9c9ca647bcb85aebd3102effac4f1`
- **Actual deployed commit / image digest:** [Required]
- **Environment / approved upstream tool:** [Required]
- **Pilot dates / staffed operating windows:** [Required]
- **Pilot owner / document approver:** [Required]
- **Next document review:** [Required]

This handbook consolidates the pilot checklist, post-deployment monitoring plan, incident response procedure, incident log template, and reconciliation report template. Bracketed fields must be completed by the operator. Unchecked controls are unverified, not implicitly satisfied.

No deployment, authenticated tool invocation, fault-injection test, or production recovery was performed as part of the repository review. The reviewed source commit is not evidence of the deployed version. Verify documentation and procedures against the exact deployment candidate.

## Contents
1. [Operating boundaries](#1-operating-boundaries)
2. [Ownership and coverage](#2-ownership-and-coverage)
3. [Pilot deployment checklist](#3-pilot-deployment-checklist)
4. [Post-deployment monitoring](#4-post-deployment-monitoring)
5. [Incident response](#5-incident-response)
6. [Incident log template](#6-incident-log-template)
7. [Reconciliation report template](#7-reconciliation-report-template)
8. [Approval and change control](#8-approval-and-change-control)
9. [Source references](#9-source-references)

## 1. Operating boundaries

### Guarantees and limitations
- The intended boundary is at most one gateway dispatch and at most one debit per accepted request key. It is not exactly-once downstream execution.
- By default, a new request key starts a separate request. On upstream tools, a matching [intent ID](/docs/calls-and-request-keys/) can link retries of the same request under the same wallet and permit across keys.
- Stable request keys do not replace durable business-operation identities. A restarted agent may otherwise repeat an action under a new key.
- After a durable dispatch claim, an unavailable trustworthy result can become `delivery_uncertain`. The debit remains, and the gateway must not automatically redispatch. A claim committed before the actual network send can also produce uncertainty.
- Local governed tools do not have the same remote dispatch state machine. A post-effect crash can require manual review without a terminal receipt. This pilot uses the configured remote path.
- Receipts authenticate issuer claims, not independent downstream effects. Missing receipts are not evidence of non-execution.
- Operator-controlled keys and mutable databases do not provide independent, immutable compliance evidence.
- Internal gateway credits are metering units, not automatically equivalent to downstream currency.

### Scope restrictions
- One approved upstream origin and exact MCP tool.
- No shared multi-tenant expansion or unsupported deployment model without a separate review.
- No PHI, PCI data, regulated production records, or sensitive tool arguments.
- No assumption of a public SLA, recovery objective, or production certification.
- The gateway is FSL-1.1-ALv2; confirm licensing suitability before commercial embedding.

## 2. Ownership and coverage

Assign a named primary, backup, and contact route for each role:
- **Pilot owner:** [Required]. Approves scope, exposure, risk acceptance, and restart after critical incidents.
- **Deployment operator:** [Required]. Owns configuration, deployment inventory, backups, and compatibility checks.
- **On-call operator:** [Required]. Receives alerts, pauses affected traffic, and preserves evidence.
- **Reconciliation owner:** [Required]. Determines downstream outcomes and resolves accounting discrepancies.
- **Incident lead:** [Required]. Coordinates containment, communications, and recovery.
- **Security contact:** [Required]. Handles credential or signing-key compromise.

### Response targets
The following are proposed pilot targets, not AMW guarantees:
- Critical/high alert acknowledgment: within 15 minutes.
- Initial uncertainty triage: within one hour.
- Critical/high incident updates: at least hourly while active.
- Next review or resolution deadline for each unresolved operation: explicitly recorded by its owner.

Restrict consequential traffic to staffed windows unless equivalent coverage is available. Assign owners for operations still in flight or unresolved when a staffed window ends.

### Required operating values
- **Per-action exposure limit and units:** [Required]
- **Per-permit budget and supported call caps:** [Required]
- **Total pilot exposure cap and units:** [Required]
- **Latency/error alert thresholds and measurement windows:** [Required after baseline]
- **Reconciliation alert/grace windows:** [Required; consistent with configured timeouts]
- **Receipt/log/evidence retention period:** [Required]
- **Backup schedule and tested recovery objectives:** [Required]
- **Dispatch shutdown procedure:** [Required; exact tested steps]
- **Credential/key rotation procedure:** [Required; exact tested steps]

## 3. Pilot deployment checklist

### 3.1 Completed repository review
- [x] Identified the primary repository and reviewed source commit.
- [x] Reviewed selected dispatch, reconciliation, and receipt-verification implementation.
- [x] Checked current-head CI results available during the review.
- [x] Documented retry, uncertainty, evidence-trust, and deployment limitations.
- [x] Identified gateway licensing restrictions.
- [x] Defined required failure tests and operational controls in this handbook.

These checks concern review work only. They do not establish deployment acceptance or full security-audit coverage.

### 3.2 Scope and accountability
- [ ] Select one remote MCP tool and document allowed actions and prohibited inputs.
- [ ] Confirm synthetic or redacted, low-sensitivity data only.
- [ ] Set pilot dates, operating windows, per-action limits, permit budgets, and total exposure.
- [ ] Assign all primary and backup owners in Section 2.
- [ ] Confirm support-model and licensing suitability.

### 3.3 Infrastructure and security
- [ ] Record deployed commit, image digest, SDK versions, and database revision.
- [ ] Verify database migrations match the packaged application revision.
- [ ] Provision dedicated PostgreSQL, Redis, credentials, domain, and signing material.
- [ ] Enable strict trust mode and disable legacy unpermitted invocation and proof surfaces.
- [ ] Verify production configuration does not enable unsafe execution or network settings.
- [ ] Configure Redis-backed limiting and test configured-backend outage behavior.
- [ ] Restrict outbound traffic to the approved upstream and verify TLS.
- [ ] Remove upstream credentials and alternate invocation paths from agent environments.
- [ ] Issue short-lived, narrowly scoped, wallet/key-bound permits where supported.
- [ ] Configure supported call caps and confirm unsupported constraints fail closed.
- [ ] Apply human approval requirements at the approved risk threshold.
- [ ] Store secrets securely; rehearse credential/signing-key rotation and explicit disabling of a compromised signing key.
- [ ] Test backup restoration and document migration/rollback boundaries.

### 3.4 Request identity and failure validation
Run failure tests against disposable PostgreSQL and the exact deployment candidate:
- [ ] Persist a business-operation ID and request key before dispatch, outside the LLM conversation.
- [ ] Verify retries and restarts reuse the original key and unchanged payload.
- [ ] Verify changed payloads under one key conflict before dispatch.
- [ ] Verify native upstream idempotency and the actual forwarded key behavior.
- [ ] Verify concurrent identical requests produce at most one gateway dispatch and debit.
- [ ] Verify replay after completion returns stored accounting without execution.
- [ ] Inject crashes before/after the dispatch claim and after upstream execution.
- [ ] Verify lost responses become documented uncertainty without automatic redispatch.
- [ ] Verify a replacement cannot execute until the original attempt is provably unable to dispatch and a fresh authoritative lookup after fencing and resolution of outstanding sends establishes non-execution.
- [ ] Verify refund/reconciliation races cannot duplicate refunds or reservation release.
- [ ] Test regression scenarios from reported accounting defects, including issue #434.
- [ ] Verify expired, revoked, out-of-scope, and over-budget permits block new actions.
- [ ] Separately verify documented replay access after permit expiry or revocation.
- [ ] Verify signing failure and key rotation do not create unsafe dispatch/accounting behavior.
- [ ] Independently count downstream effects rather than relying on gateway receipts alone.

An open issue is not proof of a current defect. The reviewed source contains a once-only reservation-release guard intended to address #434; validate the behavior on the exact deployed candidate.

### 3.5 Evidence and operational acceptance
- [ ] Verify exported receipts offline against separately retained trusted public-key snapshots.
- [ ] Store evidence outside the gateway's administrative boundary with appropriate access controls.
- [ ] Implement upstream read-only lookup or document manual outcome verification.
- [ ] Demonstrate uncertainty reconciliation and original-attempt fencing before any approved replacement execution.
- [ ] Validate every alert path with an injected failure.
- [ ] Exercise dispatch shutdown, containment, and a controlled recovery canary.
- [ ] Attach owner, evidence, timestamp, tested version, and result to each completed control.
- [ ] Resolve or explicitly disposition defects threatening authorization, dispatch, or accounting.
- [ ] Obtain pilot-owner approval before consequential traffic.

### 3.6 Acceptance evidence entry
Repeat for each operational control:
- **Control / checklist section:** [Required]
- **Owner / reviewer:** [Required]
- **Candidate commit / image / database revision:** [Required]
- **Test or inspection method:** [Required]
- **Result:** Pass / Fail / Not tested
- **Evidence location:** [Required]
- **Completed at (UTC):** [Required]
- **Limitations / follow-up:** [Required if applicable]

**Go/no-go:** Missing security, accounting, reconciliation, or shutdown evidence blocks consequential traffic. Compiling this handbook does not change that status.

## 4. Post-deployment monitoring

### 4.1 Correlation and evidence handling
Correlate business-operation IDs with request identities, wallets, permits, dispatch attempts, receipts, ledger/refund entries, and upstream references where available.

Keep raw request keys in access-controlled records, not high-cardinality metric labels. Do not log secrets, authentication headers, sensitive arguments, or unredacted tool responses. Set retention and access policy before launch.

Use native metrics where available; otherwise implement structured-log or durable-record checks. Alert names and dashboard references must be mapped to actual instrumentation before acceptance.

### 4.2 Integrity monitoring
Critical signals:
- Multiple gateway dispatches or debits for one accepted request identity.
- Confirmed duplicate downstream effects for one intended business operation.
- Unauthorized invocation or confirmed bypass.
- Spending beyond an authorized limit.
- Suspected credential or signing-key compromise.

**Response:** Immediately block new affected dispatches and activate Section 5.

### 4.3 Accounting and reconciliation monitoring
Create an operator work item for:
- Every `delivery_uncertain` result.
- Receipt/audit-write failures or effects without terminal accounting.
- Refund failure, unresolved reconciliation, or stuck reservation.
- Reconciliation backlog growth or an item exceeding its approved investigation window.

Quarantine affected operations from automatic retries. Distinguish slow active calls from orphaned work using configured call timeouts and reconciliation grace periods, including rolling-deployment safety bounds.

### 4.4 Availability and configuration monitoring
Monitor:
- PostgreSQL/Redis health and dependency-degradation signals.
- Upstream latency, errors, timeouts, and rejected responses.
- Signing failures, authentication failures, and unexpected denial patterns.
- Changes to deployed revision, trust settings, tool bindings, signing keys, and credentials.
- Unexpected outbound destinations or attempted direct agent-to-upstream access.

Baseline-based latency/error thresholds must be approved before launch. Integrity violations are immediate stop conditions, not baseline-tuned warnings.

### 4.5 Operating schedule
**Each operating day**
- Reconcile intended operations, gateway attempts, charges/refunds, receipts, and independent upstream effects.
- Review uncertainty, pending refunds, stuck reservations, oldest unresolved items, and assigned deadlines.
- Check remaining exposure and deployment/configuration drift.

**After every deployment**
- Record the exact version inventory and inspect security configuration.
- Verify dependencies.
- Run one capped canary covering authority, dispatch, receipt verification, and replay.
- Independently verify its downstream effect before increasing traffic.

**Weekly**
- Review alert quality, incidents, backlog age, capacity, and staffing.
- Check backup success and rehearse restoration on the approved schedule.
- Reassess exposure and scope. Expansion requires a new readiness review.

### 4.6 Alert record
- **Alert / actual metric or log query:** [Required]
- **Severity / threshold / evaluation window:** [Required]
- **Dashboard / evidence link:** [Required]
- **Primary / backup recipient:** [Required]
- **Runbook / shutdown reference:** [Required]
- **Last exercised / result:** [Required]

## Dependency health for demo echo and tracing

In Agent Middleware (Preview), `/health/dependencies` reports dedicated demo echo configuration separately from advertised demo availability under `upstream_mcp`:

* `upstream_mcp.demo_echo` reports whether `MCP_DEMO_ECHO_ENABLED` is turned on (`enabled: true` or `false`) and its registration status (`registered`, `not_configured`, or `unavailable`).
* `upstream_mcp.demo_availability` reports whether the gateway advertises `partner.echo` through `ENABLE_DEMO_TENANT` and `DEMO_ALLOWED_TOOLS=partner.echo`, with its own `enabled` boolean and status.
* When either enabled check fails, `/health/dependencies` includes a sanitized `reason` code (such as `registration_missing`, `registration_inactive`, or `budget_exceeded`) without exposing secrets or credentials. Discovery failures such as `discovery_timeout` appear in the startup log, not in the health response; after a failed discovery with no registration, health reports `registration_missing`.

Disabling `MCP_DEMO_ECHO_ENABLED` does not hide an unavailable advertised demo in monitoring. `/health/dependencies` and `scripts/ops/uptime_probe.py` verify echo upstream registration, not live upstream reachability; passing those checks does not prove that a demo call will succeed. When upgrading operators who run `scripts/ops/uptime_probe.py` on a separate host, deploy the updated probe before rolling out the split gateway health schema so valid disabled states (`enabled: false`, `status: not_configured`) are accepted alongside legacy responses.

Optional Langfuse tracing is off by default and activates only when `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, and `LANGFUSE_HOST` (HTTPS, or HTTP for local loopback only) are all set in the gateway environment. Remove active Langfuse entries from `.env` before rolling back to an older gateway release.

## 5. Incident response

### 5.1 Classification
- **Critical:** Duplicate consequential effects, unauthorized dispatch, budget overrun, or suspected credential/key compromise. Stop new affected dispatches immediately.
- **High:** Missing accounting or refund/reconciliation/infrastructure failures threatening correctness. Pause the affected tool or wallet.
- **Reconciliation case:** Isolated uncertainty consistent with documented semantics. Hold that operation; escalate if material, accumulating, or beyond its response target.

### 5.2 Response procedure
1. **Contain.** Use the exact tested dispatch-blocking control from Section 2. Revocation does not cancel already dispatched calls or fence a paused worker that already holds a dispatch claim. Preserve read-only investigative access and account for in-flight operations.
2. **Preserve evidence.** Capture UTC timestamps, deployed versions, operation/request identifiers, state transitions, receipt/ledger links, and upstream references. Exclude secrets and sensitive content.
3. **Determine downstream status.** Use an authoritative, read-only lookup for initial triage. Gateway timeouts, missing receipts, and dispatch claims do not independently prove execution or non-execution. This preliminary lookup does not authorize replacement; Step 5 requires a fresh post-fence check.
4. **Reconcile.** Use supported reconciliation mechanisms. Do not directly edit balances, clear request identities, delete idempotency records, or reset reservations to restore service.
5. **Control replacement actions.** Never automatically retry uncertainty under a new key. First establish that the original attempt cannot later dispatch and resolve outstanding sends. Then obtain a fresh authoritative non-execution lookup after fencing completes and outstanding sends are resolved, with provider finality/consistency sufficient to cover the original operation. An earlier lookup is insufficient because the original could have executed before fencing. Replacement also requires explicit approval and linkage to the original operation. If post-fence non-execution, outstanding-send resolution, or prevention of later dispatch cannot be established, quarantine the operation.
6. **Repair and validate.** Reproduce the failure in isolation, add a regression test, and validate the recovery candidate. Verify database compatibility before rollback; migrations may prevent older images from restarting.
7. **Recover gradually.** Obtain incident-lead approval, run one capped canary, verify accounting and independent upstream outcome, then restore traffic incrementally. Critical incidents also require pilot-owner restart approval.
8. **Review.** Complete the incident log, reconciliation reports, root-cause analysis, and corrective actions with owners and deadlines.

### 5.3 Credential or signing-key compromise
- Disable affected authority and dispatch paths using the tested containment procedure.
- Before recovery, explicitly disable the affected signing `kid` with `status="disabled"` through the approved operator/service procedure. Rotation or retirement alone is not sufficient: a redeploy can leave the old key active, and a stale replica can reactivate a retired key. Follow the [signing-key compromise procedure](https://github.com/agentmiddleware/agent-middleware/blob/main/gateway/docs/key-management.md#compromise-response) and its current-posture limitations. There is no public admin rotation/disable endpoint or implemented KMS integration to assume.
- Rotate credentials through the approved process without including secret values in incident records.
- Preserve historical public-key material and identify potentially affected operations and receipts.
- Do not accept receipts or permits under the disabled key as valid authorization. Preserve historical evidence, but treat receipts issued during the compromise window as requiring further corroboration. Previously retained offline key snapshots do not automatically learn the disabled status; notify consumers and refresh their trust decisions.
- Do not delay disabling a compromised signing key for reconciliation. For upstream bearer-token rotation, reconcile stale/in-flight attempts before rotation only where safe and consistent with the deployment's credential-redaction limitations. If immediate rotation is required, restrict captured results and investigate possible reflected old credentials.

### 5.4 Communications
- Open a timestamped incident record and assign the incident lead.
- Notify the pilot owner at critical/high declaration.
- Update at least hourly while active: containment, affected operations, confirmed exposure, uncertainty, and next steps.
- Do not report non-execution without authoritative evidence.
- Record internal and any required external notification decisions and approvals.

### 5.5 Recovery and closure gates
- Fault contained; affected authority and credentials appropriately secured.
- For signing-key compromise, the affected `kid` is confirmed disabled and no replica can sign under it; replacement signing material and consumer key-status handling are verified.
- Affected operations reconciled or explicitly quarantined with owners and deadlines.
- Authorization, dispatch, budget, refund, and accounting invariants checked.
- Recovery candidate validated, compatibility checked, and canary successful.
- Restart approved and monitoring confirms expected behavior.
- Residual risks accepted by the pilot owner and corrective actions assigned.

## 6. Incident log template

Copy this section for each incident into the approved incident system or restricted record location. Preserve this handbook's blank template.

### Incident summary
- **Incident ID / title:** [Required]
- **Severity:** Critical / High / Reconciliation case
- **Status:** Investigating / Contained / Recovering / Monitoring / Closed
- **Detected at (UTC) / detection source:** [Required]
- **Incident lead / on-call operator:** [Required]
- **Reconciliation owner / security contact:** [Required as applicable]
- **Next update due (UTC):** [Required]

### Deployment and affected scope
- **Environment / tenant:** [Required]
- **Gateway commit / image digest:** [Required]
- **SDK versions / database revision:** [Required]
- **Upstream origin / exact tool:** [Required]
- **Affected wallets / permits / time window (UTC):** [Required]
- **Related incidents / reconciliation reports:** [References]

### Impact
- **Intended business action:** [Description]
- **Observed failure:** [Facts]
- **Confirmed downstream effects:** [Facts or unknown]
- **Gateway credits debited / refunded / unresolved:** [Amounts]
- **Confirmed monetary impact / currency:** [Separate from credits]
- **Potential exposure still under investigation:** [Scope and basis]
- **Affected users / operations:** [Count or unknown]

### Timeline entry
Repeat for each event:
- **Event timestamp (UTC):** [Required; unknown if not established]
- **Discovered / recorded at (UTC):** [Required]
- **Actor / system:** [Required]
- **Observation or action:** [Facts]
- **Evidence reference:** [Restricted link]
- **Result / remaining uncertainty:** [Required]

### Containment record
- **Dispatch restriction applied:** [Exact control]
- **Applied by / at (UTC):** [Required]
- **Verification new dispatches are blocked:** [Evidence]
- **Original-attempt fencing / outstanding send status:** [Evidence or explicitly not established]
- **Outstanding in-flight operations:** [References]
- **Credentials / permits disabled or rotated:** [Identifiers only]
- **Evidence preserved at:** [Restricted location]

### Findings and recovery
- **Confirmed facts and supporting evidence:** [Required]
- **Unproven hypotheses:** [Explicitly separated]
- **Root cause:** Confirmed / Suspected / Unknown
- **Repair / configuration change:** [Reference]
- **Regression results:** [Version and evidence]
- **Migration / rollback compatibility:** [Evidence]
- **Recovery approver / approval time:** [Required]
- **Canary operation / accounting / upstream result:** [Evidence]
- **Traffic restored at (UTC):** [Time or not restored]

### Closure
- **Reconciliation reports:** [Links]
- **Unresolved/quarantined operations / owners / deadlines:** [Required if any]
- **Residual risk / acceptance authority:** [Required if any]
- **Corrective actions / owners / due dates:** [Required]
- **Notification decisions and approvals:** [References]
- **Next review date:** [Required if follow-up remains]
- **Closure approver / timestamp:** [Required]

## 7. Reconciliation report template

Copy this section for each intended business operation. Include every associated request identity and upstream reference: different keys may represent accidental retries of the same business action.

### Report identification
- **Report ID / related incident ID:** [Required]
- **Status:** Open / Awaiting upstream evidence / Action approved / Resolved / Quarantined
- **Prepared by / reviewer:** [Required]
- **Created / last updated (UTC):** [Required]
- **Environment / tenant / exact tool:** [Required]
- **Gateway commit / image digest / database revision:** [Required]

### Operation identity
- **Business-operation ID:** [Required]
- **Intended action and approved limits:** [Required]
- **Wallet / permit / API-key identifier:** [Identifiers only; no secret key values]
- **Request identities:** [Restricted references to all associated keys]
- **Request payload hash / method / scope of bytes hashed:** [Required if available]
- **Dispatch-attempt IDs:** [References or unavailable]
- **Receipt IDs:** [References or missing]
- **Ledger debit / refund IDs:** [References or absent]
- **Upstream transaction / operation references:** [References or unknown]

### Evidence register entry
Repeat for each evidence source:
- **Evidence ID / restricted location:** [Required]
- **Source system / collection method / collector:** [Required]
- **Captured at (UTC):** [Required]
- **Relevant event time (UTC):** [Time or unknown]
- **Integrity hash / method:** [Where applicable]
- **What this establishes:** [Specific fact]
- **Limitations / conflicting evidence:** [Required if any]

For each receipt:
- **Offline verification result:** [Exact verifier status and reason]
- **Verifier version:** [Required]
- **Signing-key ID:** [Required if available]
- **Trusted key-snapshot reference / provenance:** [Required]
- **Compromise-window concerns:** [Assessment]

A missing key or unavailable verifier is not the same as an invalid signature. A valid signature authenticates issuer claims, not independent downstream effects.

### Accounting and delivery findings
- **Gateway attempt states / timestamps:** [Evidence]
- **Gateway dispatch count:** [Observed count or unknown; state evidence basis]
- **Debit count / total credits:** [Required]
- **Refund count / total credits:** [Required]
- **Net gateway charge:** [Debits less refunds, expressed as positive net cost]
- **Reservation amount / release status:** [Required]
- **Receipt outcome / signed charge:** [Required if available]
- **Independent downstream effect count:** [Confirmed count or unknown]
- **Downstream amount / currency:** [Separate from gateway credits]
- **Authoritative read-only lookup / result / consistency limitations:** [Required]
- **Original-attempt fencing evidence / verified at (UTC):** [Required before replacement; otherwise record not established]
- **Paused workers / queued or in-flight sends / replicas covered:** [Evidence that none can later dispatch the original attempt]
- **Fencing completion / outstanding sends resolved at (UTC):** [Both timestamps and evidence]
- **Post-fence lookup time / authority / finality evidence:** [Required before replacement; lookup must follow fencing completion and resolution of outstanding sends]
- **Outstanding discrepancy:** [Description or none]

### Outcome classification
Select one and cite supporting evidence:
- [ ] **Not executed:** Authoritative evidence establishes non-execution.
- [ ] **Executed once:** Independent upstream evidence establishes one effect.
- [ ] **Duplicate effects:** Independent evidence establishes multiple effects.
- [ ] **Unknown:** Available evidence cannot determine execution.
- [ ] **Other discrepancy:** [Describe precisely]

- **Supporting evidence:** [References]
- **Evidence limitations:** [Required]

Do not infer non-execution from a timeout, missing receipt, or an absent result in an eventually consistent lookup. A non-execution observation is not evidence that a paused original worker cannot later send.

### Resolution and approval
- **Decision:** No action / Supported reconciliation / Refund / Downstream compensation / Replacement operation / Continue quarantine
- **Rationale and evidence:** [Required]
- **Approved by / at (UTC):** [Required before corrective action]
- **Supported procedure / runbook used:** [Reference]
- **Action performed by / at (UTC):** [Required if action taken]
- **Resulting receipt / ledger / upstream references:** [Required if applicable]
- **Post-action verification:** [Evidence]
- **Replacement business-operation and request references:** [Required if approved]

**Replacement gate:** No automatic new-key retry. First verify fencing that prevents any later dispatch by the original attempt and resolve outstanding sends. Then obtain a fresh authoritative non-execution lookup after fencing completes and outstanding sends are resolved. Record the lookup's time, authority, and provider finality/consistency evidence: a stale or eventually consistent negative lookup is not conclusive. Evidence from before fencing is not sufficient because an effect could occur between that lookup and fencing. Replacement also requires explicit approval and linkage to the original operation. Fencing evidence must cover paused workers, queued/in-flight sends, and every replica that can resume the original attempt. Pausing new traffic, permit revocation, and a read-only status lookup alone do not establish this. If the original attempt may still resume or send, keep the operation quarantined; do not assume the gateway provides a built-in send fence. Keep it quarantined as well if a conclusive post-fence lookup or outstanding-send resolution is unavailable. Downstream compensation is a separately authorized action, not a replay.

### Completion checks
- [ ] Every known request identity for the operation was examined.
- [ ] Dispatch, debit, refund, and reservation records were cross-checked.
- [ ] Receipt signatures and trusted key provenance were checked where available.
- [ ] Independent upstream evidence was reviewed.
- [ ] No duplicate refund or reservation release was introduced.
- [ ] No direct balance edits, reservation resets, or idempotency-record deletion were used as a shortcut.
- [ ] Any replacement or compensation is explicitly approved and linked.
- [ ] Original-attempt fencing was verified before any replacement was approved. Outstanding sends were resolved, and a later authoritative lookup conclusively established non-execution before approval.
- [ ] Remaining uncertainty and evidence gaps are recorded.

### Final disposition
- **Resolved:** Evidence and accounting agree; reviewer approval is recorded.
- **Quarantined:** Outcome remains uncertain; replacement execution is blocked, an owner is assigned, and the next review is scheduled.

- **Disposition / approver / timestamp:** [Required]
- **Remaining action / owner / next review:** [Required if unresolved]

## 8. Approval and change control
- **Checklist evidence reviewed by / at:** [Required]
- **Monitoring and alert rehearsal approved by / at:** [Required]
- **Shutdown/reconciliation/recovery rehearsal approved by / at:** [Required]
- **Residual risks and explicit limits:** [Required]
- **Pilot launch decision:** Not approved / Approved for stated capped scope
- **Pilot-owner signature or approval reference / timestamp:** [Required]

Changes to tools, data sensitivity, exposure, credentials, signing behavior, deployment topology, or failure semantics require review before rollout. Preserve prior approvals and version references.

Documentation completion is not deployment completion. This handbook remains a draft until operational fields, evidence, and approvals are supplied.

## 9. Source references
Sources reflect the repository review, not independent validation of a hosted deployment:
- [Primary repository at reviewed commit](https://github.com/agentmiddleware/agent-middleware/tree/f4f5124e7fd9c9ca647bcb85aebd3102effac4f1)
- [Security limitations](https://github.com/agentmiddleware/agent-middleware/blob/f4f5124e7fd9c9ca647bcb85aebd3102effac4f1/gateway/SECURITY_LIMITATIONS.md)
- [Failure semantics](https://github.com/agentmiddleware/agent-middleware/blob/f4f5124e7fd9c9ca647bcb85aebd3102effac4f1/gateway/docs/failure-semantics.md)
- [Proof matrix and coverage caveats](https://github.com/agentmiddleware/agent-middleware/blob/f4f5124e7fd9c9ca647bcb85aebd3102effac4f1/gateway/docs/PROOF_MATRIX.md)
- [Gateway license](https://github.com/agentmiddleware/agent-middleware/blob/f4f5124e7fd9c9ca647bcb85aebd3102effac4f1/gateway/LICENSE.md)
- [Reported reservation-release issue #434](https://github.com/agentmiddleware/agent-middleware/issues/434)
- [Reviewed refund/release guard](https://github.com/agentmiddleware/agent-middleware/blob/f4f5124e7fd9c9ca647bcb85aebd3102effac4f1/gateway/app/services/refund_reconciliation.py#L774-L855)
