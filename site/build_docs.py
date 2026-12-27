"""Build the small, source-controlled documentation site from Markdown."""

from __future__ import annotations

import html
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

DOCS_SOURCE = Path(__file__).resolve().parent / "docs-src"
SITE_URL = "https://www.agentmiddleware.dev"
LICENSE_LINE = "Apache 2.0 (gateway is Fair Source, FSL-1.1)"
FRONT_MATTER_FIELDS = {"title", "section", "order", "description"}
# Code spans and complete links are atomic before bold delimiters are paired.
INLINE = re.compile(r"`([^`]+)`|\[([^\]]+)\]\(([^)]+)\)|(\*\*)")
HEADING = re.compile(r"^(#{1,6})\s+(.+)$")
LIST_ITEM = re.compile(r"^(?:([-*])\s+|(\d+)\.\s+)(.+)$")
TABLE_RULE = re.compile(
    r"^\|?\s*:?-{3,}:?(?:\s*\|\s*:?-{3,}:?)*\s*\|?$|^\|(?:\s*:?-{3,}:?\s*\|)+$"
)


class DocsBuildError(ValueError):
    """A documentation source cannot be rendered safely or consistently."""


def _safe_href(destination: str) -> str:
    destination = destination.strip()
    parsed = urlsplit(destination)
    if not destination or parsed.scheme not in {"", "http", "https", "mailto"}:
        raise DocsBuildError(f"unsafe Markdown link: {destination}")
    if parsed.scheme == "" and (
        destination.startswith("//") or not destination.startswith(("/", "#"))
    ):
        raise DocsBuildError(
            f"Markdown links must use an absolute site path or anchor: {destination}"
        )
    return html.escape(destination, quote=True)


def _inline(source: str) -> str:
    parts: list[str] = []
    cursor = 0
    matches = list(INLINE.finditer(source))
    strong_remaining = sum(match[4] is not None for match in matches)
    strong_remaining -= strong_remaining % 2
    in_strong = False
    for match in matches:
        parts.append(html.escape(source[cursor : match.start()]))
        code, label, destination, strong = match.groups()
        if code is not None:
            parts.append(f"<code>{html.escape(code)}</code>")
        elif strong is not None:
            if strong_remaining:
                parts.append("</strong>" if in_strong else "<strong>")
                in_strong = not in_strong
                strong_remaining -= 1
            else:
                parts.append(html.escape(strong))
        else:
            parts.append(
                f'<a href="{_safe_href(destination)}">{html.escape(label)}</a>'
            )
        cursor = match.end()
    parts.append(html.escape(source[cursor:]))
    return "".join(parts)


def _anchor_id(title: str, seen: dict[str, int]) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", title.casefold()).strip("-") or "section"
    seen[base] = seen.get(base, 0) + 1
    return base if seen[base] == 1 else f"{base}-{seen[base]}"


def _table_cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def render_markdown(source: str) -> str:
    """Render only the Markdown forms used by the documentation sources."""

    lines = source.splitlines()
    result: list[str] = []
    paragraph: list[str] = []
    list_kind: str | None = None
    seen_anchors: dict[str, int] = {}
    index = 0

    def flush_paragraph() -> None:
        if paragraph:
            result.append(f"<p>{_inline(' '.join(paragraph))}</p>")
            paragraph.clear()

    def close_list() -> None:
        nonlocal list_kind
        if list_kind is not None:
            result.append(f"</{list_kind}>")
            list_kind = None

    while index < len(lines):
        line = lines[index]
        stripped = line.strip()
        if stripped.startswith("```"):
            flush_paragraph()
            close_list()
            language = {"bash": "Bash", "python": "Python"}.get(
                stripped[3:].strip(), "Code"
            )
            code: list[str] = []
            index += 1
            while index < len(lines) and not lines[index].strip().startswith("```"):
                code.append(lines[index])
                index += 1
            if index == len(lines):
                raise DocsBuildError("unclosed Markdown code fence")
            result.append(
                f'<div class="docs-snippet"><span>{language}</span>'
                f'<pre tabindex="0" aria-label="{language}"><code>{html.escape(chr(10).join(code))}</code></pre></div>'
            )
        elif not stripped:
            flush_paragraph()
            close_list()
        elif heading := HEADING.fullmatch(stripped):
            flush_paragraph()
            close_list()
            level = len(heading[1])
            title = heading[2]
            anchor = _anchor_id(title, seen_anchors)
            result.append(f'<h{level} id="{anchor}">{_inline(title)}</h{level}>')
        elif (
            index + 1 < len(lines)
            and "|" in stripped
            and TABLE_RULE.fullmatch(lines[index + 1].strip())
        ):
            flush_paragraph()
            close_list()
            headings = _table_cells(line)
            result.append('<table tabindex="0"><thead><tr>')
            result.extend(f"<th>{_inline(cell)}</th>" for cell in headings)
            result.append("</tr></thead><tbody>")
            index += 2
            while index < len(lines) and "|" in lines[index] and lines[index].strip():
                cells = _table_cells(lines[index])
                if len(cells) != len(headings):
                    raise DocsBuildError("Markdown table row has wrong column count")
                result.append("<tr>")
                result.extend(f"<td>{_inline(cell)}</td>" for cell in cells)
                result.append("</tr>")
                index += 1
            result.append("</tbody></table>")
            continue
        elif item := LIST_ITEM.fullmatch(stripped):
            flush_paragraph()
            kind = "ul" if item[1] else "ol"
            if list_kind != kind:
                close_list()
                result.append(f"<{kind}>")
                list_kind = kind
            task = (
                re.fullmatch(r"\[([ xX])\]\s+(.+)", item[3]) if kind == "ul" else None
            )
            if task is not None:
                checked = " checked" if task[1].casefold() == "x" else ""
                result.append(
                    '<li><label><input type="checkbox" disabled'
                    f"{checked} /> {_inline(task[2])}</label></li>"
                )
            else:
                result.append(f"<li>{_inline(item[3])}</li>")
        else:
            close_list()
            paragraph.append(stripped)
        index += 1
    flush_paragraph()
    close_list()
    return "\n".join(result)


def _front_matter(source: str, filename: str) -> tuple[dict[str, str], str]:
    lines = source.splitlines()
    if not lines or lines[0] != "---":
        raise DocsBuildError(f"{filename} needs front matter")
    try:
        end = lines.index("---", 1)
    except ValueError as exc:
        raise DocsBuildError(f"{filename} has unclosed front matter") from exc
    fields: dict[str, str] = {}
    for line in lines[1:end]:
        key, separator, value = line.partition(":")
        if not separator or key not in FRONT_MATTER_FIELDS or key in fields:
            raise DocsBuildError(f"{filename} has invalid front matter: {line}")
        fields[key] = value.strip()
    if fields.keys() != FRONT_MATTER_FIELDS or not all(fields.values()):
        raise DocsBuildError(f"{filename} needs title, section, order, description")
    return fields, "\n".join(lines[end + 1 :])


def _page_template(
    title: str, description: str, canonical: str, sidebar: str, body: str
) -> str:
    page_url = f"{SITE_URL}{canonical}"
    return f"""<!DOCTYPE html>
<html lang="en">
  <head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1" />
    <title>{html.escape(title)} | AMW docs</title>
    <meta name="description" content="{html.escape(description, quote=True)}" />
    <meta name="robots" content="index, follow" />
    <meta name="theme-color" content="#ffffff" />
    <link rel="canonical" href="{page_url}" />
    <link rel="alternate" hreflang="en" href="{page_url}" />
    <link rel="alternate" hreflang="x-default" href="{page_url}" />
    <link rel="icon" href="/favicon.svg" type="image/svg+xml" />
    <link rel="alternate" type="application/json" title="Agent manifest" href="/.well-known/agent.json" />
    <link rel="alternate" type="text/plain" title="Instructions for autonomous agents" href="/llms.txt" />
    <link rel="alternate" type="text/plain" title="Extended briefing for autonomous agents" href="/llms-full.txt" />
    <meta property="og:type" content="website" />
    <meta property="og:locale" content="en_US" />
    <meta property="og:site_name" content="Agent Middleware API" />
    <meta property="og:title" content="{html.escape(title, quote=True)} | AMW docs" />
    <meta property="og:description" content="{html.escape(description, quote=True)}" />
    <meta property="og:url" content="{page_url}" />
    <meta property="og:image" content="{SITE_URL}/social-card.png" />
    @@FONT_PRELOADS@@
    <link rel="stylesheet" href="/fonts.css?v=@@FONTS_CSS_VERSION@@" />
    <link rel="stylesheet" href="/styles.css?v=@@STYLES_CSS_VERSION@@" />
    <link rel="stylesheet" href="/docs-ui.css" />
    <script src="/a11y-preload.js?v=gateway-19"></script>
    @@POSTHOG_CONFIG@@
    <script defer src="/analytics.js?v=posthog-2"></script>
    <script defer src="/utm-capture.js?v=utm-2"></script>
    <script defer src="/a11y.js?v=gateway-19"></script>
    <script defer src="/docs-ui.js"></script>
  </head>
  <body class="site-light">
    <a class="skip-link" href="#docs-content">Skip to content</a>
    @@SITE_NAV@@
    <main id="main" class="docs-layout">
      <aside class="docs-sidebar" aria-label="Documentation">
        <div id="docs-finder" role="search" aria-label="Documentation" hidden>
          <div class="docs-field">
            <svg aria-hidden="true" width="18" height="18" viewBox="0 0 20 20" fill="none"
                 stroke="currentColor" stroke-width="1.6" stroke-linecap="round">
              <circle cx="8.5" cy="8.5" r="6" /><path d="m13 13 5 5" />
            </svg>
            <input type="search" id="docs-search" placeholder="Search docs" aria-label="Search docs"
                   aria-controls="docs-results" autocomplete="off" spellcheck="false" enterkeyhint="go" />
            <button type="button" id="docs-clear" aria-label="Clear search" hidden>×</button>
          </div>
          <p id="docs-search-status" role="status"></p>
          <ul id="docs-results" aria-label="Search results" hidden></ul>
        </div>
        <details>
          <summary>Browse documentation</summary>
          <a class="docs-sidebar-home" href="/docs/"{' aria-current="page"' if canonical == "/docs/" else ""}>Documentation overview</a>
{sidebar}
        </details>
      </aside>
      <article class="docs-content" id="docs-content" tabindex="-1">
{body}
      </article>
    </main>
    @@SITE_FOOTER@@
  </body>
</html>
"""


def _sidebar(
    sections: list[dict], descriptions: dict[str, str], current: str | None
) -> str:
    markup: list[str] = []
    for section in sections:
        markup.append(f"<section><h2>{html.escape(section['title'])}</h2><ul>")
        for page in section["pages"]:
            title = html.escape(page["title"])
            href = page.get("href")
            if href:
                description = page.get("description")
                if not isinstance(description, str) or not description.strip():
                    raise DocsBuildError(
                        f"nav href entry {page.get('title')!r} needs a description for docs search"
                    )
                desc = html.escape(description.strip(), quote=True)
                markup.append(
                    f'<li><a href="{_safe_href(href)}" data-description="{desc}">{title}</a></li>'
                )
                continue
            slug = page["slug"]
            if slug in descriptions:
                active = ' aria-current="page"' if slug == current else ""
                description = html.escape(descriptions[slug], quote=True)
                markup.append(
                    f'<li><a href="/docs/{slug}/"{active} data-description="{description}">{title}</a></li>'
                )
            else:
                markup.append(f"<li><span>{title}</span></li>")
        markup.append("</ul></section>")
    return "\n".join(markup)


def _overview(sections: list[dict], descriptions: dict[str, str]) -> str:
    intros = {
        "Start": "Learn how the gateway works and choose a hosted or local sandbox.",
        "Concepts": "See how a permit, a request key and a receipt fit together.",
        "Guides": "Connect your agent or put a tool behind the gateway.",
        "Reference": "Look up an API call, an error or the signed receipt format.",
        "Trust": "Check what a receipt proves and where the guarantees end.",
    }
    landing = [
        """<header class="docs-intro">
      <p class="section-kicker">Developer guides</p>
      <h1>Documentation<span aria-hidden="true">.</span></h1>
      <p>Set up your first tool call, retry it safely, and verify the receipt.</p>
      <div class="docs-actions">
        <a class="docs-start" href="/docs/three-minute-quickstart/">Three-minute quickstart <span aria-hidden="true">→</span></a>
        <a class="text-link" href="/#retry-demo">Try the retry demo <span aria-hidden="true">↗</span></a>
      </div>
    </header>
    <nav class="docs-directory" aria-label="All guides">"""
    ]
    for section in sections:
        name = section["title"]
        landing.append(f"<section><div><h2>{html.escape(name)}</h2>")
        if name in intros:
            landing.append(f"<p>{intros[name]}</p>")
        landing.append("</div><ul>")
        for entry in section["pages"]:
            title = html.escape(entry["title"])
            href = entry.get("href")
            if href:
                landing.append(f'<li><a href="{_safe_href(href)}">{title}</a></li>')
                continue
            slug = entry["slug"]
            if slug in descriptions:
                landing.append(f'<li><a href="/docs/{slug}/">{title}</a></li>')
            else:
                landing.append(f"<li><span>{title}</span></li>")
        landing.append("</ul></section>")
    landing.append(f'</nav><p class="docs-license">{LICENSE_LINE}</p>')
    return "\n".join(landing)


def build_docs() -> dict[str, str]:
    """Return generated relative output paths and content for the site build."""

    manifest = json.loads((DOCS_SOURCE / "nav.json").read_text(encoding="utf-8"))
    sections = manifest["sections"]
    pages: list[tuple[str, dict[str, str], str]] = []
    slugs: set[str] = set()
    for section in sections:
        doc_order = 0
        for entry in section["pages"]:
            href = entry.get("href")
            if href:
                if "slug" in entry:
                    raise DocsBuildError(
                        f"nav entry {entry.get('title')!r} cannot set both href and slug"
                    )
                if not isinstance(href, str) or not href.startswith("/"):
                    raise DocsBuildError(
                        f"nav href must be an absolute site path: {href!r}"
                    )
                continue
            doc_order += 1
            slug = entry["slug"]
            if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug) or slug in slugs:
                raise DocsBuildError(f"invalid or duplicate docs slug: {slug}")
            slugs.add(slug)
            source_path = DOCS_SOURCE / f"{slug}.md"
            if not source_path.exists():
                continue
            fields, markdown = _front_matter(
                source_path.read_text(encoding="utf-8"), slug
            )
            if (
                fields["title"] != entry["title"]
                or fields["section"] != section["title"]
                or fields["order"] != str(doc_order)
            ):
                raise DocsBuildError(f"{slug}.md does not match nav.json")
            pages.append((slug, fields, markdown))
    orphans = {path.stem for path in DOCS_SOURCE.glob("*.md")} - {
        slug for slug, _, _ in pages
    }
    if orphans:
        raise DocsBuildError(
            "Markdown pages missing from nav.json: " + ", ".join(sorted(orphans))
        )

    descriptions = {slug: fields["description"] for slug, fields, _ in pages}
    generated: dict[str, str] = {}
    generated["docs/index.html"] = _page_template(
        "Documentation",
        "Agent Middleware documentation",
        "/docs/",
        _sidebar(sections, descriptions, None),
        _overview(sections, descriptions),
    )

    index_lines = ["# Agent Middleware documentation", ""]
    for index, (slug, fields, markdown) in enumerate(pages):
        path = f"/docs/{slug}/"
        neighbors = []
        for label, offset in (("Previous", -1), ("Next", 1)):
            if 0 <= index + offset < len(pages):
                target, other, _ = pages[index + offset]
                neighbors.append(
                    f'<a href="/docs/{target}/"><span>{label}</span>{html.escape(other["title"])}</a>'
                )
        generated[f"docs/{slug}/index.html"] = _page_template(
            fields["title"],
            fields["description"],
            path,
            _sidebar(sections, descriptions, slug),
            f'<p class="section-kicker">Docs / {html.escape(fields["section"])}</p>\n'
            + render_markdown(markdown)
            + f'\n<nav class="docs-neighbors" aria-label="Related pages">{"".join(neighbors)}</nav>',
        )
        index_lines.append(
            f"- [{fields['title']}]({SITE_URL}{path}): {fields['description']}"
        )
    generated["docs/llms.txt"] = "\n".join(index_lines) + "\n"
    return generated
