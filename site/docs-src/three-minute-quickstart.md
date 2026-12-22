---
title: Three minute quickstart
section: Start
order: 2
description: Try the hosted demo when available or verify a published sample Receipt offline.
---

# Three minute quickstart

The hosted demo requires `partner.echo`, Python 3.10 or later and `git`. When the tool is available, you can make one Call, retry it with the same Request key and check its Receipt.

If the tool is missing or key issuance returns HTTP 503, stop here. Do not request a replacement key. [Verify a published sample offline](https://www.agentmiddleware.dev/proof/) or [run a local demo](/docs/run-locally/) without a hosted key. The sample is a separate historical call.

If you already started a call, [check its outcome](/demo-key/#check-call) using the original wallet, permit and Request key. A replacement key creates a separate wallet.

## Get a demo key

Get a free demo key with the button on [the demo key page](https://www.agentmiddleware.dev/demo-key/) or run:

```bash
curl -fsS -X POST https://api.agentmiddleware.dev/v1/demo/keys
```

Continue only if the response includes both `api_key` and `wallet_id`. Save them together. Never paste the key into an issue or chat.

## Run the example

Replace `YOUR_DEMO_KEY` and `YOUR_WALLET_ID` with the values you saved:

```bash
git clone https://github.com/agentmiddleware/amw-demo.git
cd amw-demo
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
export AMW_API_KEY='YOUR_DEMO_KEY'
export AMW_WALLET_ID='YOUR_WALLET_ID'
python examples/permit_echo_retry.py
```

## What success looks like

Look for the same Receipt ID twice. The example retries the completed Call with the same Request key and arguments, then verifies the Receipt offline. Running the script again generates a new Request key and starts a new action.

Read [Receipts](/docs/receipts/) for what that verification establishes.

Ready to test your own workflow? [Bring one tool to the Preview](/pilot/#brief). Start with one staging MCP tool and what goes wrong when the agent retries. If you know how you check whether it ran, include that too. Use only synthetic or redacted examples.

For the gateway checkout and local server, see [Run locally](/docs/run-locally/).
