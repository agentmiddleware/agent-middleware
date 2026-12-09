"""Alembic head includes the Slack hub limiter state revision."""

from __future__ import annotations

from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory


def _script() -> ScriptDirectory:
    ini = Path(__file__).resolve().parents[1] / "alembic.ini"
    config = Config(str(ini))
    config.set_main_option("script_location", str(ini.parent / "migrations"))
    return ScriptDirectory.from_config(config)


def test_slack_hub_limiter_migration_is_single_head() -> None:
    script = _script()
    heads = script.get_heads()
    assert heads == ["059_slack_hub_limiter_state"]
    revision = script.get_revision("059_slack_hub_limiter_state")
    assert revision is not None
    assert revision.down_revision == "058_seal_legacy_audit_chains"
