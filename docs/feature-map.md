# AMW feature map

Shared names for humans and agents. Behavior is described from the **user**
(wallet holder / operator) and **API caller** (agent or SDK) point of view.
Based on `gateway/app/main.py` and `gateway/app/routers/`. Items marked
**unsure** need a human to confirm product intent.

## Core path (transaction integrity)

These are the features the gateway positioning text treats as the product:

| Name | Caller sees | Notes |
| --- | --- | --- |
| **MCP invoke** | `POST /mcp` (standard) and legacy `POST /mcp/messages` | Governed tool call: permit (or allowed auto-mint), idempotency key, debit, dispatch, receipt. |
| **Public MCP** | `POST /mcp/public` | Narrower public surface; do not confuse with the authenticated `/mcp` path. |
| **Action permits** | `POST/GET /v1/permits`, `/v1/action-permits` | Signed spend authority for a subject wallet and tool scope. |
| **Permit requests** | `/v1/permit-requests` | Request/approve flow before a permit exists. |
| **Quotes** | `/v1/quotes` | Price a call before committing a permit. |
| **Receipts** | `/v1/receipts` | Signed evidence of what was charged and dispatched. |
| **Evidence bundles** | `/v1/evidence` | Packaged verification material for a call. |
| **Billing / wallets** | `/v1/billing` | Balances, top-ups, expansions; Stripe where configured. |
| **API keys** | `/v1/api-keys`, admin variants | Authenticate callers; demo and dev key helpers are separate. |
| **Auth** | `/v1/auth` | Session/token style auth for non-key clients. |
| **Signing keys** | `/v1/signing-keys` | Trust plane keys that sign receipts and permits. |
| **Audit chain** | `/v1/audit` | Hash-chained events per wallet; verification endpoints. |
| **Policies** | `/v1/policies` | Wallet policy bundles (including human-approval flags). |
| **Approvals** | `/v1/approvals` | Human approval gate for governed actions. |
| **Self inspection** | `/v1/me` | Caller's own permits, alerts, and related views. |
| **Discovery** | `/.well-known/` and `/v1` discover routes | Agent.json / metadata for clients. |
| **Idempotency** | Header/body request keys on governed routes | Same key replays; new key is a new request. |

## Operator and trust adjacent

| Name | Caller sees | Notes |
| --- | --- | --- |
| **Health** | `/health`, dependency reports | Public vs detailed probes differ when proof surfaces are unmounted. |
| **Demo tenant** | `/v1/demo`, demo keys | Synthetic credits for trying the product; not production money. |
| **Dev keys** | `/v1/dev-keys` | Local/dev convenience; worthless outside local (see docs). |
| **KYC** | `/v1/kyc` | Verification records for wallets that need them. |
| **Webhooks** | `/v1/webhooks` | Outbound event delivery when enabled. |
| **X402 settlement** | `/v1/x402` | Settlement helper surface. **Unsure** how widely deployed. |
| **Pods** | `/v1/pods` | Multi-agent pod coordination. **Unsure** of production use. |
| **Preflight / launch** | `/v1/launch` | Launch checks before going live. |
| **Planner / optimizer** | `/v1/planner` | Optimizer request surface. |

## Proof surfaces (labeled non-core)

`main.py` calls out workloads beyond the core debit/dispatch/receipt path as
proof surfaces. Treat these as experimental or adjacent unless a doc says
otherwise:

| Name | Prefix | Status |
| --- | --- | --- |
| Agent communications | `/v1/comms`, `/v1/agent-comms` | Present in tree. **Unsure** of hosted availability. |
| Agent intelligence | `/v1/ai` | Present. **Unsure**. |
| AWI | `/v1/awi` | Present (base + enhanced). **Unsure**. |
| Content factory | `/v1/factory`, `/v1/content` | Present. **Unsure**. |
| Media engine | `/v1/media` | Present. **Unsure**. |
| IoT bridge | `/v1/iot` | Present. **Unsure**. |
| Oracle / broadcast | `/v1/oracle`, `/v1/broadcast` | Present. **Unsure**. |
| Red team / RTaaS | `/v1/security`, `/v1/rtaas` | Present. **Unsure**. |
| Sandboxes | `/v1/sandbox`, `/v1/sandbox/behavioral` | Present. **Unsure**. |
| Telemetry / APM | `/v1/telemetry`, `/v1/telemetry-scope` | Present. **Unsure**. |
| Protocol generation | `/v1/protocol` | Present. **Unsure**. |

## SDK and integrations (caller libraries)

| Name | Location | Notes |
| --- | --- | --- |
| **Python SDK (`amw-sdk`)** | `sdk/python/` | Receipt verify, MCP helpers, typed actions. |
| **TypeScript SDK** | `sdk/typescript/` | Client helpers for the same HTTP/MCP surfaces. |
| **Framework wrappers** | `integrations/*` | CrewAI, LangChain, AutoGen, OpenAI, Goose: governed tool wrappers. |
| **Examples** | `examples/` | Runnable demos; not the hosted product itself. |
| **Verifier vectors** | `verifier/` | Offline receipt vector checks used in CI. |

## Correction-to-check tooling (maintainer / agent process)

| Name | Location | Notes |
| --- | --- | --- |
| Correction log | `docs/corrections.jsonl` | Real review/fix evidence only. |
| Warn-only checks | `.github/scripts/corrections/` | `amw-no-em-dash`, `amw-comment-justification`, `amw-layer-boundary`, `amw-proof-section`. |
| Feature names | this file | Prefer these names in PRs and issues. |
