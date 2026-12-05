# Implementation notes

This directory is the host Slack hub service: Block Kit builders, the FastAPI app, migrations, and the dispatcher. It is not a message builder change on its own.

Host-side Slack hub for Company A, built from `SPEC.md` on branch `amw/hub-slack-coordinator`. Nothing outside `integrations/slack-hub/` was edited. The Performance limiter worktree was not edited.

## What was built

A Python package `slack-hub-agent-middleware` under `src/slack_hub/`. It is a FastAPI app (`create_app`) with:

- Slack HMAC verification on the raw body, a 300 second timestamp window, `url_verification`, inbound `event_id` dedupe, and an allowlist that ignores everyone else with HTTP 200.
- Task creation from a top-level `task @bot` mention. Thread replies handle approve, deny, cancel, and status. A worker bot message in the task thread is a worker turn. A worker that sends `task @other` is refused and does not create a task.
- Policy checks in spec order, approval when the bot requires it or the estimate is above the org auto-approve maximum, and permit creation through `b2a_sdk.AgentMiddlewareClient` when the gateway is configured. Tests use a fake permit client. The hub stores a receipt ID only when the provider returns a valid `rcpt-` plus 16 hex characters. It does not mint receipt IDs.
- An append-only audit hash chain. `GET /v1/tasks/{id}/audit` returns that task's events plus `chain_ok` for the whole chain.
- Optimistic state updates (`version`), a durable dispatch queue (`FOR UPDATE SKIP LOCKED` on PostgreSQL only), and a dispatcher that expires deadlines, leases coordinator jobs, runs policy and the limiter, calls the provider, and posts the transcript in a later transaction.
- Fallback HMAC dispatch (client and inbound). Inbound accepts `kind=worker_turn` for an existing task only.
- Admin routes under `/v1` with bearer auth, idempotency keys, health live/ready, and Alembic revision `0001_hub_initial`.
- `FixtureLimiter` plus `PerfLimiterAdapter`. `HUB_LIMITER=perf` imports `slack_hub.limiter` lazily and falls back to the fixture limiter if that module is absent.

`__init__.py` is a docstring only, so it does not import `config.py`, `limiter.py`, or `errors.py`.

## Tests

Command:

```bash
uv run --directory integrations/slack-hub --isolated --python 3.12 --extra dev python -m pytest tests -q
```

`--with pytest` alone fails at collection because `tests/hub/conftest.py` imports httpx. Result of the last run of the command above: **120 passed**, 0 failed. Two warnings: FastAPI imports a deprecated OpenTelemetry logs module, and importing `b2a_sdk` warns that the package is deprecated. The spec names `b2a_sdk`, so the hub still imports it.

`ruff check` and `ruff format --check` were clean for `src`, `tests`, and `migrations`.

The local `python3` used to create `.venv` is Python 3.15.2. CI runs 3.11 through 3.14. The code does not use 3.15-only syntax.

Tests are fixture-only. Secrets in fixtures start with `TEST-ONLY-`. No test opens a network connection. Slack, the provider, and the permit client are fakes. The fallback retry test uses `httpx.MockTransport`.

## Deviations from SPEC.md

- **Permit client class.** Section 5.4 says `b2a_sdk.AsyncClient`. That name does not exist. `permits.py` calls `b2a_sdk.AgentMiddlewareClient.create_permit`. `B2AClient` is a deprecated subclass and was not used.
- **`fallback_idempotency` table.** Section 2 does not list it. Section 5.3 requires storing the fallback response and replaying the same body. The table holds the idempotency key, body hash, status, and response JSON. Task idempotency fingerprints stay in the `task.created` audit details, so `tasks` has no extra fingerprint column.
- **Extra settings.** `HUB_ORG_SETTINGS` (default auto-approve max `1000000`), `HUB_DEFAULT_BUDGET_CREDITS` (default 25 for Slack-created tasks), `HUB_FALLBACK_BASE_URL`, and `AMW_SUBJECT_WALLET_ID` (defaults to the issuer wallet). These are required by the policy, Slack create path, and fallback client and are not in the env list in section 6.
- **`ix_audit_task`.** Extra index on `audit_events.task_id` so the task audit read is not a full scan. The partial unique indexes from section 2 are present.
- **Wording guard vs SPEC.md.** SPEC.md line 8 states the ban and line 375 tells the test to search for the banned phrase. A grep of SPEC.md therefore cannot be empty. The test skips those two instruction lines (`never write`, `case-insensitive`). `src/` and `README.md` are still required to be clean, and they are.
- **Production guard is slightly stricter.** Besides the spec's `TEST-ONLY-` secrets, `HUB_PROVIDER=fake`, and a non-HTTPS fallback base URL, production also rejects a non-HTTPS `AMW_GATEWAY_URL`.
- **Package name.** This branch's project name is `slack-hub-agent-middleware`. The Performance branch uses `slack-hub`, imports limiter modules from `__init__.py`, and ships `slack-hub-micro-bench`. Those files are merge points. This branch does not add `[tool.mypy]` and does not add the bench script, so CI will not typecheck this project or look for `bench.py`.
- **SQLite datetimes.** `DateTime(timezone=True)` comes back naive from SQLite. Approval expiry compares both sides as UTC. That is a driver quirk, not a spec change.
- **Alembic connection commit.** Enabling the SQLite foreign-key pragma starts a DBAPI transaction. `migrations/env.py` commits that before Alembic's transaction, then commits again after the migration. Without that, closing the async connection rolled the upgrade back and the next upgrade saw the tables without a version row.

## Open issues

- `PerfLimiterAdapter` is covered with fake modules injected into `sys.modules`. It has not been run against the real `SlackHubLimiter`. `limits.py` marks that with `TODO(perf-limiter)`.
- `GrokProvider` and `HttpSlackTranscript` are real HTTP clients and are not called by tests. The default provider in tests is `FakeProvider`.
- Ready health returns 503 until `alembic upgrade head` has stamped the database. `create_all` alone is not enough. That matches the spec and is what the ready test asserts.
- `railway.toml` is in this directory (Dockerfile builder, `/health/ready`, start command runs `alembic upgrade head` then uvicorn). The repository root `.gitignore` lists `railway.toml` under retired production config, so Git will not track it without a change outside `integrations/slack-hub/`. The file is on disk and was not force-added.
- Merging this branch with the Performance limiter branch will conflict on `pyproject.toml` and `src/slack_hub/__init__.py`. Keep this branch's import-free `__init__.py` or the collision rule breaks.
- Dispatcher follow-up for a non-final worker turn enqueues a new job with origin `coordinator`. A worker still cannot enqueue or pass `dispatch` / `target_bot`.
