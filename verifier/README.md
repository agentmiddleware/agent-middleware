# Offline receipt verifier

License: Apache-2.0.

A receipt is only "verifiable without us" if anyone can check it with no account,
no network call to the issuer, and no gateway code. Two independent
implementations do that:

| Language | Receipts | Permits |
|---|---|---|
| Python ([`../sdk/python/`](../sdk/python/)) | `b2a_sdk.receipt_verifier.verify_bundle` (`b2a-verify-receipt` CLI) | `b2a_sdk.receipt_verifier.verify_permit_bundle` |
| TypeScript ([`../sdk/typescript/`](../sdk/typescript/)) | `verifyBundle` in `src/verify.ts` | `verifyPermitBundle` in `src/verify.ts` |

Neither imports the gateway. Both pass the shared vectors in
[`../spec/test-vectors/`](../spec/test-vectors/) (`receipts.json` and
`permits.json`).

```bash
# Python, from the repository root
pip install -e "./sdk/python[verify]"
b2a-verify-receipt --bundle receipt.json --keys trust-keys.json
python verifier/check_vectors.py

# TypeScript (Node 22.18+)
cd sdk/typescript && npm test
```

Exit codes of the CLI: `0` verified, `1` rejected (signature failed or the
bundle contradicts its signed bytes), `2` cannot tell (unknown key, malformed
input). Treat `2` as "go get the key set", not as fraud.

What verification proves and does not prove: [`../spec/README.md`](../spec/README.md).

## Archived receipts

Use `amw.verify_bundle` for current receipts and the current permit verifier for permits.
For a receipt **already known to come from the archived issuer contract**, use
`amw.verify_archived_receipt(bundle, keys, expected_issuer=issuer)` with trusted keys.
That entry point also verifies Ed25519 summary signatures over inputs larger than
4,096 bytes. Choose the contract from your own issuer policy before checking a
bundle. Never use a failed verification as permission to switch contracts.

The standalone Python script in `site/proof` recognizes the historical signature
tag as well. A valid P-256 signature is outside the supported receipt contract.
The verifier reports it as unsupported after authenticating its bytes. A bad
signature is invalid. Neither result authorizes accepting the receipt.

The standard CI command above checks the current suites and all 38 cases copied
unchanged from [the archived Apache-2.0 corpus](https://github.com/agentmiddleware/agent-middleware-spec/tree/443c2bd6f3f7f169db62604127a0470806bb13fb/spec/test-vectors).
The snapshots in `fixtures/archive` contain public test data. Never trust these
keys for a real receipt.
