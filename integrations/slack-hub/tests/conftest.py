"""Shared fixtures for Slack hub limiter tests."""

from __future__ import annotations

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from slack_hub.config import SlackHubLimiterConfig
from slack_hub.limiter import SlackHubLimiter

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS slack_hub_thread_limits (
    workspace_id VARCHAR(64) NOT NULL,
    thread_id VARCHAR(128) NOT NULL,
    turn_count INTEGER NOT NULL DEFAULT 0,
    chain_started_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    PRIMARY KEY (workspace_id, thread_id)
);
CREATE TABLE IF NOT EXISTS slack_hub_rate_buckets (
    workspace_id VARCHAR(64) NOT NULL,
    agent_id VARCHAR(128) NOT NULL,
    window_start DATETIME NOT NULL,
    request_count INTEGER NOT NULL DEFAULT 0,
    updated_at DATETIME NOT NULL,
    PRIMARY KEY (workspace_id, agent_id, window_start)
);
CREATE TABLE IF NOT EXISTS slack_hub_agent_budgets (
    agent_id VARCHAR(128) NOT NULL,
    spent_credits NUMERIC(20, 8) NOT NULL DEFAULT 0,
    max_credits NUMERIC(20, 8) NOT NULL,
    updated_at DATETIME NOT NULL,
    PRIMARY KEY (agent_id)
);
"""


@pytest_asyncio.fixture
async def sqlite_limiter():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with engine.begin() as conn:
        for statement in _SCHEMA_SQL.strip().split(";"):
            stmt = statement.strip()
            if stmt:
                await conn.exec_driver_sql(stmt)

    config = SlackHubLimiterConfig(
        max_turns=3,
        max_wall_seconds=60,
        rate_limit=5,
        rate_window_seconds=60,
        default_budget_credits=10.0,
    )
    limiter = SlackHubLimiter(session_factory, config=config)
    try:
        yield limiter, session_factory, engine
    finally:
        await engine.dispose()


@pytest.fixture
def tight_config() -> SlackHubLimiterConfig:
    return SlackHubLimiterConfig(
        max_turns=2,
        max_wall_seconds=30,
        rate_limit=2,
        rate_window_seconds=60,
        default_budget_credits=2.0,
    )
