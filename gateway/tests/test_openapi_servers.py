"""OpenAPI servers must never advertise a host the operator did not set.

An unset PUBLIC_URL used to fall back to a test domain labeled "Public API",
so generated clients pointed at a host nobody configured. The public entry
now appears only with an explicit PUBLIC_URL. The localhost entry appears
alongside an explicit public URL in local environments.
"""

from app.main import app, build_openapi_servers
from fastapi.testclient import TestClient


def _urls(servers):
    return [entry["url"] for entry in servers]


def test_unset_public_url_advertises_no_test_domain_locally():
    assert build_openapi_servers("", "local") is None


def test_unset_public_url_advertises_no_servers_in_production():
    assert build_openapi_servers("", "production") is None


def test_explicit_public_url_is_advertised():
    servers = build_openapi_servers("https://gateway.example-buyer.com", "local")
    assert _urls(servers) == [
        "https://gateway.example-buyer.com",
        "http://localhost:8000",
    ]


def test_explicit_public_url_alone_in_production():
    servers = build_openapi_servers("https://gateway.example-buyer.com", "production")
    assert _urls(servers) == ["https://gateway.example-buyer.com"]


# Document-level security is the default for protected operations. These routes
# stay public at runtime and must opt out with an empty requirement, or clients
# generated from the spec will send credentials they do not have.
_PUBLIC_OPERATIONS = (
    ("/.well-known/agent.json", "get"),
    ("/llms.txt", "get"),
    ("/mcp/tools.json", "get"),
    ("/health", "get"),
)


async def test_openapi_json_endpoint_returns_200(clean_database):
    """Verify GET /openapi.json succeeds without RecursionError."""
    client = TestClient(app)
    response = client.get("/openapi.json")
    assert response.status_code == 200
    schema = response.json()
    assert schema.get("openapi") == "3.1.0"
    # Verify default security requirement is present
    assert "security" in schema
    assert schema["security"] == [
        {"APIKeyHeader": []},
        {"HTTPBearer": []},
    ]
    for path, method in _PUBLIC_OPERATIONS:
        operation = schema["paths"][path][method]
        assert operation.get("security") == [], path
    sponsor = schema["paths"]["/v1/billing/wallets/sponsor"]["post"]
    assert sponsor["security"]
