"""The feature map must mirror the API description and must not drift from it."""

import contextlib
import io
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import feature_map

SPEC = {
    "info": {"version": "9.9.9"},
    "components": {
        "securitySchemes": {
            "APIKeyHeader": {"type": "apiKey", "in": "header", "name": "X-API-Key"},
            "HTTPBearer": {"type": "http", "scheme": "bearer"},
        }
    },
    "paths": {
        "/v1/permits": {
            "post": {
                "tags": ["Trust Permits"],
                "summary": "Issue a permit",
                "security": [{"APIKeyHeader": []}, {"HTTPBearer": []}],
                "responses": {"201": {}, "401": {}, "422": {}},
            },
            "get": {
                "tags": ["Trust Permits"],
                "summary": "List permits | newest first",
                "security": [{"APIKeyHeader": []}],
                "responses": {"200": {}},
                "deprecated": True,
            },
        },
        "/health": {"get": {"operationId": "health_get", "responses": {"200": {}}}},
    },
}
SERVER = {
    "remotes": [
        {
            "type": "streamable-http",
            "url": "https://api.example.test/mcp",
            "headers": [{"name": "X-API-Key", "isRequired": True}],
        }
    ]
}


class RenderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text = feature_map.render(SPEC, SERVER)

    def test_each_operation_is_one_row_with_auth_and_status_codes(self) -> None:
        self.assertIn(
            "| POST | `/v1/permits` | Issue a permit | APIKeyHeader or HTTPBearer | 201 | 401, 422 |",
            self.text,
        )
        self.assertIn(
            "| GET | `/v1/permits` | List permits \\| newest first (deprecated) | APIKeyHeader "
            "| 200 | none listed |",
            self.text,
        )

    def test_every_method_the_api_description_allows_is_listed(self) -> None:
        self.assertEqual(
            sorted(feature_map.METHODS),
            ["delete", "get", "head", "options", "patch", "post", "put", "trace"],
        )
        spec = json.loads(json.dumps(SPEC))
        spec["paths"]["/v1/permits"]["trace"] = {
            "tags": ["Trust Permits"],
            "summary": "Echo the request",
            "responses": {"200": {}},
        }
        text = feature_map.render(spec, SERVER)
        self.assertNotEqual(text, self.text)
        self.assertIn(
            "| TRACE | `/v1/permits` | Echo the request | not declared | 200 | none listed |",
            text,
        )

    def test_a_route_without_security_or_tag_is_undeclared_and_untagged(self) -> None:
        self.assertIn("### Untagged (1)", self.text)
        self.assertIn(
            "| GET | `/health` | health_get | not declared | 200 | none listed |",
            self.text,
        )
        self.assertIn("`not declared` means", self.text)

    def test_auth_says_what_the_document_declares_and_no_more(self) -> None:
        label = feature_map.auth_label
        self.assertEqual(label({}, None), "not declared")
        self.assertEqual(label({}, [{"APIKeyHeader": []}]), "APIKeyHeader")
        self.assertEqual(label({"security": []}, [{"APIKeyHeader": []}]), "none")
        self.assertEqual(label({"security": [{}]}, None), "none")
        self.assertEqual(
            label({"security": [{"APIKeyHeader": []}, {}]}, None),
            "APIKeyHeader or none",
        )
        self.assertEqual(
            label({"security": [{"HTTPBearer": [], "APIKeyHeader": []}]}, None),
            "APIKeyHeader and HTTPBearer",
        )

    def test_header_counts_operations_and_names_how_to_connect(self) -> None:
        self.assertIn("## Routes (3 operations in 2 areas)", self.text)
        self.assertIn("### Trust Permits (2)", self.text)
        self.assertIn(
            "- MCP over streamable-http: `https://api.example.test/mcp`, "
            "headers: `X-API-Key` (required)",
            self.text,
        )
        self.assertIn("- Auth scheme `APIKeyHeader`: `X-API-Key` header", self.text)
        self.assertIn("API version 9.9.9", self.text)


class CheckTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "gateway/docs").mkdir(parents=True)
        (self.root / feature_map.OPENAPI_PATH).write_text(json.dumps(SPEC))
        (self.root / feature_map.SERVER_PATH).write_text(json.dumps(SERVER))

    def run_main(self, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = feature_map.main(["--root", str(self.root), *args])
        return code, out.getvalue()

    def test_check_fails_until_the_map_is_written_and_again_after_a_route_changes(
        self,
    ) -> None:
        code, output = self.run_main("--check")
        self.assertEqual(code, 1)
        self.assertIn(
            "Fix: run `python3 scripts/correction_loop/feature_map.py`", output
        )

        self.assertEqual(self.run_main()[0], 0)
        self.assertEqual(self.run_main("--check")[0], 0)

        changed = json.loads(json.dumps(SPEC))
        changed["paths"]["/v1/permits"]["post"]["responses"]["409"] = {}
        (self.root / feature_map.OPENAPI_PATH).write_text(json.dumps(changed))
        self.assertEqual(self.run_main("--check")[0], 1)


if __name__ == "__main__":
    unittest.main()
