"""scripts/human_preflight.sh against a local stand-in service.

Production-like services lock their tool catalogs (#444): an unauthenticated
read answers 401. The operator checklist script must expect that there, keep
expecting public catalogs on a local-compatible service, and never read
/v1/discover anonymously where a key is required.
"""

import json
import os
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "human_preflight.sh"

CATALOGS = {
    "/v1/discover": "Discover index",
    "/mcp/tools.json": "MCP tools manifest",
    "/mcp/tools": "MCP tools list",
    "/.well-known/mcp/tools.json": "Well-known MCP (alternate route)",
}
REFUSAL = {
    "detail": {
        "error": "missing_credentials",
        "message": "X-API-Key or Authorization: Bearer header is required.",
        "docs": "/docs",
    }
}
RELEASE_SHA = "106835ec0ff107411481ac73aefb688f06dacb0c"
DEMO_RELEASE = {
    "AMW_EXPECTED_COMMIT": RELEASE_SHA,
    "AMW_DEMO_EXPECTED_PRIMARY_ID": "tools",
    "AMW_DEMO_EXPECTED_PRIMARY_COUNT": "1",
}
AGENT_FIRST = {"start_here": "/.well-known/agent.json"}

pytestmark = pytest.mark.skipif(
    shutil.which("bash") is None or shutil.which("curl") is None,
    reason="needs bash and curl",
)


def _handler(production_like, catalog_status, requests, overrides):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            # A proxy receives an absolute URL. An origin receives a path.
            path = urlsplit(self.path).path
            requests.append((path, self.headers.get("X-API-Key")))
            status = 200
            if path == "/health/dependencies":
                body = {
                    "status": "healthy",
                    "version": "1.3.0",
                    "commit_sha": RELEASE_SHA,
                    "build_provenance": "stamped",
                    "unhealthy": [],
                    "runtime_degradation": {"degraded": False},
                    "dependencies": {
                        name: {"status": "up"}
                        for name in ("postgres", "signing_key", "redis", "upstream_mcp")
                    },
                    "enable_proof_surfaces": False,
                }
                if production_like != "absent":
                    body["production_like"] = production_like
                body["diagnostic"] = "private-diagnostic"
            elif path == "/health/ready":
                body = {
                    "status": "ready",
                    "checks": {
                        "database": {"status": "up"},
                        "signing_key": {"status": "up"},
                        "state_store": {"status": "up"},
                        "mqtt": {"status": "not_used"},
                    },
                }
            elif path in CATALOGS:
                status = catalog_status
                body = REFUSAL if status == 401 else {"agent_first": AGENT_FIRST}
            elif path == "/.well-known/agent.json":
                body = {"agent_first": AGENT_FIRST}
            elif path == "/health":
                body = {
                    "commit_sha": RELEASE_SHA,
                    "build_provenance": "stamped",
                    "status": "healthy",
                }
            elif path in {"/openapi.json", "/llm.txt"}:
                body = {}
            else:
                status, body = 404, {"detail": "Not Found"}
            if path in overrides:
                status, changes = overrides[path]
                body = body | changes if isinstance(changes, dict) else changes
            payload = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_args):
            pass

    return Handler


@pytest.fixture
def stand_in():
    servers = []

    def start(*, production_like, catalog_status, overrides=None):
        requests = []
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            _handler(production_like, catalog_status, requests, overrides or {}),
        )
        threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        ).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_address[1]}", requests

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def _run(api_url, **extra_env):
    env = {
        key: value
        for key, value in os.environ.items()
        if key.lower() not in {"http_proxy", "https_proxy", "all_proxy"}
    }
    env.update(API_URL=api_url, NO_PROXY="127.0.0.1", no_proxy="127.0.0.1")
    for name in DEMO_RELEASE:
        env.pop(name, None)
    env.update(extra_env)
    return subprocess.run(
        ["bash", str(SCRIPT)],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_production_like_service_passes_with_locked_catalogs(stand_in):
    api_url, requests = stand_in(production_like=True, catalog_status=401)

    result = _run(api_url)

    assert result.returncode == 0, result.stdout + result.stderr
    for path, name in CATALOGS.items():
        assert f"  401  {name}  {path}" in result.stdout
    assert "SKIP" in result.stdout
    assert "/v1/discover requires an API key" in result.stdout
    assert "private-diagnostic" not in result.stdout + result.stderr
    assert [path for path, _ in requests].count("/health/ready") == 1
    # One status probe per catalog and no anonymous body read of discovery.
    assert [path for path, _ in requests].count("/v1/discover") == 1
    assert all(api_key is None for _, api_key in requests)


@pytest.mark.parametrize(
    ("path", "status", "changes"),
    [
        ("/health/dependencies", 503, {}),
        ("/health/dependencies", 302, {}),
        ("/health/dependencies", 200, b"private-diagnostic"),
        ("/health/dependencies", 200, {"status": "degraded"}),
        ("/health/dependencies", 200, {"status": None}),
        ("/health/dependencies", 200, {"dependencies": {}}),
        ("/health/dependencies", 200, {"runtime_degradation": {}}),
        ("/health/dependencies", 200, {"unhealthy": ["postgres"]}),
        ("/health/dependencies", 200, {"runtime_degradation": {"degraded": True}}),
        (
            "/health/dependencies",
            200,
            {"dependencies": {"postgres": {"status": "down"}}},
        ),
        ("/health/ready", 503, {}),
        ("/health/ready", 200, b"private-diagnostic"),
        ("/health/ready", 200, []),
        ("/health/ready", 200, {"status": "not_ready"}),
        ("/health/ready", 200, {"checks": {}}),
        ("/health/ready", 200, {"checks": {"signing_key": {"status": "down"}}}),
    ],
)
def test_production_health_fails_closed(stand_in, path, status, changes):
    api_url, _ = stand_in(
        production_like=True,
        catalog_status=401,
        overrides={path: (status, changes)},
    )

    result = _run(api_url)

    assert result.returncode == 1
    assert path in result.stdout
    assert "private-diagnostic" not in result.stdout + result.stderr


def test_preflight_rejects_embedded_credentials_without_disclosure(stand_in):
    api_url, requests = stand_in(production_like=True, catalog_status=401)
    result = _run(api_url.replace("://", "://user:private-diagnostic@"))
    assert result.returncode == 1
    assert "private-diagnostic" not in result.stdout + result.stderr
    assert requests == []


def test_production_like_service_fails_when_a_catalog_is_public(stand_in):
    api_url, _ = stand_in(production_like=True, catalog_status=200)

    result = _run(api_url)

    assert result.returncode == 1
    for path, name in CATALOGS.items():
        assert f"200 (expected 401)  {name}  {path}" in result.stdout


@pytest.mark.parametrize("status", ["healthy", "degraded"])
def test_local_service_keeps_public_catalogs_and_agent_first_check(stand_in, status):
    api_url, requests = stand_in(
        production_like=False,
        catalog_status=200,
        overrides={"/health/dependencies": (200, {"status": status})},
    )

    result = _run(api_url)

    assert result.returncode == 0, result.stdout + result.stderr
    for path, name in CATALOGS.items():
        assert f"  200  {name}  {path}" in result.stdout
    assert "agree on agent_first" in result.stdout
    assert ("Warning" in result.stdout) is (status == "degraded")
    assert all(path != "/health/ready" for path, _ in requests)


def test_local_service_fails_when_catalogs_are_locked(stand_in):
    api_url, _ = stand_in(production_like=False, catalog_status=401)

    result = _run(api_url)

    assert result.returncode == 1
    assert "401 (expected 200)  Discover index  /v1/discover" in result.stdout


def test_local_service_fails_on_mismatched_agent_first(stand_in):
    api_url, _ = stand_in(
        production_like=False,
        catalog_status=200,
        overrides={"/v1/discover": (200, {"agent_first": {}})},
    )
    result = _run(api_url)
    assert result.returncode == 1
    assert "could not verify agent_first" in result.stdout


@pytest.mark.parametrize("production_like", ["absent", None, "true"])
def test_unreadable_production_posture_fails(stand_in, production_like):
    api_url, _ = stand_in(production_like=production_like, catalog_status=401)

    result = _run(api_url)

    assert result.returncode == 1
    assert "does not report production_like as true or false" in result.stdout


@pytest.mark.parametrize("production_like", [True, False])
def test_non_loopback_uses_configured_proxy(stand_in, production_like):
    proxy_url, requests = stand_in(
        production_like=production_like, catalog_status=401 if production_like else 200
    )
    result = _run("http://amw.invalid", http_proxy=proxy_url)

    assert result.returncode == 0, result.stdout + result.stderr
    paths = [path for path, _ in requests]
    assert paths.count("/health/dependencies") == 1
    assert paths.count("/health/ready") == int(production_like)
    assert paths.count("/v1/discover") == (1 if production_like else 2)


def test_preflight_ignores_ambient_proxy(stand_in):
    """Checklist curls and the alignment check must hit API_URL, not HTTP_PROXY."""
    api_url, origin_requests = stand_in(production_like=False, catalog_status=200)
    proxy_hits: list[str] = []

    class Proxy(BaseHTTPRequestHandler):
        def _take(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            proxy_hits.append(self.path)
            body = b'{"status":"proxy"}'
            self.send_response(500)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            self._take()

        def do_POST(self) -> None:
            self._take()

        def log_message(self, *_args: object) -> None:
            pass

    proxy = ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
    threading.Thread(target=proxy.serve_forever, daemon=True).start()
    try:
        proxy_url = f"http://127.0.0.1:{proxy.server_address[1]}"
        env = {
            key: value
            for key, value in os.environ.items()
            if key.lower() not in {"http_proxy", "https_proxy", "all_proxy", "no_proxy"}
            and key not in DEMO_RELEASE
        }
        for name in (
            "HTTP_PROXY",
            "http_proxy",
            "HTTPS_PROXY",
            "https_proxy",
            "ALL_PROXY",
            "all_proxy",
        ):
            env[name] = proxy_url
        env["API_URL"] = api_url
        result = subprocess.run(
            ["bash", str(SCRIPT)],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    finally:
        proxy.shutdown()
        proxy.server_close()

    assert result.returncode == 0, result.stdout + result.stderr
    assert proxy_hits == []
    assert any(path == "/health/dependencies" for path, _key in origin_requests)
    assert "agree on agent_first" in result.stdout


@pytest.mark.parametrize("path", ["/health", "/health/dependencies"])
@pytest.mark.parametrize(
    "fields", [{"commit_sha": "different"}, {"build_provenance": "unknown"}]
)
def test_release_checks_both_stamps(stand_in, path, fields):
    url, _ = stand_in(
        production_like=True, catalog_status=401, overrides={path: (200, fields)}
    )
    assert _run(url, AMW_EXPECTED_COMMIT=RELEASE_SHA).returncode == 1


def test_release_requires_production_like_and_full_revision(stand_in):
    url, _ = stand_in(production_like=True, catalog_status=401)
    assert _run(url, AMW_EXPECTED_COMMIT=RELEASE_SHA).returncode == 0
    assert _run(url, AMW_EXPECTED_COMMIT="").returncode == 1
    assert _run(url, AMW_EXPECTED_COMMIT=RELEASE_SHA[:7]).returncode == 1
    local, _ = stand_in(production_like=False, catalog_status=200)
    assert _run(local, AMW_EXPECTED_COMMIT=RELEASE_SHA).returncode == 1


def _demo_target(stand_in, *, manifest=None, key_help=None, **changes):
    upstream = {
        "enabled": True,
        "status": "up",
        "public_tool_id": "tools",
        "upstream_tool_mode": "single_tool",
        "upstream_tool_count": 1,
        "demo_echo": {"status": "registered"},
        "diagnostic": "private-diagnostic",
    }
    upstream.update(changes)
    if "demo_echo" in changes and changes["demo_echo"] is None:
        del upstream["demo_echo"]
    dependencies = {
        name: {"status": "up"} for name in ("postgres", "signing_key", "redis")
    }
    dependencies["upstream_mcp"] = upstream
    return stand_in(
        production_like=True,
        catalog_status=401,
        overrides={
            "/health/dependencies": (200, {"dependencies": dependencies}),
            "/.well-known/agent.json": (
                (200, {"endpoints": {"mcp": "/mcp"}}) if manifest is None else manifest
            ),
            "/v1/demo/keys": (
                (200, {"post": {"method": "POST", "path": "/v1/demo/keys"}})
                if key_help is None
                else key_help
            ),
        },
    )


@pytest.mark.parametrize(
    ("mode", "count"), [("single_tool", 1), ("multi_tool_preview", 2)]
)
def test_demo_release_uses_same_public_report(stand_in, mode, count):
    url, requests = _demo_target(
        stand_in, upstream_tool_mode=mode, upstream_tool_count=count
    )
    result = _run(
        url, **(DEMO_RELEASE | {"AMW_DEMO_EXPECTED_PRIMARY_COUNT": str(count)})
    )
    assert result.returncode == 0
    assert "Demo registration" in result.stdout
    assert "private-diagnostic" not in result.stdout + result.stderr
    assert requests.count(("/health/dependencies", None)) == 1
    assert requests.count(("/.well-known/agent.json", None)) == 1
    assert requests.count(("/v1/demo/keys", None)) == 1
    assert all(key is None for _, key in requests)


@pytest.mark.parametrize(
    "key_help",
    [
        (404, {}),
        (302, {"post": {"method": "POST", "path": "/v1/demo/keys"}}),
        (503, {}),
        (200, b"private-diagnostic"),
        (200, {}),
        (200, {"post": {"method": "GET", "path": "/v1/demo/keys"}}),
        (200, {"post": {"method": "POST", "path": "/v1/demo"}}),
    ],
)
def test_demo_release_requires_key_help_only_when_requested(stand_in, key_help):
    url, requests = _demo_target(stand_in, key_help=key_help)
    result = _run(url, **DEMO_RELEASE)
    assert result.returncode == 1
    assert "/v1/demo/keys" in result.stdout
    assert "private-diagnostic" not in result.stdout + result.stderr
    assert requests.count(("/v1/demo/keys", None)) == 1
    assert all(key is None for _, key in requests)

    # A primary-only rollback must not depend on demo issuance routes.
    assert _run(url, AMW_EXPECTED_COMMIT=RELEASE_SHA).returncode == 0
    assert requests.count(("/v1/demo/keys", None)) == 1


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"endpoints": {}},
        {"endpoints": {"mcp": "/mcp/tools"}},
        {"endpoints": {"mcp": True}},
        {"endpoints": None},
        {"integrations": {"standard_mcp_streamable_http": "/mcp"}},
        b"private-diagnostic",
    ],
)
def test_demo_release_requires_standard_mcp_route_only_when_requested(stand_in, body):
    url, requests = _demo_target(stand_in, manifest=(200, body))
    result = _run(url, **DEMO_RELEASE)
    assert result.returncode == 1
    assert "/.well-known/agent.json" in result.stdout
    assert "private-diagnostic" not in result.stdout + result.stderr
    assert requests.count(("/.well-known/agent.json", None)) == 1
    assert all(key is None and path != "/mcp" for path, key in requests)
    # The rollback check still supports an older release without standard MCP.
    assert _run(url, AMW_EXPECTED_COMMIT=RELEASE_SHA).returncode == 0


@pytest.mark.parametrize("status", [301, 503])
def test_demo_release_requires_successful_manifest_response(stand_in, status):
    url, _ = _demo_target(stand_in, manifest=(status, {"endpoints": {"mcp": "/mcp"}}))
    result = _run(url, **DEMO_RELEASE)
    assert result.returncode == 1
    assert "/.well-known/agent.json" in result.stdout


@pytest.mark.parametrize(
    "changes",
    [
        {"demo_echo": None},
        {"demo_echo": {"status": "unavailable"}},
        {"demo_echo": "private-diagnostic"},
        {"enabled": False},
        {"enabled": 1},
        {"status": "not_configured"},
        {"public_tool_id": "private-diagnostic"},
        {"upstream_tool_count": True},
        {"upstream_tool_count": 2, "upstream_tool_mode": "multi_tool_preview"},
        {"upstream_tool_mode": "unknown"},
    ],
)
def test_demo_release_rejects_wrong_registration_only_when_requested(stand_in, changes):
    url, _ = _demo_target(stand_in, **changes)
    assert _run(url, AMW_EXPECTED_COMMIT=RELEASE_SHA).returncode == 0
    result = _run(url, **DEMO_RELEASE)
    assert result.returncode == 1
    assert "private-diagnostic" not in result.stdout + result.stderr


@pytest.mark.parametrize("name", DEMO_RELEASE)
def test_demo_release_requires_all_pins(stand_in, name):
    url, _ = _demo_target(stand_in)
    partial = DEMO_RELEASE.copy()
    del partial[name]
    assert _run(url, **partial).returncode == 1
    assert _run(url, **(DEMO_RELEASE | {name: ""})).returncode == 1


@pytest.mark.parametrize(
    ("mode", "primary", "count", "accepted"),
    [
        ("single_tool", "partner.echo", 1, False),
        ("multi_tool_preview", "partner.echo", 1, True),
        ("single_tool", "tools", 2, False),
        ("multi_tool_preview", "tools", 0, False),
        ("multi_tool_preview", "x" * 64, 1, False),
        ("single_tool", "private-diagnostic invalid", 1, False),
    ],
)
def test_demo_release_validates_matching_pins(stand_in, mode, primary, count, accepted):
    url, _ = _demo_target(
        stand_in,
        public_tool_id=primary,
        upstream_tool_mode=mode,
        upstream_tool_count=count,
    )
    result = _run(
        url,
        AMW_EXPECTED_COMMIT=RELEASE_SHA,
        AMW_DEMO_EXPECTED_PRIMARY_ID=primary,
        AMW_DEMO_EXPECTED_PRIMARY_COUNT=str(count),
    )
    assert result.returncode == (0 if accepted else 1)
    assert "private-diagnostic" not in result.stdout + result.stderr


@pytest.mark.parametrize(
    ("name", "state", "accepted"),
    [
        ("database", "down", False),
        ("state_store", "down", False),
        ("signing_key", "down", False),
        ("mqtt", "down", False),
        ("mqtt", "not_configured", True),
        ("mqtt", "up", True),
        ("mqtt", None, False),
        ("signing_key", None, False),
    ],
)
def test_ready_status_also_requires_each_dependency(stand_in, name, state, accepted):
    checks = {
        key: {"status": "up"}
        for key in ("database", "state_store", "signing_key", "mqtt")
    }
    if state is None:
        del checks[name]
    else:
        checks[name]["status"] = state
    url, _ = stand_in(
        production_like=True,
        catalog_status=401,
        overrides={"/health/ready": (200, {"status": "ready", "checks": checks})},
    )
    result = _run(url)
    assert (result.returncode == 0) is accepted, result.stdout
    if not accepted:
        assert "BAD" in result.stdout and "/health/ready" in result.stdout
