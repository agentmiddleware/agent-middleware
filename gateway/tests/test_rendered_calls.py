"""Exercise the published instructions against the local signing gateway."""

from __future__ import annotations

import html
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest

from tests.test_mcp_retry_example import ECHO, gateway as gateway
from tests.test_mcp_trust_mode import strict_trust_mode as strict_trust_mode
from tests.test_standard_mcp_endpoint import MCP_HEADERS, _ledger_debits

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("strict_trust_mode")]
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
