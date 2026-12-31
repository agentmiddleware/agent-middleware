"""Alembic environment for the host hub.

Online upgrades use an async engine. If a caller already has an event loop
(pytest), the migration runs in a worker thread so ``asyncio.run`` is safe.
"""

from __future__ import annotations

import asyncio
import os
from logging.config import fileConfig

from alembic import context
from alembic.util import CommandError
from sqlalchemy import Connection, inspect, pool
from sqlalchemy.exc import NoSuchTableError
from sqlalchemy.ext.asyncio import async_engine_from_config

from slack_hub.db import Base
from slack_hub.settings import as_sqlalchemy_url

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata

database_url = os.environ.get("DATABASE_URL")
if database_url:
    # Alembic uses ConfigParser interpolation. Preserve URL-escaped credentials.
    config.set_main_option("sqlalchemy.url", as_sqlalchemy_url(database_url).replace("%", "%%"))


def _enable_sqlite_fk(connection: Connection) -> None:
    if connection.dialect.name == "sqlite":
        connection.exec_driver_sql("PRAGMA foreign_keys=ON")


def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=url is not None and url.startswith("sqlite"),
        version_table="slack_hub_alembic_version",
    )
    with context.begin_transaction():
        context.run_migrations()


def _do_run_migrations(connection: Connection) -> None:
    _enable_sqlite_fk(connection)
    # The PRAGMA starts a transaction. Commit it so Alembic owns the real
    # transaction. Otherwise begin_transaction() is only a savepoint, and
    # closing the async connection rolls the migration back.
    if connection.in_transaction():
        connection.commit()
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        render_as_batch=False,
        version_table="slack_hub_alembic_version",
    )
    with context.begin_transaction():
        # A pre-release schema used the same 0001 revision without task tenancy.
        # Also catch databases previously advanced from that revision to head.
        if context.get_context().get_current_heads():
            try:
                columns = {col["name"] for col in inspect(connection).get_columns("tasks")}
            except NoSuchTableError:
                columns = set()
            if not {"slack_team_id", "amw_tenant_id"} <= columns:
                raise CommandError(
                    "Incompatible Slack hub schema missing task tenancy. "
                    "Preserve the database and follow the legacy upgrade notes in README.md."
                )
        context.run_migrations()
    if connection.in_transaction():
        connection.commit()


async def _run_async() -> None:
    section = config.get_section(config.config_ini_section, {}) or {}
    section["sqlalchemy.url"] = config.get_main_option("sqlalchemy.url")
    connectable = async_engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(_do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        asyncio.run(_run_async())
        return

    import threading

    error: list[BaseException] = []

    def _target() -> None:
        try:
            asyncio.run(_run_async())
        except BaseException as exc:
            error.append(exc)

    thread = threading.Thread(target=_target)
    thread.start()
    thread.join()
    if error:
        raise error[0]


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
