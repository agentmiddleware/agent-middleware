# Slack hub coordinator limiter

Postgres-backed per-dispatch limits for the Slack hub coordinator:

- **turns** — max turns per conversation/thread
- **wall time** — max elapsed seconds per dispatch chain
- **rate** — requests per window per agent/workspace
- **budget** — credit/token budget per agent

Over-limit dispatches raise a typed error and are not executed.

State tables live in the gateway Alembic chain (`058_slack_hub_limiter_state`).
This package owns the limiter and coordinator dispatch paths.

Existing Slack code elsewhere in the repo is ops alerting only
(`gateway/app/services/notifications.py`); this hub lives beside other
framework integrations under `integrations/`.

## Config (env, safe defaults)

| Variable | Default | Meaning |
|----------|---------|---------|
| `SLACK_HUB_MAX_TURNS` | `20` | Max turns per thread |
| `SLACK_HUB_MAX_WALL_SECONDS` | `600` | Max wall clock per chain |
| `SLACK_HUB_RATE_LIMIT` | `60` | Max requests per window |
| `SLACK_HUB_RATE_WINDOW_SECONDS` | `60` | Rate window length |
| `SLACK_HUB_DEFAULT_BUDGET_CREDITS` | `1000` | Default agent credit budget |

## Docs note

Refer to receipt IDs when correlating outcomes. This hub does not claim
exactly-once delivery or tamper-proof history, and the gateway does not yet
verify signed agent origin before permit evaluation.
