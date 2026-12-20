"""Exercise signed intents across a full gateway interpreter restart."""

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from uuid import uuid4

import pytest

from tests.support.db_gate import collection_mark, require_live_postgres

_FLAG = "RUN_POSTGRES_CONCURRENCY_TESTS"
_REASON = "requires a migrated, disposable PostgreSQL database for both workers"
_WORKER = Path(__file__).parent / "support" / "intent_restart_worker.py"


@collection_mark(flag=_FLAG, reason=_REASON)
def test_signed_intent_survives_gateway_restart(tmp_path):
    """Exit the first worker before a second one generates new grants."""
    require_live_postgres(flag=_FLAG, reason=_REASON)
    if os.getenv("AMW_TEST_DB_DISPOSABLE") != "1" or os.getenv("ENVIRONMENT") != "test":
        pytest.fail(_REASON)

    # Do not propagate signing keys, caller credentials or pytest options.
    # Child sessions share only the test DB and a public operation namespace.
    env = {
        key: os.environ[key]
        for key in ("DATABASE_URL", "PGPASSWORD", "PATH", "SYSTEMROOT", "TMPDIR")
        if key in os.environ
    }
    env.update(
        ENVIRONMENT="test",
        AMW_TEST_DB_DISPOSABLE="1",
        RUN_POSTGRES_CONCURRENCY_TESTS="1",
        CI_STRICT="1",
        TRUST_MODE_ENABLED="true",
        ALLOW_LEGACY_UNPERMITTED_MCP="false",
        MCP_UPSTREAM_DUPLICATE_GUARD="enforce",
        MCP_RELEASE_EFFECT_FREE_DENIALS="true",
        AMW_RESTART_NAMESPACE=uuid4().hex,
    )
    for phase in ("initial", "restarted"):
        # Separate working directories also keep local state and .env files
        # out of the proof. Each interpreter gets the normal session fixtures.
        directory = tmp_path / phase
        directory.mkdir()
        # Startup verifies the live schema against the packaged Alembic head.
        # Make that check work in the isolated directory without a local .env.
        gateway = Path(__file__).resolve().parents[1]
        shutil.copyfile(gateway / "alembic.ini", directory / "alembic.ini")
        shutil.copytree(gateway / "migrations", directory / "migrations")
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "-p",
                "no:cacheprovider",
                "--color=no",
                "--tb=short",
                "--show-capture=no",
                str(_WORKER),
            ],
            cwd=directory,
            env={**env, "AMW_RESTART_PHASE": phase},
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=90,
        )
        # A successful pytest exit alone can hide a skipped worker case.
        # Report file locations only. Captured responses can contain keys.
        if result.returncode or not re.search(r"^2 passed\b", result.stdout, re.M):
            locations = re.findall(r"[\w.-]+\.py:\d+", result.stdout)
            pytest.fail(
                f"{phase} worker did not pass both grants "
                f"(exit {result.returncode}, locations {locations[-5:]})"
            )
