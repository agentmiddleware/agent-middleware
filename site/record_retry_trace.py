"""Record a fresh local payout demo and its public verification evidence.

Run with the gateway requirements installed. The demo uses an in-memory
provider, a temporary SQLite ledger, and a disposable signer. No money moves.

    python site/record_retry_trace.py --output /path/to/empty-directory

To update the public sample, review and copy the three JSON files together
under site/proof/. The trace records observations made by the demo. Only
the portable receipt's signing_input is covered by the signature.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sqlite3
import sys
import tempfile
from contextlib import chdir, closing
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def capture(database: Path) -> tuple[dict, dict, dict]:
    sys.path.insert(0, str(ROOT / "examples" / "retry-safe-refund"))
    import demo

    calls = []

    class Observe(demo.LoseFirstPayoutResponse):
        """Record only the three tool calls, never the credential exchanges."""

        async def handle_async_request(self, request):
            if request.url.path != "/mcp/messages":
                return await super().handle_async_request(request)
            params = json.loads(request.content)["params"]
            try:
                response = await super().handle_async_request(request)
            except demo.httpx.ReadError:
                observe(params, self.dropped_result["receipt"]["receipt_id"], None)
                raise
            await response.aread()
            body = response.json()
            if "error" in body:
                observe(params, None, body["error"]["message"])
            else:
                observe(params, body["result"]["receipt"]["receipt_id"], None)
            return response

    def observe(params, receipt_id, error):
        wallet = params["mcpContext"]["wallet_id"]
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
            debits = db.execute(
                "SELECT entry_id FROM ledger_entries WHERE wallet_id=? AND action='debit'",
                (wallet,),
            ).fetchall()
        calls.append((params, receipt_id, error, debits))

    admin = demo.configure_sandbox(database)
    with patch.object(demo, "LoseFirstPayoutResponse", Observe):
        bundle, keys, dispatches = asyncio.run(demo.run(admin))

    verification = demo.verify_bundle(
        bundle, demo.key_set_from_document(keys), expected_issuer="http://sandbox"
    )
    if not verification.ok:
        raise ValueError("Local signature check failed")
    claims = verification.claims
    first, retry, conflict = calls
    if (
        first[0] != retry[0]
        or first[1] != retry[1]
        or first[1] != claims["receipt_id"]
        or first[0]["name"] != claims["tool"]
        or first[0]["mcpContext"] != conflict[0]["mcpContext"]
        or first[0]["arguments"]["amount_usd"] == conflict[0]["arguments"]["amount_usd"]
        or conflict[2] != "idempotency_key_reused"
        or any(call[3] != [(claims["ledger_entry_id"],)] for call in calls)
        or dispatches != 1
    ):
        raise ValueError("Payout, retry, conflict or ledger evidence did not match")

    # demo.run asserts the provider has been called once after each stage.
    # Its final cumulative count therefore applies to all three snapshots.
    def snapshot(call):
        result = {"error": call[2]} if call[2] else {"receipt_id": call[1]}
        return {**result, "dispatches": dispatches, "debits": len(call[3])}

    trace = {
        "tool": claims["tool"],
        "request_key": first[0]["mcpContext"]["idempotency_key"],
        "invoice": first[0]["arguments"]["invoice"],
        "amount_usd": first[0]["arguments"]["amount_usd"],
        "changed_amount_usd": conflict[0]["arguments"]["amount_usd"],
        "created_at": claims["created_at"],
        "credits_charged": claims["credits_charged"],
        "original": snapshot(first),
        "retry": snapshot(retry),
        "conflict": snapshot(conflict),
    }
    return trace, bundle, keys


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    target = parser.parse_args().output.resolve()
    target.mkdir(parents=True, exist_ok=True)
    if any(target.iterdir()):
        parser.error("Choose an empty output directory")

    # Avoid inherited credentials, operator settings and project .env files.
    with (
        tempfile.TemporaryDirectory() as tmp,
        chdir(tmp),
        patch.dict(os.environ, {}, clear=True),
    ):
        trace, bundle, keys = capture(Path.cwd() / "sandbox.db")

    replay = target / "replay"
    replay.mkdir()
    for path, value in (
        (replay / "receipt.json", bundle),
        (replay / "trust-keys.json", keys),
        (target / "retry-trace.json", trace),
    ):
        with path.open("x", encoding="utf-8") as stream:
            json.dump(value, stream, indent=2)
            stream.write("\n")


if __name__ == "__main__":
    main()
