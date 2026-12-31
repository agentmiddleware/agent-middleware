---
title: MCP client setup
section: Guides
order: 2
description: Connect an MCP client to the local standard MCP endpoint.
---

# MCP client setup

Run the local gateway from the [AMW repository](https://github.com/agentmiddleware/agent-middleware). It enables the standard `POST /mcp` endpoint on loopback. Provision a wallet scoped key by following the [gateway quickstart](https://github.com/agentmiddleware/agent-middleware/blob/main/gateway/docs/quickstart.md).

```bash
git clone https://github.com/agentmiddleware/agent-middleware
cd agent-middleware/gateway
make quickstart
```

In another terminal, register the local endpoint with Claude Code using the wallet key you provisioned:

```bash
claude mcp add --transport http agent-middleware \
  http://127.0.0.1:8000/mcp \
  --header 'X-API-Key: YOUR_WALLET_KEY'
```

The local quickstart and the demo tenant create a bounded Permit automatically for eligible callers. A bootstrap admin key has no wallet and cannot invoke a tool.

`POST /mcp` is enabled by default. Operators can disable it with `ENABLE_STANDARD_MCP_ENDPOINT=false`. Check for `mcp_endpoint` in `GET /v1/discover/tools` on a remote gateway. In the current source checkout, automatic Permit creation defaults to off outside the demo tenant and quickstart. Older hosted revisions can use different defaults. Confirm the setting with the operator. Unless the operator has enabled it for your caller, supply the Permit ID as shown in the [HTTP API example](/docs/http-api/).

Keep the `Idempotency-Key` header or `params._meta["io.agentmiddleware/idempotency_key"]` value stable across a retry. For a finalized Call, a retry with the same key and payload returns the original receipt instead of dispatching again. By default, a new key starts a separate request. See [Calls and request keys](/docs/calls-and-request-keys/).
