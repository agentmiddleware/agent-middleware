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
PRIMARY = {"status": "up", "enabled": True, "upstream_tool_count": 2}
DEPENDENCIES = json.dumps(
    {
        "status": "healthy",
        "runtime_degradation": {"degraded": False},
        "dependencies": {"upstream_mcp": PRIMARY},
    }
).encode()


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

    def test_hosted_upstream_required(self):
        def check(dependencies):
            data = json.loads(DEPENDENCIES)
            data["dependencies"] = dependencies
            body = json.dumps(data).encode()
            return probe.check(
                Mock(return_value=response(body)), "/health/dependencies"
            )

        for invalid in (None, [], {}, {"upstream_mcp": None}, {"upstream_mcp": []}):
            with self.subTest(dependencies=invalid):
                self.assertEqual(check(invalid), "primary_upstream_unavailable")
        for field, values in (
            ("enabled", (False, 1, "true")),
            ("status", ("down", "not_configured")),
            ("upstream_tool_count", (True, "2", 0, -1, 0.5, 2**53)),
        ):
            for value in (*values, None):
                with self.subTest(field=field, value=value):
                    primary = PRIMARY.copy()
                    if value is None:
                        del primary[field]
                    else:
                        primary[field] = value
                    self.assertEqual(
                        check({"upstream_mcp": primary}), "primary_upstream_unavailable"
                    )

        self.assertEqual(check({"upstream_mcp": PRIMARY}), "ok")
        for echo in (None, [], {}, {"status": "missing"}, {"status": "registered"}):
            with self.subTest(echo=echo):
                primary = {**PRIMARY, "demo_echo": echo}
                expected = (
                    "ok"
                    if echo == {"status": "registered"}
                    else "demo_echo_unavailable"
                )
                self.assertEqual(check({"upstream_mcp": primary}), expected)

    @patch.object(probe.time, "sleep")
    def test_disabled_upstream_retries_only_affected_host(self, sleep):
        url = f"https://{probe.HOSTS[1]}/health/dependencies"

        def fetch(target, timeout):
            if target == url:
                return response(DEPENDENCIES.replace(b"true", b"false"))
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
        self.assertEqual(events[-1]["result"], "primary_upstream_unavailable")

    @patch.object(probe.time, "sleep")
    @patch.object(probe.time, "monotonic", return_value=0)
    def test_slow_api_success_retries_and_counts_by_host(self, clock, sleep):
        # Each host returns valid JSON for all three requests. Only the second
        # host's dependencies response meets the deadline on retry.
        durations = iter((0, 10, 0, 0, 11, 0, 12, 9.99))

        def fetch(url, timeout):
            self.assertEqual(timeout, 10)
            clock.return_value += next(durations)
            if url.endswith("/ready"):
                return response(READY)
            return response(DEPENDENCIES if url.endswith("/dependencies") else HEALTH)

        with redirect_stdout(io.StringIO()) as log:
            hosts = probe.host_results(fetch)
        first, second = probe.HOSTS
        self.assertEqual(hosts, {first: 1, second: 0})
        sleep.assert_called_once_with(20)
        events = [json.loads(line) for line in log.getvalue().splitlines()]
        self.assertEqual(
            [e["url"] for e in events if e["attempt"] == 2],
            [f"https://{host}/health/dependencies" for host in probe.HOSTS],
        )
        self.assertEqual(
            [e["result"] for e in events if e["url"].endswith("/dependencies")],
            ["timeout", "timeout", "timeout", "ok"],
        )

    @patch.object(probe.time, "sleep")
    @patch.object(probe.time, "monotonic", return_value=0)
    def test_slow_demo_outage_keeps_the_failure_reason(self, clock, sleep):
        data = json.loads(DEPENDENCIES)
        data["dependencies"]["upstream_mcp"]["demo_echo"] = {"status": "unavailable"}

        def fetch(url, timeout):
            if url.endswith("/dependencies"):
                clock.return_value += timeout
                return response(json.dumps(data).encode())
            return response(READY if url.endswith("/ready") else HEALTH)

        with redirect_stdout(io.StringIO()) as log:
            self.assertEqual(probe.host_results(fetch), dict.fromkeys(probe.HOSTS, 1))
        sleep.assert_called_once_with(20)
        events = [json.loads(line) for line in log.getvalue().splitlines()]
        self.assertEqual(
            [e["result"] for e in events if e["result"] != "ok"],
            ["demo_echo_unavailable"] * 4,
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


class ObserverTest(unittest.TestCase):
    now = 300000
    first, second = probe.HOSTS

    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.state = Path(self.folder.name) / "transitions"

    def observe(self, lines, when=None, expected=0):
        with redirect_stdout(io.StringIO()) as log:
            status = probe.observe(lines, self.state, when or self.now)
        self.assertEqual(status, expected)
        return [json.loads(line) for line in log.getvalue().splitlines()]

    def record(self, stamp, hosts=None, **changes):
        data = {
            "event": "complete",
            "time": stamp,
            "hosts": hosts if hosts is not None else dict.fromkeys(probe.HOSTS, 0),
            "source": "timer",
            "paths": list(probe.PATHS),
        }
        return json.dumps({**data, **changes})

    def test_rolling_coverage_out_of_order_retries_and_ties(self):
        records = [self.record(self.now - 300 * i) for i in range(1, 289)]
        records.append(self.record(self.now - 1, {self.first: 1}))
        records.append(self.record(self.now - 1, {self.first: 0}))
        records.append(self.record(self.now - 300 * 289, {self.second: 1}))
        result = self.observe(records, expected=1)
        alert, first, second = result
        self.assertEqual((alert["host"], alert["reason"]), (self.first, "failed"))
        self.assertEqual((first["failed"], second["failed"]), (1, 0))
        for row in first, second:
            self.assertEqual(row["event"], "coverage")
            self.assertEqual((row["observed"], row["missing"]), (288, 0))
            self.assertEqual((row["start"], row["end"]), (self.now - 86400, self.now))
        self.assertEqual(len(self.observe(reversed(records), expected=1)), 2)
        records.append(self.record(self.now, {self.first: 0}))
        recovery, first, second = self.observe(records)
        self.assertEqual(
            (recovery["event"], recovery["previous"]), ("recovery", "failed")
        )
        self.assertEqual((first["failed"], first["status"]), (1, "healthy"))

    def test_alerts_independent_of_other_host_and_historical_gaps(self):
        records = [self.record(self.now - probe.MAX_AGE)]
        self.observe(records)
        records.append(self.record(self.now, {self.first: 0}))
        first, alert, second = self.observe(records, self.now + 1, expected=2)
        self.assertEqual((alert["host"], alert["reason"]), (self.second, "missing"))
        self.assertEqual((first["observed"], second["observed"]), (1, 1))
        records.append(self.record(self.now + 2))
        first, recovery, second = self.observe(records, self.now + 2)
        self.assertEqual(
            (recovery["host"], recovery["previous"]), (self.second, "missing")
        )
        self.assertEqual((first["missing"], second["missing"]), (287, 287))

    def test_invalid_and_unverified_events_do_not_fill_slots(self):
        stamp = self.now - 1
        records = [
            self.record(stamp, source="manual"),
            self.record(stamp, source="unconfirmed"),
            self.record(stamp, paths=list(probe.PATHS[:2])),
            self.record(stamp, paths=list(probe.SITE_PAGES)),
            self.record(stamp, {self.first: False, self.second: 2}),
            self.record(self.now + 1),
            self.record(stamp, event="probe"),
            self.record(stamp)[:-1] + ', "other": NaN}',
            self.record(stamp)[:-1] + ', "time": 299999}',
            "incomplete",
            "null",
        ]
        rows = self.observe(records, expected=2)
        self.assertEqual(
            [r["missing"] for r in rows if r["event"] == "coverage"], [288, 288]
        )
        self.assertEqual(
            [r["reason"] for r in rows if r["event"] == "alert"], ["missing"] * 2
        )

    def test_invalid_state_is_preserved_and_unwritable_state_reports_error(self):
        for data in (
            "{",
            "null",
            '{"other": "healthy"}',
            json.dumps({host: [] for host in probe.HOSTS}),
        ):
            self.state.write_text(data)
            result = self.observe([], expected=2)
            self.assertEqual(result[0]["event"], "observer_state_unreadable")
            self.assertEqual(self.state.read_text(), data)
        self.state = self.state / "invalid"
        result = self.observe([self.record(self.now)], expected=2)
        self.assertEqual(result[-1]["event"], "observer_state_unwritable")

    @patch.object(probe.time, "sleep")
    @patch.object(probe, "build_opener")
    def test_timer_keeps_readiness_failure_separate_and_retries_only_failures(
        self, opener, sleep
    ):
        opener.return_value.open.side_effect = [
            response(HEALTH),
            response(DEPENDENCIES),
            response(HEALTH),
            TimeoutError,
            response(DEPENDENCIES),
            response(READY),
            response(HEALTH),
            response(HEALTH),
        ]
        args = ["--timer", "--heartbeat", str(self.state.parent / "last")]
        with (
            patch.dict("os.environ", {"TRIGGER_UNIT": "amw-uptime.timer"}),
            redirect_stdout(io.StringIO()) as log,
        ):
            self.assertEqual(probe.main(args), 1)
        sleep.assert_called_once_with(20)
        events = [json.loads(line) for line in log.getvalue().splitlines()]
        self.assertEqual(
            [e["url"] for e in events if e.get("attempt") == 2],
            [f"https://{self.first}/health/ready", f"https://{self.second}/health"],
        )
        self.assertEqual(events[-1]["hosts"], {self.first: 1, self.second: 0})
        self.assertEqual(events[-1]["source"], "timer")
        self.assertEqual(events[-1]["paths"], list(probe.PATHS))
        with (
            patch.object(probe.sys, "stdin", io.StringIO(log.getvalue())),
            redirect_stdout(io.StringIO()) as report,
        ):
            self.assertEqual(probe.main(["--observe", str(self.state)]), 1)
        self.assertEqual(
            json.loads(report.getvalue().splitlines()[0])["host"], self.first
        )

    @patch.object(probe, "build_opener")
    def test_manual_entries_do_not_mark_scheduled_coverage(self, opener):
        for command, trigger in (
            ([], "amw-uptime.timer"),
            (["--timer"], ""),
            (["--timer"], "other.timer"),
        ):
            args = [*command, "--heartbeat", str(self.state.parent / "last")]
            opener.return_value.open.side_effect = [
                response(x) for x in (HEALTH, DEPENDENCIES, READY) * 2
            ]
            with (
                patch.dict("os.environ", {"TRIGGER_UNIT": trigger}),
                redirect_stdout(io.StringIO()) as log,
            ):
                self.assertEqual(probe.main(args), 0)
            self.assertNotEqual(
                json.loads(log.getvalue().splitlines()[-1])["source"], "timer"
            )
            self.observe(log.getvalue().splitlines(), expected=2)

    @patch.object(probe, "build_opener")
    def test_observer_modes_never_contact_hosts(self, opener):
        for args in (
            ["--timer"],
            ["--site", "--timer", "--heartbeat", "unused"],
            ["--site", "--observe", "unused"],
            ["--timer", "--observe", "unused"],
        ):
            with patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
                probe.main(args)
        with patch("sys.stdin", io.StringIO("")), redirect_stdout(io.StringIO()):
            self.assertEqual(probe.main(["--observe", str(self.state)]), 2)
        opener.assert_not_called()
