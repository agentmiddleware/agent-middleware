# AMW product principles

Short principles for Agent Middleware product and docs work. Each bullet is grounded in an existing repo doc. This file adds no customer, revenue, or metric claims.

## Governed calls

- Risky agent tool calls require a signed permit that limits tools, budget, and expiry. [README.md](../README.md)
- For each accepted request key, the gateway dispatches a configured upstream call at most once and debits at most once. [README.md](../README.md)
- A finalized receipt is signed and can be checked offline. It signs request and response hashes, not raw tool content, and cannot prove a remote effect happened. [README.md](../README.md)
- Credits are internal metering units, not money. [README.md](../README.md)

## Real data only

- Do not invent customers, wallets, keys, receipts, ledger entries, metrics, or claims in product code, shipped fixtures, docs, examples, or user facing copy. Anything the product records must come from the product. [AGENTS.md](../AGENTS.md)

## Trust boundaries

- Prevent unauthenticated access to state-changing or execution endpoints, and keep one wallet from reading or mutating another. [Threat model](../gateway/docs/threat-model.md)
- Read [Security Limitations](../gateway/SECURITY_LIMITATIONS.md) before relying on the gateway for a consequential action. [README.md](../README.md)

## Evidence over claims

- Attach run evidence from `scripts/correction_loop/evidence.py`, not a claim, under Validation on pull requests. [Correction loop](correction-loop/README.md)
- Before claiming a change works, drive the matching surface in [.claude/skills/verify/SKILL.md](../.claude/skills/verify/SKILL.md).
