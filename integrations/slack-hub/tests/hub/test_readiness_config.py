"""The packaged app must inspect the same migration history as the startup CLI."""

from pathlib import Path

from alembic.script import ScriptDirectory

from slack_hub import app


def test_installed_app_uses_container_config(monkeypatch, tmp_path):
    root = Path(__file__).resolve().parents[2]
    image = (root / "Dockerfile").read_text()
    assert "ENV ALEMBIC_CONFIG=/app/integrations/slack-hub/alembic.ini" in image
    monkeypatch.setenv("ALEMBIC_CONFIG", str(root / "alembic.ini"))
    monkeypatch.setattr(app, "__file__", str(tmp_path / "site-packages/slack_hub/app.py"))
    monkeypatch.chdir(tmp_path)
    head = ScriptDirectory(str(root / "migrations")).get_current_head()
    assert head is not None
    assert app._alembic_head() == head
