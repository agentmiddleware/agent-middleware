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

## Run

Build context is the repository root:

```bash
docker build -f integrations/slack-hub/Dockerfile .
```

Use the repository root as the build context. Docker BuildKit reads
`Dockerfile.dockerignore` for this image. The container starts migrations
before the server. Set `DATABASE_URL` to the hub's own PostgreSQL database.
The hub runs its own Alembic chain and uses its own version table.
Pause dispatchers during an upgrade to `0004_slack_transcript_retry` so an
older worker cannot send a delayed message early. Existing posts have no
initial delay. Use the hub database only for these migrations.

Before upgrading to `0005_slack_permit_intents`, quiesce all old API and
dispatcher writers and preserve a database snapshot. The migration is additive,
but does not establish historical permit provenance. Drain active work or
reconcile retained tasks in an isolated rehearsal before resuming production
dispatch. Downgrading a nonempty intent table is refused: dropping issuance
history could allow a duplicate gateway effect.

**Legacy upgrade notes.** The pre-release limiter branch (#454) reused
`0001_hub_initial` without task tenancy and tracked each agent's budget across
workspaces in `0002_slack_hub_limiter_state`. Neither version supports an
in-place upgrade. Online migrations check the task columns before proceeding.
Offline SQL cannot inspect the target database. If either `tasks.slack_team_id`
or `tasks.amw_tenant_id` is missing, stop workers and preserve a snapshot.
Do not stamp the database or apply offline SQL. For retained data, reconcile
task ownership and outstanding spend per workspace on an isolated copy before
importing into a fresh hub. Verify audit continuity and pending work before
resuming dispatch. A disposable development database can start fresh.

A separate worker can run `python -m slack_hub.dispatcher`. The API process
also runs the dispatcher loop when `HUB_RUN_DISPATCHER=1` (the default).
See [dispatch recovery](docs/dispatch-recovery.md) before releasing held work.

For live delivery, explicitly set `HUB_PROVIDER=grok`, `GROK_API_BASE`,
`GROK_MODEL`, `GROK_API_KEY` and `SLACK_BOT_TOKEN`. Development uses the
same provider and Slack Web API adapters as production. The default app
and dispatcher refuse to start without these settings. Offline tests
inject their adapters directly.

## Worker handoff

The bundled production Grok adapter returns a synchronous chat completion.
It cannot send a job to a separate worker. Worker replies through Slack,
the turns API and fallback delivery require a task in `awaiting_worker`.
Only an injected provider that confirms a durable handoff can enter this
state. Model text and HTTP 202 alone cannot establish a handoff. Grok
completions require a nonempty first choice with `finish_reason=stop`.
Incomplete responses are held for reconciliation.

## Dispatch limits

The default `HUB_LIMITER=perf` uses the same transaction for the dispatch
claim, rate, turn and credit reservations, state transition and audit log.
Denials roll back partial counter writes. The provider is called only after
commit. Retry is safe only after a confirmed pre-send failure. Uncertain
results remain held for reconciliation. Use `HUB_LIMITER=fixture` only in
development or tests.

The rollback guarantee for a caller-owned session applies only to
SQLAlchemy-managed transactions and savepoints. Use `session.begin()` and
`session.begin_nested()`. Do not mix the session with autocommit or raw
transaction-control SQL such as `BEGIN`, `SAVEPOINT`, `RELEASE`, `COMMIT`
or `ROLLBACK`. SQLAlchemy cannot track those changes. Releasing a raw
SQLite savepoint can commit counters even if the session later rolls back.

The hub leases its in-memory SQLite connection to one session at a time.
Finish the outer transaction before awaiting another session on that engine.
For concurrent connections use a SQLite file or PostgreSQL. If you supply
your own session factory, its pool must give each transaction exclusive
use of its connection. SQLAlchemy's SQLite `StaticPool` allows overlapping
checkouts, so use `slack_hub.db.make_engine` for in-memory SQLite.

For SQLite tests, reserve limits before the first SQL statement inside a
caller savepoint. The limiter needs to start or verify the outer transaction
first. If a SQLAlchemy savepoint is already active and the limiter cannot
verify its parent, it raises `RuntimeError` before writing counters.
PostgreSQL supports the normal nested transaction path.

Each tenant and organization has independent agent budgets and rate
windows. The task ID anchors the thread's turn and wall-clock counters even
before its first Slack post. Task-specific budget, deadline and turn limits
still apply.

| Environment variable | Default | Purpose |
| --- | --- | --- |
| `SLACK_HUB_MAX_TURNS` | `HUB_DEFAULT_MAX_TURNS` | Reservations per task |
| `SLACK_HUB_MAX_WALL_SECONDS` | `HUB_DEFAULT_DEADLINE_SECONDS` | Seconds since the first reservation |
| `SLACK_HUB_RATE_LIMIT` | `HUB_RATE_PER_MINUTE` | Reservations per agent and window |
| `SLACK_HUB_RATE_WINDOW_SECONDS` | 60 | Fixed window length |
| `SLACK_HUB_DEFAULT_BUDGET_CREDITS` | 1000 | Initial lifetime budget per agent |

Changing the initial budget only affects new agents. Use the fixture
benchmark after installing the development dependencies.

```bash
python -m slack_hub.bench --check --iterations 200 --trials 3
python -m slack_hub.bench --fail-on-regression
```

The bundled reference captures a macOS arm64 run. For repeatable comparisons
on other hardware, record a reference from the unchanged release with
`--write-baseline /tmp/hub-reference.json` and pass
`--baseline /tmp/hub-reference.json` when testing the candidate.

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


Production requires an HTTPS `AMW_GATEWAY_URL`, `AMW_API_KEY`, and
`AMW_ISSUER_WALLET_ID`. An omitted `AMW_SUBJECT_WALLET_ID` defaults to the
issuer. In production the hub persists a permit intent with task and approval
evidence before contacting the gateway. The dispatcher claims it in a short
transaction, then requests the permit outside any database transaction. A task
is not queued until the returned permit is durably recorded and authorization
is revalidated. Direct Grok requests use provider credentials and give no
proof of gateway execution. A local task permit is not proof that Grok executed
through the gateway.

Production API callers may receive a task in `received` or `pending_approval`
while issuance is outstanding. Poll the existing task endpoint and audit
endpoint; the approval event alone does not confirm issuance. A held or
quarantined intent is not dispatch authorization. See
[permit issuance recovery](docs/permit-issuance-recovery.md).

Use a stable, private `HUB_IDEMPOTENCY_HMAC_KEY` on every replica. Changing
it invalidates lookups of previously stored request keys. For each fallback
key, configure the secret environment variable in `HUB_FALLBACK_KEYS`, the
tenant in `HUB_FALLBACK_KEY_TENANTS`, and the organization and assigned
worker in `HUB_FALLBACK_KEY_BINDINGS`. Give each key a distinct secret.
The receiver checks the current assignment on every delivery and replay.

## Slack worker mentions and task status

For each worker in `HUB_WORKER_BOTS`, keep `slack_bot_id` set to the bot ID
that appears on incoming worker events. Set `slack_user_id` to the bot
user's Slack member ID so the mention picker resolves the same worker.
The member ID must be distinct from other member IDs, worker keys and bot IDs.
Without it, use the existing `task @worker-key` form. Channel and requester
permissions still apply.

An allowed requester can send `status` or `status <task-id>` in the bound
thread. The hub queues the reply in the same transaction as the event.
The dispatcher reports the task ID and current state when sending the
reply. Status requests do not create turns, spend credits or call a model.
The dispatcher checks the original thread, active tenant and channel before
each attempt.

Stop older dispatchers before enabling these commands. Upgrade every
dispatcher and the event handler together. Older dispatchers interpret
a transcript without a turn as task input and cannot render a status reply.
Drain pending status replies with a compatible worker before rolling back.
