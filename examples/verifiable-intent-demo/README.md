# Verifiable Intent checkout demo (Agent Middleware)

Run this command from the repository root:

```bash
bash examples/verifiable-intent-demo/run.sh
```

## What you see

A user issues a compact Verifiable Intent (VI) mandate that allows merchant `192.0.2.10` (RFC 5737) at most 50.00 USD (5000 cents) per checkout. An agent then calls a simulated checkout tool through an in process Agent Middleware (AMW) gateway.

1. ALLOW: 29.99 USD at `192.0.2.10` succeeds, AMW writes a success receipt, and the merchant stub runs once.
2. RETRY: the same request key returns the original receipt and does not dispatch the merchant stub again.
3. BLOCK: 75.00 USD exceeds the intent max. AMW records a failed_refunded receipt and the merchant stub does not run.
4. BLOCK: merchant `192.0.2.11` is outside the allowlist. Same receipt outcome, still no merchant dispatch.

Receipts printed at the end include the intent id (from the tool arguments), the AMW policy or tool outcome, the request hash, the request key used for allow/retry, and offline Ed25519 verification of the portable allow receipt.

## Expected output shape

Receipt ids vary per run. A real id is `rcpt-` plus 16 hex characters.

```text
Verifiable Intent + Agent Middleware checkout demo
AMW status: Preview
Checkout: simulated local stub (no card data, no network payment calls)
User intent: vi-intent-<hex> allows merchant 192.0.2.10 at most 5000 USD cents

Cases:
  ALLOW  ORD-1001 amount=2999 cents merchant=192.0.2.10
  RETRY  same request key, merchant stub still dispatched once
  BLOCK  ORD-1002 amount=7500 cents (over intent max)
  BLOCK  ORD-1003 merchant=192.0.2.11 (not allowed)

Allow receipt:
  receipt_id: rcpt-<16-hex-chars>
  intent_id: vi-intent-<hex>
  tool: demo.checkout.complete
  outcome: success
  ...
Merchant stub dispatches: 1
Offline Ed25519 receipt verification: verified
```

Artifacts land in `examples/verifiable-intent-demo/output/` (`intent.json`, `receipt-bundle.json`, `trust-keys.json`, `decisions.json`).

## Spec notes

Constraint type names and fulfillment fields follow Verifiable Intent draft v0.1 `spec/constraints.md` (allowed merchants and payment amount range in integer minor units). Signing uses ES256 over P-256, matching the reference crypto in the VI repository. This demo uses a compact signed IntentMandate rather than a full SD-JWT L1/L2/L3 chain.

VI repository: https://github.com/agent-intent/verifiable-intent

## Limitations

* AMW is in Preview.
* The checkout tool is a local simulated stub. No real payments, no card data, and no network calls to Mastercard or any payment network.
* Verifiable Intent is a draft specification (v0.1). This example implements a compact form of the L2 constraint vocabulary for a short demo, not a production credential stack.
* The demo pins the user public key and intent id in the local checkout gate, outside agent controlled tool arguments. It still omits the full VI credential chain.
* This project is not affiliated with or endorsed by Mastercard or Google.
