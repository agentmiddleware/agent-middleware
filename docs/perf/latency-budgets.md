# Slack hub latency budgets

Fixture micro-benchmarks for the Slack hub coordinator hot paths. Numbers
below are from one local run of `python -m slack_hub.bench` (see
`integrations/slack-hub`). Targets are engineering budgets; actuals are only
what that run printed.

## Machine / runtime

- platform: `macOS-27.2.1-arm64-arm-64bit`
- python: `3.12.16` (CPython)
- machine: `arm64`
- benchmark: `slack-hub-micro-v1`
- iterations: `200` (warmup `20`)
- trials: `3` (report keeps the worst latency across trials)
- limiter fixture: in-memory SQLite via `aiosqlite` (not live customer data)

## Paths

| Path | p50 target (ms) | p50 actual (ms) | p95 target (ms) | p95 actual (ms) | p99 target (ms) | p99 actual (ms) |
|------|-----------------|-----------------|-----------------|-----------------|-----------------|-----------------|
| Idempotency key derivation (`derive_slack_hub_idempotency_key`) | 0.05 | 0.013749995559919626 | 0.10 | 0.014666999049950391 | 0.20 | 0.01579283038154244 |
| Upstream status lookup (fixture registry) | 0.05 | 0.00012500095181167126 | 0.10 | 0.00016700505511835217 | 0.20 | 0.00016700505511835217 |
| Limiter check (atomic consume) | 2.0 | 0.8295000006910414 | 5.0 | 1.3376961513131391 | 10.0 | 1.848580922669482 |

Mean values printed by the same run:

- idempotency_key_derivation mean_ms: `0.013929705019108951`
- upstream_status_lookup mean_ms: `0.00014519991964334622`
- limiter_check mean_ms: `0.9188301398535259`

## Regression gate

Recorded baseline: `integrations/slack-hub/bench_baseline.json`.

```bash
uv run --directory integrations/slack-hub --no-project --isolated --python 3.12 \
  --with aiosqlite --with 'sqlalchemy[asyncio]>=2' --with greenlet \
  --with-editable '../../sdk/python' --with-editable '.' \
  python -m slack_hub.bench --fail-on-regression --baseline bench_baseline.json
```

The command fails when a stable path (baseline p95 of at least 0.05 ms) exceeds
2x that baseline. A baseline below 0.05 ms is near-zero fixture noise and uses
an absolute floor instead: 0.5 ms for the in-memory paths and 3 ms for the
limiter check.

Gateway wrapper: `gateway/scripts/slack_hub_micro_bench.py`.

## Docs wording

Correlate outcomes by **receipt ID**. This document does not claim exactly-once
delivery or tamper-proof history. The gateway does not yet verify signed agent
origin before permit evaluation.
