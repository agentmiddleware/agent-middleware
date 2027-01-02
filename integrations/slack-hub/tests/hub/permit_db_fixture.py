"""Disposable database fixture for permit-intent and approval arbitration tests."""

from __future__ import annotations

import os

import pytest
from sqlalchemy.engine import make_url
from sqlalchemy.schema import CreateSchema, DropSchema

from slack_hub.db import Base, make_engine, make_session_factory
from slack_hub.ids import new_id


@pytest.fixture(params=["sqlite", "postgresql"])
async def race_db(request, tmp_path):
    if request.param == "sqlite":
        # Separate file-backed connections: the in-memory fixture shares a
        # single DB connection and cannot demonstrate transaction arbitration.
        engine = make_engine(f"sqlite+aiosqlite:///{tmp_path / 'create.sqlite'}")
        schema = None
    else:
        url = os.getenv("HUB_AUDIT_TEST_DATABASE_URL")
        if not url:
            pytest.skip("set HUB_AUDIT_TEST_DATABASE_URL to opt in to disposable PostgreSQL")
        target = make_url(url)
        if not (
            os.getenv("AMW_TEST_DB_DISPOSABLE") == "1"
            and target.drivername == "postgresql+asyncpg"
            and target.host == "127.0.0.1"
            and target.port
            and target.database
            and target.database.startswith("amw_")
            and not target.query
        ):
            pytest.fail("expected a disposable local PostgreSQL test database")
        schema = new_id("hubtest")
        engine = make_engine(url).execution_options(schema_translate_map={None: schema})

    try:
        async with engine.begin() as conn:
            if schema:
                await conn.execute(CreateSchema(schema))
            await conn.run_sync(Base.metadata.create_all)
        try:
            yield engine, make_session_factory(engine)
        finally:
            if schema:
                async with engine.begin() as conn:
                    await conn.execute(DropSchema(schema, cascade=True))
    finally:
        await engine.dispose()
