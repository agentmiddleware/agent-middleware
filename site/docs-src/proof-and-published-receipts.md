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
