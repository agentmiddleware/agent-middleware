"""The README is the PyPI long description, so it must not call amw-sdk unpublished.

Issue 394: amw-sdk 0.5.0 shipped a long description that still said "Until
publication, install from this checkout" and "once published to PyPI". The
source README was corrected; this guard keeps that wording from returning.
"""

from __future__ import annotations

import re
from pathlib import Path

SDK_ROOT = Path(__file__).resolve().parents[1]
README = SDK_ROOT / "README.md"
PYPROJECT = SDK_ROOT / "pyproject.toml"

# Phrases that told readers the published distribution was not on PyPI yet.
_BANNED_PHRASES = (
    "Until publication",
    "From PyPI after publication",
    "once published to PyPI",
    "install from a checkout instead",
    "Until `amw-sdk` is on PyPI",
    "when `amw-sdk` is available on PyPI",
    "before publication",
)


def test_pyproject_uses_readme_as_long_description() -> None:
    text = PYPROJECT.read_text(encoding="utf-8")
    assert re.search(r'^name\s*=\s*"amw-sdk"\s*$', text, re.MULTILINE)
    assert re.search(r'^readme\s*=\s*"README\.md"\s*$', text, re.MULTILINE)


def test_readme_does_not_describe_amw_sdk_as_unpublished() -> None:
    text = README.read_text(encoding="utf-8")
    hits = [phrase for phrase in _BANNED_PHRASES if phrase in text]
    assert hits == [], (
        "sdk/python/README.md is the PyPI long description; remove wording "
        f"that implies amw-sdk is unpublished: {hits}"
    )


def test_readme_presents_pypi_install_as_the_primary_path() -> None:
    text = README.read_text(encoding="utf-8")
    assert "The `amw-sdk` distribution is published on PyPI." in text
    assert "### From PyPI" in text
    assert "### From a checkout (for development)" in text
    assert "pip install amw-sdk" in text
    assert 'pip install "amw-sdk[verify]"' in text
    # Checkout install stays available, but must not be the recommended default.
    assert "### From a checkout (recommended)" not in text
