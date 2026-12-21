# Run Agent Middleware locally

If you just want to try Agent Middleware (AMW), use the
[3 minute hosted quickstart](https://github.com/agentmiddleware/amw-demo).
This page is for running the gateway on your own machine.

## Prerequisites

Python 3.11+, `git`, `make`, `curl`, and
[`uv`](https://docs.astral.sh/uv/). The first run needs network access to
clone the repository and resolve Python dependencies. No AMW account or hosted
gateway is required.

## Run locally

```bash
git clone https://github.com/agentmiddleware/agent-middleware
cd agent-middleware/gateway
make quickstart
```

## What the command does

`make quickstart` starts the gateway on `127.0.0.1:8000` with strict trust
mode, SQLite, a locally generated signing key, and one available demo tool.
Wait for `[quickstart] Trust plane is up: http://127.0.0.1:8000`. The banner
also lists the discovery URL, the standard MCP endpoint (`POST /mcp`), and the
local key provisioning route.

The tool, `partner.notes.write`, appends a line to
`data/dogfood_partner_notes.jsonl` when called. The command starts the server
but does not provision a key, call the tool, retry, or verify a receipt.
Complete those steps below in a second terminal while the server stays
running.

The server binds to loopback because anyone who can reach its local key
provisioning route can mint a key with synthetic credits. Do not expose this
setup on a shared host. A production configuration refuses to boot with self
provisioning enabled. State and the signing key persist under
`data/quickstart/`; press Ctrl-C to stop the server without clearing them.

## Step by step

### Using the hosted endpoint instead

The hosted demo requires `partner.echo`. If the tool is unavailable or
key issuance returns HTTP 503, use the local steps above or
[verify a published sample offline](https://www.agentmiddleware.dev/proof/).
A separate local call cannot recover an interrupted hosted call. For that,
[check the original outcome](https://www.agentmiddleware.dev/demo-key/#check-call).

To use the hosted demo, skip `make quickstart` and step 1. [Get a demo
key](https://www.agentmiddleware.dev/demo-key/). In Bash, start in the
parent directory that contains `agent-middleware`. Paste the key when prompted.

```bash
cd agent-middleware/gateway
export API_URL=https://api.agentmiddleware.dev
export AMW_MCP_URL="$API_URL/mcp"
export AMW_TOOL=partner.echo
unset AMW_PERMIT_ID
read -rs -p "Demo API key: " AGENT_API_KEY </dev/tty
printf '\n'
export AGENT_API_KEY
```

Once you have a key and `partner.echo` is available, continue at step 2.
The demo tenant can issue a bounded permit for `partner.echo` automatically. The example sends a `message` to that tool.
The note count check applies only to the local server.

### 1. Provision a local key and issue a permit

Open a second terminal in the parent directory that contains
`agent-middleware`:

```bash
cd agent-middleware/gateway
export API_URL=http://127.0.0.1:8000
export AMW_MCP_URL="$API_URL/mcp"
export AMW_TOOL=partner.notes.write
PROVISION_JSON=$(curl -fsS -X POST "$API_URL/v1/dev-keys/self-provision" \
  -H "Content-Type: application/json" -d '{"agent_id": "quickstart"}')
AGENT_API_KEY=$(printf '%s' "$PROVISION_JSON" | python3 -c 'import json,sys; print(json.load(sys.stdin)["api_key"])')
export AGENT_API_KEY
```

Issue a permit for this wallet and key. It covers one note at 2 credits
and expires after 10 minutes. Use a separate request key to issue the
permit. The example generates its own key for the tool call.

```bash
PERMIT_BODY=$(printf '%s' "$PROVISION_JSON" | python3 -c '
import json, sys
from datetime import datetime, timedelta, timezone
agent = json.load(sys.stdin)
print(json.dumps({
    "issuer_wallet_id": agent["wallet_id"],
    "subject_wallet_id": agent["wallet_id"],
    "subject_key_id": agent["key_id"],
    "allowed_tools": ["partner.notes.write"],
    "scopes": ["tool:partner.notes.write:invoke", "billing:charge"],
    "max_credits": 2,
    "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
}))')
PERMIT_KEY=$(python3 -c 'import uuid; print(uuid.uuid4())')
AMW_PERMIT_ID=$(curl -fsS "$API_URL/v1/permits" \
  -H "X-API-Key: $AGENT_API_KEY" -H "Idempotency-Key: $PERMIT_KEY" \
  -H "Content-Type: application/json" -d "$PERMIT_BODY" \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["permit_id"])')
export AMW_PERMIT_ID
```

If issuance fails, repeat the `AMW_PERMIT_ID` command with the same
`PERMIT_KEY` and body. To write another note after a successful run,
repeat the whole permit block for a fresh allowance.

### 2. Call the tool and check the retry

The example authenticates with `X-API-Key` and sends `AMW_PERMIT_ID` in
`params._meta["io.agentmiddleware/permit_id"]`. Explicit permits require
a request key. Supply it as `Idempotency-Key` or
`params._meta["io.agentmiddleware/idempotency_key"]` and reuse it for
retries of the same operation. In your own client, persist that key before
issuing a call and reuse it across process restarts. Generate a new key for
each intentional repeat.

Ordinary callers need an explicit permit by default. The local
`make quickstart` process enables automatic issuance so that clients
with only header support can also use the
[`mcp.json` template](examples/mcp-client/mcp.json). Other deployments
must explicitly enable this behavior for the caller.

With automatic permits, identical writes from the same caller without a key
can share one receipt during a [short retry window](gateway/docs/failure-semantics.md#what-counts-as-a-key).
After that window, the same write can run and charge again. Supply a key for
read-only tools, calls requiring approval, or when the retry window is disabled.

Run the included client using the official MCP Python SDK:

```bash
uv run --with "mcp>=1.29,<2" python ../examples/mcp-client/call_with_retry.py
```

It prints `first receipt: rcpt-...` and `retry receipt: rcpt-...` with the
same receipt ID. The client checks for a successful receipt and matches
it to the supplied permit. On the local server, run
`wc -l data/dogfood_partner_notes.jsonl`. The count increases by one for
the pair of calls. Starting the script again creates a new request key.
If a reply is lost, check the receipt history before starting a new run.

### 3. Verify the receipt offline

Replace `rcpt-...` with the receipt ID printed by the client:

```bash
export RECEIPT_ID=rcpt-...
mkdir -p data/quickstart
curl -s "$API_URL/v1/receipts/$RECEIPT_ID/portable" -H "X-API-Key: $AGENT_API_KEY" \
  -o data/quickstart/receipt-bundle.json
curl -s "$API_URL/.well-known/trust-keys.json" -o data/quickstart/trust-keys.json

PYTHONPATH=../sdk/python/src uv run --with "cryptography>=50" --with "httpx>=0.27,<1" \
  python -m b2a_sdk.verify_cli \
  --bundle data/quickstart/receipt-bundle.json --keys data/quickstart/trust-keys.json
```

The public key request needs no credential, and the verifier does not import
the gateway. Edit one character inside `signing_input` in the saved bundle and
run the verifier again. It reports the receipt as tampered and exits with
status 1. A TypeScript verifier is in [`sdk/typescript/`](sdk/typescript/).

### Troubleshooting and more detail

If the startup banner does not appear, inspect `data/quickstart/server.log`
and check whether port 8000 is in use. The
[full local walkthrough](gateway/docs/quickstart.md) covers explicit permits,
budget caps, a denied overspend, and the audit chain; start at step 2 after
launching the server here. The [failure lab](gateway/docs/failure-lab.md)
covers lost responses, and the
[tool runbook](gateway/docs/partner-first-tool-runbook.md) shows how to put
your own MCP tool behind the gateway. Read the
[security limitations](gateway/SECURITY_LIMITATIONS.md) before relying on
this pattern for real actions.
