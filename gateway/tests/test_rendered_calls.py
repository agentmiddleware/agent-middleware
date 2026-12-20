"""Exercise the published instructions against the local signing gateway."""

from __future__ import annotations

import asyncio
import html
import json
import os
import re
import shlex
import socket
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
import uvicorn

from app.core.config import get_settings
from app.main import app

from tests.test_mcp_retry_example import ECHO, gateway as gateway
from tests.test_mcp_trust_mode import strict_trust_mode as strict_trust_mode
from tests.test_standard_mcp_endpoint import MCP_HEADERS, _ledger_debits

# Keep the Uvicorn fixture and its curl-driving test on the same asyncio loop.
pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("strict_trust_mode")]
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def rendered_site(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "site"))
    from build_site import render_site

    out = tmp_path / "output"
    render_site(
        out,
        {
            "PUBLIC_DISPLAY_NAME": "AMW build validation",
            "PUBLIC_CONTACT_EMAIL": "build-validation@agentmiddleware.dev",
        },
    )
    return out


async def test_machine_permit_and_rendered_http_call(gateway, rendered_site):
    client, agent, calls = gateway
    auth = agent["agent_headers"]
    brief = (await client.get("/llms.txt")).text
    guide = (rendered_site / "docs/http-api/index.html").read_text()
    schema = (await client.get("/openapi.json")).json()["paths"]
    operation = schema["/v1/discover/tools"]["get"]
    for doc in (guide, brief, operation["description"]):
        assert "/mcp/tools.json" in doc and "inputSchema" in doc
    summary = (await client.get("/v1/discover/tools", headers=auth)).json()
    assert summary["mcp_endpoint"] == "/mcp"
    assert summary["mcp_tools_json"] == "/mcp/tools.json"
    short = next(t for t in summary["tools"] if t["name"] == ECHO)
    assert "inputSchema" not in short
    manifest = (await client.get(summary["mcp_tools_json"], headers=auth)).json()
    tool = next(t for t in manifest["tools"] if t["name"] == ECHO)
    assert "message" in tool["inputSchema"]["properties"]

    expires = datetime.now(timezone.utc) + timedelta(minutes=15)
    raw, rpc = re.findall(
        r"^({.*})$", brief.split("### 4. Governed Tool Loop")[1].split("---")[0], re.M
    )
    permit = json.loads(
        raw.replace("YOUR_WALLET_ID", agent["agent_wallet_id"])
        .replace("YOUR_TOOL_NAME", ECHO)
        .replace("YOUR_EXPIRY_UTC", expires.isoformat())
        .replace("YOUR_MAX_CREDITS", str(short["credits_per_call"]))
    )
    for field in ("issuer_wallet_id", "subject_wallet_id"):
        assert permit[field] == agent["agent_wallet_id"]
    issued = await client.post(
        "/v1/permits", json=permit, headers={**auth, "Idempotency-Key": uuid4().hex}
    )
    assert issued.status_code == 201
    permit_id = issued.json()["permit_id"]
    (command,) = re.findall(r"<code>(API_URL=.*?)</code>", guide, re.S)
    (data,) = re.findall(r"-d '([^']+)'", html.unescape(command))
    key = uuid4().hex
    body = json.loads(
        data.replace("YOUR_REQUEST_KEY", key)
        .replace("YOUR_PERMIT_ID", permit_id)
        .replace("YOUR_TOOL_NAME", ECHO)
    )
    assert json.loads(rpc)["params"] == json.loads(data)["params"]
    message = uuid4().hex
    body["params"]["arguments"]["message"] = message
    headers = {**auth, **MCP_HEADERS}
    no_key = await client.post("/mcp", json=body, headers=headers)
    assert no_key.json()["error"]["message"] == "idempotency_key_required"
    assert not calls
    receipts = []
    for _ in range(2):
        reply = await client.post(
            "/mcp", json=body, headers={**headers, "Idempotency-Key": key}
        )
        receipts.append(reply.json()["result"]["receipt"])
    assert receipts[0] == receipts[1]
    assert receipts[0]["outcome"] == "success" and receipts[0]["signature"]
    assert calls == [message]
    assert len(await _ledger_debits(client, agent, ECHO)) == 1


@pytest.fixture
async def local_gateway_url(clean_database):
    # Exercise real curl with the in-process test gateway and database.
    config = uvicorn.Config(
        app, lifespan="off", log_config=None, access_log=False, ws="none"
    )
    server = uvicorn.Server(config)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if task.done():
                        await task
                        pytest.fail("Gateway stopped before startup")
                    await asyncio.sleep(0.01)
            yield f"http://127.0.0.1:{sock.getsockname()[1]}"
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, 10)


# Keep the displayed commands intact. Only the test gateway may receive requests.
LOCAL_CURL = r"""
curl() {
  local arg
  local -a args=()
  for arg in "$@"; do
    case "$arg" in
      https://api.agentmiddleware.dev/*) arg="$TEST_GATEWAY/${arg#https://api.agentmiddleware.dev/}" ;;
      https://*|http://*) return 2 ;;
    esac
    args+=("$arg")
  done
  command curl -q --proto '=http' --noproxy '*' "${args[@]}"
}
"""


async def test_demo_commands_verify_only_the_current_call(
    gateway, rendered_site, tmp_path, local_gateway_url, monkeypatch
):
    client, agent, calls = gateway
    monkeypatch.setattr(
        get_settings(), "RECEIPT_ISSUER", "https://api.thisisatest.tech"
    )
    demo = (rendered_site / "demo-key/index.html").read_text()
    (block,) = re.findall(r'<code id="demo-commands">(.*?)</code>', demo, re.S)
    commands = (
        html.unescape(block)
        .replace("'YOUR_DEMO_KEY'", shlex.quote(agent["agent_headers"]["X-API-Key"]))
        .replace("'YOUR_WALLET_ID'", shlex.quote(agent["agent_wallet_id"]))
    )

    async def run(script, **env):
        return await asyncio.to_thread(
            subprocess.run,
            ["bash"],
            input=LOCAL_CURL + script,
            text=True,
            capture_output=True,
            timeout=45,
            cwd=tmp_path,
            env={
                "HOME": str(tmp_path),
                "PATH": str(Path(sys.executable).parent)
                + os.pathsep
                + os.environ["PATH"],
                "PYTHONPATH": str(ROOT / "sdk/python/src"),
                "TEST_GATEWAY": local_gateway_url,
                **env,
            },
        )

    output = await run(commands)
    assert output.returncode == 0, output.stderr
    assert calls == ["hello from the AMW demo"]
    assert len(await _ledger_debits(client, agent, ECHO)) == 1
    (proof,) = tmp_path.glob("amw-call.*")
    receipt = proof / "receipt.json"
    keys = proof / "trust-keys.json"
    bundle = json.loads(receipt.read_bytes())
    document = json.loads(keys.read_bytes())
    claims = json.loads(bundle["signing_input"])
    assert output.stdout.count(claims["receipt_id"]) == 3
    assert agent["agent_headers"]["X-API-Key"] not in output.stdout

    # Repeat just the last step against the saved evidence, with no new calls.
    verify = commands[commands.rindex("python3 -c '") :].rstrip().removesuffix(")")

    def scope_for(directory, signed):
        return {
            "PROOF": str(directory),
            "RECEIPT": signed["receipt_id"],
            "PERMIT": signed["permit_id"],
            "WALLET": signed["wallet_id"],
            "REQUEST_HASH": signed["request_hash"],
        }

    scope = scope_for(proof, claims)
    sample = ROOT / "site/proof"
    historical = json.loads((sample / "receipt.json").read_bytes())
    other = scope_for(sample, json.loads(historical["signing_input"]))
    assert (await run(verify, **scope)).returncode == 0
    assert (await run(verify, **other)).returncode == 0
    for name, value in other.items():
        output = await run(verify, **{**scope, name: value})
        assert output.returncode == 1 and "did not verify" in output.stderr
    for path, data, message in (
        (receipt, bundle, "did not verify"),
        (keys, document, "Unexpected key issuer"),
    ):
        path.write_text(json.dumps({**data, "issuer": "https://other.invalid"}))
        output = await run(verify, **scope)
        assert output.returncode == 1 and message in output.stderr
        path.write_text(json.dumps(data))
    receipt.write_text(json.dumps({**bundle, "signature": historical["signature"]}))
    output = await run(verify, **scope)
    assert output.returncode == 1 and "did not verify" in output.stderr
