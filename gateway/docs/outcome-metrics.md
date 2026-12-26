# Recovery metrics

From the gateway directory, run `python -m app.services.pilot_metrics` with
`DATABASE_URL` supplied by the environment. Use an existing pilot database
and read-only credentials. The command scans retained observation history in
a PostgreSQL read-only transaction or opens a local SQLite test file read-only.
It prints one aggregate JSON object and never calls the provider.

| Field | Interpretation |
| --- | --- |
| `receipts` | Dispatched, outcome-bound receipts, including those awaiting a first observation. |
| `confirmed` | Receipts with at least one trusted success or mismatch recorded by AMW. |
| `unresolved` | Receipts with no such confirmation, including those waiting for operator review. |
| `mean_first_confirmation_ms` | Mean elapsed time from receipt issuance to the first trusted confirmation recorded by AMW. Null when none qualify. Later revisions leave this duration unchanged. |
| `ever_mismatched` | Receipts with a trusted mismatch at any point in their history. |
| `duplicate_readbacks` | Receipts where a direct provider read contradicted the contract's exactly-one assertion while confirming a correlated effect. This is a subset of `ever_mismatched`. |

Each count uses receipts as its unit. Multiple receipts can refer to one
operation. Missing evidence, cancelled events and effects that become visible
after polling ends limit coverage. The report summarizes stored gateway
decisions without re-verifying signatures. For specific evidence, verify the
linked records as described in [the outcome pilot](outcome-pilot.md).

The [pilot status endpoint](innovation-pilot.md) tracks the current queue.
It counts a scheduled recheck as open even after a trusted confirmation.
Its unresolved count covers only queued work and lists operator review
separately.
