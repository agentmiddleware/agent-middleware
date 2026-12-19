"""Unauthenticated AMW availability checks. Python 3.11+, standard library only."""

import argparse
import json
import socket
import ssl
import time
from html.parser import HTMLParser
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, build_opener

HOSTS = ("api.agentmiddleware.dev", "api.thisisatest.tech")
PATHS = ("/health", "/health/dependencies", "/health/ready")
SITE_PAGES = {
    f"https://{host}{path}": f"https://www.agentmiddleware.dev{path}"
    for host in ("agentmiddleware.dev", "www.agentmiddleware.dev")
    for path in ("/", "/docs/three-minute-quickstart/")
}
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
        with open_url(url, timeout=SITE_TIMEOUT if canonical else 10) as response:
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
    return "ok"


def probe(open_url, *, site=False):
    pending = (
        list(SITE_PAGES)
        if site
        else [f"https://{host}{path}" for host in HOSTS for path in PATHS]
    )
    for attempt in (1, 2):
        if attempt == 2:
            time.sleep(20)
        failed = []
        for url in pending:
            start = time.monotonic()
            result = check(open_url, url)
            elapsed = time.monotonic() - start
            if site and elapsed >= SITE_TIMEOUT:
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
            return 0
        pending = failed
    return 1


def heartbeat_status(path):
    try:
        timestamp, status = path.read_text(encoding="ascii").split()
        age = int(time.time()) - int(timestamp)
    except (OSError, ValueError):
        return 2
    if not 0 <= age <= MAX_AGE or status not in ("0", "1"):
        return 2
    return int(status)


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
    args = parser.parse_args(argv)
    if args.check_heartbeat:
        status = heartbeat_status(args.check_heartbeat)
        emit("heartbeat", status=status)
        return status
    path = args.heartbeat
    if path and path.exists() and heartbeat_status(path) == 2:
        emit("heartbeat_gap", max_age_seconds=MAX_AGE)
    status = probe(build_opener(NoRedirect()).open, site=args.site)
    if path:
        try:
            temp = path.with_name(path.name + ".tmp")
            temp.write_text(f"{int(time.time())} {status}\n", encoding="ascii")
            temp.replace(path)
        except OSError:
            emit("heartbeat_write_failed", probe_status=status)
            return 2
    emit("complete", status=status)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
