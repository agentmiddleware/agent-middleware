"""Sentry init is startup-only and off unless SENTRY_DSN is set."""

from __future__ import annotations

from unittest.mock import MagicMock

from starlette.testclient import TestClient

import app.main as main_module
from app.core.build_metadata import get_build_commit_sha
from app.core.config import Settings, get_settings
from app.main import app, init_sentry_if_configured


FAKE_DSN = "https://public@example.invalid/1"


def test_settings_empty_sentry_env_entries_keep_defaults(tmp_path, monkeypatch):
    """A copied .env with blank Sentry lines must not break Settings parsing."""
    env = tmp_path / ".env"
    env.write_text(
        "SENTRY_DSN=\nSENTRY_ENVIRONMENT=\nSENTRY_TRACES_SAMPLE_RATE=\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("SENTRY_DSN", raising=False)
    monkeypatch.delenv("SENTRY_ENVIRONMENT", raising=False)
    monkeypatch.delenv("SENTRY_TRACES_SAMPLE_RATE", raising=False)
    s = Settings(_env_file=str(env))
    assert s.SENTRY_DSN is None
    assert s.SENTRY_ENVIRONMENT == "production"
    assert s.SENTRY_TRACES_SAMPLE_RATE == 0.0


def test_sentry_init_skipped_without_dsn(monkeypatch):
    mock_init = MagicMock()
    monkeypatch.setattr("sentry_sdk.init", mock_init)
    monkeypatch.setattr(main_module.settings, "SENTRY_DSN", None)
    monkeypatch.setattr(get_settings(), "SENTRY_DSN", None)

    assert init_sentry_if_configured(main_module.settings) is False
    mock_init.assert_not_called()

    with TestClient(app):
        pass
    mock_init.assert_not_called()


def test_sentry_init_called_once_with_configured_dsn(monkeypatch):
    mock_init = MagicMock()
    monkeypatch.setattr("sentry_sdk.init", mock_init)
    monkeypatch.setenv("RAILWAY_GIT_COMMIT_SHA", "a" * 40)
    monkeypatch.setattr(main_module.settings, "SENTRY_DSN", FAKE_DSN)
    monkeypatch.setattr(main_module.settings, "SENTRY_ENVIRONMENT", "staging")
    monkeypatch.setattr(main_module.settings, "SENTRY_TRACES_SAMPLE_RATE", 0.25)
    monkeypatch.setattr(get_settings(), "SENTRY_DSN", FAKE_DSN)
    monkeypatch.setattr(get_settings(), "SENTRY_ENVIRONMENT", "staging")
    monkeypatch.setattr(get_settings(), "SENTRY_TRACES_SAMPLE_RATE", 0.25)

    assert init_sentry_if_configured(main_module.settings) is True
    mock_init.assert_called_once()
    kwargs = mock_init.call_args.kwargs
    assert kwargs["dsn"] == FAKE_DSN
    assert kwargs["environment"] == "staging"
    assert kwargs["traces_sample_rate"] == 0.25
    assert kwargs["send_default_pii"] is False
    assert kwargs["release"] == get_build_commit_sha()
    assert kwargs["release"] == "a" * 40
