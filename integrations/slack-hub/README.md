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

`railway.toml` points at that Dockerfile. DevOps provisions the Railway
project and Postgres. This package does not create those resources. A separate
worker process can run `python -m slack_hub.dispatcher`. By default the API
process also runs the dispatcher loop when `HUB_RUN_DISPATCHER=1`.

The performance limiter lives in `slack_hub.limiter` on another branch. This
branch does not create that module. `load_limiter` uses it when it imports,
and otherwise uses the in-memory fixture limiter. `src/slack_hub/__init__.py`
and `pyproject.toml` are shared merge points: the init module stays
import-free, and the dependency list should remain a superset of both branches.

## Tests

```bash
uv run --directory integrations/slack-hub --isolated --python 3.12 --extra dev python -m pytest tests -q
```

`--with pytest` alone does not install httpx, so collection fails in `tests/hub`.

Tests are fixtures only. They do not call Slack, Grok, or the AMW gateway.
Test secrets use the `TEST-ONLY-` prefix and are rejected when `HUB_ENV=production`.

## Environment

See `.env.example`. `DATABASE_URL` may use `postgres://`; startup rewrites it
to `postgresql+asyncpg://` for SQLAlchemy.
