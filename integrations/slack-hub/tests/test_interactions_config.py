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


def test_package_source_has_no_hardcoded_host() -> None:
    src = Path(__file__).resolve().parents[1] / "src"
    for path in src.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        lowered = text.lower()
        assert "://" not in text, path
        assert "localhost" not in lowered, path
        assert "slack-hub.example" not in lowered, path
        assert "example.com" not in lowered, path
