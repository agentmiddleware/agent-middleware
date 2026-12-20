"""The README is the PyPI long description, so each link must work off the repository.

A repository relative target such as ``../../gateway/docs/README.md`` resolves on
GitHub but not on pypi.org (issue 396). Links must be absolute URLs or in page
anchors.

The scan is a heuristic and not a Markdown parser. It can fail on text that pypi.org
does not render as a link, for example code in backticks, an indented code block or a
commented out link. It can also miss a link, for example one behind a code fence that
opens on a list marker line. Rendering the README with readme_renderer, which pypi.org
uses, and reading the links from the result would be exact.
"""

import re
from pathlib import Path

README = Path(__file__).resolve().parents[1] / "README.md"

# Every inline link or image writes its destination straight after "](", so a linked
# image such as [![alt](image)](target) yields both destinations. Each destination is
# read in a lookahead, so one with a missing closing parenthesis cannot swallow the
# next. The read stops after 300 characters, which is enough to judge a destination
# and keeps the scan linear.
_INLINE_LINK = re.compile(r"\]\((?=\s*<?([^)\s>]{1,300}))")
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
# HTML also allows a value with no quotes. It is read only inside a tag, because an
# address may carry a query such as ?src=readme. This is a second pattern and not a
# branch of the first, so that it cannot step over a quoted value in the same tag.
_HTML_BARE_TARGET = re.compile(r"""<[a-z][^<>]*?\s(?:href|src)\s*=\s*([^\s"'<>]+)""", re.IGNORECASE)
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
        _INLINE_LINK.findall(prose)
        + _REFERENCE_LINK.findall(prose)
        + _HTML_TARGET.findall(prose)
        + _HTML_BARE_TARGET.findall(prose)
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


def test_link_scan_flags_html_targets_without_quotes():
    assert _relative("<a href=docs/guide.md>guide</a>") == ["docs/guide.md"]
    assert _relative("<img src=img/x.png>") == ["img/x.png"]
    assert _relative('<img alt="logo" src=img/x.png>') == ["img/x.png"]
    assert _relative("<a href=https://example.com/x>x</a>") == []


def test_link_scan_reads_a_value_without_quotes_only_inside_a_tag():
    assert _relative("[docs](https://example.com/page?src=readme)") == []
    assert _relative("![badge](https://example.com/b.svg?href=x&src=y)") == []
    # A quoted value is still read when later text in the tag looks like a bare one.
    tag = '<a href="docs/guide.md" title="set src=https://example.com/x">z</a>'
    assert _relative(tag) == ["docs/guide.md"]


def test_link_scan_flags_both_targets_of_a_linked_image():
    assert _relative("[![build](https://example.com/b.svg)](docs/status.md)") == ["docs/status.md"]
    assert _relative("[![logo](img/logo.png)](https://example.com)") == ["img/logo.png"]
    assert _relative("[![build](https://example.com/b.svg)](https://example.com)") == []


def test_link_scan_judges_each_inline_destination_on_its_own():
    assert _relative("[Install](#install[Usage](docs/usage.md)") == ["docs/usage.md"]
