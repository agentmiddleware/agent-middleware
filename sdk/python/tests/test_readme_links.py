"""The README is the PyPI long description, so each link must work off the repository.

A repository relative target such as ``../../gateway/docs/README.md`` resolves on
GitHub but not on pypi.org (issue 396). Links must be absolute URLs or in page
anchors.
"""

import re
from pathlib import Path

README = Path(__file__).resolve().parents[1] / "README.md"

_INLINE_LINK = re.compile(r"!?\[[^\]]*\]\(\s*<?([^)\s>]+)")
_REFERENCE_LINK = re.compile(r"^\s{0,3}\[[^\]]+\]:\s*<?(\S+?)>?\s*$", re.MULTILINE)
_HTML_TARGET = re.compile(r"""\b(?:href|src)=["']([^"']+)["']""")
_ALLOWED_PREFIXES = ("https://", "http://", "mailto:", "#")


def _prose_without_code_fences(text: str) -> str:
    kept: list[str] = []
    fence: str | None = None
    for line in text.splitlines():
        marker = line.lstrip()[:3]
        if fence is None and marker in ("```", "~~~"):
            fence = marker
        elif fence is not None and line.lstrip().startswith(fence):
            fence = None
        elif fence is None:
            kept.append(line)
    return "\n".join(kept)


def _link_targets() -> list[str]:
    prose = _prose_without_code_fences(README.read_text(encoding="utf-8"))
    return (
        _INLINE_LINK.findall(prose) + _REFERENCE_LINK.findall(prose) + _HTML_TARGET.findall(prose)
    )


def test_readme_has_links_to_check():
    # A broken pattern must not make the next test pass by finding nothing.
    targets = _link_targets()
    assert len(targets) >= 4
    assert any(target.startswith("https://github.com/") for target in targets)


def test_readme_links_work_off_the_repository():
    relative = [t for t in _link_targets() if not t.startswith(_ALLOWED_PREFIXES)]
    assert relative == [], (
        "sdk/python/README.md is the PyPI long description; "
        f"use absolute URLs instead of: {relative}"
    )


def test_link_scan_flags_relative_targets_and_skips_code_fences():
    sample = (
        "[a](../../gateway/docs/README.md) [b](https://example.com) [c](#top)\n"
        "![i](img/logo.png)\n"
        "[ref]: docs/guide.md\n"
        '<a href="x/y.md">z</a>\n'
        "```\n[skipped](../in/a/fence.md)\n```\n"
    )
    prose = _prose_without_code_fences(sample)
    found = (
        _INLINE_LINK.findall(prose) + _REFERENCE_LINK.findall(prose) + _HTML_TARGET.findall(prose)
    )
    flagged = [t for t in found if not t.startswith(_ALLOWED_PREFIXES)]
    assert sorted(flagged) == sorted(
        ["../../gateway/docs/README.md", "img/logo.png", "docs/guide.md", "x/y.md"]
    )
