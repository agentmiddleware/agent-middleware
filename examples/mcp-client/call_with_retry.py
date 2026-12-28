"""Call a governed tool through the gateway's standard MCP endpoint, then retry.

Uses the official MCP Python SDK (`pip install "mcp>=1.29,<2"`). Run a local
gateway first (`cd gateway && make quickstart`) and export AGENT_API_KEY and
AMW_PERMIT_ID as shown in QUICKSTART.md. From the repository root run:

    python examples/mcp-client/call_with_retry.py

The second call reuses the permit and idempotency key. Only omit AMW_PERMIT_ID
for an eligible demo or a caller with automatic permit creation enabled.

Licensed under Apache-2.0.
"""

from __future__ import annotations

import asyncio
import os
import uuid

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

try:  # mcp 2.x ships its own httpx fork
    import httpx2 as httpx
except ImportError:  # mcp 1.x
    import httpx

URL = os.environ.get("AMW_MCP_URL", "http://127.0.0.1:8000/mcp")
TOOL = os.environ.get("AMW_TOOL", "partner.notes.write")


async def call_once(
    api_key: str, idempotency_key: str, permit_id: str | None = None
) -> dict:
    headers = {"X-API-Key": api_key, "Idempotency-Key": idempotency_key}
    meta = (
        {"io.agentmiddleware/permit_id": permit_id} if permit_id is not None else None
    )
    field = "message" if TOOL == "partner.echo" else "text"
    async with (
        httpx.AsyncClient(
            headers=headers, timeout=httpx.Timeout(30, read=300)
        ) as http_client,
        streamable_http_client(URL, http_client=http_client) as (read, write, *_),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        result = await session.call_tool(
            TOOL, {field: "hello from an MCP client"}, meta=meta
        )
        return result.model_dump(mode="json")


RECEIPT_META_KEY = "io.agentmiddleware/receipt"


def _receipt(result: dict) -> dict:
    """The gateway returns the signed receipt in the tool result's _meta."""
    return (result.get("meta") or result.get("_meta") or {}).get(RECEIPT_META_KEY) or {}


def receipt_id(result: dict) -> str | None:
    return _receipt(result).get("receipt_id")


def _outcome(result: dict) -> str | None:
    return _receipt(result).get("outcome")


async def main() -> int:
    api_key = os.environ["AGENT_API_KEY"]
    permit_id = os.environ.get("AMW_PERMIT_ID")
    if permit_id is not None and not permit_id.strip():
        print("AMW_PERMIT_ID is blank. Supply the ID of a permit for this tool.")
        return 1
    key = f"mcp-example-{uuid.uuid4()}"
    first_id = None
    for attempt in ("first", "retry"):
        result = await call_once(api_key, key, permit_id)
        current_id = receipt_id(result)
        print(f"{attempt} receipt:", current_id, "outcome:", _outcome(result))
        if result.get("isError") or not current_id or _outcome(result) != "success":
            print("tool call did not return a successful receipt")
            return 1
        if permit_id is not None and _receipt(result).get("permit_id") != permit_id:
            print("receipt does not match the supplied permit")
            return 1
        if first_id is not None and first_id != current_id:
            print("retry did not return the same receipt")
            return 1
        first_id = current_id
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
