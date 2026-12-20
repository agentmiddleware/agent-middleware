"""Exercise the preview's HTTP boundary with no sockets or external calls."""

import io
import json
import subprocess
import tempfile
import threading
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import Mock, patch

import preview_sandbox as preview

HOST = "127.0.0.1:8744"
ORIGIN = f"Origin: http://{HOST}\r\n"
RUN = "X-AMW-Demo: run\r\n"


class PreviewTest(unittest.TestCase):
    def test_cli_only_accepts_the_browser_preview_port(self):
        parser = preview.argument_parser()
        self.assertEqual(parser.parse_args([]).port, 8744)
        self.assertEqual(parser.parse_args(["--port", "8744"]).port, 8744)
        with (
            redirect_stderr(io.StringIO()) as errors,
            self.assertRaises(SystemExit) as exc,
        ):
            parser.parse_args(["--port", "8745"])
        self.assertEqual(exc.exception.code, 2)
        self.assertIn("8744", errors.getvalue())

    def setUp(self):
        # Don't bind a port. Give the handler a byte stream as its connection.
        self.server = object.__new__(preview.PreviewServer)
        self.server.authority = HOST
        self.server.run_lock = threading.Lock()
        self.server.cache_lock = threading.Lock()
        self.server.bundles = {}
        self.enterContext(patch.object(preview.PreviewHandler, "log_message"))

    def request(self, method, path, headers="", host=HOST):
        wire = f"{method} {path} HTTP/1.1\r\nHost: {host}\r\n{headers}\r\n"
        sock = Mock()
        sock.makefile.return_value = io.BytesIO(wire.encode())
        response = io.BytesIO()
        sock.sendall.side_effect = response.write
        preview.PreviewHandler(sock, ("127.0.0.1", 1), self.server)
        head, _, body = response.getvalue().partition(b"\r\n\r\n")
        self.assertNotIn(b"access-control-allow-origin", head.lower())
        self.assertIn(b"Cache-Control: no-store", head)
        return int(head.split()[1]), body

    @patch.object(preview, "capture")
    def test_only_explicit_same_origin_post_starts_a_run(self, capture):
        code, body = self.request("GET", "/_local/health")
        self.assertEqual((code, json.loads(body)), (200, {"sandbox": True}))
        self.assertEqual(self.request("GET", "/_local/health", host="other")[0], 403)
        self.assertEqual(self.request("GET", "/_local/retry")[0], 404)
        for headers in [
            RUN,
            ORIGIN,
            ORIGIN + ORIGIN + RUN,
            ORIGIN + RUN + "Content-Length: 1\r\n",
            ORIGIN + RUN + "Transfer-Encoding: chunked\r\n",
            ORIGIN + RUN + "Host: other\r\n",
            "Origin: https://other.invalid\r\n" + RUN,
        ]:
            self.assertEqual(self.request("POST", "/_local/retry", headers)[0], 403)
        self.assertEqual(self.request("POST", "/_local/retry?a", ORIGIN + RUN)[0], 404)
        with self.server.run_lock:
            self.assertEqual(
                self.request("POST", "/_local/retry", ORIGIN + RUN)[0], 429
            )
        capture.assert_not_called()

    @patch.object(preview, "capture")
    def test_timeout_then_fresh_artifacts_and_eviction(self, capture):
        capture.side_effect = subprocess.TimeoutExpired("recorder", 30)
        self.assertEqual(self.request("POST", "/_local/retry", ORIGIN + RUN)[0], 504)
        capture.side_effect = None
        for i in range(13):
            receipt = {"receipt_id": f"run-{i}"}
            result = {
                "trace": {"original": receipt, "retry": receipt},
                "receipt": receipt,
                "keys": {"keys": []},
            }
            capture.return_value = result
            code, body = self.request("POST", "/_local/retry", ORIGIN + RUN)
            self.assertEqual((code, json.loads(body)), (200, result))
        prefix = "/_local/replay/"
        self.assertEqual(self.request("GET", prefix + "run-0/receipt.json")[0], 404)
        self.assertEqual(self.request("GET", prefix + "run-12/trace.json")[0], 404)
        for name, field in [("receipt", "receipt"), ("trust-keys", "keys")]:
            code, body = self.request("GET", f"{prefix}run-12/{name}.json")
            self.assertEqual((code, json.loads(body)), (200, result[field]))

    def test_static_files_are_confined_to_dist(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        public = root / "dist"
        public.mkdir()
        (public / "index.html").write_text("preview")
        (public / "folder").mkdir()
        (root / "outside").write_text("private")
        (public / "alias").symlink_to(root / "outside")
        with patch.object(preview, "DIST", public):
            self.assertEqual(self.request("GET", "/"), (200, b"preview"))
            for path in ["/folder/", "/alias", "/%2e%2e/outside"]:
                self.assertEqual(self.request("GET", path)[0], 404)
            (public / "folder/index.html").symlink_to(root / "outside")
            self.assertEqual(self.request("GET", "/folder/")[0], 404)
