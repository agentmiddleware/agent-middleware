"""Offline contract checks. No socket or external account required."""

import io
import json
import socket
import ssl
import unittest
from contextlib import redirect_stdout
from email.message import Message
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

import uptime_probe as probe

HEALTH = b'{"status":"healthy"}'
DEPENDENCIES = b'{"status":"healthy","runtime_degradation":{"degraded":false}}'


READY = json.dumps(
    {
        "status": "ready",
        "checks": {
            name: {"status": "up"}
            for name in ("database", "signing_key", "state_store", "mqtt")
        },
    }
).encode()


def response(body, status=200, length=None):
    stream = io.BytesIO(body)
    stream.status = status
    stream.headers = {"Content-Length": str(len(body) if length is None else length)}
    return stream


class ProbeTest(unittest.TestCase):
    def test_strict_body(self):
        for body in (
            b"",
            HEALTH + b"{}",
            b"[]",
            b'{"status":"healthy","status":"healthy"}',
            b'{"status":"healthy","x":NaN}',
            HEALTH[:-1],
            b" " * probe.LIMIT + HEALTH,
        ):
            with self.subTest(body=body[:50]):
                self.assertNotEqual(
                    probe.check(Mock(return_value=response(body)), "/health"), "ok"
                )
        for body in (
            HEALTH,
            DEPENDENCIES.replace(b"false", b"true"),
            DEPENDENCIES.replace(b"false", b"0"),
            DEPENDENCIES.replace(b"false", b'"false"'),
        ):
            with self.subTest(body=body):
                self.assertNotEqual(
                    probe.check(
                        Mock(return_value=response(body)), "/health/dependencies"
                    ),
                    "ok",
                )

    def test_readiness_contract(self):
        def check(body):
            return probe.check(Mock(return_value=response(body)), "/health/ready")

        for mode in ("up", "not_configured", "not_used"):
            body = json.loads(READY)
            body["checks"]["mqtt"]["status"] = mode
            self.assertEqual(check(json.dumps(body).encode()), "ok")
        for invalid in (
            HEALTH,
            DEPENDENCIES,
            b'{"status":"ready"}',
            READY + READY,
            READY.replace(b'"ready"', b'"not_ready"'),
        ):
            self.assertNotEqual(check(invalid), "ok")
        for name in json.loads(READY)["checks"]:
            for invalid_check in (None, [], {}, {"status": "down"}):
                with self.subTest(name=name, invalid=invalid_check):
                    body = json.loads(READY)
                    body["checks"][name] = invalid_check
                    self.assertEqual(
                        check(json.dumps(body).encode()), f"{name}_not_ready"
                    )

    @patch.object(probe.time, "sleep")
    def test_state_store_outage_fails_even_with_healthy_dependencies(self, sleep):
        broken = json.loads(READY)
        broken["checks"]["state_store"]["status"] = "down"
        url = f"https://{probe.HOSTS[0]}/health/ready"

        def fetch(target, timeout):
            if target == url:
                return response(json.dumps(broken).encode())
            if target.endswith("/ready"):
                return response(READY)
            return response(
                DEPENDENCIES if target.endswith("/dependencies") else HEALTH
            )

        with redirect_stdout(io.StringIO()) as log:
            self.assertEqual(probe.probe(fetch), 1)
        sleep.assert_called_once_with(20)
        events = [json.loads(line) for line in log.getvalue().splitlines()]
        self.assertEqual([e["url"] for e in events if e["attempt"] == 2], [url])
        self.assertEqual(events[-1]["result"], "state_store_not_ready")

    def test_http_and_incomplete_transfer(self):
        self.assertIsNone(
            probe.NoRedirect().redirect_request(None, None, 302, "", {}, "")
        )
        self.assertEqual(
            probe.check(lambda *a, **k: response(HEALTH, 302), "/health"), "http_302"
        )
        self.assertEqual(
            probe.check(lambda *a, **k: response(HEALTH, length=100), "/health"),
            "incomplete",
        )

    @patch.object(probe.time, "sleep")
    @patch.object(probe, "build_opener")
    def test_retry_and_heartbeat(self, opener, sleep):
        with TemporaryDirectory() as folder, redirect_stdout(io.StringIO()) as log:
            path = Path(folder) / "last"
            self.assertEqual(probe.main(["--check-heartbeat", path.as_posix()]), 2)
            fetch = opener.return_value.open
            fetch.side_effect = [
                response(b"private body", 503),
                response(DEPENDENCIES),
                response(READY),
                response(HEALTH),
                response(DEPENDENCIES),
                response(READY),
                response(HEALTH),
            ]
            self.assertEqual(probe.main(["--heartbeat", str(path)]), 0)
            self.assertEqual(probe.heartbeat_status(path), 0)
            sleep.assert_called_once_with(20)
            calls = fetch.call_args_list
            self.assertEqual(len(calls), 7)
            self.assertEqual(calls[0], calls[-1])
            self.assertEqual(len({c.args[0] for c in calls}), 6)
            self.assertNotIn("private body", log.getvalue())
            with patch.object(probe.time, "time", return_value=probe.time.time() + 700):
                self.assertEqual(probe.heartbeat_status(path), 2)
                fetch.side_effect = TimeoutError
                self.assertEqual(probe.main(["--heartbeat", str(path)]), 1)
                self.assertEqual(probe.heartbeat_status(path), 1)
                self.assertIn("heartbeat_gap", log.getvalue())

    def test_corrupt_or_future_heartbeat(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "last"
            for value in ("", "broken", "0 0", "999999999999 0", "0 x"):
                with self.subTest(value=value):
                    path.write_text(value, encoding="ascii")
                    self.assertEqual(probe.heartbeat_status(path), 2)


def site_response(url):
    page = response(
        f'<html><head><link rel="canonical" href="{url}" /></head></html>'.encode()
    )
    page.headers["Content-Type"] = "text/html; charset=utf-8"
    return page


def redirect(url, *targets):
    headers = Message()
    for target in targets:
        headers["Location"] = target
    return HTTPError(url, 308, "", headers, io.BytesIO())


class SiteProbeTest(unittest.TestCase):
    apex = "https://agentmiddleware.dev/"
    home = "https://www.agentmiddleware.dev/"
    docs = home + "docs/three-minute-quickstart/"

    def test_only_apex_can_redirect_to_its_exact_www_page(self):
        for source, targets in (
            (self.home, (self.home,)),
            (self.apex, (self.docs,)),
            (self.apex, ("http://www.agentmiddleware.dev/",)),
            (self.apex, (self.home + "?query",)),
            (self.apex, (self.home, self.home)),
            (self.apex, (self.home, self.docs)),
            (self.apex, ("https://example.com/",)),
            ("/health", (self.home,)),
        ):
            with self.subTest(source=source, targets=targets):
                fetch = Mock(side_effect=redirect(source, *targets))
                self.assertEqual(probe.check(fetch, source), "http_308")
                fetch.assert_called_once()

    def test_site_distinguishes_wrapped_transport_failures(self):
        for cause, reason in (
            (TimeoutError(), "timeout"),
            (socket.gaierror(), "dns_error"),
            (ssl.SSLError(), "tls_error"),
        ):
            fetch = Mock(side_effect=URLError(cause))
            self.assertEqual(probe.check(fetch, self.apex), reason)
            self.assertEqual(probe.check(fetch, "/health"), "transport_error")
            direct = Mock(side_effect=cause)
            self.assertEqual(probe.check(direct, self.home), reason)

    def test_site_rejects_wrong_page_and_truncated_or_non_html(self):
        wrong_type = site_response(self.home)
        wrong_type.headers["Content-Type"] = "text/plain"
        short = site_response(self.home)
        short.truncate(len(short.getvalue()) - 7)
        short.headers.pop("Content-Length")
        for page in (site_response(self.docs), short, wrong_type):
            self.assertNotEqual(probe.check(Mock(return_value=page), self.home), "ok")
        self.assertEqual(
            probe.check(Mock(return_value=site_response(self.home)), self.apex), "ok"
        )

    @patch.object(probe.time, "sleep")
    @patch.object(probe, "build_opener")
    def test_redirect_cannot_hide_failed_destination(self, opener, sleep):
        def fetch(url, timeout):
            self.assertEqual(timeout, 8)
            canonical = probe.SITE_PAGES[url]
            if canonical != url:
                raise redirect(url, canonical)
            if url == self.docs:
                raise TimeoutError("sensitive message")
            return site_response(url)

        opener.return_value.open.side_effect = fetch
        with redirect_stdout(io.StringIO()) as log:
            self.assertEqual(probe.main(["--site"]), 1)
        self.assertNotIn("sensitive message", log.getvalue())
        events = [json.loads(line) for line in log.getvalue().splitlines()]
        self.assertEqual(len(events), 6)
        self.assertEqual(len({e["url"] for e in events[:4]}), 4)
        self.assertEqual(
            [e["url"] for e in events if e.get("result") == "timeout"],
            [self.docs, self.docs],
        )
        sleep.assert_called_once_with(20)

    @patch.object(probe.time, "sleep")
    @patch.object(
        probe.time, "monotonic", side_effect=[0, 8, 9, 10, 11, 12, 13, 14, 35, 36]
    )
    def test_slow_success_is_logged_and_retried(self, clock, sleep):
        def fetch(url, timeout):
            return site_response(probe.SITE_PAGES[url])

        with redirect_stdout(io.StringIO()) as log:
            self.assertEqual(probe.probe(fetch, site=True), 0)
        events = [json.loads(line) for line in log.getvalue().splitlines()]
        self.assertEqual(events[0]["result"], "timeout")
        self.assertEqual(events[0]["latency_ms"], 8000)
        self.assertEqual(events[-1]["url"], events[0]["url"])
        self.assertEqual(events[-1]["result"], "ok")
        self.assertEqual(events[-1]["attempt"], 2)
