"""Unauthenticated AMW availability checks. Python 3.11+, standard library only."""

import argparse
import json
import os
import socket
import ssl
import sys
import time
from html.parser import HTMLParser
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

HOSTS = ("api.agentmiddleware.dev", "api.thisisatest.tech")
PATHS = ("/health", "/health/dependencies", "/health/ready")
SITE_PAGES = {
    f"https://{host}{path}": f"https://www.agentmiddleware.dev{path}"
    for host in ("agentmiddleware.dev", "www.agentmiddleware.dev")
    for path in ("/", "/docs/three-minute-quickstart/")
}
API_TIMEOUT = 10
SITE_TIMEOUT = 8
LIMIT = 65536
MAX_AGE = 660


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def emit(event, **fields):
    print(json.dumps({"event": event, "time": int(time.time()), **fields}), flush=True)


def reject_constant(value):
    raise ValueError("non-finite JSON number")


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


class SitePage(HTMLParser):
    def __init__(self):
        super().__init__()
        self.canonicals = []
        self.closed = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "link" and attrs.get("rel") == "canonical":
            self.canonicals.append(attrs.get("href"))

    def handle_endtag(self, tag):
        if tag == "html":
            self.closed = True


def check(open_url, url):
    canonical = SITE_PAGES.get(url)
    try:
        timeout = SITE_TIMEOUT if canonical else API_TIMEOUT
        with open_url(url, timeout=timeout) as response:
            if response.status != 200:
                return f"http_{response.status}"
            body = response.read(LIMIT + 1)
            if len(body) > LIMIT:
                return "oversize"
            size = response.headers.get("Content-Length")
            if size is not None and int(size) != len(body):
                return "incomplete"
            if canonical:
                mime = response.headers.get("Content-Type", "").partition(";")[0]
                if mime.strip().lower() != "text/html":
                    return "invalid_content_type"
                page = SitePage()
                try:
                    page.feed(body.decode("utf-8"))
                    page.close()
                except AssertionError:  # Unsupported declaration in HTMLParser.
                    return "invalid_page"
                if not page.closed or page.canonicals != [canonical]:
                    return "invalid_page"
                return "ok"
            data = json.loads(
                body.decode("utf-8"),
                parse_constant=reject_constant,
                object_pairs_hook=unique_object,
            )
    except HTTPError as exc:
        exc.close()
        # Never follow redirects. The only allowed destination is also
        # requested and checked independently on this run.
        if (
            canonical
            and url != canonical
            and exc.code in (301, 302, 307, 308)
            and exc.headers.get_all("Location") == [canonical]
        ):
            return "canonical_redirect"
        return f"http_{exc.code}"
    except (HTTPException, OSError) as exc:
        if canonical:
            cause = exc.reason if isinstance(exc, URLError) else exc
            if isinstance(cause, TimeoutError):
                return "timeout"
            if isinstance(cause, socket.gaierror):
                return "dns_error"
            if isinstance(cause, ssl.SSLError):
                return "tls_error"
        return "transport_error"
    except (ValueError, RecursionError):
        return "invalid_response"
    if not isinstance(data, dict):
        return "unhealthy"
    if url.endswith("/health/ready"):
        checks = data.get("checks")
        if data.get("status") != "ready" or not isinstance(checks, dict):
            return "not_ready"
        for name in ("state_store", "database", "signing_key", "mqtt"):
            check_result = checks.get(name)
            allowed = (
                ("up", "not_used", "not_configured") if name == "mqtt" else ("up",)
            )
            if (
                not isinstance(check_result, dict)
                or check_result.get("status") not in allowed
            ):
                return f"{name}_not_ready"
        return "ok"
    if data.get("status") != "healthy":
        return "unhealthy"
    if url.endswith("/dependencies"):
        state = data.get("runtime_degradation")
        if not isinstance(state, dict) or state.get("degraded") is not False:
            return "degraded_or_missing"
        dependencies = data.get("dependencies")
        upstream = (
            dependencies.get("upstream_mcp") if isinstance(dependencies, dict) else None
        )
        if not isinstance(upstream, dict):
            return "primary_upstream_unavailable"
        echo = upstream.get("demo_echo")
        if "demo_availability" in upstream or (
            isinstance(echo, dict) and "enabled" in echo
        ):
            for name in ("demo_echo", "demo_availability"):
                registration = upstream.get(name)
                if not isinstance(registration, dict) or type(
                    registration.get("enabled")
                ) is not bool:
                    return f"{name}_unavailable"
                expected = (
                    "registered" if registration["enabled"] else "not_configured"
                )
                if registration.get("status") != expected:
                    return f"{name}_unavailable"
        elif "demo_echo" in upstream and (
            not isinstance(echo, dict) or echo.get("status") != "registered"
        ):
            return "demo_echo_unavailable"
        count = upstream.get("upstream_tool_count")
        if (
            upstream.get("status") != "up"
            or upstream.get("enabled") is not True
            or type(count) not in (int, float)
            or not 1 <= count <= 2**53 - 1
            or count != int(count)
        ):
            return "primary_upstream_unavailable"
    return "ok"


def host_results(open_url, *, site=False):
    timeout = SITE_TIMEOUT if site else API_TIMEOUT
    pending = (
        list(SITE_PAGES)
        if site
        else [f"https://{host}{path}" for host in HOSTS for path in PATHS]
    )
    hosts = dict.fromkeys((urlsplit(url).hostname for url in pending), 0)
    for attempt in (1, 2):
        if attempt == 2:
            time.sleep(20)
        failed = []
        for url in pending:
            start = time.monotonic()
            result = check(open_url, url)
            elapsed = time.monotonic() - start
            # A socket timeout limits individual waits, not the whole attempt.
            # Keep specific API failures such as an unavailable demo in the log.
            if elapsed >= timeout and (site or result == "ok"):
                result = "timeout"
            emit(
                "probe",
                url=url,
                attempt=attempt,
                result=result,
                latency_ms=round(elapsed * 1000),
            )
            if result not in ("ok", "canonical_redirect"):
                failed.append(url)
        if not failed:
            break
        pending = failed
    for url in failed:
        hosts[urlsplit(url).hostname] = 1
    return hosts


def probe(open_url, *, site=False):
    return max(host_results(open_url, site=site).values())


def heartbeat_status(path):
    try:
        timestamp, status = path.read_text(encoding="ascii").split()
        age = int(time.time()) - int(timestamp)
    except (OSError, ValueError):
        return 2
    if not 0 <= age <= MAX_AGE or status not in ("0", "1"):
        return 2
    return int(status)


def observe(lines, state_file, now):
    """Read a single timer's journal independently of its next successful run."""
    # The most recent 288 complete UTC slots exclude the in-progress slot.
    end = now // 300
    start = end - 288
    samples = {host: {} for host in HOSTS}
    latest = {}
    for line in lines:
        try:
            record = json.loads(
                line, object_pairs_hook=unique_object, parse_constant=reject_constant
            )
        except (ValueError, RecursionError):
            continue
        if not isinstance(record, dict) or record.get("event") != "complete":
            continue
        stamp, hosts = record.get("time"), record.get("hosts")
        if (
            type(stamp) is not int
            or not 0 <= stamp <= now
            or not isinstance(hosts, dict)
        ):
            continue
        if record.get("source") != "timer" or record.get("paths") != list(PATHS):
            continue
        slot = stamp // 300
        for host in HOSTS:
            value = hosts.get(host)
            if type(value) is not int or value not in (0, 1):
                continue
            latest[host] = max(latest.get(host, (-1, 0)), (stamp, value))
            if start <= slot < end:
                # Count each slot once and retain any observed failure.
                samples[host][slot] = max(samples[host].get(slot, 0), value)

    last = {}
    try:
        if state_file.exists():
            last = json.loads(
                state_file.read_text(encoding="ascii"), object_pairs_hook=unique_object
            )
            if (
                not isinstance(last, dict)
                or set(last) != set(HOSTS)
                or any(
                    value not in ("healthy", "failed", "missing")
                    for value in last.values()
                )
            ):
                raise ValueError("invalid observer state")
    except (OSError, ValueError, RecursionError):
        emit("observer_state_unreadable")
        return 2

    current = {}
    for host in HOSTS:
        stamp, failed = latest.get(host, (-1, 0))
        if stamp < 0 or now - stamp > MAX_AGE:
            condition = "missing"
        else:
            condition = "failed" if failed else "healthy"
        current[host] = condition
        if last.get(host) != condition:
            if condition != "healthy":
                emit("alert", host=host, reason=condition)
            elif host in last:
                emit("recovery", host=host, previous=last[host])
        emit(
            "coverage",
            host=host,
            status=condition,
            last_completion=stamp if stamp >= 0 else None,
            start=start * 300,
            end=end * 300,
            expected=288,
            observed=len(samples[host]),
            failed=sum(samples[host].values()),
            missing=288 - len(samples[host]),
        )
    try:
        temp = state_file.with_name(state_file.name + ".tmp")
        temp.write_text(json.dumps(current), encoding="ascii")
        temp.replace(state_file)
    except OSError:
        emit("observer_state_unwritable")
        return 2
    if "missing" in current.values():
        return 2
    return int("failed" in current.values())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--site", action="store_true", help="check public pages instead of the API"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--heartbeat", type=Path, help="save last completion and exit code"
    )
    mode.add_argument(
        "--check-heartbeat", type=Path, help="check local state without HTTP"
    )
    mode.add_argument(
        "--observe",
        type=Path,
        metavar="STATE",
        help="read the API timer journal on stdin, report 24h coverage and save alert state",
    )
    parser.add_argument(
        "--timer",
        action="store_true",
        help="classify API checks triggered by amw-uptime.timer",
    )
    args = parser.parse_args(argv)
    if args.timer and (not args.heartbeat or args.site):
        parser.error("--timer requires an API probe with --heartbeat")
    if args.observe:
        if args.site:
            parser.error("--observe accepts API samples only")
        return observe(sys.stdin, args.observe, int(time.time()))
    if args.check_heartbeat:
        status = heartbeat_status(args.check_heartbeat)
        emit("heartbeat", status=status)
        return status
    path = args.heartbeat
    if path and path.exists() and heartbeat_status(path) == 2:
        emit("heartbeat_gap", max_age_seconds=MAX_AGE)
    source = "manual"
    if args.timer:
        # A manual start of the same service gets the same argv but no timer trigger.
        source = (
            "timer"
            if os.getenv("TRIGGER_UNIT") == "amw-uptime.timer"
            else "unconfirmed"
        )
    hosts = host_results(build_opener(NoRedirect()).open, site=args.site)
    status = max(hosts.values())
    if path:
        try:
            temp = path.with_name(path.name + ".tmp")
            temp.write_text(f"{int(time.time())} {status}\n", encoding="ascii")
            temp.replace(path)
        except OSError:
            emit("heartbeat_write_failed", probe_status=status)
            return 2
    if args.site:
        emit("complete", status=status)
    else:
        emit("complete", status=status, hosts=hosts, paths=PATHS, source=source)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
