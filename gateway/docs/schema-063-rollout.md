# Schema 063: Slack hub limiter state

Migration `063_slack_hub_limiter_state` adds three tables for per-thread turn
and wall-time state, per-workspace/agent rate windows, and per-agent credit
budgets. The tables start empty and the limiter updates them atomically.
The standalone Slack hub uses its own database and its own migration
`0002_slack_hub_limiter_state`; this gateway migration does not upgrade that
database.

## Compatibility release

For stamped databases, production boot requires the Alembic revision to match
the packaged head. A 062-packaged gateway image cannot start after this
migration advances the database to 063. Qualify a 063-capable image against a
disposable PostgreSQL upgrade from 062 before applying the migration. These
release checks have not been run against staging or production.

## Rollback after activation

Downgrade drops all three limiter tables and destroys their persisted turn,
rate-window, and budget state. Stop limiter writes and preserve any state needed
for recovery before downgrading. Only then can a 062-packaged gateway image run
against the downgraded schema. Reapplying 063 creates empty tables, so previous
rate, turn, wall-time, and budget consumption is not reconstructed.
