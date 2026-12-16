"""The README is the PyPI long description, so each link must work off the repository.

A repository relative target such as ``../../gateway/docs/README.md`` resolves on
GitHub but not on pypi.org (issue 396). Links must be absolute URLs or in page
anchors.
"""

import re
from pathlib import Path

README = Path(__file__).resolve().parents[1] / "README.md"

_INLINE_LINK = re.compile(r"!?\[[^\]]*\]\(\s*<?([^)\s>]+)")
# A reference definition may carry a title. The title may sit on the next line or span
# several lines, but it cannot contain a blank line.
_TITLE_LINE = r"(?:[^\n]|\n(?!\s*\n))"
_REFERENCE_LINK = re.compile(
    r"^\s{0,3}\[[^\]]+\]:\s*<?([^\s>]+)>?"
    rf"""(?:\s+(?:"{_TITLE_LINE}*?"|'{_TITLE_LINE}*?'|\({_TITLE_LINE}*?\)))?\s*$""",
    re.MULTILINE,
)
# HTML allows spaces around the equals sign and any case in the attribute name.
_HTML_TARGET = re.compile(r"""\b(?:href|src)\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_ALLOWED_PREFIXES = ("https://", "http://", "mailto:", "#")


def _prose_without_code_fences(text: str) -> str:
    """Drop fenced code. A closing fence repeats the opener's character, at least as long."""
    kept: list[str] = []
    opener: str | None = None
    for line in text.splitlines():
        match = _FENCE.match(line)
        if opener is None:
            if match and not (match.group(1)[0] == "`" and "`" in match.group(2)):
                opener = match.group(1)
            else:
                kept.append(line)
        elif (
            match
            and match.group(1)[0] == opener[0]
            and len(match.group(1)) >= len(opener)
            and not match.group(2).strip()
        ):
            opener = None
    return "\n".join(kept)


def _targets_in(text: str) -> list[str]:
    prose = _prose_without_code_fences(text)
    return (
        _INLINE_LINK.findall(prose) + _REFERENCE_LINK.findall(prose) + _HTML_TARGET.findall(prose)
    )


def _link_targets() -> list[str]:
    return _targets_in(README.read_text(encoding="utf-8"))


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


def _relative(text: str) -> list[str]:
    return sorted(t for t in _targets_in(text) if not t.startswith(_ALLOWED_PREFIXES))


def test_link_scan_flags_relative_targets_and_skips_code_fences():
    sample = (
        "[a](../../gateway/docs/README.md) [b](https://example.com) [c](#top)\n"
        "![i](img/logo.png)\n"
        "[ref]: docs/guide.md\n"
        '<a href="x/y.md">z</a>\n'
        "```\n[skipped](../in/a/fence.md)\n```\n"
    )
    assert _relative(sample) == sorted(
        ["../../gateway/docs/README.md", "img/logo.png", "docs/guide.md", "x/y.md"]
    )


def test_link_scan_flags_reference_definitions_that_carry_a_title():
    assert _relative('[g]: docs/guide.md "Guide"\n') == ["docs/guide.md"]
    assert _relative("[g]: docs/guide.md 'Guide'\n") == ["docs/guide.md"]
    assert _relative("[g]: docs/guide.md (Guide)\n") == ["docs/guide.md"]
    assert _relative('[g]:\n  docs/guide.md\n  "Guide"\n') == ["docs/guide.md"]
    assert _relative('[g]: docs/guide.md "Guide\ncontinued"\n') == ["docs/guide.md"]
    assert _relative("[g]: docs/guide.md 'Guide\ncontinued'\n") == ["docs/guide.md"]
    assert _relative("[g]: docs/guide.md (Guide\ncontinued)\n") == ["docs/guide.md"]
    assert _relative('[g]: https://example.com/guide "Guide"\n') == []


def test_link_scan_keeps_a_long_fence_open_until_an_equal_or_longer_close():
    inside = "````\n```\n[hidden](inside.md)\n````\n[bad](relative.md)\n"
    assert _relative(inside) == ["relative.md"]
    assert _relative("~~~\n[hidden](a.md)\n```\n[still](b.md)\n~~~\n[bad](c.md)\n") == ["c.md"]
    assert _relative("```\n[hidden](a.md)\n```  \n[bad](c.md)\n") == ["c.md"]
    assert _relative("```\n[hidden](a.md)\n``` trailing\n[still](b.md)\n```\n") == []


def test_link_scan_flags_html_targets_with_spacing_and_any_case():
    assert _relative('<a href = "docs/x.md">x</a>') == ["docs/x.md"]
    assert _relative('<a HREF="docs/x.md">x</a>') == ["docs/x.md"]
    assert _relative("<img SRC = 'img/x.png'>") == ["img/x.png"]
    assert _relative('<a href="https://example.com/x">x</a>') == []
