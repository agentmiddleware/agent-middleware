---
title: Proof and published receipts
section: Trust
order: 3
description: Verify the published sample Receipt offline and understand what it proves.
---

# Proof and published receipts

Verify the historical sample from the [published proof page](https://www.agentmiddleware.dev/proof/). It is a self issued `partner.echo` Receipt. It is not customer evidence or a test of the deployment running today.

## Try a signature check

Open the [payout retry receipt](/proof/?sample=replay#inspector) and select **Verify signature**. Select **Tamper with copy** to change one digit in the charge. The browser checks the edited bytes against the same signature. Select **Restore original** to check the original bytes again.

The [retry demo](/#retry-demo) uses a local payout simulator. No money moved. Its call and debit counts are separate test observations. The signed receipt covers one gateway result. For this payout sample the expected issuer label is `http://sandbox`. Use its own matching downloads for offline verification.

The payout demo loses the reply after AMW records success. In a separate [Stripe sandbox test](/docs/put-a-refund-tool-behind-amw/#test-a-stripe-refund), the tool’s reply was lost before it reached AMW. The original receipt stayed `delivery_uncertain` even after a provider lookup confirmed the refund.

## Reproduce the payout locally

From the [repository](https://github.com/agentmiddleware/agent-middleware) root with Bash and `uv` installed, run the payout example. It simulates a lost reply, checks that a retry returns the same Receipt, rejects the changed amount and verifies a single dispatch to the simulator.

```bash
bash examples/retry-safe-refund/run.sh
```

The example saves `receipt-bundle.json` and `trust-keys.json` in `examples/retry-safe-refund/output/`. To check ledger debits too, use the site recorder from the same root with the gateway requirements and Python SDK verification dependencies installed.

```bash
out=$(mktemp -d)
python -B site/record_retry_trace.py --output "$out"
cat "$out/retry-trace.json"
```

The recorder starts a fresh run. Compare the original and retry IDs within that run. Both must match `replay/receipt.json` in the output folder. The log should show one cumulative dispatch and one debit through the rejected change. The matching public keys are in `replay/trust-keys.json`.

Use the [staging checklist](/pilot/#staging-check) to assess your own evidence, then [connect a refund tool](/docs/put-a-refund-tool-behind-amw/) to test against your provider’s records.

## Verify the historical echo sample

Download the Receipt, matching public key snapshot, and standalone verifier. Then verify the saved files:

```bash
curl -fsSLO https://www.agentmiddleware.dev/proof/receipt.json
curl -fsSLO https://www.agentmiddleware.dev/proof/trust-keys.json
curl -fsSLO https://www.agentmiddleware.dev/proof/verify_receipt.py
curl -fsSLO https://www.agentmiddleware.dev/proof/jcs.py
python3 -m pip install cryptography
python3 verify_receipt.py \
  --bundle receipt.json \
  --keys trust-keys.json \
  --expect-issuer https://api.thisisatest.tech
```

Keep `https://api.thisisatest.tech` in `--expect-issuer` for this historical sample. That issuer matches the published Receipt and key snapshot.

Send live API requests to `https://api.agentmiddleware.dev`. Configure the expected issuer separately using the identity agreed with the operator through a trusted channel. The API hostname can change while the issuer stays the same.

The verifier makes no network request. Exit 0 means the Receipt matches the supplied key snapshot. Exit 1 means verification rejected it; exit 2 means the verifier could not determine a result. The command does not independently authenticate who supplied the snapshot. Pin the key through a trusted channel before relying on issuer identity.

The signature covers hashes of the request and tool response, not the response body or the correctness of the tool output. It does not prove that an upstream effect occurred. Read [Receipts](/docs/receipts/) and [Security limitations](/docs/security-limitations/).
