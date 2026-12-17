# Local backup and restore rehearsal

Use this rehearsal to check the [reference staging policy](reference-staging.md)
offline. Keep the four staging deployments stopped. The drill cannot reach
Railway, Slack, a remote database or an existing artifact store. It does
not install a timer or enable a workflow.

From the repository root, use Python 3.11 or newer with the gateway's
`cryptography` dependency installed. Run the policy and artifact checks.

```sh
python -m unittest discover -s scripts/ops -p test_staging_watchdog.py -v
python -m unittest discover -s scripts/ops/drill -v
```

## Disposable PostgreSQL check

The optional check requires a local Linux Docker socket and a trusted
`postgres:16-alpine` image already present on the host. It never pulls an
image. Use a host approved for running that image.

```sh
python -m scripts.ops.drill.postgres
```

The command starts two temporary instances with networking disabled. Each
uses a private PostgreSQL Unix socket, a read-only container filesystem and
memory-backed data and temporary directories. No host data is mounted.

1. The first database builds a small table and emits a custom-format
   `pg_dump`. The drill checks the exit status, size and archive signature.
   It accepts only this local fixture, buffered in memory and limited to
   8 MiB. Never substitute a staging or production dump.
2. A fresh in-memory AES-256-GCM key encrypts the dump with a random nonce.
   The authenticated metadata binds the generated target IDs, capture time
   and expiry. The temporary directory holds only nonce, ciphertext and
   authentication tag in a private file. The digest and catalog stay in memory.
3. The drill checks the SHA-256 digest and authenticates the entire artifact
   before sending bytes on stdin to `pg_restore` in the second, empty instance.
   Restore runs as one transaction and stops on the first error. A query checks
   the restored IDs, count and values. Failed checks produce no backup evidence.
4. The drill advances a test clock and checks the artifact survives until the
   seven-day boundary and expires there. The unit tests separately check the
   watchdog flags a backup at one hour and a fresh capture clears that fault.
   The rehearsal removes its temporary files on exit.

Treat any nonzero exit as a failed drill. Investigate locally without printing
dump data or keys. A successful run only demonstrates recovery of the fixture.
It does not establish provider retention, hourly delivery, key recovery,
application recovery time or a recovery point for staging.

Before live use, follow the [activation checklist](reference-staging.md#before-any-live-workflow)
and the [database recovery runbook](../../gateway/docs/backup-restore-runbook.md).
Production-grade capture needs an approved streaming encryptor, independent
key custody and verified ciphertext storage and expiry. Rehearse recovery
with the custodian against an isolated empty database and verify AMW schema,
application integrity and any state outside PostgreSQL. Keep live controls
disabled until the owner approves the targets, credential capabilities,
staffed windows, budget, alert routing and activation.
