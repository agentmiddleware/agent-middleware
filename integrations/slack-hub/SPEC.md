# integrations/slack-hub: Slack multi-company agent hub (host side), SPEC v1

Status: spec for engine implementation. Base: agentmiddleware/agent-middleware origin/main `f6f23deb` (assignment named 37618e04; main moved; see status file).
Branch: `amw/hub-slack-coordinator`. Owner: AMW Pod Gateway & Backend Engineer. Author engine: Cursor CLI.
Scope: host side only (Company A). Cross-company / partner-workspace half is OUT of scope.

Wording rules (apply to code, comments, docs, PR text):
- Say "receipt ID". Never write "signed receipt".
- Do not claim the hub or the AMW gateway verifies signed agent origin. The hub verifies Slack's request
  signature (proof the HTTP request came from Slack with our signing secret) and, for fallback dispatch,
  an HMAC between two gateways with a shared secret. Nothing more.
- No real secrets anywhere. Test values must be literally prefixed `TEST-ONLY-` (e.g.
  `TEST-ONLY-slack-signing-secret`), live only in tests/fixtures, and be rejected at startup when
  `HUB_ENV=production`.

## 0. Ground rules (invariants, each has a test)
- I1 One task = one Slack thread (`channel_id`, `thread_ts`) in a Slack Connect channel. A second task may
  not bind to an existing thread (unique constraint).
- I2 Workers never dispatch other workers. Only the coordinator dispatcher creates dispatches. An inbound
  event or API call whose actor is a registered worker bot can append a turn (reply) to its own task, but
  cannot create a task or a dispatch. Enforced in `dispatcher.py` AND in `policy.py` (defense in depth).
- I3 Coordinator DB is authoritative. Slack is transcript only: Slack message content never changes task
  state except via a parsed, policy-checked, recorded command event. If Slack and DB disagree, DB wins;
  posting to Slack is a side effect recorded as `transcript_posts` with retry.
- I4 Every dispatch runs `policy.check()` first and records the decision in `audit_events` (allow or deny).
- I5 Every state transition is written in the same DB transaction as its audit row.
- I6 Inbound Slack events are deduped on `event_id` (DB unique) before any work.

## 1. Package layout (Python >=3.11, mirror gateway/ conventions: FastAPI, pydantic v2, SQLAlchemy 2 async,
Alembic, structlog, ruff line-length 100, mypy-friendly type hints, pytest + pytest-asyncio)

```
integrations/slack-hub/
  SPEC.md  README.md  pyproject.toml  Dockerfile  railway.toml  .env.example  alembic.ini
  migrations/env.py  migrations/versions/0001_hub_initial.py
  src/slack_hub/
    __init__.py
    settings.py          # HubSettings (pydantic-settings), env contract §8, production guard
    app.py               # FastAPI app factory create_app(settings, deps) ; routes §5
    db.py                # async engine/session; models (SQLAlchemy 2 typed ORM) §2
    hub_errors.py        # HubError(code, http_status, detail) ; codes §7
    ids.py               # task/turn/audit id helpers; receipt ID format helper (see §9)
    state_machine.py     # TaskState, transitions table, transition() §3
    queue.py             # DurableQueue protocol + PostgresQueue (SKIP LOCKED) + InMemoryQueue(test) §4
    dispatcher.py        # Dispatcher: lease job -> policy -> limiter -> provider -> turn -> transcript §4
    policy.py            # PolicyInput/PolicyDecision, check() §6
    limits.py            # Limiter protocol + FixtureLimiter + adapter to Performance module §6.3
    approvals.py         # approval request/grant/deny/expire §3.3
    permits.py           # AMW permit adapter (wraps b2a_sdk) + FakePermitClient §9
    slack/
      signature.py       # v0 HMAC verify §5.1
      events.py          # event parsing, dedupe, command parsing
      allowlist.py       # team/channel/user/bot allowlist
      transcript.py      # SlackTranscript protocol + FakeSlackTranscript (no network in tests)
    providers/
      base.py            # Provider protocol
      fake.py            # FakeProvider (deterministic)
      grok.py            # GrokProvider skeleton: httpx, base URL+model+key from env, never called in tests
    fallback/
      signing.py         # partner dispatch HMAC sign/verify §5.3
      client.py          # FallbackDispatchClient (httpx) with retries/backoff/idempotency
  tests/ (fixtures only; see §10)
```
pyproject: name `slack-hub-agent-middleware`, license Apache-2.0 (match other integrations), deps:
fastapi, uvicorn[standard], pydantic>=2.14.1,<2.15, pydantic-settings, sqlalchemy[asyncio]>=2, asyncpg,
alembic, httpx>=0.28.1,<0.29, structlog, amw-sdk>=0.4.0 (via `[tool.uv.sources]` path ../../sdk/python like
goose). dev: pytest, pytest-asyncio, aiosqlite, respx (or httpx.MockTransport), ruff.
`[tool.pytest.ini_options] pythonpath = ["src", "../../sdk/python/src"]`, asyncio_mode = "auto".
Tests use SQLite (aiosqlite) through the same models; Postgres-only SQL (SKIP LOCKED, JSONB) behind a
dialect switch. A test asserts the Alembic migration upgrades/downgrades on SQLite (offline SQL render
for Postgres is also generated and snapshot-checked for table/index names). The hub's Alembic chain is
independent (down_revision=None) and uses version_table="slack_hub_alembic_version" to avoid collision
with the gateway's alembic_version table.

## 2. DB schema (migration 0001_hub_initial; all timestamps `timestamptz` UTC; ids text)

orgs_allowlist is config, not a table (§8). Tables:

tasks
- task_id text PK (`task_<26 char ulid-like or uuid4 hex>`)
- org_id text NOT NULL (Slack team_id of requester org)
- channel_id text NOT NULL ; thread_ts text NULL (set when the root message is posted/bound)
- requester_user_id text NOT NULL ; assigned_bot_id text NOT NULL (worker bot key)
- title text NOT NULL ; input_text text NOT NULL
- state text NOT NULL (CHECK in TaskState values)
- requires_approval bool NOT NULL default false
- budget_credits numeric(18,6) NOT NULL ; spent_credits numeric(18,6) NOT NULL default 0
- max_turns int NOT NULL ; turn_count int NOT NULL default 0
- deadline_at timestamptz NOT NULL
- permit_id text NULL (AMW permit for this task) ; last_receipt_id text NULL (AMW receipt ID)
- idempotency_key text NOT NULL UNIQUE (from source event_id or API Idempotency-Key)
- version int NOT NULL default 0 (optimistic lock; every transition does WHERE version=:v)
- created_at, updated_at
- UNIQUE(channel_id, thread_ts) WHERE thread_ts IS NOT NULL  (I1)
- INDEX(state), INDEX(org_id, created_at)

turns
- turn_id text PK ; task_id FK tasks ON DELETE RESTRICT ; seq int NOT NULL ; UNIQUE(task_id, seq)
- role text CHECK in ('requester','coordinator','worker','system')
- actor_id text NOT NULL ; content text NOT NULL
- dispatch_id text NULL ; provider text NULL ; credits_charged numeric(18,6) NOT NULL default 0
- receipt_id text NULL ; slack_ts text NULL (transcript message ts once posted)
- created_at

dispatches
- dispatch_id text PK ; task_id FK ; attempt int NOT NULL ; UNIQUE(task_id, attempt)
- origin text CHECK in ('coordinator'). Only value allowed (I2)
- status text CHECK in ('queued','leased','succeeded','failed','denied','dead')
- lease_owner text NULL ; lease_expires_at timestamptz NULL ; available_at timestamptz NOT NULL
- attempts_made int default 0 ; last_error_code text NULL ; created_at, updated_at
- INDEX(status, available_at): queue scan (§4)

approvals
- approval_id text PK ; task_id FK ; status CHECK ('pending','granted','denied','expired')
- requested_reason text ; approver_user_id text NULL ; decided_at NULL ; expires_at NOT NULL
- UNIQUE(task_id) WHERE status='pending'

inbound_events  (dedupe, I6)
- event_id text PK ; team_id text ; received_at ; kind text ; outcome text ('accepted','ignored','denied')

transcript_posts
- post_id text PK ; task_id FK ; turn_id NULL ; status ('pending','posted','failed') ; attempts int ;
  slack_ts NULL ; last_error NULL ; created_at, updated_at

audit_events  (append-only; no UPDATE/DELETE in code; test asserts repo has no update path)
- audit_id text PK ; task_id text NULL ; at timestamptz ; actor_type ('slack_user','bot','coordinator',
  'partner_gateway','system') ; actor_id ; action text (e.g. task.created, task.transition,
  policy.decision, limit.decision, approval.*, dispatch.*, event.duplicate, signature.rejected)
- from_state NULL ; to_state NULL ; decision ('allow','deny') NULL ; reason_code text NULL
- receipt_id NULL ; details jsonb (sqlite: JSON text) NOT NULL default '{}'
- prev_hash text NULL ; row_hash text NOT NULL. sha256 over canonical JSON of the row plus prev_hash
  (tamper-evidence chain like gateway/app/trust/audit_chain.py; call it a hash chain, not a signature)

## 3. Task state machine (state_machine.py)

States: `received` → `pending_approval` → `queued` → `dispatched` → `awaiting_worker` →
`completed` | `failed` | `denied` | `cancelled` | `expired`. Terminal: completed, failed, denied,
cancelled, expired.

Transitions (anything else raises HubError `invalid_transition`, 409):
| from | to | trigger |
|---|---|---|
| received | pending_approval | create, requires_approval=true |
| received | queued | create, policy pre-check allow, no approval needed |
| received | denied | policy pre-check deny |
| pending_approval | queued | approval granted |
| pending_approval | denied | approval denied |
| pending_approval | expired | approval expires_at passed |
| queued | dispatched | dispatcher leases job AND policy allow AND limiter allow |
| queued | denied | dispatch-time policy deny (reason recorded) |
| queued | queued | limiter says retry_after (rate). Job rescheduled, no state change, audit limit.decision |
| dispatched | awaiting_worker | provider accepted (async) |
| dispatched | completed | provider returned final output (sync) |
| dispatched | queued | provider transient error, attempts < max_attempts |
| dispatched | failed | provider permanent error or attempts exhausted |
| awaiting_worker | queued | worker turn received and task needs another coordinator turn (follow-up) |
| awaiting_worker | completed | worker posts final turn (`done`) |
| any non-terminal | cancelled | requester or admin cancel |
| any non-terminal | expired | now > deadline_at (sweeper), or turn_count >= max_turns → `failed` with reason `turn_limit_exceeded` |

`transition(session, task, to, *, actor, reason_code, details)` checks the table, bumps `version` with
optimistic lock (conflict → `state_conflict` 409), and inserts the audit row in the same transaction (I5).

### 3.3 Approvals
Required when: policy marks bot/task as approval-required, or estimated budget > org
`auto_approve_max_credits`. Approver must be in `approvers` allowlist for the org and must not be the
requester (`approver_is_requester` deny). Approve/deny via API or Slack command `approve <task_id>` /
`deny <task_id>` in the task thread. Expiry default 1h (`HUB_APPROVAL_TTL_SECONDS`).

## 4. Durable queue + dispatcher

DurableQueue protocol: `enqueue(task_id, available_at)`, `lease(owner, n, lease_seconds) -> list[Job]`,
`complete(job)`, `retry(job, delay, error_code)`, `dead(job, error_code)`. PostgresQueue uses the
`dispatches` table with `SELECT ... FOR UPDATE SKIP LOCKED` ordered by available_at; expired leases are
re-leasable. InMemoryQueue for unit tests; a contract test runs the same cases against both InMemoryQueue
and the SQLite-backed table queue (SKIP LOCKED omitted on sqlite).
The HTTPS receiver only writes (inbound_events, tasks, dispatches) and returns 200 within Slack's 3s;
no provider calls on the request path.

Dispatcher.run_once(): lease → load task (FOR UPDATE) → assert job.origin=='coordinator' and that the
dispatch was not created from a worker-actor event (I2; `worker_dispatch_forbidden`) → policy.check →
limiter.check(turn/time/rate/budget) → provider.run(task, turns) → write turn (+receipt_id if AMW
charged) → update spent_credits/turn_count → transition → enqueue transcript_post. Retries: exponential
backoff base 2s, factor 2, max 5 attempts, jitter ±20% (injectable clock/random for tests).
Worker turns: a registered worker bot's message in its own task thread → `turns` row (role worker) via
`POST /v1/tasks/{id}/turns` or Slack event; it may set `final=true`. It can never create a dispatch or a
task; an attempt returns/records `worker_dispatch_forbidden` (403).

## 5. API contracts (FastAPI)

### 5.1 POST /slack/events  (Slack Events API + slash/interactive optional later)
Headers `X-Slack-Signature: v0=<hex>`, `X-Slack-Request-Timestamp`. Verify: basestring
`v0:{ts}:{raw_body}`, HMAC-SHA256 with `SLACK_SIGNING_SECRET`, constant-time compare
(`hmac.compare_digest`; same pattern as gateway/app/core/webhook_auth.secure_compare. The gateway app is not
a dependency, so a 5-line local helper is acceptable and must cite that function). Reject if
|now - ts| > 300s (`HUB_SLACK_REPLAY_WINDOW_SECONDS`) → 401 `slack_timestamp_out_of_window`; bad sig →
401 `slack_signature_invalid`; missing headers → 401 `slack_signature_missing`. Verification happens on
raw bytes BEFORE JSON parsing.
- `type=url_verification` → 200 `{"challenge": ...}` (after signature check).
- `type=event_callback`: dedupe on `event_id` (insert inbound_events; duplicate → 200
  `{"ok":true,"duplicate":true}` and audit event.duplicate). Also honor `X-Slack-Retry-Num` (just logged).
- Allowlist (allowlist.py): team_id in HUB_ALLOWED_TEAMS, channel in HUB_ALLOWED_CHANNELS, user in
  HUB_ALLOWED_REQUESTERS (or `*` for team), bot ids in HUB_WORKER_BOTS. Not allowed → 200 `{"ok":true,
  "ignored":"not_allowlisted"}` (Slack must get 2xx) + audit deny.
- Ignore our own bot's messages (bot_id == HUB_SELF_BOT_ID) to avoid loops.
- Commands (app_mention or message in allowlisted channel, top-level): `task @bot <text>` creates task;
  in a task thread: `approve|deny|cancel|status`. Worker bot messages in a task thread → worker turn.
  Response is always 200 JSON `{"ok":true, "task_id"?: ..., "ignored"?: ...}`.

### 5.2 Coordinator API (bearer API token for auth; tests use TEST-ONLY token)
- `POST /v1/tasks` header `Idempotency-Key` (required, 8 to 128 ascii). Body
  `{org_id, channel_id, requester_user_id, bot_id, title, input_text, budget_credits, max_turns?,
  deadline_seconds?, requires_approval?}` → 201 `TaskView`; same key+same body → 200 same TaskView;
  same key different body → 409 `idempotency_conflict`.
  Note: Idempotency keys are stored as HMAC(tenant_id + raw_key + secret). This design is forward-
  compatible; existing tasks need no backfill when switching from plaintext to HMAC storage.
- `GET /v1/tasks/{task_id}` → TaskView `{task_id, state, org_id, channel_id, thread_ts, bot_id,
  budget_credits, spent_credits, turn_count, max_turns, deadline_at, permit_id, last_receipt_id,
  version, turns:[TurnView]}`.
- `POST /v1/tasks/{id}/turns` (worker, authenticated by `X-Hub-Bot-Token` mapped per bot in config)
  `{content, final?: bool}` → 201 TurnView. Body fields `dispatch`, `target_bot` → 403
  `worker_dispatch_forbidden`.
- `POST /v1/tasks/{id}/approve` `{approver_user_id}` ; `POST /v1/tasks/{id}/deny` ; `POST /v1/tasks/{id}/cancel`.
- `GET /v1/tasks/{id}/audit` → list of audit rows + `chain_ok` bool.
- `POST /v1/fallback/dispatch`: partner gateway inbound (§5.3 verify). Host side accepts only a
  worker-turn delivery for an existing task (the "bot-authored Slack event wasn't delivered" case); it
  can never create a task or dispatch (I2).
- `GET /health/live` 200 always; `GET /health/ready` 200 when DB reachable and migrations at head, else 503.
Error body everywhere: `{"error": {"code": "<code>", "message": "...", "details": {...}}}`.

### 5.3 Signed HTTPS dispatch fallback (fallback/signing.py, fallback/client.py)
Purpose: when a bot-authored Slack event isn't delivered across Slack Connect, deliver the same payload
gateway→gateway over HTTPS.
Headers: `X-AMW-Hub-Key-Id`, `X-AMW-Hub-Timestamp` (unix s), `X-AMW-Hub-Nonce` (16+ bytes urlsafe b64),
`Idempotency-Key`, `X-AMW-Hub-Signature: v1=<hex>`. Signature = HMAC-SHA256(secret[key_id],
`v1\n{method}\n{path}\n{timestamp}\n{nonce}\n{idempotency_key}\n{sha256_hex(body)}`).
Verify the signature on the raw body before parsing JSON or loading a task. Each key id maps to one
amw_tenant_id, and that tenant must own the task. actor_id must equal the task's assigned bot.
Then: key_id known; |now-ts| <= 300s; nonce not seen within window (table or TTL cache:
`fallback_nonces(nonce PK, seen_at)`, add to migration); constant-time compare; idempotency key replay
with same body hash → original response, different hash → 409.
Client: `FallbackDispatchClient(base_url, key_id, secret, transport=None, clock, sleep)`;
`deliver(payload, idempotency_key)`; retries on connect errors/timeouts/429/502/503/504 with exponential
backoff (0.5s, x2, max 5 tries, cap 8s, honor Retry-After), same idempotency key + fresh nonce/ts
per attempt; no retry on 4xx other than 429. HTTPS required unless `allow_insecure_for_tests=True`.
Only https base URLs in production config.

## 6. Policy + limits

### 6.1 policy.check(PolicyInput) -> PolicyDecision (pure function + config; called at create and at
every dispatch, I4)
PolicyInput: `{org_id, channel_id, requester_user_id, bot_id, task_id, task_state, action
('create'|'dispatch'|'approve'|'worker_turn'|'fallback_deliver'), actor_type, actor_id,
estimated_credits, spent_credits, budget_credits, is_slack_connect_channel}`.
PolicyDecision: `{allowed: bool, reason_code: str, requires_approval: bool, checks: {org, channel,
requester, bot, task, budget: "pass"|"fail"}, decision_id: "pol-<16hex>"}` (decision_id format matches
gateway/app/policy/decisions.py).
Rules, evaluated in order, first fail wins: org allowlisted (`org_not_allowed`); channel allowlisted and is
a Slack Connect channel per config (`channel_not_allowed`); requester allowlisted for org
(`requester_not_allowed`); bot is a registered worker allowed in that channel (`bot_not_allowed`);
task in a dispatchable state and not terminal (`task_not_dispatchable`); actor_type is not a worker for
create/dispatch (`worker_dispatch_forbidden`); spent+estimated <= budget (`budget_exceeded`); approval
flag computed (bot.requires_approval or estimated > org.auto_approve_max_credits).

### 6.2 AMW permit / receipt ID reuse (§9)

### 6.3 Limiter interface (limits.py): integrate Performance's SlackHubLimiter
Performance's module exists on the Mac as LOCAL branch `amw/perf-slack-hub-limiter` (commit `e880955`,
worktree ~/amw-work/perf-slack-hub-limiter, not pushed as of Dec 3 ~4:25 AM PT). Its public API:
`slack_hub.limiter.SlackHubLimiter(...).check_and_consume(DispatchLimitRequest(workspace_id, agent_id,
thread_id, cost_credits: Decimal = 1, now=None)) -> LimitCheckResult(turn_count, chain_started_at,
rate_count, window_start, spent_credits, max_credits)`; raises `slack_hub.errors.SlackHubLimitExceeded`
subclasses `TurnsLimitExceeded`, `WallTimeLimitExceeded`, `RateLimitExceeded`, `BudgetLimitExceeded`.
It also owns gateway/migrations/versions/058_slack_hub_limiter_state.py.
READ those files (read-only; do not edit that worktree) and build to that contract.

FILE-COLLISION RULE (both branches live under integrations/slack-hub): this branch MUST NOT create
these paths, which the perf branch owns: src/slack_hub/{config,coordinator,cost,errors,idempotency,
limiter,bench,upstream_status}.py, bench_baseline.json, tests/conftest.py, tests/test_coordinator.py,
tests/test_limiter_unit.py, anything under gateway/. Use instead: `settings.py` (not config.py),
`hub_errors.py` (not errors.py), `hub_coordinator.py` if needed, tests under `tests/hub/` with
`tests/hub/conftest.py`. `src/slack_hub/__init__.py` and `pyproject.toml` are unavoidable shared files:
keep `__init__.py` to a docstring only (no imports), and keep pyproject deps a superset; note both as
expected merge points in the PR.

Hub-side protocol (what the dispatcher calls):
```python
class LimitKind(StrEnum): TURN="turn"; TIME="time"; RATE="rate"; BUDGET="budget"
@dataclass(frozen=True) class LimitRequest: org_id; bot_id; task_id; thread_key; cost_credits: Decimal;
    now: datetime | None = None
@dataclass(frozen=True) class LimitDecision: allowed: bool; kind: LimitKind|None;
    reason_code: str|None; retry_after_seconds: float|None; snapshot: dict
class Limiter(Protocol):
    async def check_and_consume(self, req: LimitRequest) -> LimitDecision: ...
```
- `PerfLimiterAdapter`: lazily `importlib.import_module("slack_hub.limiter")`; maps org_id→workspace_id,
  bot_id→agent_id, thread_key (`{channel_id}:{thread_ts}` or task_id)→thread_id; maps the four exception
  types to LimitDecision(kind, reason_code turn_limit_exceeded|deadline_exceeded|rate_limited|
  budget_exceeded). If the module is absent (this branch alone), `load_limiter()` falls back to
  FixtureLimiter and logs `limiter_fallback_fixture`.
- `FixtureLimiter`: in-memory, same semantics (turn, wall time, token-bucket rate per (org,bot), budget)
  with injectable clock. Selection: `HUB_LIMITER=perf|fixture|<dotted.path>` (default perf-if-importable).
- Adapter tests: use a fake module injected in sys.modules that mimics the perf API/exceptions, so tests
  pass on this branch alone; mark `# TODO(perf-limiter): run against real SlackHubLimiter after merge`.
Rate denials reschedule (queued→queued); turn/time/budget denials are terminal (failed/expired/denied).
The hub's own task-level max_turns/deadline/budget checks in policy remain (defense in depth).

## 7. Error codes (hub_errors.py; stable strings, HTTP status)
slack_signature_missing 401 · slack_signature_invalid 401 · slack_timestamp_out_of_window 401 ·
fallback_signature_invalid 401 · fallback_timestamp_out_of_window 401 · fallback_nonce_replayed 401 ·
fallback_key_unknown 401 · unauthorized 401 · not_allowlisted 403 (API; Slack path returns 200 ignored) ·
org_not_allowed 403 · channel_not_allowed 403 · requester_not_allowed 403 · bot_not_allowed 403 ·
worker_dispatch_forbidden 403 · approver_not_allowed 403 · approver_is_requester 403 ·
task_not_found 404 · invalid_transition 409 · state_conflict 409 · idempotency_conflict 409 ·
thread_already_bound 409 · task_not_dispatchable 409 · budget_exceeded 402 · turn_limit_exceeded 409 ·
deadline_exceeded 409 · rate_limited 429 (Retry-After) · validation_error 422 · provider_error 502 ·
provider_timeout 504 · db_unavailable 503.

## 8. Railway + Postgres env contract (no project creation, no deploy. DevOps provisions)
railway.toml: builder DOCKERFILE, dockerfilePath `integrations/slack-hub/Dockerfile`, startCommand
`sh -c "alembic upgrade head && uvicorn slack_hub.app:create_app --factory --host 0.0.0.0 --port $PORT"`,
healthcheckPath `/health/ready`, restartPolicyType ON_FAILURE. Worker loop runs in-process as a lifespan
task by default (`HUB_RUN_DISPATCHER=1`); a separate Railway worker service can run
`python -m slack_hub.dispatcher` (document only). Dockerfile: python:3.12-slim, non-root user, installs
the package + ../../sdk/python. Build context is repo root.
Env (all read via HubSettings; `.env.example` lists names with placeholder values, no secrets):
DATABASE_URL (Railway Postgres; `postgres://`→`postgresql+asyncpg://` normalization, like
gateway/app/core/db_urls.py), PORT, HUB_ENV (development|test|production), SLACK_SIGNING_SECRET,
SLACK_BOT_TOKEN (transcript posting; unused in tests), HUB_SELF_BOT_ID, HUB_ALLOWED_TEAMS,
HUB_ALLOWED_CHANNELS (json: channel_id → {org_id, slack_connect: bool, bots: [...]}),
HUB_ALLOWED_REQUESTERS (json org → [user|*]), HUB_APPROVERS (json org → [user]), HUB_WORKER_BOTS (json
bot_id → {slack_bot_id, requires_approval, token_env}), HUB_FALLBACK_KEYS (json key_id
→ secret env name), HUB_FALLBACK_KEY_TENANTS (json key_id to amw_tenant_id),
HUB_SLACK_REPLAY_WINDOW_SECONDS=300, HUB_APPROVAL_TTL_SECONDS=3600,
HUB_DEFAULT_MAX_TURNS=20, HUB_DEFAULT_DEADLINE_SECONDS=3600, HUB_RATE_PER_MINUTE=30,
HUB_LIMITER, HUB_PROVIDER (fake|grok), GROK_API_BASE, GROK_MODEL, GROK_API_KEY,
AMW_GATEWAY_URL, AMW_API_KEY, AMW_ISSUER_WALLET_ID, HUB_RUN_DISPATCHER.
Production guard: in HUB_ENV=production, startup fails if any secret starts with `TEST-ONLY-`, if
HUB_PROVIDER=fake, if a fallback base URL is not https, if HUB_LIMITER is the in-memory fixture
(including the default perf adapter when SlackHubLimiter is not installed), or if a fallback key
has no tenant binding.

## 9. AMW reuse
- Permits: `permits.py` wraps `b2a_sdk.AsyncClient.create_permit(PermitRequest(...),
  idempotency_key=f"hub-task-{task_id}")` once per task at queued time, scopes `["slack-hub:dispatch"]`,
  allowed_tools `[bot_id]`, max_credits = budget_credits, expires_at = deadline_at; store permit_id.
  Do NOT reimplement permit evaluation; the gateway evaluates permits on governed calls. FakePermitClient
  in tests returns deterministic Permit objects (use `Permit.from_dict`).
- Receipt IDs: when the provider call goes through the AMW gateway, store the gateway's `receipt_id`
  on turns/tasks/audit (format `rcpt-<16 hex>`, from gateway/app/services/receipts.py). The hub never
  mints receipt IDs; `ids.is_receipt_id()` only validates shape. When AMW is not configured
  (dev/test), receipt_id is NULL.
- Audit hash chain modeled on gateway/app/trust/audit_chain.py (read it; do not import gateway app).

## 10. Fixture test plan (pytest; no network, no real Slack, no secrets; all secrets `TEST-ONLY-...`)
tests/hub/fixtures/: slack_event_app_mention.json, slack_event_thread_reply.json,
slack_event_worker_bot_reply.json, slack_url_verification.json, settings_test.env.
1 signature: valid; bad sig; missing headers; ts too old/new (±301s); body tampered after signing;
  verification uses raw bytes (reordered JSON fails).
2 dedupe: same event_id twice → one task, second returns duplicate, audit event.duplicate.
3 allowlist: unknown team/channel/user/bot → ignored + audit deny; self bot ignored.
4 state machine: every allowed transition passes; a table-driven test that every non-listed pair raises
  invalid_transition; optimistic lock conflict → state_conflict; each transition writes one audit row.
5 I1: second task on same (channel, thread_ts) → thread_already_bound.
6 I2: worker bot event attempting `task @other ...` → worker_dispatch_forbidden, no task, no dispatch;
  worker POST /turns with `dispatch` field → 403; dispatcher refuses a job whose origin isn't
  coordinator; fallback endpoint cannot create tasks.
7 policy: each of the six checks fails independently with its reason_code; allow path; decision_id format.
8 limits: turn, time, budget, rate (fake clock) via FixtureLimiter; dotted-path loader picks custom impl.
9 approvals: required → pending_approval; grant → queued; deny → denied; requester can't approve; expiry.
10 queue: lease/complete/retry/dead/lease-expiry contract on InMemoryQueue and SQLite table queue;
   backoff schedule with fake clock + seeded jitter.
11 dispatcher e2e with FakeProvider + FakeSlackTranscript + FakePermitClient: create → queued →
   dispatched → awaiting_worker → worker final turn → completed; spent_credits/turn_count updated;
   permit_id stored; receipt_id stored when fake AMW returns one; transcript_posts created; Slack
   failure doesn't change task state (I3).
12 fallback: sign/verify round trip; tamper each signed field; nonce replay; idempotency replay same/
   different body; client retry on 503 then success with same Idempotency-Key and new nonce (httpx
   MockTransport); no retry on 400; Retry-After honored; https required.
13 audit chain: chain_ok true; mutate a row → false.
14 config: production guard rejects TEST-ONLY secrets, fake provider, http fallback URL.
15 migrations: alembic upgrade head + downgrade base on SQLite; offline Postgres SQL contains all tables
   and the partial unique indexes.
16 wording guard: test greps src/ and README/SPEC for "signed receipt" (case-insensitive) → must be absent.
Run: `cd integrations/slack-hub && uv run --extra dev pytest -q` (or python -m pytest with pythonpath).
Also `ruff check src tests`.

## 11. Out of scope
Partner (Company B) gateway and cross-company dispatch; Slack app manifest/creation (SRE); Railway
project creation/deploy (DevOps); real Grok calls; Performance's production limiter (adapter only);
CI workflow changes (integration auto-discovered by existing CI scandir of integrations/. Verify, do
not edit workflows unless discovery fails, then note it).
