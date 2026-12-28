---
title: Permits
section: Concepts
order: 1
description: A Permit binds a wallet and API key to tools, scope, Credits, and expiry.
---

# Permits

A Permit is signed authority for a wallet scoped agent. It defines what a Call may do before the gateway considers a debit or tool invocation.

A Permit binds:

- An issuer wallet and a subject wallet.
- An optional subject API key.
- Allowed tools and scopes.
- A maximum amount of Credits.
- An expiry and revocation state.

For example, a Permit for `partner.echo` can carry `tool:partner.echo:invoke` and `billing:charge` scopes. The gateway checks the wallet, key, tool, scope, budget, expiry, revocation, and signature before charging.

`POST /v1/permits` creates a Permit and requires an `Idempotency-Key` header. Permits are reusable budget envelopes. A live single action Permit issuance path is frozen in the current repository.

`POST /mcp` can also mint a Permit. When a wallet scoped API key calls a tool without a permit id, the gateway can mint one single tool Permit for that wallet and tool, then evaluate it. Auto-mint is enabled for the demo tenant and is opt-in for non-demo tenants, using `MCP_AUTO_MINT_SELF_ISSUED_PERMIT`, `MCP_AUTO_MINT_SELF_ISSUED_PERMIT_TENANTS`, or `MCP_AUTO_MINT_SELF_ISSUED_PERMIT_KEY_IDS`. Without an opt-in, a non-demo call without a permit id is refused with `self_issued_permit_auto_mint_disabled`. The key's tool allowlist is enforced before minting. The gateway signs the Permit. The agent does not. The signed issuer wallet on that path is the caller's wallet. Auto-mint does not verify a signed agent origin: a tool configured for signed intent, or a request carrying an intent header, requires an existing Permit instead. For those calls the gateway verifies the signed intent before permit evaluation. Authentication is the API key. An enterprise bearer is not an agent origin signature. The governed pipeline checks a present enterprise bearer after permit validation. An unkeyed retry verifies that bearer earlier, before a permit is minted. If that earlier verification fails, the call is `idempotency_key_required` and nothing is minted. A call rejected before that evaluation does not return a receipt ID, and no portable receipt exists, unless the refusal stored a denial receipt.
[Typed actions for consequential tools: SDK helpers, fixture example, and issuance limits](https://github.com/agentmiddleware/agent-middleware/blob/main/gateway/docs/concepts/typed-actions.md).

Read [Calls and request keys](/docs/calls-and-request-keys/) to see how a Call presents a Permit. Read [Credits](/docs/credits/) for the budget rule.
