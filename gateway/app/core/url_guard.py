"""Outbound-URL guard for agent-driven navigation and proxied requests.

Agent-supplied URLs reach two genuinely dangerous sinks: the AWI Playwright
bridge (a real headless browser that will happily open ``file://`` and
intranet URLs) and the behavioral sandbox's HTTP proxy mode (a raw
``httpx`` request). Both run inside our infrastructure, so an unchecked
URL is an SSRF primitive against link-local metadata services, RFC1918
networks, and the host filesystem.

``check_outbound_url`` returns ``None`` when the URL is safe to fetch and a
short machine-readable reason string when it must be blocked. Scheme and
literal-address checks are unconditional; hostname checks resolve DNS and
block names that resolve to non-global addresses. Resolution failure fails
closed (``dns_resolution_failed``): the guard cannot vouch for a name it
could not resolve, and the fetching client (a headless browser with its own
resolver, or a later retry) may well resolve it — possibly to an intranet
address. This matches the upstream MCP URL guard. Tests that exercise
public hostnames pin ``_resolve_host`` instead of relying on live DNS.

``pin_outbound_url`` goes one step further and returns the validated IP
addresses to connect to alongside the verdict. Hostname validation resolves
DNS exactly once, so callers that connect only to those pinned addresses
(rather than resolving the hostname again) are not exposed to DNS
rebinding between validation and connection: every IP that passed
validation may be dialed, in order, without a fresh lookup. This mirrors
the upstream MCP pinned transport. Callers that cannot control connection
DNS (a headless browser) must still revalidate immediately before use.
Either way this guard is a pre-flight check, not a substitute for
network-level egress policy.

Setting ``ALLOW_PRIVATE_NETWORK_TARGETS=true`` (local development against
mock servers) skips only the private-address refusal; the URL is still
pinned to the address that will be dialed. Non-http(s) schemes such as
``file://`` and ``javascript:`` are never allowed.

Non-canonical IPv4 literals (decimal ``2130706433``, hex ``0x7f000001``,
octal ``0177.0.0.1``, short form ``127.1``) are decoded locally. Browsers
treat those as addresses and do not ask DNS, so a resolver that answers
unknown names with a public address must not be allowed to approve them.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from collections.abc import Awaitable, Callable, Sequence
from urllib.parse import urlsplit

from app.core.config import get_settings

_ALLOWED_SCHEMES = {"http", "https"}
_BLOCKED_HOSTNAMES = {"localhost", "metadata.google.internal"}
_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal")
# Schemes a browser uses inside a page without opening a socket.
_PAGE_LOCAL_SCHEMES = frozenset({"about", "data", "blob"})


def _ipv4_number(part: str) -> int | None:
    """Parse one WHATWG IPv4 number, or None when the part is not one."""
    if part == "":
        return None
    if len(part) >= 2 and part[:2] == "0x":
        digits = part[2:]
        alphabet = "0123456789abcdef"
        base = 16
    elif len(part) >= 2 and part[0] == "0":
        digits = part[1:]
        alphabet = "01234567"
        base = 8
    else:
        digits = part
        alphabet = "0123456789"
        base = 10
    if digits == "":
        return 0
    if any(character not in alphabet for character in digits):
        return None
    significant = digits.lstrip("0")
    if len(significant) > 12:
        return None
    return int(significant or "0", base)


def _parse_legacy_ipv4(host: str) -> ipaddress.IPv4Address | None:
    """Decode a browser IPv4 literal that ``ipaddress`` would reject.

    Returns None for ordinary hostnames so those still go through DNS.
    """
    parts = host.split(".")
    if not parts or len(parts) > 4:
        return None
    numbers: list[int] = []
    for part in parts:
        number = _ipv4_number(part)
        if number is None:
            return None
        numbers.append(number)
    if any(number > 255 for number in numbers[:-1]):
        return None
    if numbers[-1] >= 256 ** (5 - len(numbers)):
        return None
    ipv4 = numbers[-1]
    for index, number in enumerate(numbers[:-1]):
        ipv4 += number * (256 ** (3 - index))
    return ipaddress.IPv4Address(ipv4)


# libc and browsers parse these as IPv4. ipaddress rejects them, so a guard
# that only calls ip_address() then DNS will follow a public DNS answer
# while the client dials the embedded private address (2130706433 is
# 127.0.0.1, 0177.0.0.1 is octal loopback, 127.1 is shorthand loopback).
_LEGACY_IPV4 = re.compile(
    r"^(?:0[xX][0-9a-fA-F]+|[0-9]+)(?:\.(?:0[xX][0-9a-fA-F]+|[0-9]+)){0,3}$"
)
# Deprecated IPv4-compatible form (::/96) and the well-known NAT64 prefix.
# DNS64 publishes public IPv4 destinations inside 64:ff9b::/96, so the whole
# prefix must not be refused: only an embedded address that is itself blocked.
_IPV4_COMPATIBLE = ipaddress.IPv6Network("::/96")
_NAT64_WELL_KNOWN = ipaddress.IPv6Network("64:ff9b::/96")
# RFC 2765 SIIT form. Not IPv4-mapped (::ffff:0:0/96). is_global stays true
# on Python 3.11 through 3.14, including when the low 32 bits are metadata.
_IPV4_TRANSLATED = ipaddress.IPv6Network("::ffff:0:0:0/96")


def _embedded_ipv4_literal(
    ip: ipaddress.IPv6Address,
) -> ipaddress.IPv4Address | None:
    """Return the IPv4 a stack may dial for a compatible, translated, or NAT64 literal.

    IPv4-mapped addresses (``::ffff:0:0/96``) are omitted. ``is_global``
    already follows the mapped IPv4 for those. IPv4-translated addresses
    (``::ffff:0:0:0/96``) are not mapped, and ``is_global`` is true for them.
    """
    if ip.ipv4_mapped is not None:
        return None
    if ip in _IPV4_COMPATIBLE or ip in _NAT64_WELL_KNOWN or ip in _IPV4_TRANSLATED:
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return None


def address_is_blocked(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """True when this address must not be fetched or dialed.

    ``is_global`` misses multicast (it can be global), deprecated site-local
    ``fec0::/10``, and IPv6 literals whose embedded IPv4 is private or
    link-local. ``::169.254.169.254``, ``::ffff:0:169.254.169.254``, and
    ``64:ff9b::10.0.0.1`` are ``is_global`` and still name metadata or
    RFC1918. A public embedding such as ``64:ff9b::8.8.8.8`` stays allowed
    so DNS64 can publish an IPv4-only host.
    """
    if ip.is_multicast or bool(getattr(ip, "is_site_local", False)) or not ip.is_global:
        return True
    if isinstance(ip, ipaddress.IPv6Address):
        embedded = _embedded_ipv4_literal(ip)
        if embedded is not None and address_is_blocked(embedded):
            return True
    return False


def is_ambiguous_ipv4_literal(host: str) -> bool:
    """True for a numeric host that is not a canonical IP address.

    Callers use this after ``ip_address`` rejects ``host``. Canonical
    addresses such as ``8.8.8.8`` parse and return False.
    """
    if _LEGACY_IPV4.fullmatch(host) is None:
        return False
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return True
    return False


# Host shapes that some resolver or fetcher parses as an IP literal even
# though strict parsing rejects them: bare integers, dotted digit groups with
# leading zeros (octal on glibc, decimal elsewhere), and 0x hex forms. The
# guard and the fetching client may resolve these differently, so they fail
# closed here instead of depending on this platform's getaddrinfo.
_NUMERIC_LITERAL_RE = re.compile(
    r"(?:[0-9]+|0[xX][0-9a-fA-F]+)(?:\.(?:[0-9]+|0[xX][0-9a-fA-F]+))*"
)


def _address_blocked(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return address_is_blocked(ip)


def _is_ambiguous_numeric_literal(host: str) -> bool:
    """True when the host looks like an IP literal strict parsing rejects.

    Each dotted component must be digits or explicitly prefixed 0x hex.
    Ordinary hostnames such as ``007.com`` and ``0xabc.de`` still take the
    DNS path. A match that ``ipaddress`` also accepts is a
    real literal and is handled by the address check above, not here.
    """
    if _NUMERIC_LITERAL_RE.fullmatch(host) is None:
        return False
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return True
    return False


async def _resolve_host(host: str):
    """Resolve a hostname through the event loop; split out for deterministic tests."""

    return await asyncio.get_running_loop().getaddrinfo(
        host, None, type=socket.SOCK_STREAM
    )


async def _default_resolver(host: str) -> Sequence[str]:
    """Resolve a hostname to address strings via the monkeypatchable hook."""
    infos = await _resolve_host(host)
    return tuple(dict.fromkeys(str(info[4][0]) for info in infos))


async def pin_outbound_url(
    url: str,
    *,
    resolver: Callable[[str], Awaitable[Sequence[str]]] | None = None,
) -> tuple[str | None, tuple[str, ...] | None]:
    """Validate an outbound URL and return the IP addresses to connect to.

    Returns ``(block_reason, pinned_addresses)``. When the URL is safe,
    ``block_reason`` is None and ``pinned_addresses`` is a non-empty tuple
    of IPs that passed validation: the literal itself for literal hosts, or
    every resolved address for hostnames (resolver order preserved).
    Hostnames are resolved exactly once and every resolved address must be
    globally routable, so connecting only to those pins (instead of
    resolving again) closes DNS rebinding between validation and
    connection. Callers may try pins in order on connect failure without a
    fresh lookup (needed when ``localhost`` resolves to ``::1`` then
    ``127.0.0.1`` and the listener is IPv4-only). When the URL is blocked,
    ``pinned_addresses`` is None. When ``ALLOW_PRIVATE_NETWORK_TARGETS`` is
    set, private addresses are still pinned (callers must never dial an
    unvalidated hostname); only the private-address refusal is skipped so
    local mock servers stay reachable. The optional ``resolver`` override
    exists for tests.
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        return "unparseable_url", None

    if parts.scheme.lower() not in _ALLOWED_SCHEMES:
        return "scheme_not_allowed", None

    host = parts.hostname
    if not host:
        return "missing_host", None

    allow_private = get_settings().ALLOW_PRIVATE_NETWORK_TARGETS

    host = host.strip("[]").rstrip(".").lower()
    if not allow_private:
        if host in _BLOCKED_HOSTNAMES or host.endswith(_BLOCKED_SUFFIXES):
            return "private_host_blocked", None

        if _address_blocked(host):
            return "private_address_blocked", None

    if _is_ambiguous_numeric_literal(host):
        # This platform's resolver may map the form somewhere harmless while
        # the fetching client's resolver maps it to loopback or intranet
        # space (or the reverse). Refuse without consulting DNS.
        return "private_address_blocked", None

    try:
        ipaddress.ip_address(host)
    except ValueError:
        # Browsers accept decimal, hex, octal, and short IPv4 forms that
        # ipaddress rejects, and they connect to the decoded address without
        # DNS. Decode and pin the actual address they dial.
        literal = _parse_legacy_ipv4(host)
        if literal is not None:
            if not allow_private and address_is_blocked(literal):
                return "private_address_blocked", None
            return None, (str(literal),)
        # Reject ambiguous numeric hosts that could be interpreted by a
        # client but could not be decoded safely here.
        if is_ambiguous_ipv4_literal(host):
            return "private_address_blocked", None
    else:
        return None, (host,)

    # A hostname, not a literal address: resolve it once and require every
    # resolved address to be globally routable (unless private targets are
    # explicitly allowed for local mocks).
    try:
        addresses = tuple(await (resolver or _default_resolver)(host))
    except Exception:
        # socket.gaierror is an OSError; UnicodeError covers names the
        # IDNA codec rejects (e.g. an over-long label). Fail closed.
        return "dns_resolution_failed", None
    if not addresses:
        return "dns_resolution_failed", None
    for address in addresses:
        # Even when private IPs are allowed, a fallback must never cause
        # the transport to resolve another hostname.
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            return "dns_resolution_failed", None
        if not allow_private and address_is_blocked(ip):
            return "private_address_blocked", None

    return None, addresses


async def check_outbound_url(url: str) -> str | None:
    """Return a block reason for an agent-supplied outbound URL, or None."""
    reason, _ = await pin_outbound_url(url)
    return reason


async def browser_request_block_reason(url: str) -> str | None:
    """Block reason for one browser request or proposed redirect target.

    about, data, and blob URLs stay inside the page and do not open a
    socket. Every other URL uses ``check_outbound_url``.
    """
    try:
        scheme = urlsplit(url).scheme.lower()
    except ValueError:
        return "unparseable_url"
    if scheme in _PAGE_LOCAL_SCHEMES:
        return None
    return await check_outbound_url(url)
