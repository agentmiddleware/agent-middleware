---
title: Calls and request keys
section: Concepts
order: 2
description: A Call carries a Permit and a stable Request key across retries.
---

# Calls and request keys

A Call invokes one governed MCP tool. Send its Request key in the `Idempotency-Key` header. Standard `POST /mcp` also accepts `params._meta["io.agentmiddleware/idempotency_key"]`. Supply an existing Permit in `params._meta["io.agentmiddleware/permit_id"]` unless the gateway creates one for your caller. The legacy `POST /mcp/messages` route accepts `idempotency_key` in `mcpContext`.

The caller mints the Request key: the agent or orchestrator chooses one key per logical operation and keeps it across retries. The gateway records a supplied key exactly as sent. A stable operation ID, such as an LLM tool call's `tool_call.id`, is a suitable key when it is stable for that operation, at most 128 characters, and has no control characters.

For a Call to `partner.echo`, the Request key identifies one logical operation. Keep both the key and the payload unchanged when retrying. For a finalized Call, a retry with the same key returns the original receipt instead of dispatching again.

On `POST /mcp`, changing the arguments for the same tool returns JSON-RPC `-32603`. Changing the tool can cause an earlier conflict during automatic Permit creation with code `-32003`. In both cases, match `error.message` against `idempotency_key_reused`. Stop and fix the caller. Retrying under a new key could dispatch a second action. See [Request key conflicts](/docs/errors/#request-key-conflicts) for the response on each route.

If the agent regenerates arguments for a retry and derives the key from them, a change to any field the key covers produces a different key, and the retry becomes a new request that can dispatch and charge again. A change confined to a field the helper excludes keeps the key but is rejected with `idempotency_key_reused`. A hash of the arguments is therefore a poor identity for a retry. Persist the key from the first attempt and resend the original payload. The [request keys guide](https://github.com/agentmiddleware/agent-middleware/blob/main/gateway/docs/concepts/request-keys.md) covers the optional argument-derived helper and its limits.

The gateway checks the Permit before charging. On the configured upstream MCP path, an accepted Request key can produce at most one gateway dispatch and one ledger debit. A Call still in progress can return an in progress response. An upstream timeout after dispatch can produce `delivery_uncertain`, which requires reconciliation.

Unkeyed mutating Calls on `POST /mcp` receive a derived key for a bounded suppression window. The effective window is the minimum of `MCP_UNKEYED_RETRY_WINDOW_SECONDS` (300 seconds by default) and the auto Permit TTL (120 seconds by default), so it is 120 seconds by default. After that window, an identical retry runs and bills again. Refunded pre-dispatch failures may run again within the window. If a derived key cannot be supplied, the mutating Call is refused. Explicit-permit Calls always require a key. Consequential Calls must send a persistent caller-owned [Request key](/docs/calls-and-request-keys/).

By default, a new key starts a separate request. The upstream tool must honor the forwarded key to avoid duplicate downstream effects.

## Optional intent ID

For upstream MCP tools, send the same optional `intent_id` on the original Call and all retries. Keep the Request key stable too. Local tools reject intent IDs.

- Standard `POST /mcp` uses `params._meta["io.agentmiddleware/intent_id"]`.
- Legacy `POST /mcp/messages` uses `params.mcpContext.intent_id`.
- REST `POST /mcp/tools/{id}/invoke` accepts `mcp_context.intent_id` or `mcpContext.intent_id`.

For the same wallet, Permit and request, that ID lets the gateway recognize the action even under a different Request key. It returns the prior Receipt when finalized or `idempotency_in_progress` while the Call is running. A different request with that intent ID in the same scope is refused.

If your client sends its own idempotency key to the downstream inside the tool arguments and mints a new one after a restart, the retry is a different request, so the gateway's duplicate check does not match it and the Call can dispatch and charge again. Derive the `intent_id` from the business operation, such as the invoice or order ID, and keep it across restarts: the retry is then refused with `intent_id_reused` before dispatch. The binding is per wallet and Permit, so a retry under a new Permit is not covered.

Read [Permits](/docs/permits/), [Receipts](/docs/receipts/), and [Limits](/docs/limits/) before relying on a Call for a consequential tool.
