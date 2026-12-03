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

`POST /mcp` can also mint a Permit. When a wallet scoped API key calls a tool and does not send a permit id, the gateway mints one single tool Permit for that wallet and that tool, then evaluates it. The gateway signs the Permit. The agent does not. The signed issuer wallet on that path is the caller's wallet. The gateway does not verify a signed agent origin before permit evaluation. A call rejected before that evaluation does not return a receipt ID, and no portable receipt exists, unless the refusal stored a denial receipt. The conditions and the audit trail are in the permit format draft, `spec/permit-v0.1.md`, in the repository. A planned change on branch `amw/security-automint-optin` would make this auto-mint opt-in for non-demo tenants. That change is not shipped.

Read [Calls and request keys](/docs/calls-and-request-keys/) to see how a Call presents a Permit. Read [Credits](/docs/credits/) for the budget rule.
