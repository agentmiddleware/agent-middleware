"""Postgres integration and concurrency proofs for the Slack hub limiter.

Requires ``RUN_POSTGRES_CONCURRENCY_TESTS=1`` and a live PostgreSQL
``DATABASE_URL``. SQLite silently weakens row locking, so these proofs stay
opt-in like the other money-safety concurrency suites.
"""

from __future__ import annotations

import asyncio
import sys
import uuid
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_session_factory
from tests.support.db_gate import collection_mark, require_live_postgres

_HUB_SRC = Path(__file__).resolve().parents[2] / "integrations" / "slack-hub" / "src"
if str(_HUB_SRC) not in sys.path:
    sys.path.insert(0, str(_HUB_SRC))

from slack_hub.config import SlackHubLimiterConfig  # noqa: E402
from slack_hub.errors import BudgetLimitExceeded  # noqa: E402
from slack_hub.limiter import DispatchLimitRequest, SlackHubLimiter  # noqa: E402

_PG_REASON = (
    "requires PostgreSQL DATABASE_URL for advisory locks and atomic "
    "UPDATE...RETURNING; set RUN_POSTGRES_CONCURRENCY_TESTS=1 only with an "
    "isolated PostgreSQL test database"
)

pytestmark = [
    # Same loop as the session-scoped engine in tests/conftest.py. A
    # function-scoped loop checks out asyncpg connections created during
    # setup_database and fails with "Future attached to a different loop".
    pytest.mark.asyncio(loop_scope="session"),
    collection_mark(flag="RUN_POSTGRES_CONCURRENCY_TESTS", reason=_PG_REASON),
]


def _require_opted_in_postgres() -> None:
    require_live_postgres(flag="RUN_POSTGRES_CONCURRENCY_TESTS", reason=_PG_REASON)


async def _ensure_tables(session: AsyncSession) -> None:
    await session.execute(
        text(
            """
            CREATE TABLE IF NOT EXISTS slack_hub_thread_limits (
                workspace_id VARCHAR(64) NOT NULL,
                thread_id VARCHAR(128) NOT NULL,
                turn_count INTEGER NOT NULL DEFAULT 0,
                chain_started_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
                updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
                PRIMARY KEY (workspace_id, thread_id)
            )
            """
        )
    )
    await session.execute(
        text(
            """
            CREATE TABLE IF NOT EXISTS slack_hub_rate_buckets (
                workspace_id VARCHAR(64) NOT NULL,
                agent_id VARCHAR(128) NOT NULL,
                window_start TIMESTAMP WITHOUT TIME ZONE NOT NULL,
                request_count INTEGER NOT NULL DEFAULT 0,
                updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
                PRIMARY KEY (workspace_id, agent_id, window_start)
            )
            """
        )
    )
    await session.execute(
        text(
            """
            CREATE TABLE IF NOT EXISTS slack_hub_agent_budgets (
                agent_id VARCHAR(128) NOT NULL,
                spent_credits NUMERIC(20, 8) NOT NULL DEFAULT 0,
                max_credits NUMERIC(20, 8) NOT NULL,
                updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
                PRIMARY KEY (agent_id),
                CONSTRAINT ck_slack_hub_budget_spent_le_max
                    CHECK (spent_credits <= max_credits)
            )
            """
        )
    )
    await session.commit()


@pytest.mark.asyncio(loop_scope="session")
async def test_postgres_budget_not_overspent_under_concurrency(clean_database) -> None:
    _require_opted_in_postgres()
    factory = get_session_factory()
    suffix = uuid.uuid4().hex[:12]
    agent_id = f"slack-hub-agent-{suffix}"
    workspace_id = f"W-{suffix}"

    async with factory() as session:
        await _ensure_tables(session)
        await session.execute(
            text("DELETE FROM slack_hub_agent_budgets WHERE agent_id = :agent_id"),
            {"agent_id": agent_id},
        )
        await session.execute(
            text(
                "DELETE FROM slack_hub_rate_buckets WHERE workspace_id = :workspace_id"
            ),
            {"workspace_id": workspace_id},
        )
        await session.execute(
            text(
                "DELETE FROM slack_hub_thread_limits WHERE workspace_id = :workspace_id"
            ),
            {"workspace_id": workspace_id},
        )
        await session.commit()

    limiter = SlackHubLimiter(
        factory,
        config=SlackHubLimiterConfig(
            max_turns=10_000,
            max_wall_seconds=10_000,
            rate_limit=10_000,
            rate_window_seconds=3600,
            default_budget_credits=5.0,
        ),
    )

    async def one_attempt(index: int) -> str:
        try:
            await limiter.check_and_consume(
                DispatchLimitRequest(
                    workspace_id=workspace_id,
                    agent_id=agent_id,
                    thread_id=f"thread-{index}",
                    cost_credits=Decimal("1"),
                )
            )
            return "ok"
        except BudgetLimitExceeded:
            return "budget"

    results = await asyncio.gather(*[one_attempt(i) for i in range(20)])
    assert results.count("ok") == 5
    assert results.count("budget") == 15

    async with factory() as session:
        spent = (
            await session.execute(
                text(
                    "SELECT spent_credits, max_credits FROM slack_hub_agent_budgets "
                    "WHERE agent_id = :agent_id"
                ),
                {"agent_id": agent_id},
            )
        ).one()
    assert Decimal(str(spent[0])) == Decimal("5")
    assert Decimal(str(spent[1])) == Decimal("5")


@pytest.mark.asyncio(loop_scope="session")
async def test_postgres_integration_single_consume(clean_database) -> None:
    _require_opted_in_postgres()
    factory = get_session_factory()
    suffix = uuid.uuid4().hex[:12]
    async with factory() as session:
        await _ensure_tables(session)

    limiter = SlackHubLimiter(
        factory,
        config=SlackHubLimiterConfig(
            max_turns=3,
            max_wall_seconds=600,
            rate_limit=10,
            rate_window_seconds=60,
            default_budget_credits=100.0,
        ),
    )
    result = await limiter.check_and_consume(
        DispatchLimitRequest(
            workspace_id=f"W-{suffix}",
            agent_id=f"A-{suffix}",
            thread_id=f"T-{suffix}",
            cost_credits=Decimal("2"),
        )
    )
    assert result.turn_count == 1
    assert result.rate_count == 1
    assert result.spent_credits == Decimal("2")
