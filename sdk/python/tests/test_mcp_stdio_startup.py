"""Exercise the installed CLI and FastMCP over a real stdio pipe, offline."""

import asyncio
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from b2a_sdk import mcp

# Use the interpreter's installed SDK when running the release checks. For a
# source checkout propagate only the import root of the module under test.
_RUNNER = """
import sys
import tempfile
sys.path.insert(0, sys.argv.pop(1))
from b2a_sdk import mcp
mcp.generate_manifest = lambda **kw: {"tools": []}
if sys.argv.pop(1) == 'missing':
    sys.modules['mcp'] = None
mcp.main()
"""


def _args(mode):
    return ["-I", "-c", _RUNNER, str(Path(mcp.__file__).parents[1]), mode, "serve"]


def test_missing_extra_exits_nonzero_before_transport():
    result = subprocess.run(
        [sys.executable, *_args("missing")],
        input="",
        env={k: v for k, v in os.environ.items() if k in ("SYSTEMROOT", "PATH", "TEMP", "TMP")},
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert result.returncode == 2
    assert 'pip install "amw-sdk[mcp]"' in result.stderr
    assert "Traceback" not in result.stderr
    assert not result.stdout


def test_stdio_initializes_and_lists_tools():
    pytest.importorskip("mcp.server.fastmcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def handshake():
        params = StdioServerParameters(command=sys.executable, args=_args("installed"))
        with tempfile.TemporaryFile(mode="w+") as errlog:
            async with (
                stdio_client(params, errlog=errlog) as (reader, writer),
                ClientSession(reader, writer) as session,
            ):
                result = await session.initialize()
                assert result.serverInfo.name == "B2A Marketplace"
                assert (await session.list_tools()).tools == []

    asyncio.run(asyncio.wait_for(handshake(), timeout=20))
