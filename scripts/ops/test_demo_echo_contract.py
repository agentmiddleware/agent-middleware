"""Exercise Python and Actions predicates against the same health inputs."""

import io
import json
import re
import subprocess
import unittest
from pathlib import Path
from unittest.mock import Mock

import uptime_probe as probe


def registration(enabled, status=None):
    return {
        "enabled": enabled,
        "status": status or ("registered" if enabled else "not_configured"),
    }


def cases():
    yield "legacy_without_echo", {}, True
    yield "legacy_registered_echo", {"demo_echo": {"status": "registered"}}, True
    yield "legacy_unavailable_echo", {"demo_echo": {"status": "unavailable"}}, False
    for dedicated in (False, True):
        for demo in (False, True):
            valid = {
                "demo_echo": registration(dedicated),
                "demo_availability": registration(demo),
            }
            yield f"configured_{dedicated}_{demo}", valid, True
            for field in valid:
                for invalid in (
                    None,
                    [],
                    {},
                    {"status": "registered"},
                    {"enabled": 1, "status": "registered"},
                    {"enabled": "false", "status": "not_configured"},
                    registration(True, "unavailable"),
                    registration(True, "not_configured"),
                    registration(False, "registered"),
                    registration(False, "unavailable"),
                ):
                    yield f"invalid_{field}_{invalid!r}", valid | {field: invalid}, False
                yield f"missing_{field}", {
                    key: value for key, value in valid.items() if key != field
                }, False


def body(fields):
    return {
        "status": "healthy",
        "runtime_degradation": {"degraded": False},
        "dependencies": {
            "upstream_mcp": {
                "enabled": True,
                "status": "up",
                "upstream_tool_count": 1,
                **fields,
            }
        },
    }


class EchoContractTest(unittest.TestCase):
    def test_python_probe(self):
        for name, fields, expected in cases():
            with self.subTest(name=name):
                content = json.dumps(body(fields)).encode()
                response = io.BytesIO(content)
                response.status = 200
                response.headers = {"Content-Length": str(len(content))}
                result = probe.check(
                    Mock(return_value=response), "/health/dependencies"
                )
                self.assertEqual(result == "ok", expected, result)

    def test_actual_actions_predicate(self):
        workflow = (
            Path(__file__).resolve().parents[2] / ".github/workflows/uptime-api.yml"
        ).read_text()
        predicate = re.search(
            r"UPSTREAM_OK=0\s+if .*?jq -e '(.*?)' \"\$BODY_FILE\"",
            workflow,
            flags=re.DOTALL,
        )
        self.assertIsNotNone(predicate)
        for name, fields, expected in cases():
            with self.subTest(name=name):
                result = subprocess.run(
                    ["jq", "-e", predicate[1]],
                    input=json.dumps(body(fields)),
                    text=True,
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(result.returncode == 0, expected, result.stderr)
