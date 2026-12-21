"""Serve a built site and a fresh, local gateway run on loopback only.

After building site/dist, run from the repo root with the gateway and SDK
verification dependencies installed: python -B site/preview_sandbox.py
Open http://127.0.0.1:8744/. Only an explicit same-origin POST runs the
recorder. The last 12 public bundles disappear when this process stops.
This developer utility and its recorder stay out of the published build.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlsplit

SITE = Path(__file__).resolve().parent
DIST = SITE / "dist"
LOOPBACK = "127.0.0.1"
ARTIFACT = re.compile(
    r"/_local/replay/([\w-]{1,128})/(receipt|trust-keys)\.json", re.ASCII
)


def capture() -> dict:
    """Run the fixed sandbox in a new process without the caller's environment."""
    with TemporaryDirectory(prefix="amw-preview-") as temp:
        subprocess.run(
            [
                sys.executable,
                "-B",
                str(SITE / "record_retry_trace.py"),
                "--output",
                temp,
            ],
            cwd=temp,
            env={"HOME": temp, "TMPDIR": temp, "PATH": os.defpath},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=30,
        )
        return {
            key: json.loads((Path(temp) / filename).read_text(encoding="utf-8"))
            for key, filename in (
                ("trace", "retry-trace.json"),
                ("receipt", "replay/receipt.json"),
                ("keys", "replay/trust-keys.json"),
            )
        }


class PreviewServer(ThreadingHTTPServer):
    # Browsers can open several connections per resource group during reloads.
    request_queue_size = 128

    def __init__(self, port: int) -> None:
        super().__init__((LOOPBACK, port), PreviewHandler)
        self.authority = f"{LOOPBACK}:{self.server_port}"
        self.run_lock = threading.Lock()
        self.cache_lock = threading.Lock()
        self.bundles: dict[str, dict] = {}

    def remember(self, result: dict) -> None:
        receipt_id = result["receipt"]["receipt_id"]
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", receipt_id) or any(
            result["trace"][step]["receipt_id"] != receipt_id
            for step in ("original", "retry")
        ):
            raise ValueError("Invalid run")
        with self.cache_lock:
            self.bundles[receipt_id] = result
            if len(self.bundles) > 12:
                del self.bundles[next(iter(self.bundles))]


class PreviewHandler(SimpleHTTPRequestHandler):
    server: PreviewServer
    timeout = 10

    def __init__(self, *args):
        super().__init__(*args, directory=str(DIST))

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; object-src 'none'; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        )
        super().end_headers()

    def allowed(self, *, post=False):
        if self.headers.get_all("Host") != [self.server.authority]:
            return False
        origins = self.headers.get_all("Origin")
        return (not post and origins is None) or origins == [
            f"http://{self.server.authority}"
        ]

    def reply(self, status, payload):
        body = json.dumps(payload, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if (
            not self.allowed(post=True)
            or self.headers.get_all("X-AMW-Demo") != ["run"]
            or self.headers.get_all("Content-Length", ["0"]) != ["0"]
            or "Transfer-Encoding" in self.headers
        ):
            return self.reply(403, {"error": "request_refused"})
        if self.path != "/_local/retry":
            return self.reply(404, {"error": "not_found"})
        if not self.server.run_lock.acquire(blocking=False):
            return self.reply(429, {"error": "run_in_progress"})
        try:
            result = capture()
            self.server.remember(result)
        except subprocess.TimeoutExpired:
            return self.reply(504, {"error": "run_timed_out"})
        except (
            subprocess.CalledProcessError,
            OSError,
            KeyError,
            ValueError,
            TypeError,
        ):
            return self.reply(503, {"error": "run_failed"})
        finally:
            self.server.run_lock.release()
        self.reply(200, result)

    def do_GET(self):
        if not self.allowed():
            return self.reply(403, {"error": "request_refused"})
        if self.path == "/_local/health":
            return self.reply(200, {"sandbox": True})
        match = ARTIFACT.fullmatch(self.path)
        if match:
            receipt_id, kind = match.groups()
            field = "keys" if kind == "trust-keys" else "receipt"
            with self.server.cache_lock:
                item = self.server.bundles.get(receipt_id, {}).get(field)
            if item is not None:
                return self.reply(200, item)
        if self.path.startswith("/_local/"):
            return self.reply(404, {"error": "not_found"})
        super().do_GET()

    def send_head(self):
        # SimpleHTTPRequestHandler otherwise lists directories, follows
        # symlinks, and selects a directory index after resolving the URL.
        if not self.allowed():
            self.send_error(403)
            return None
        path = Path(self.translate_path(self.path))
        if path.is_dir():
            path /= "index.html"
        if (
            ".." in unquote(urlsplit(self.path).path).split("/")
            or not path.is_file()
            or path.resolve() != path
            or not path.is_relative_to(DIST)
        ):
            self.send_error(404)
            return None
        return super().send_head()


def argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--port",
        type=int,
        default=8744,
        choices=(8744,),
        help="The retry demo and receipt inspector require http://127.0.0.1:8744.",
    )
    return parser


if __name__ == "__main__":
    parser = argument_parser()
    args = parser.parse_args()
    if not (DIST / "index.html").is_file():
        parser.error("Build site/dist first.")
    with PreviewServer(args.port) as server:
        print(f"Local demo at http://{server.authority}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
