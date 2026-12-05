"""Interactivity target is POST /slack/interactions on the configured base URL."""

from __future__ import annotations

from pathlib import Path

import pytest

from slack_hub.hub_config import INTERACTIONS_METHOD, INTERACTIONS_PATH, interactions_url

# RFC 2606 documentation host. Test input only; product code must not embed it.
_BASE = "https://slack-hub.example/hub"


def test_interactions_url_uses_configured_base_and_fixed_path() -> None:
    assert INTERACTIONS_METHOD == "POST"
    assert INTERACTIONS_PATH == "/slack/interactions"
    assert interactions_url(_BASE) == "https://slack-hub.example/hub/slack/interactions"
    assert interactions_url(_BASE + "/") == "https://slack-hub.example/hub/slack/interactions"


def test_interactions_url_reads_slack_hub_base_url(monkeypatch: pytest.MonkeyPatch) -> None:
    from slack_hub.hub_config import interactions_url_from_env

    monkeypatch.setenv("SLACK_HUB_BASE_URL", _BASE)
    assert interactions_url_from_env() == "https://slack-hub.example/hub/slack/interactions"


# Builders must not embed a scheme or a host. The service rewrites database
# URL schemes and posts to Slack's Web API, so a scheme separator is allowed
# outside these modules. A deployment host is not.
_BLOCK_MODULES = frozenset({"hub_messages.py", "hub_config.py", "copy.py", "block_limits.py"})
_BANNED_HOSTS = ("localhost", "slack-hub.example", "example.com")


def test_package_source_has_no_hardcoded_host() -> None:
    src = Path(__file__).resolve().parents[1] / "src"
    for path in src.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        lowered = text.lower()
        for host in _BANNED_HOSTS:
            assert host not in lowered, path
        if path.name in _BLOCK_MODULES:
            assert "://" not in text, path


def test_build_deps_uses_http_transcript_for_every_hub_env() -> None:
    from slack_hub.app import build_deps
    from slack_hub.settings import HubSettings
    from slack_hub.slack.transcript import FakeSlackTranscript, HttpSlackTranscript

    for env in ("development", "test", "production"):
        settings = HubSettings(
            hub_env=env,  # type: ignore[arg-type]
            database_url="sqlite+aiosqlite:///:memory:",
            hub_provider="grok" if env == "production" else "fake",
            hub_limiter="fixture",
            hub_run_dispatcher=False,
        )
        deps = build_deps(settings)
        assert isinstance(deps.transcript, HttpSlackTranscript)
        assert not isinstance(deps.transcript, FakeSlackTranscript)
