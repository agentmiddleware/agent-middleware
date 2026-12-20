---
title: HTTP API
section: Reference
order: 1
description: Find the live API contract and invoke a governed MCP tool.
---

# HTTP API

Read `GET /openapi.json` on your gateway for its current HTTP contract. Send your wallet key in `X-API-Key` to `GET /v1/discover/tools`. Look for `mcp_endpoint` and choose a tool and its argument schema. The standard endpoint is `POST /mcp`. The deprecated `POST /mcp/messages` and REST invoke routes remain available for existing clients.

Create a [Permit](/docs/permits/) with `POST /v1/permits` and its own `Idempotency-Key` header. The following Call uses a separate Request key. The gateway reads the wallet from your API key and the Permit ID from `params._meta`.

Set `AMW_API_KEY` to your wallet key. Replace the API URL, Request key, tool name, arguments and Permit ID before running the command.

```bash
API_URL='YOUR_API_URL'
curl -sS -X POST "$API_URL/mcp" \
  -H 'Accept: application/json, text/event-stream' \
  -H 'Content-Type: application/json' \
  -H "X-API-Key: $AMW_API_KEY" \
  -H 'Idempotency-Key: YOUR_REQUEST_KEY' \
  -d '{"jsonrpc":"2.0","id":"YOUR_REQUEST_KEY","method":"tools/call","params":{"name":"YOUR_TOOL_NAME","arguments":{},"_meta":{"io.agentmiddleware/permit_id":"YOUR_PERMIT_ID"}}}'
```

Check for `error` and `result.isError` even on HTTP 200. Read `result.receipt` for the signed outcome. If delivery is uncertain, [reconcile with the upstream](/docs/errors/) before taking further action. For a finalized Call, a retry with the same key and payload returns the original receipt instead of dispatching again. By default, a new key starts a separate request.

Use `GET /v1/receipts/{receipt_id}/portable` to export an authorized Receipt. Its public verification keys are at `GET /.well-known/trust-keys.json` without a credential. See the [gateway routes](https://github.com/agentmiddleware/agent-middleware/tree/main/gateway/app/routers), the [Python SDK](/docs/python-sdk/), and the [AMW site](https://www.agentmiddleware.dev/).
