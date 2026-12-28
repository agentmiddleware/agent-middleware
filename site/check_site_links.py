"""Check references in the built site, without fetching URLs or running scripts."""

import json
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit

ORIGIN = "https://www.agentmiddleware.dev"
IDREFS = ("aria-controls", "aria-labelledby", "aria-describedby", "aria-owns")


class _Page(HTMLParser):
    def __init__(self, source: str, errors: list[str]):
        super().__init__()
        self.source = source
        self.errors = errors
        self.ids: set[str] = set()
        self.names: set[str] = set()
        self.refs: list[tuple[int, str, str]] = []
        self.links: list[tuple[int, str]] = []

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        line = self.getpos()[0]
        if "id" in fields:
            identifier = fields["id"] or ""
            if not identifier or any(c.isspace() for c in identifier):
                self.errors.append(f"{self.source}:{line} invalid id {identifier!r}")
            if identifier in self.ids:
                self.errors.append(f"{self.source}:{line} duplicate id {identifier!r}")
            self.ids.add(identifier)
        if tag == "a" and fields.get("name"):
            self.names.add(fields["name"])
        for attr in IDREFS + ("for",):
            if attr in fields:
                value = fields[attr] or ""
                # An output can name several controls. A label names just one.
                tokens = [value] if attr == "for" and tag == "label" else value.split()
                for token in tokens or [""]:
                    self.refs.append((line, attr, token))
        if tag in ("a", "area", "link") and "href" in fields:
            self.links.append((line, fields["href"] or ""))
        if tag in ("img", "script", "source") and "src" in fields:
            self.links.append((line, fields["src"] or ""))


def _local_target(base: str, href: str, redirects: dict[str, str]):
    """Resolve directory indexes and exact redirects, preserving fragment IDs."""
    target = urlsplit(urljoin(base, href))
    seen = set()
    while target.scheme in {"http", "https"} and target.hostname in {
        "www.agentmiddleware.dev",
        "agentmiddleware.dev",
    }:
        path = unquote(target.path) or "/"
        if path not in redirects:
            if path.endswith("/"):
                path += "index.html"
            return path, unquote(target.fragment.split(":~:", 1)[0])
        if path in seen:
            raise ValueError(f"redirect loop at {path}")
        seen.add(path)
        redirect = urlsplit(urljoin(target.geturl(), redirects[path]))
        target = redirect._replace(fragment=redirect.fragment or target.fragment)
    return None


def check_site_links(output: Path) -> list[str]:
    """Return source locations for broken local links, IDs and control references."""
    rules = json.loads(Path(__file__).with_name("vercel.json").read_text("utf-8"))
    redirects = {
        rule["source"]: rule["destination"]
        for rule in rules["redirects"]
        if not rule.get("has") and ":" not in rule["source"]
    }
    errors: list[str] = []
    pages: dict[str, _Page] = {}
    files = set()
    for file in sorted(output.rglob("*")):
        if not file.is_file() or file.is_symlink():
            continue
        source = "/" + file.relative_to(output).as_posix()
        files.add(source)
        if file.suffix == ".html":
            page = pages[source] = _Page(source, errors)
            page.feed(file.read_text("utf-8"))
            page.close()

    if "/index.html" not in pages:
        errors.append("missing site root /index.html")
    for source, page in pages.items():
        for line, attr, token in page.refs:
            if not token or token not in page.ids:
                errors.append(f"{source}:{line} {attr} references missing id {token!r}")
        for line, href in page.links:
            try:
                target = _local_target(ORIGIN + source, href, redirects)
            except ValueError as exc:
                errors.append(f"{source}:{line} invalid link ({exc})")
                continue
            if target is None:
                continue
            path, anchor = target
            if path not in files:
                errors.append(f"{source}:{line} missing file {path}")
            elif path in pages and anchor and anchor.lower() != "top":
                dest = pages[path]
                if anchor not in dest.ids and anchor not in dest.names:
                    errors.append(f"{source}:{line} missing anchor {path}#{anchor}")
    return errors
