"""Check the explicit Docker migration target before Alembic can fall back."""

from __future__ import annotations

import os

from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from app.core.db_urls import as_sqlalchemy_url, sqlite_path_from_url
from app.core.trust_mode import (
    TrustModeGuardrailError,
    is_production_like_environment,
    require_explicit_environment_on_hosted_runtime,
)


def valid_target(url: str) -> bool:
    environment = os.environ.get("ENVIRONMENT")
    require_explicit_environment_on_hosted_runtime(environment)
    target = make_url(url)
    if not (target.database or "").strip():
        return False
    if target.drivername == "postgresql+asyncpg":
        return True
    if is_production_like_environment(environment) or os.environ.get(
        "STATE_BACKEND", ""
    ).strip().lower() in {"postgres", "postgresql"}:
        return False
    return (
        target.drivername in {"sqlite", "sqlite+aiosqlite"}
        and bool(sqlite_path_from_url(url))
        and target.database.strip().lower() != ":memory:"
    )


def main() -> None:
    url = as_sqlalchemy_url(os.environ.get("DATABASE_URL", ""))
    if not url:
        raise SystemExit("docker_entrypoint: DATABASE_URL is empty; refusing to start")
    try:
        if valid_target(url):
            return
    except (ArgumentError, ValueError, TrustModeGuardrailError):
        # Parser errors can include the full connection string.
        pass
    raise SystemExit(
        "docker_entrypoint: invalid migration target. Check ENVIRONMENT and "
        "DATABASE_URL (PostgreSQL with a database name, or a local SQLite file); "
        "refusing to start"
    )


if __name__ == "__main__":
    main()
