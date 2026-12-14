# Slack Hub regression analysis for PR #456

The isolated SQLite run on commit `1af016b4` reproduced the four reported
failures and eight more in `test_codex_round1_fixes.py`. The latter all
stopped at an obsolete `Installation(bot_token=...)` fixture.

## What changed

- The approval and tenant isolation tests now include Slack's per-action
  timestamp, which forms part of the durable interaction key. The original
  state-transition and tenant-boundary assertions still apply.
- The acknowledgment tests observe the Starlette response callbacks and
  check that the ASGI response body is sent before background work starts.
  The persistence test checks the accepted row from a fresh session while
  that work is held back.
- The regression tests use the shared hub fixture and the real signed
  request paths for recovery. Dropping the background callback exposed
  a timestamp mismatch in recovery logging. SQLite returns naive timestamps
  for stored UTC values. Recovery now handles both naive UTC and aware
  timestamps, then processes the event or interaction once. A second sweep
  must schedule no further work.
- Malformed top-level commands directed at a configured worker by another
  worker now record a policy denial. The command parser still rejects
  malformed human commands. Ordinary worker messages remain unaffected.

## Reproduction

Run from this directory with the package and test dependencies installed.

```sh
python -m pytest -q --tb=short -k "not test_migrations_sqlite_and_postgres_sql"
```

This check excludes the migration test. It uses local SQLite and fake
providers. It does not verify a live Slack workspace or PostgreSQL deployment.
