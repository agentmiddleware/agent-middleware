---
title: Errors
section: Reference
order: 2
description: Read governed Call errors without mistaking an uncertain result for a safe retry.
---

# Errors

## Request key conflicts

Treat `idempotency_key_reused` as a terminal conflict. Match `error.message` in JSON-RPC or `detail.error` in REST. Other failures share the same numeric codes. Stop and fix the caller. A fresh key starts a new request and could cause a second charge.

| Route | What changed | Response |
| --- | --- | --- |
| `POST /mcp` | Arguments for the same tool | JSON-RPC `-32603` |
| `POST /mcp` | Tool during automatic Permit creation | JSON-RPC `-32003` |
| `POST /mcp/messages` | Arguments for the same tool | JSON-RPC `-32603` |
| `POST /mcp/tools/{id}/invoke` | Arguments for the same tool | HTTP 409 with `{"detail":{"error":"idempotency_key_reused"}}` |

## Other outcomes

Read the JSON-RPC `error.code`, `error.message`, and any `error.data.receipt` from `POST /mcp/messages`. An HTTP route instead returns its status and a `detail` body. The [Python SDK](/docs/python-sdk/) maps common responses to typed exceptions.

| JSON-RPC code | HTTP status | Meaning |
| --- | --- | --- |
| `-32602` | Varies by route | Invalid parameters, including an invalid Request key. |
| `-32003` | Varies by route | Permit, wallet, or policy denial. |
| `-32004` | Varies by route | Insufficient funds. |
| `-32005` | 504 for `delivery_uncertain` | Also used for `idempotency_in_progress`. Read the message and Receipt outcome. |
| `-32006` | 502 | Upstream `response_rejected` (charged) or upstream `failed_refunded` (refunded). A failing local tool also uses this JSON-RPC code (REST stays 500) and carries a `failed_refunded` receipt ID. Read the receipt ID outcome. |
| `-32603` | 500 | `failed_unrefunded`: execution failed and the refund failed. Reconcile the receipt ID before any retry. |
| `-32007` | 500 | Effects were committed but a terminal record could not be written. Manual review is required. |

`delivery_uncertain` is charged and never redispatched. The legacy `POST /mcp/messages` route returns JSON-RPC `-32005` and the REST invoke route returns HTTP 504. On `POST /mcp`, look for `result.isError` and `result._meta.outcome` with the Receipt in `result.receipt`. Reconcile with the upstream before taking further action.

A `failed_refunded` Receipt records zero net AMW credits. With `upstream_returned_error`, the tool may have completed the action before reporting the error. Stop automatic retries. Reconcile the original operation with the provider. A replacement requires authorization and authoritative evidence that the original had no effect and cannot complete later. If the evidence is missing, refer the case for review. See [replacement controls](/docs/pilot-operations/).

Save a JSON-RPC response as `response.json` and inspect the fields that are present:

```bash
python3 - <<'PY'
import json

with open('response.json', encoding='utf-8') as file:
    response = json.load(file)
if 'error' in response:
    error = response['error']
    print(error.get('code'), error.get('message'))
    print((error.get('data') or {}).get('receipt'))
else:
    result = response.get('result') or {}
    print(result.get('isError'), (result.get('_meta') or {}).get('outcome'))
    print(result.get('receipt'))
PY
```

For a finalized Call, a retry with the same key returns the original receipt instead of dispatching again. Do not infer that an upstream action failed from a timeout. See [Calls and request keys](/docs/calls-and-request-keys/), [standard MCP handling](https://github.com/agentmiddleware/agent-middleware/blob/main/gateway/app/routers/mcp_standard.py), and [failure semantics](https://github.com/agentmiddleware/agent-middleware/blob/main/gateway/docs/failure-semantics.md).
