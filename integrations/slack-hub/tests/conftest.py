"""Shared fixtures for Slack hub limiter tests."""

from __future__ import annotations

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from slack_hub.config import SlackHubLimiterConfig
from slack_hub.db import Base
from slack_hub.limiter import SlackHubLimiter


@pytest_asyncio.fixture
async def sqlite_limiter():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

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
