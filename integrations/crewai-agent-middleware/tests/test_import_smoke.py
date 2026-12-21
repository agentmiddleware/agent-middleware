"""Import smoke checks for crewai + jinja2 (SEL-904)."""

from pathlib import Path

import crewai

import crewai_b2a


def test_crewai_b2a_and_crewai_import_cleanly() -> None:
    """crewai_b2a and crewai must import without ModuleNotFoundError."""
    assert crewai_b2a.__version__
    assert crewai.__name__ == "crewai"


def test_pyproject_declares_jinja2() -> None:
    """pyproject.toml must declare jinja2 so runtime installs stay importable."""
    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    text = pyproject.read_text(encoding="utf-8")
    assert "jinja2>=" in text
