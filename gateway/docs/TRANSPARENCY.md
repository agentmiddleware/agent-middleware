# Checking a sealed wallet log

This opt-in feature proves membership or absence **within the supplied signed log**
for a specified wallet and UTC interval. A provider can have effects outside AMW.
A witness signs what it observes and cannot establish whether the gateway
recorded every real-world action. Avoid inferring non-delivery from a missing
record, an open interval, an outage, a period before activation or a disabled
logging interval.

## Operating the gateway

Apply the migrations and set `TRANSPARENCY_ENABLED=true` consistently on all
replicas. Each new receipt, signed outcome and signed negative audit event
contributes a commitment in its own write transaction. An invocation with both
a denial event and a denial receipt has two commitments. Existing signed data
stays unchanged. Wallet-less events belong to a separate operator stream.

The MCP transport also records early refusals when the normal pipeline
has no signed audit event. It uses only the authenticated wallet and key,
a fixed endpoint name and the normalized action hash when available.
Malformed requests can lack an action hash. Requests blocked outside the
application, including by edge controls, body limits and rate limits, are
outside this stream. Investigate any `MCP refusal audit unavailable` warning
as a gap in coverage.

The worker closes UTC ten-minute intervals every minute, including empty
intervals after the first entry. Under a backlog, each pass closes up to
12 intervals per wallet. A sequence gap or a missing predecessor stops that
wallet's sealing. Bootstrap admins can check `GET /v1/pilot/status` for
`transparency.overdue_batches`, `oldest_unsealed_lag_seconds` and
`unattested_checkpoints`. Investigate delayed seals before relying on an
export. The witness and timestamp authority are external. Their availability
never gates tool dispatch.

Get `/v1/transparency/batches/{period}` with a wallet key, where `period` is
the start time in Unix seconds divisible by 600. Operators can pass
`?wallet_id=` for the gateway stream or specify a wallet. The end is exclusive.
The batch contains ordered commitments, the AMW signature, exact checkpoint
signing input, and any attached witness and timestamp evidence. A missing
checkpoint returns 404. A checkpoint awaiting evidence contains null fields.
Neither condition establishes absence.

## Independent witness

Keep the witness private key and its durable history outside AMW. Pin gateway
keys independently and persist one predecessor per wallet. For each expected
period in order, use `amw.prepare_witness_message(proof, keys, wallet_id=wallet,
period=start, previous=last_digest, offset=last_count)`. On first enrollment
use `None` and zero, with an independently established starting period.
This verifies the original signature, interval, preceding digest, sequence
offset and Merkle root. Refuse divergent heads, rewinds and skipped intervals.
Persist the signed head before returning its countersignature. For the next
period use the SHA-256 hex digest of the current UTF-8 `signing_input` and
advance the offset by its signed count.

Sign the returned bytes with the independent Ed25519 key. Request an RFC 3161
SHA-256 timestamp over those same bytes concatenated with the raw witness
signature. Request certificate inclusion. The gateway accepts the DER
TimeStampResp, including the token and signer certificate.

Configure `TRANSPARENCY_WITNESS_PUBLIC_KEY_B64` with the base64 raw 32-byte
witness public key and `TRANSPARENCY_TSA_CA_FILE` with an independently trusted
PEM CA file. A bootstrap admin posts the padded standard base64
`witness_signature` and `timestamp_response` fields to
`/v1/transparency/batches/{period}/attest?wallet_id={wallet}`.
Only a verified attestation is recorded. Identical retries are safe and a
conflicting replacement is rejected. Re-export the batch for offline use.

## Offline checks

Install the Python SDK with its verify extra. Use OpenSSL 3 with `openssl ts`.
Obtain gateway keys, a witness public key and a TSA CA file through trusted
channels separate from the proof. Check the wallet and period independently.

```sh
b2a-verify-receipt --log --bundle "$BATCH" --keys "$GATEWAY_KEYS" \
  --wallet "$WALLET" --period "$START" --witness-key "$WITNESS_KEY_FILE" \
  --tsa-ca "$TSA_CA_FILE" --include-receipt "$PORTABLE_RECEIPT"
```

Omit `--include-receipt` to check completeness alone. Use
`--absent-receipt-id` or `--absent-action` to check an ID or exact
lowercase SHA-256 request hash. Action absence is indeterminate if any leaf
lacks a request hash. The verifier reconstructs the full ordered Merkle tree.
An inclusion check also verifies the portable receipt signature and its exact
signing-input digest.

For multiple intervals, supply a JSON array of consecutive exports and
`--until` with the independently expected exclusive end. Pin the preceding
checkpoint digest with `--previous` when available. Every interval must have
its own valid attestation, including empty intervals. The verifier checks
the timestamp certificate at issuance and at verification time. It cannot
validate expired TSA chains for archival use.

Exit 0 means verified, 1 means invalid or contradicted and 2 means
undetermined. Treat missing trust roots and outstanding evidence as pending.
The gateway test `tests/test_transparency.py` uses local, ephemeral witness
and TSA keys and does not contact an outside service.
