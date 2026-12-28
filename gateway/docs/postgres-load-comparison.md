# PostgreSQL gateway load comparison

Measure governed gateway overhead against a direct loopback provider baseline on
disposable local PostgreSQL. This is a localhost qualification procedure, not a
hosted staging or production battery.

## Why

`LoadResult.throughput_rps` historically divided request count by the sum of
per-request latencies. Concurrent work then appeared slower than wall-clock
reality. The local in-process echo battery also cannot quantify remote dispatch,
replay, or shared-permit contention on PostgreSQL.

## Pinned workload

| Setting | Value |
| --- | --- |
| Database | Disposable local PostgreSQL (`STATE_BACKEND=postgres`, `MCP_STRESS_DB_ISOLATED=1`) |
| Gateway workers | 2 Uvicorn workers sharing the database |
| Trust posture | Strict (`TRUST_MODE_ENABLED=true`, `ALLOW_LEGACY_UNPERMITTED_MCP=false`) |
| Provider | One loopback MCP partner with fixed delay (`MCP_REMOTE_PARTNER_FIXED_DELAY_MS=5`) |
| Request size | 64-byte call token payload |
| Rate limits | Disabled for the measurement window |
| Concurrency | 1, 10, 50 |
| Repetitions | 3 per case |
| Measured requests | At least 1,000 per repetition (setup and warmup excluded) |

Scenarios (fresh isolated operation sets each time):

1. `shared_permit`: many unique keys against one permit
2. `separate_permits`: one permit per unique operation
3. `completed_key_replay`: completed idempotency keys replayed intentionally
4. `same_key_race`: concurrent same-key requests; in-progress answers are not
   completed operations

Each scenario runs as a paired `direct` vs `governed` path.

## Measurement rules

- Start `perf_counter` immediately before launching the measured tasks and stop
  when the batch completes.
- Report requests/sec and successful logical operations/sec separately from that
  elapsed wall-clock sample.
- Keep per-request latency distributions, including failures.
- Reconcile unique operations against provider calls, durable effects, debit
  rows, permit spend, and signed receipts.
- Count intentional replays separately.
- Reject missing or incomparable samples.
- Never treat expected `idempotency_in_progress` responses as completed
  operations.

Record commit SHA, hardware facts, database and pool configuration, worker
count, request size, rate-limit posture, fixed partner delay, error classes,
p50/p95/p99, and elapsed time. Reports must omit credentials, raw keys, and tool
payloads.

## Baseline selection

1. Run the comparison on a quiet localhost machine against a disposable database
   provisioned as in [TESTING_TIERS.md](TESTING_TIERS.md).
2. Keep the direct path as the provider baseline. It is reported separately and
   is not the release gate.
3. Review the governed path results and promote one report to the approved
   same-machine reference only after human review.
4. Store candidate and reference JSON privately. Do not commit customer evidence.

## Proposed release gates

Against the approved reference, for every governed case:

- Zero accounting errors and unexpected failures
- Median throughput at least 90% of the reference median
- Median p95 at most 120% of the reference median
- Boundary values (exactly 90% / 120%) pass
- Direct-call overhead remains reported separately

Disable the performance threshold while investigating environmental drift.
Keep wall-clock measurement, the reviewed reference, and accounting checks in
force. Any release with duplicate effects or debits stays blocked.

Validate with:

```bash
python scripts/check_load_comparison.py \
  --candidate "$CANDIDATE_REPORT" \
  --reference "$APPROVED_REPORT"
```

A missing case, skipped database suite, altered workload, injected accounting
mismatch, or out-of-limit sample fails the check.

## Reporting procedure

```bash
# Provision a disposable action database (see TESTING_TIERS.md), migrate to head,
# then:
cd gateway
STATE_BACKEND=postgres \
MCP_STRESS_DB_ISOLATED=1 \
RUN_LOCAL_LOAD_COMPARISON=1 \
RUN_MCP_MULTIPROCESS_TESTS=1 \
DATABASE_URL=postgresql+asyncpg://sellers@127.0.0.1:55439/amw_action_local \
ENVIRONMENT=test \
python -m pytest -q -rs tests/test_postgres_load_comparison.py
```

Unit checks that do not need PostgreSQL:

```bash
cd gateway
python -m pytest -q -rs tests/test_load_battery.py tests/test_postgres_load_comparison.py
```

Capture the tested commit, environment, commands, counts, skips, and redacted
evidence. Separate simulated results from customer observations. Document any
check that did not run because no disposable PostgreSQL instance was available.
