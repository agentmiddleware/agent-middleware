"""SEL-830: script/style stripping must not miss odd end tags.

CodeQL py/bad-tag-filter (alert #1): naive ``</script>`` / ``</style>``
regexes miss ``</script >``, whitespace-bearing end tags, and mixed case,
so script/style content can leak into extracted text. Self-closing
``<script/>`` / ``<style/>`` must also enter skip mode (AMW review).
"""

from __future__ import annotations

from html.parser import HTMLParser

from app.services.awi_representation import (
    ProgressiveRepresentationEngine,
    _ScriptStyleStrippingTextExtractor,
)


def _text(html: str) -> str:
    return ProgressiveRepresentationEngine()._extract_text(html)


def test_strips_script_with_space_before_end_tag_gt() -> None:
    html = "<p>visible</p><script>alert('xss')</script ><p>after</p>"
    assert _text(html) == "visible after"


def test_strips_script_with_tab_and_attrs_in_end_tag() -> None:
    html = "<div>keep</div><script>LEAK_SCRIPT</script\t foo><span>ok</span>"
    assert _text(html) == "keep ok"


def test_strips_uppercase_and_mixed_case_script() -> None:
    html = "<p>hi</p><SCRIPT>LEAK_UPPER</SCRIPT><p>mid</p><Script>LEAK_MIXED</sCrIpT>"
    assert _text(html) == "hi mid"


def test_strips_style_with_space_before_end_tag_gt() -> None:
    html = "<p>body</p><style>.x{color:red}</style ><p>tail</p>"
    assert _text(html) == "body tail"


def test_strips_style_with_tab_and_mixed_case() -> None:
    html = "<em>e</em><STYLE>LEAK_STYLE</style\t bar><b>bold</b>"
    assert _text(html) == "e bold"


def test_normal_html_regression_preserves_readable_text() -> None:
    html = (
        "<html><head><title>T</title>"
        "<script>var x=1;</script>"
        "<style>body{margin:0}</style>"
        "</head><body><h1>Hello</h1><p>World</p></body></html>"
    )
    assert _text(html) == "T Hello World"


def test_self_closing_script_suppresses_until_end_tag() -> None:
    # Reviewer repro: trailing slash is not a true close; content until the
    # matching </script> must not appear (same as main's regex span).
    html = "before<script/>LEAK<script>x</script>after"
    assert _text(html) == "beforeafter"


def test_self_closing_style_suppresses_until_end_tag() -> None:
    html = "before<style/>LEAK<style>y</style>after"
    assert _text(html) == "beforeafter"


def test_self_closing_uppercase_script_and_style() -> None:
    assert _text("before<SCRIPT/>LEAK_G<script>x</script>after") == "beforeafter"
    assert _text("before<STYLE/>LEAK_H<style>y</style>after") == "beforeafter"


def test_nested_start_tags_inside_script_do_not_deepen_skip() -> None:
    # Script/style are CDATA; nested starts must not deepen skip depth so the
    # first matching end tag closes the region.
    html = "<script><script>x</script>after"
    assert _text(html) == "after"


def test_nested_start_tags_inside_style_do_not_deepen_skip() -> None:
    html = "<style><style>css</style>after"
    assert _text(html) == "after"


def test_self_closing_script_secret_until_end_tag() -> None:
    html = "<script/>secret</script>after"
    assert _text(html) == "after"


def test_self_closing_style_css_until_end_tag() -> None:
    html = "<style/>css</style>after"
    assert _text(html) == "after"


def test_self_closing_script_with_style_markup_keeps_following_text() -> None:
    # Regression vs main: without CDATA mode on start-end tags, a ``<style>``
    # token inside a ``<script/>`` body swallows ``</script>`` and drops ``after``.
    html = 'before<script/>const x="<style>";</script><p>after</p>'
    assert _text(html) == "before after"


def test_self_closing_script_space_slash_with_style_markup() -> None:
    html = 'before<script />const x="<style>";</script><p>after</p>'
    assert _text(html) == "before after"


def test_self_closing_style_with_script_markup_keeps_following_text() -> None:
    html = 'before<style/>const x="<script>";</style><p>after</p>'
    assert _text(html) == "before after"


def test_self_closing_style_with_broken_markup_keeps_following_text() -> None:
    html = "before<style/>a<b</style><p>after</p>"
    assert _text(html) == "before after"


def test_script_inside_iframe_does_not_leak() -> None:
    # Rawtext: HTMLParser emits ``<script>…</script>`` as data inside iframe.
    html = "<iframe><script>LEAK</script></iframe><p>after</p>"
    assert _text(html) == "after"


def test_style_inside_iframe_does_not_leak() -> None:
    html = "<iframe><style>LEAK</style></iframe><p>after</p>"
    assert _text(html) == "after"


def test_script_inside_noembed_does_not_leak() -> None:
    html = "<noembed><script>LEAK</script></noembed><p>after</p>"
    assert _text(html) == "after"


def test_script_inside_noframes_does_not_leak() -> None:
    html = "<noframes><script>LEAK</script></noframes><p>after</p>"
    assert _text(html) == "after"


def test_script_inside_xmp_does_not_leak() -> None:
    html = "<xmp><script>LEAK</script></xmp><p>after</p>"
    assert _text(html) == "after"


def test_script_inside_textarea_does_not_leak() -> None:
    html = "<textarea><script>LEAK</script></textarea><p>after</p>"
    assert _text(html) == "after"


def test_script_inside_title_does_not_leak() -> None:
    html = "<title><script>LEAK</script></title><p>after</p>"
    assert _text(html) == "after"


def test_style_inside_xmp_does_not_leak() -> None:
    html = "<xmp><style>LEAK</style></xmp><p>after</p>"
    assert _text(html) == "after"


def test_script_inside_plaintext_does_not_leak() -> None:
    # plaintext has no end tag; the rest of the document is raw text.
    html = "<plaintext><script>LEAK</script>after"
    assert _text(html) == "after"


def test_iframe_plain_text_still_extracted() -> None:
    html = "<iframe>hello</iframe><p>after</p>"
    assert _text(html) == "hello after"


def test_bare_less_than_does_not_recurse() -> None:
    assert _text("a < b") == "a < b"


def test_escaped_script_in_ordinary_text_is_kept() -> None:
    # convert_charrefs turns &lt;script&gt; into literal <script>; re-extract
    # must not run on ordinary text or the sample is deleted.
    assert _text("<p>&lt;script&gt;text&lt;/script&gt;</p>") == "<script>text</script>"


def test_escaped_script_phrase_in_ordinary_text_is_kept() -> None:
    html = "<p>Use &lt;script&gt; tags carefully &lt;/script&gt; here</p>"
    assert _text(html) == "Use <script> tags carefully </script> here"


def test_escaped_style_in_ordinary_text_is_kept() -> None:
    assert (
        _text("before &lt;style&gt;body{color:red}&lt;/style&gt; after")
        == "before <style>body{color:red}</style> after"
    )


def test_title_entities_are_not_decoded_twice() -> None:
    # Outer unescape turns &amp;copy; into &copy;. Re-extract must not decode again.
    html = "<title>&lt;b&gt; &amp;copy;</title><p>after</p>"
    assert _text(html) == "&copy; after"


def test_textarea_double_encoded_ampersand_is_not_decoded_twice() -> None:
    html = "<textarea>see &amp;amp; &lt;b&gt;</textarea><p>x</p>"
    assert _text(html) == "see &amp; x"


def test_script_in_title_keeps_following_entity() -> None:
    html = "<title><script>LEAK</script>keep &amp;copy;</title><p>after</p>"
    assert _text(html) == "keep &copy; after"


def test_iframe_entities_stay_literal_when_script_is_stripped() -> None:
    html = "<iframe>a &amp;lt;b&amp;gt; <script>LEAK</script> &amp;copy;</iframe><p>after</p>"
    assert _text(html) == "a &amp;lt;b&amp;gt; &amp;copy; after"


def test_nested_iframe_entities_are_not_escaped_again() -> None:
    html = "<iframe><iframe>Tom &amp; Jerry &lt;b&gt;</iframe></iframe><p>after</p>"
    assert _text(html) == "Tom &amp; Jerry &lt;b&gt; after"
    assert _text("<iframe><iframe>a &amp; b</iframe></iframe>") == "a &amp; b"
    assert _text("<xmp><iframe>a &amp; b</iframe></xmp>") == "a &amp; b"
    assert _text("<iframe>" * 3 + "a &amp; b" + "</iframe>" * 3) == "a &amp; b"


def test_self_closed_title_decodes_entities_like_a_start_tag() -> None:
    closed = "<title/>Hello &amp;copy;</title><p>after</p>"
    opened = "<title>Hello &amp;copy;</title><p>after</p>"
    assert _text(closed) == _text(opened) == "Hello &copy; after"


def test_self_closed_textarea_decodes_entities_like_a_start_tag() -> None:
    closed = "<textarea/>see &amp;amp;</textarea><p>x</p>"
    opened = "<textarea>see &amp;amp;</textarea><p>x</p>"
    assert _text(closed) == _text(opened) == "see &amp; x"


def test_skipped_data_attributed_script_end_keeps_following_text() -> None:
    # Older parsers emit ``</script\\t foo>`` as data and never call handle_endtag.
    extractor = _ScriptStyleStrippingTextExtractor()
    extractor._skip_depth = 1
    extractor._skip_tag = "script"
    extractor.handle_data("LEAK</script\t foo><b>bold</b> &amp; more")
    assert extractor.text() == "bold & more"


def test_skipped_data_attributed_style_end_keeps_following_text() -> None:
    extractor = _ScriptStyleStrippingTextExtractor()
    extractor._skip_depth = 1
    extractor._skip_tag = "style"
    extractor.handle_data("LEAK</STYLE\n bar><p>tail</p>")
    assert extractor.text() == "tail"


def _install_legacy_html_parser(monkeypatch) -> None:
    """Stand in for CPython patches before the HTML5 rawtext backport.

    ``set_cdata_mode`` on 3.13.5 takes no ``escapable`` argument, and
    ``<=3.12.11`` / ``3.13.5`` / ``3.13.7`` only treat script and style as
    raw text. iframe and xmp are ordinary elements there, so their entities
    are decoded unless the extractor enters CDATA itself. title and textarea
    stay non-escapable, so the extractor decodes that chunk once.
    """
    original = HTMLParser.set_cdata_mode

    def set_cdata_mode(self, elem, *, escapable=False):
        if escapable:
            raise TypeError(
                "set_cdata_mode() got an unexpected keyword argument 'escapable'"
            )
        try:
            original(self, elem, escapable=False)
        except TypeError:
            original(self, elem)

    monkeypatch.setattr(HTMLParser, "set_cdata_mode", set_cdata_mode)
    monkeypatch.setattr(
        HTMLParser,
        "CDATA_CONTENT_ELEMENTS",
        ("script", "style"),
        raising=False,
    )
    monkeypatch.setattr(HTMLParser, "RCDATA_CONTENT_ELEMENTS", (), raising=False)


def test_legacy_set_cdata_mode_without_escapable_decodes_title_and_textarea(
    monkeypatch,
) -> None:
    _install_legacy_html_parser(monkeypatch)
    closed_title = "<title/>Hello &amp;copy;</title><p>after</p>"
    opened_title = "<title>Hello &amp;copy;</title><p>after</p>"
    assert _text(closed_title) == _text(opened_title) == "Hello &copy; after"
    closed_area = "<textarea/>see &amp;amp;</textarea><p>x</p>"
    opened_area = "<textarea>see &amp;amp;</textarea><p>x</p>"
    assert _text(closed_area) == _text(opened_area) == "see &amp; x"


def test_style_end_inside_script_does_not_hide_attributed_script_end() -> None:
    html = "<script>LEAK</style> y</script\t foo><p>after</p>"
    assert _text(html) == "after"


def test_deeply_nested_iframes_do_not_raise() -> None:
    depth = 300
    html = (
        "<iframe>" * depth
        + "hello <script>LEAK</script>"
        + "</iframe>" * depth
        + "<p>after</p>"
    )
    assert _text(html) == "hello after"


def test_bounded_fallback_does_not_leak_script_after_bare_lt() -> None:
    # Past the re-extract cap, a bare "<" must not swallow the next script tag.
    depth = 40
    html = (
        "<iframe>" * depth
        + "a < b <script>LEAK</script> z </script> tail"
        + "</iframe>" * depth
        + "<p>after</p>"
    )
    assert _text(html) == "a < b z tail after"


def test_legacy_parser_keeps_iframe_and_xmp_entity_spelling(monkeypatch) -> None:
    _install_legacy_html_parser(monkeypatch)
    iframe = "<iframe>a &amp;lt;b&amp;gt; <script>LEAK</script> &amp;copy;</iframe><p>after</p>"
    xmp = "<xmp>a &amp;lt;b&amp;gt; <script>LEAK</script> &amp;copy;</xmp><p>after</p>"
    assert _text(iframe) == "a &amp;lt;b&amp;gt; &amp;copy; after"
    assert _text(xmp) == "a &amp;lt;b&amp;gt; &amp;copy; after"
