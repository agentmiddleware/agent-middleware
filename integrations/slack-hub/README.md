# Slack hub (host side)

Host-side coordinator for one company. A task is one Slack thread in a Slack
Connect channel. The coordinator database is authoritative. Slack is the
transcript: message text does not change task state unless it is a parsed,
policy-checked command.

This package does not verify agent origin. It checks Slack's request signature
(the HTTP request was signed with our signing secret) and, for the fallback
path, an HMAC between two gateways that share a secret.

Receipt IDs are produced by the AMW gateway. The hub stores a receipt ID when
a governed provider call returns one. It does not mint receipt IDs. The audit
log is a hash chain (each row includes the previous row hash). That chain is
not a signature.

## Postgres-backed per-dispatch limits

The performance limiter in `slack_hub.limiter` enforces:

- **turns**: max turns per conversation/thread
- **wall time**: max elapsed seconds per dispatch chain
- **rate**: requests per window per agent/workspace
- **budget**: credit/token budget per agent

Over-limit dispatches raise a typed error (HTTP 429 with Retry-After header) and are not executed.

### Config (env, safe defaults)

| Variable | Default | Meaning |
|----------|---------|---------|
| `SLACK_HUB_MAX_TURNS` | `20` | Max turns per thread |
| `SLACK_HUB_MAX_WALL_SECONDS` | `600` | Max wall clock per chain |
| `SLACK_HUB_RATE_LIMIT` | `60` | Max requests per window |
| `SLACK_HUB_RATE_WINDOW_SECONDS` | `60` | Rate window length |
| `SLACK_HUB_DEFAULT_BUDGET_CREDITS` | `1000` | Default agent credit budget |

## Run

Build context is the repository root:

```bash
docker build -f integrations/slack-hub/Dockerfile .
```

`railway.toml` points at that Dockerfile. DevOps provisions the Railway
project and Postgres. This package does not create those resources. A separate
worker process can run `python -m slack_hub.dispatcher`. By default the API
process also runs the dispatcher loop when `HUB_RUN_DISPATCHER=1`.

The default limiter is `slack_hub.limiter.SlackHubLimiter` on this package's
database (`HUB_LIMITER=perf`). `build_deps` passes the app session factory and
a config mapped from hub settings. `HUB_LIMITER=fixture` selects the in-memory
limiter. `src/slack_hub/__init__.py` and `pyproject.toml` are shared merge
points: the init module stays import-free, and the dependency list should
remain a superset of both branches.

## Audit writes

Use PostgreSQL with transactional `READ COMMITTED` sessions. The hub stages
audit events in the session and serializes each batch under a transaction
advisory lock at outer commit. IDs and hashes can change until commit.
A rollback discards the affected events, including events in a savepoint.

Before switching versions, stop all older writers and verify the existing
chain. All writers must use the same locking protocol. An existing fork
requires investigation before writes resume.

## Tests

```bash
cd integrations/slack-hub
python3 -m venv .venv
.venv/bin/pip install -e '../../sdk/python' -e '.[dev]'
.venv/bin/python -m pytest -q
.venv/bin/ruff check src tests
```

Tests are fixtures only. They do not call Slack, Grok, or the AMW gateway.
Test secrets use the `TEST-ONLY-` prefix and are rejected when `HUB_ENV=production`.

To run the audit concurrency checks, set `AMW_TEST_DB_DISPOSABLE=1` and
`HUB_AUDIT_TEST_DATABASE_URL` to a disposable `postgresql+asyncpg` database
on `127.0.0.1` with an explicit port and a database name starting with `amw_`.
Run `.venv/bin/python -m pytest -q tests/hub/test_audit_postgres.py`.
The suite creates and removes an isolated schema per case.

## Environment

See `.env.example`. `DATABASE_URL` may use `postgres://`; startup rewrites it
to `postgresql+asyncpg://` for SQLAlchemy.
