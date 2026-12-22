"""
AWI Progressive Representation Engine — Phase 7
==============================================
Based on arXiv:2506.10953v1 - "Build the web for agents, not agents for the web"

Provides progressive information transfer: agents request exactly the
representation they need (summary, embedding, low-res, etc.) instead of
full DOM/screenshots. This reduces bandwidth and processing time.
"""

import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from html import unescape
from html.parser import HTMLParser
from typing import Any

from ..schemas.awi import AWIRepresentationType


# HTMLParser emits nested markup as character data inside these containers
# (rawtext/RCDATA, plus plaintext). script/style are skipped separately.
# Hardcoded so import does not touch HTMLParser.CDATA_CONTENT_ELEMENTS or
# RCDATA_CONTENT_ELEMENTS, which older 3.11/3.12/3.13 patch releases lack.
_RAWTEXT_OR_RCDATA_CONTAINERS = frozenset(
    {"iframe", "noembed", "noframes", "plaintext", "textarea", "title", "xmp"}
)
# title/textarea are escapable RCDATA. The rest are rawtext (entities stay literal).
_ESCAPABLE_CONTAINERS = frozenset({"textarea", "title"})
# Each rawtext re-extract parses another container. A few hundred nested
# iframes would otherwise hit the recursion limit and fail the whole extract.
_MAX_RAWTEXT_REEXTRACT_DEPTH = 32
_BOUNDED_SKIP_END = {
    "script": re.compile(r"</script(?=[\t\n\r\f />])[^>]*>", re.IGNORECASE),
    "style": re.compile(r"</style(?=[\t\n\r\f />])[^>]*>", re.IGNORECASE),
}


def _strip_markup_bounded(data: str) -> str:
    """Drop script/style and other tags without starting another parser.

    A bare ``<`` is text. Only a start tag opens a script or style region, so
    ``</script>`` does not swallow the text that follows it.
    """
    parts: list[str] = []
    index = 0
    length = len(data)
    while index < length:
        if data[index] != "<":
            parts.append(data[index])
            index += 1
            continue
        parsed = _tag_at(data, index)
        end = data.find(">", index + 1)
        if parsed is None:
            parts.append("<")
            index += 1
            continue
        tag_name, is_end = parsed
        if tag_name in _BOUNDED_SKIP_END and not is_end:
            # An unclosed script/style has no safe tail. Drop the rest.
            if end < 0:
                break
            match = _BOUNDED_SKIP_END[tag_name].search(data, end + 1)
            if match is None:
                break
            parts.append(" ")
            index = match.end()
            continue
        if end < 0:
            parts.append(data[index:])
            break
        parts.append(" ")
        index = end + 1
    return "".join(parts)


def _tag_at(data: str, index: int) -> tuple[str, bool] | None:
    """Return ``(name, is_end)`` when ``data[index]`` starts a tag."""
    cursor = index + 1
    length = len(data)
    if cursor >= length:
        return None
    is_end = False
    if data[cursor] == "/":
        is_end = True
        cursor += 1
        while cursor < length and data[cursor] in " \t\n\r\f":
            cursor += 1
    elif data[cursor] in "!?":
        return ("", False)
    if cursor >= length or not (data[cursor].isalnum() or data[cursor] in "-:"):
        return None
    start = cursor
    while cursor < length and (data[cursor].isalnum() or data[cursor] in "-:"):
        cursor += 1
    return data[start:cursor].lower(), is_end


class _ScriptStyleStrippingTextExtractor(HTMLParser):
    """Collect readable text while dropping script/style element content.

    Replaces the previous regex strip in ``_extract_text``, which missed end
    tags such as ``</script >``, ``</script\\t...>``, and mixed-case forms
    (CodeQL py/bad-tag-filter / SEL-830).
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skip_depth = 0
        self._skip_tag: str | None = None
        self._rawtext_depth = 0
        self._rawtext_tag: str | None = None
        self._reextract_depth = 0
        # True when the parent re-escaped ``&`` so one decoding pass restores
        # the spelling. A nested rawtext container does not decode, so its
        # body still has that extra escape.
        self._entities_were_reescaped = False

    def _set_cdata_mode(self, tag: str) -> None:
        # title/textarea must stay escapable. set_cdata_mode defaults escapable
        # to false, and older patch releases do not accept the keyword at all.
        if tag in _ESCAPABLE_CONTAINERS:
            try:
                self.set_cdata_mode(tag, escapable=True)
            except TypeError:
                self.set_cdata_mode(tag)
            return
        self.set_cdata_mode(tag)

    def _parser_delivered_unescaped(self) -> bool:
        # convert_charrefs unescapes a chunk only in some modes, and the
        # gate differs by patch: ``_escapable`` on the HTML5 parser, and
        # "anything outside cdata" on 3.13.5.
        if not self.convert_charrefs:
            return False
        if not hasattr(self, "_escapable"):
            return self.cdata_elem is None
        return bool(self._escapable) or self.cdata_elem is None

    def _reextract(self, data: str, *, preserve_entities: bool) -> str:
        if self._reextract_depth >= _MAX_RAWTEXT_REEXTRACT_DEPTH:
            return _strip_markup_bounded(data)
        # A second pass with convert_charrefs=True would decode surviving
        # references. Re-escape ampersands so one unescape restores the
        # spelling we already have, whether that is source text or one decode.
        if preserve_entities:
            data = data.replace("&", "&amp;")
        nested = _ScriptStyleStrippingTextExtractor()
        nested._reextract_depth = self._reextract_depth + 1
        nested._entities_were_reescaped = preserve_entities
        nested.feed(data)
        nested.close()
        return nested.text()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._skip_depth:
            # Script/style are CDATA in HTML; nested starts while skipping are
            # ignored so a later matching end tag still closes the region.
            return
        if tag in ("script", "style"):
            self._skip_tag = tag
            self._skip_depth = 1
            return
        if tag in _RAWTEXT_OR_RCDATA_CONTAINERS and self._rawtext_depth == 0:
            # HTMLParser already emits inner markup as data for these tags on
            # current patch releases. Older 3.11/3.12/3.13 builds only do that
            # for script/style, and otherwise decode entities in the body.
            # Enter raw text here so the body stays source text on every
            # supported patch, then re-extract script/style from that source.
            self._rawtext_tag = tag
            self._rawtext_depth = 1
            self._set_cdata_mode(tag)
        self._parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if self._skip_depth:
            if tag == self._skip_tag:
                self._skip_depth = 0
                self._skip_tag = None
            return
        if self._rawtext_depth and tag == self._rawtext_tag:
            self._rawtext_depth = 0
            self._rawtext_tag = None
        self._parts.append(" ")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        # A trailing slash does not self-close script/style in HTML; treat like
        # a start tag so following content is suppressed until the real end tag
        # (matches main's ``<script[^>]*>.*?</script>`` span for this shape).
        # HTMLParser does not enter CDATA/raw-text mode for start-end tags, so
        # set it here; otherwise markup like ``"<style>"`` inside a ``<script/>``
        # body is parsed as real tags and the matching end tag never closes skip.
        if self._skip_depth:
            return
        if tag in ("script", "style"):
            self._skip_tag = tag
            self._skip_depth = 1
            self._set_cdata_mode(tag)
            return
        if tag in _RAWTEXT_OR_RCDATA_CONTAINERS and self._rawtext_depth == 0:
            self._rawtext_tag = tag
            self._rawtext_depth = 1
            self._set_cdata_mode(tag)
            return
        self._parts.append(" ")

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            # Parsers before the HTML5 end-tag backport leave ``</script\t foo>``
            # inside the skipped data, so the matching handle_endtag never runs.
            # Match the open element only. An earlier ``</style>`` inside a
            # script (or the reverse) must not hide the real end tag in the
            # same chunk, which is how 3.13.5 delivers attributed end tags.
            match = re.search(
                rf"</{re.escape(self._skip_tag or '')}(?=[\t\n\r\f />])[^>]*>",
                data,
                re.IGNORECASE,
            )
            if match is None:
                return
            self._skip_depth = 0
            self._skip_tag = None
            self.clear_cdata_mode()
            tail = data[match.end() :]
            if tail:
                # This tail was held inside non-escapable script/style data, so
                # it has not been unescaped yet.
                text = self._reextract(tail, preserve_entities=False)
                if text:
                    self._parts.append(text)
            return
        # Only re-extract inside rawtext/RCDATA containers. Ordinary page text
        # can contain decoded ``&lt;script&gt;`` (convert_charrefs=True); that
        # must stay visible and must not be re-parsed as real markup.
        if (
            self._rawtext_depth
            and self._entities_were_reescaped
            and self._rawtext_tag not in _ESCAPABLE_CONTAINERS
            and not self._parser_delivered_unescaped()
        ):
            # The parent already re-escaped this source. This container will
            # not decode it, so drop that one extra ``amp;`` before looking
            # for nested tags. Otherwise each iframe adds another ``amp;``.
            data = data.replace("&amp;", "&")
        if (
            self._rawtext_depth
            and self._rawtext_tag in _ESCAPABLE_CONTAINERS
            and not self._parser_delivered_unescaped()
        ):
            # Self-closed title/textarea on parsers whose set_cdata_mode has
            # no escapable flag leave the body encoded. Decode once here.
            data = unescape(data)
        if self._rawtext_depth and re.search(r"<[A-Za-z!?/]", data):
            data = self._reextract(data, preserve_entities=True)
            if not data:
                return
        self._parts.append(data)

    def text(self) -> str:
        return re.sub(r"\s+", " ", "".join(self._parts)).strip()


class ProgressiveRepresentationEngine:
    """
    Engine for generating progressive representations of web page state.

    Based on the paper's principle: "Progressive information transfer" -
    agents should request exactly the representation they need instead of
    receiving full DOM or screenshots every time.
    """

    def __init__(self):
        self._representation_cache: dict[str, dict[str, Any]] = {}

    async def generate_representation(
        self,
        session_id: str,
        representation_type: AWIRepresentationType,
        page_state: dict[str, Any],
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        Generate a specific representation from page state.

        Args:
            session_id: The AWI session ID
            representation_type: Type of representation to generate
            page_state: Current page state (DOM, etc.)
            options: Optional parameters for representation generation

        Returns:
            Representation content and metadata
        """
        options = options or {}

        generator_map = {
            AWIRepresentationType.FULL_DOM: self._generate_full_dom,
            AWIRepresentationType.SUMMARY: self._generate_summary,
            AWIRepresentationType.EMBEDDING: self._generate_embedding,
            AWIRepresentationType.LOW_RES_SCREENSHOT: self._generate_low_res_screenshot,
            AWIRepresentationType.ACCESSIBILITY_TREE: self._generate_accessibility_tree,
            AWIRepresentationType.JSON_STRUCTURE: self._generate_json_structure,
            AWIRepresentationType.TEXT_EXTRACTION: self._generate_text_extraction,
        }

        generator = generator_map.get(representation_type)
        if not generator:
            return {
                "error": f"Unsupported representation type: {representation_type}",
                "representation_type": representation_type.value,
            }

        representation_id = f"rep-{uuid.uuid4().hex[:12]}"
        start_time = datetime.now(timezone.utc)

        content = await generator(page_state, options)

        generation_time = (datetime.now(timezone.utc) - start_time).total_seconds()

        result = {
            "representation_id": representation_id,
            "session_id": session_id,
            "representation_type": representation_type.value,
            "content": content,
            "metadata": {
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "generation_time_ms": int(generation_time * 1000),
                "size_bytes": self._estimate_size(content),
                "options": options,
            },
        }

        cache_key = f"{session_id}:{representation_type.value}"
        self._representation_cache[cache_key] = result

        return result

    async def _generate_full_dom(
        self, page_state: dict[str, Any], options: dict[str, Any]
    ) -> dict[str, Any]:
        """Generate full DOM representation."""
        return {
            "type": "full_dom",
            "html": page_state.get("html", ""),
            "title": page_state.get("title", ""),
            "url": page_state.get("url", ""),
            "elements": page_state.get("elements", []),
        }

    async def _generate_summary(
        self, page_state: dict[str, Any], options: dict[str, Any]
    ) -> dict[str, Any]:
        """Generate a concise summary of the page."""
        max_length = options.get("max_length", 500)
        html = page_state.get("html", "")

        text_content = self._extract_text(html)
        if len(text_content) > max_length:
            text_content = text_content[:max_length] + "..."

        return {
            "type": "summary",
            "title": page_state.get("title", ""),
            "url": page_state.get("url", ""),
            "summary": text_content,
            "element_count": len(page_state.get("elements", [])),
            "forms_count": page_state.get("forms_count", 0),
            "links_count": page_state.get("links_count", 0),
        }

    async def _generate_embedding(
        self, page_state: dict[str, Any], options: dict[str, Any]
    ) -> dict[str, Any]:
        """Generate a simulated embedding of the page content.

        Not a semantic model: each 10-character chunk maps to a float in
        [0, 1) taken from its SHA-256 digest, so the vector is stable across
        processes (unlike Python's per-process salted hash()) and labelled
        ``simulated``.
        """
        embedding_model = options.get("embedding_model", "default")
        html = page_state.get("html", "")

        text_content = self._extract_text(html)

        mock_embedding = [
            int.from_bytes(
                hashlib.sha256(text_content[i : i + 10].encode("utf-8")).digest()[:8],
                "big",
            )
            / 2**64
            for i in range(0, min(len(text_content), 1536), 10)
        ]

        return {
            "type": "embedding",
            "model": embedding_model,
            "simulated": True,
            "dimension": len(mock_embedding),
            "vector": mock_embedding[:768]
            if len(mock_embedding) > 768
            else mock_embedding,
            "text_length": len(text_content),
        }

    async def _generate_low_res_screenshot(
        self, page_state: dict[str, Any], options: dict[str, Any]
    ) -> dict[str, Any]:
        """Generate a low-resolution representation."""
        quality = options.get("quality", "low")
        max_width = options.get("max_width", 640)

        return {
            "type": "low_res_screenshot",
            "format": "base64_png",
            "quality": quality,
            "max_width": max_width,
            "placeholder": "[Screenshot data - base64 encoded]",
            "size_hint": "small",
            "text_overlay": self._extract_text(page_state.get("html", ""))[:200],
        }

    async def _generate_accessibility_tree(
        self, page_state: dict[str, Any], options: dict[str, Any]
    ) -> dict[str, Any]:
        """Generate an accessibility tree representation."""
        elements = page_state.get("elements", [])

        accessible_elements = []
        for el in elements:
            accessible_elements.append(
                {
                    "role": el.get("role", "unknown"),
                    "name": el.get("name", el.get("text", "")),
                    "state": el.get("state", {}),
                    "actions": el.get("actions", []),
                }
            )

        return {
            "type": "accessibility_tree",
            "element_count": len(accessible_elements),
            "tree": accessible_elements[:100],
            "focused_element": page_state.get("focused_element"),
        }

    async def _generate_json_structure(
        self, page_state: dict[str, Any], options: dict[str, Any]
    ) -> dict[str, Any]:
        """Generate a JSON-serializable structure of the page."""
        max_depth = options.get("max_depth", 5)

        def sanitize(obj: Any, depth: int = 0) -> Any:
            if depth > max_depth:
                return "..."
            if isinstance(obj, dict):
                return {k: sanitize(v, depth + 1) for k, v in list(obj.items())[:20]}
            if isinstance(obj, list):
                return [sanitize(item, depth + 1) for item in obj[:50]]
            if isinstance(obj, str) and len(obj) > 1000:
                return obj[:1000] + "..."
            return obj

        return {
            "type": "json_structure",
            "structure": sanitize(page_state),
            "depth": max_depth,
        }

    async def _generate_text_extraction(
        self, page_state: dict[str, Any], options: dict[str, Any]
    ) -> dict[str, Any]:
        """Extract plain text from the page."""
        html = page_state.get("html", "")
        text = self._extract_text(html)

        max_length = options.get("max_length", 10000)
        if len(text) > max_length:
            text = text[:max_length] + "..."

        return {
            "type": "text_extraction",
            "text": text,
            "character_count": len(text),
            "word_count": len(text.split()),
            "url": page_state.get("url", ""),
        }

    def _extract_text(self, html: str) -> str:
        """Extract readable text from HTML, dropping script/style content."""
        extractor = _ScriptStyleStrippingTextExtractor()
        extractor.feed(html)
        extractor.close()
        return extractor.text()

    def _estimate_size(self, content: Any) -> int:
        """Estimate the byte size of content."""
        if isinstance(content, str):
            return len(content.encode("utf-8"))
        return len(json.dumps(content).encode("utf-8"))

    def get_cached_representation(
        self, session_id: str, representation_type: AWIRepresentationType
    ) -> dict[str, Any] | None:
        """Get a cached representation if available."""
        cache_key = f"{session_id}:{representation_type.value}"
        return self._representation_cache.get(cache_key)


_awi_representation: ProgressiveRepresentationEngine | None = None


def get_awi_representation() -> ProgressiveRepresentationEngine:
    """Get singleton representation engine instance."""
    global _awi_representation
    if _awi_representation is None:
        _awi_representation = ProgressiveRepresentationEngine()
    return _awi_representation
