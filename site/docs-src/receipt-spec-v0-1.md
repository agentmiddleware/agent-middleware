---
title: Receipt spec v0.1
section: Reference
order: 5
description: Read the draft portable Receipt format and verification boundary.
---

# Receipt spec v0.1

Preview

The [Receipt format v0.1](https://github.com/agentmiddleware/agent-middleware/blob/main/spec/receipt-v0.1.md) is a draft interoperability spec. Its version is the document version. The current gateway's portable response has a separate `schema_version` field set to `1.0`.

Install the [Python SDK](/docs/python-sdk/) with its `verify` extra. Set `AMW_API_KEY` to your wallet key and `AMW_EXPECTED_ISSUER` to the issuer confirmed by your operator through a trusted channel. Configure the issuer independently of the API URL. Replace `YOUR_RECEIPT_ID` with the ID from your Call.

```bash
API_URL='https://api.agentmiddleware.dev'
curl -fsS -H "X-API-Key: $AMW_API_KEY" \
  "$API_URL/v1/receipts/YOUR_RECEIPT_ID/portable" > receipt.json
curl -fsS "$API_URL/.well-known/trust-keys.json" > trust-keys.json
amw verify --bundle receipt.json --keys trust-keys.json --expect-issuer "$AMW_EXPECTED_ISSUER"
```

The bundle carries `signing_input`, `signature`, and `kid`. The SDK command above checks plain Ed25519 signatures over the exact UTF-8 bytes of `signing_input`. Do not serialize the parsed payload again. For a tagged `Ed25519-sha256-envelope` signature, use the [standalone Python verifier](/proof/). It also handles the canonical hash envelope used for that form.

Read claims from the signed input. The signed payload names the Permit, wallet, tool, outcome, cost, request and response hashes, and any available gateway linkage. A key set can include active, retired, and disabled keys. Disabled keys cannot verify a Receipt.

Verification establishes the issuer's signed claim, not whether the upstream effect occurred or whether the ledger row matches the signed identifier. See the [key set format](https://github.com/agentmiddleware/agent-middleware/blob/main/spec/key-set-v0.1.md), [test vectors](https://github.com/agentmiddleware/agent-middleware/tree/main/spec/test-vectors), and [Limits](/docs/limits/).
