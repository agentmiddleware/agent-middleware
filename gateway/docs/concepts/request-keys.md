# Request keys

A request key names one action. At most one dispatch per request key. When the
full request is identical and the first call completed, a retry with the same
key returns the original receipt instead of dispatching again.

## Three scopes for refund retries

| Identifier | Scope and recovery |
|---|---|
| Invocation request key | One wallet in the governed MCP scope shared by REST and JSON-RPC. Save the key, tool, arguments, wallet and permit before sending. A retry needs the same request. Persist a separate key for permit issuance. |
| Optional caller `intent_id` | One wallet and permit for upstream MCP. It can link a retry under a different request key within that scope. It does not follow a replacement permit. |
| Signed `business_operation_id` | One approved installment within a principal and provider target. With signed intent enabled, the gateway enforces the binding across grants and wallets sharing its database. |

The SDK's `business_id` argument influences key generation only. A model can
change its tool-call ID on a fresh plan. Recover the persisted request from
the approved installment instead of deriving a new key from that call.
Keep provider idempotency separate. See the
[refund retry decision table](../refund-operation-contract.md#decide-what-to-do-next)
before changing a permit or acting on an unknown result.

## Optional caller intent_id

Supply an optional `intent_id` when a logical action must stay at most once
even if the agent retries under a new request key. Pass it as
`mcpContext.intent_id` (legacy `/mcp/messages` and REST invoke) or
`params._meta["io.agentmiddleware/intent_id"]` on standard `/mcp`. The value
follows the same rules as a request key: non-blank string, at most 128
characters, no control characters, recorded exactly as sent.

When `intent_id` is present on an upstream MCP tool, the gateway binds it to
`(wallet, permit)` on the durable dispatch attempt. A later call with the same
`intent_id` and the same request under a different key returns the prior
receipt when that prior call finished, or `idempotency_in_progress` while it
is still running. The same `intent_id` with a different request is refused
with `intent_id_reused`. Omitting `intent_id` leaves today's behavior
unchanged. Local tools refuse a supplied `intent_id` with
`intent_id_unsupported_for_backend` rather than accepting an unenforced
binding. This does not replace the request key, and it does not fingerprint
every identical tool and arguments pair by default.

### When your own key travels in the arguments

The upstream duplicate guard (`MCP_UPSTREAM_DUPLICATE_GUARD=auto` by default)
refuses a new request key only when the permit, the tool and the request hash
match an earlier attempt, and the request hash covers every argument. If your
client also sends its own idempotency key to the downstream inside the tool
arguments, as a payment API's key often is, and mints a new one after a
restart, the retry is a different request. The guard does not match it, and
the gateway dispatches and charges again.

Send an `intent_id` derived from the business operation, such as the invoice or
order ID, never from the attempt, and keep it across restarts. The retry then
carries the same `intent_id` with a different request and is refused with
`intent_id_reused` before dispatch, with no second debit. Better still, derive
the argument key from the business operation as well: the retry is then the
same request, and the gateway returns the prior receipt instead of a refusal.
The binding is per wallet and permit, so a retry under a new permit is not
covered. `tests/test_caller_intent_id.py` measures both outcomes
(`test_restart_with_new_argument_key_dispatches_again_without_intent` and
`test_restart_with_new_argument_key_is_refused_under_same_intent`).

Use a stable key when a response may be lost. A request key does not prove that
a remote tool ran exactly once. If delivery is uncertain, reconcile the remote
action before deciding what to do next.

## Key ownership for agent retries

The caller or orchestrator mints one key for each **logical operation** and
keeps it across retries. An LLM tool call's `tool_call.id` is a suitable key
when it is stable for that operation, is at most 128 characters, and has no
control characters. Pass it as `idempotency_key` to the
Python SDK, or as `key` to its synchronous `call` wrapper. Do not mint the key
by hashing the arguments: two intentional tool calls can have identical
arguments and still be different operations. Use a distinct key for each.

Keep the key, tool, full arguments, wallet, and permit stable across a retry.
Once the first call has completed, a retry with the same key returns the original receipt instead of dispatching again.
While it is still running, the gateway can return `idempotency_in_progress`.

Treat `idempotency_key_reused` as a terminal conflict. Stop and fix the
caller. A fresh key starts a new request. Check the JSON-RPC
`error.message` or the REST error body because other failures share these codes.

- Changing the arguments for the same tool returns JSON-RPC `-32603` on
  `POST /mcp` and legacy `POST /mcp/messages`.
- Changing the tool on `POST /mcp` can conflict earlier during automatic
  Permit creation. That conflict returns JSON-RPC `-32003`.
- REST `POST /mcp/tools/{id}/invoke` and billing charge return HTTP 409 with
  `detail.error` set to `idempotency_key_reused`. Permit creation returns
  HTTP 409 with `detail` set to that string.

When the caller supplies no key to a mutating tool, standard `/mcp` and the
legacy `/mcp/messages` demo auto-permit path derive an `mcp-retry-` key from
wallet, API key, verified enterprise principal, tool, and canonical arguments.
An identical retry within the effective retry window of the first call
replays its receipt. The effective window is the smaller of
`MCP_UNKEYED_RETRY_WINDOW_SECONDS` (default 300) and the auto-permit TTL
(`STANDARD_MCP_PERMIT_TTL_SECONDS`, default 120; demo tenants are capped
lower by `DEMO_AUTO_PERMIT_TTL_SECONDS`), so with default settings it is
120 seconds. A retry after the effective window is a new call: it runs and
bills again. Send your own key if retries can arrive later than that; the window slides from that first call,
so a retry across a clock bucket edge still replays. If the stored result is
a refunded pre-dispatch failure (nothing reached the tool), the retry runs
again instead. Tools registered `read_only` get no derived key.
Identical deliberate calls inside one window collapse into one, so send your
own key when that matters. To rule out the late-retry second charge for a
tool, list its `name` exactly as `tools/list` returns it in
`MCP_IDEMPOTENCY_KEY_REQUIRED_TOOLS` (comma-separated; `*` lists every
upstream-backed tool). An unkeyed call that would otherwise get a derived key
is then refused. This covers `POST /mcp`, and the demo auto-permit path on
`/mcp/messages` and `POST /mcp/tools/{service_id}/invoke`. In multi-tool mode the name is
`<prefix>.<sha256 of the upstream tool name>`, not the prefix. A name that
matches no tool has no effect; the gateway logs
`mcp_idempotency_key_required_tools_unmatched` for it at startup. Empty by
default. The gateway never mints a random per-call key:
an unkeyed call that gets no derived key (a `read_only` tool, a window of
`0`, a tool listed in `MCP_IDEMPOTENCY_KEY_REQUIRED_TOOLS`, or an enterprise
bearer that fails verification) is refused with
`-32003 idempotency_key_required` before any permit, dispatch, or charge. The SDK's `invoke_tool`
requires a key; its `"auto"` option derives one from arguments and is
unsuitable when distinct calls can have the same arguments.

## Optional argument-derived helper

| Python | TypeScript | CLI |
|---|---|---|
| Available | Coming | Coming |

The Agent Middleware (AMW) Python helper derives a key from the tool, selected
arguments, an optional business ID, and an optional scope. The output starts
with `amwk1_` and is 58 characters long. Install the SDK from this checkout as
shown in the
[Python SDK guide](https://github.com/agentmiddleware/agent-middleware/blob/main/sdk/python/README.md).
Use this helper only when your operation rules make that combination identify
one action. For LLM tool calls, pass the stable `tool_call.id` instead.

```python
from amw import request_key

args = {"order_id": "A1", "amount": "12.00"}
key = request_key("partner.refund", args, business_id="A1")
```

`AgentMiddlewareClient` currently calls governed tools with `invoke_tool`.
Pass the key explicitly, or ask that method to derive it:

```python
result = await client.invoke_tool(
    "partner.refund",
    args,
    wallet_id=wallet_id,
    permit_id=permit_id,
    idempotency_key=key,
)

result = await client.invoke_tool(
    "partner.refund",
    args,
    wallet_id=wallet_id,
    permit_id=permit_id,
    idempotency_key="auto",
    business_id="A1",
)
```

The examples assume that `client`, `wallet_id`, and `permit_id` have already
been set up for the governed tool. Both calls above use the same derived key;
two separate calls with the same inputs would also share it.

## Retry after a timeout

Keep the key and the full arguments when retrying after a lost response. If the
first call completed, the retry returns its stored receipt ID. The
[local demo](https://github.com/agentmiddleware/agent-middleware/blob/main/QUICKSTART.md)
prints `first receipt` and `retry receipt` with the same ID for this case.
Here `tool_call` is the original call object retained by the orchestrator.

```python
args = {"order_id": "A1", "amount": "12.00"}
key = tool_call.id  # Keep this operation ID when retrying.

first = await client.invoke_tool(
    "partner.refund",
    args,
    wallet_id=wallet_id,
    permit_id=permit_id,
    idempotency_key=key,
)
retry = await client.invoke_tool(
    "partner.refund",
    args,
    wallet_id=wallet_id,
    permit_id=permit_id,
    idempotency_key=key,
)
assert first.receipt.receipt_id == retry.receipt.receipt_id
```

If the response is `idempotency_in_progress`, wait and retry with the same key
and arguments. If it is `delivery_uncertain`, check the remote action before
considering another dispatch.

## Refund by order ID

Use a business ID that identifies this particular action. An order ID works
when the rule is one refund per order. If two separate refunds for the same
order are valid, give each refund its own business ID.

```python
request_key(
    "partner.refund",
    {"order_id": "A1", "amount": "12.00", "currency": "USD"},
    business_id="A1",
)
```

## See what the helper dropped

`explain` returns the key plus the argument paths used and dropped. Known
fields that change on each try are dropped by default. The helper also warns
with `unstable_field` when it drops one.

```python
info = request_key.explain(
    "partner.refund",
    {"order_id": "A1", "amount": "12.00", "requested_at": "2026-10-21T09:00:00Z"},
    business_id="A1",
)
print(info.key)
print(info.used_fields)
print(info.dropped_fields)  # includes requested_at
```

**Exclusion changes only key generation.** The gateway compares the full
arguments sent with each call. If `requested_at` changes between calls but the
key stays the same, the gateway returns `idempotency_key_reused`. Keep the
actual arguments identical for a retry.

## What goes into the key

| Input | Default |
|---|---|
| Tool name | Included |
| Business arguments such as amount, currency, and recipient | Included |
| `business_id` | Included when supplied |
| `scope` | Included when supplied |
| `timestamp`, `ts`, `requested_at`, `now`, `nonce`, `request_id`, `trace_id`, `attempt` | Dropped |
| `note`, `reason`, `memo`, `permit_id` | Dropped |

Use `include=["note"]` to keep a field that the helper would normally drop,
or `exclude=["custom_time"]` to drop another field. The lists accept argument
field paths. Choose one list per call. Inspect `explain` whenever you change
these rules. A path through an array applies to every item. Escape a literal
dot or backslash in a field name with a backslash. Changing these rules changes
future keys for the same input.

The [version 1 specification and vectors](https://github.com/agentmiddleware/agent-middleware/tree/main/spec/request-key-v1)
pin the canonical JSON and SHA 256 derivation. The prefix identifies this
version. The helper rejects NaN and Infinity. It warns with `float_argument`
for included floats because decimal values can shift between tries.

## When a key is reused for another action

If an included argument changes, the helper makes a different key. If a caller
reuses an old key with changed arguments, the
gateway returns `idempotency_key_reused`. This also happens when only an
excluded argument changes, because the gateway still checks the full request.
The billing and MCP REST invoke routes use HTTP 409 for this code. JSON RPC
calls report it in their protocol error response.

`idempotency_key_conflict` means that the key in the header differs from the
key in the request body. It is a reason under `invalid_idempotency_key`, not
the code for changed action arguments.

| Code | Message | What to do |
|---|---|---|
| `idempotency_key_reused` | This request key was already used for a different action. | For a new action, make a new key. For a retry, send the same arguments as the first time. |
| `idempotency_key_conflict` | You sent two different request keys in one call. | Send the key in one place, or the same key in both. |
| `idempotency_key_too_long` | This request key is too long. | Use 128 characters or fewer. Keys from the helper always fit. |
| `idempotency_in_progress` | The first try with this key is still running. | Wait a moment and try again with the same key. |
| `unstable_field` | This field changes on every try, so we left it out of the key: `{field}`. | Nothing to do. To keep it, add it to `include`. |
| `float_argument` | Decimal numbers can change slightly between tries. | Send amounts as text, like `"12.00"`. |

## Common mistakes

1. A custom time or random ID can create a new key on every retry. Add it to
   `exclude` and inspect `explain`. Resend identical full arguments to the
   gateway.
2. A model can rewrite a note on retry. Excluding `note` keeps the helper key
   stable, but a changed note in the request still gets
   `idempotency_key_reused`.
3. Use text such as `"12.00"` or integer minor units for amounts. Avoid floats.
4. Two intentional actions with the same tool and arguments need distinct
   caller-owned keys, such as their separate `tool_call.id` values. If you use
   the helper for a different workflow, provide a distinct business ID.
5. Changing `include` or `exclude` changes the derived key. Keep the rule
   stable for retries.
6. The helper handles JSON field order and spacing. Do not hash a hand made
   JSON string.
7. A key is a hash, but avoid logging raw arguments beside it, especially if
   the arguments contain secrets.
8. A stable key does not guarantee a remote effect happened exactly once.
   `delivery_uncertain` still needs reconciliation.

## Tool contract declarations

The tool registry allows operators to declare per-tool contract metadata when
registering tools with `register_local` or `register_upstream`:

- `honors_idempotency_key`: Optional boolean. `True` indicates that the tool
  accepts and honors forwarded request keys. `False` indicates that it does not.
  When absent or `None`, the status is unknown (never assumed `True`).
- `status_endpoint`: Optional non-empty string. Declares that the tool has an
  upstream status lookup endpoint for reconciliation. Default is `None`.

These contract fields are strictly operator declarations. The gateway never
derives them from upstream MCP annotations such as `idempotentHint`, which
untrusted remote servers could manipulate.

At prepare time the gateway snapshots the declared contract onto each upstream
dispatch attempt. When known, receipts carry additive signed fields
`upstream_honors_idempotency_key` and `upstream_status_check_supported` (Preview;
see Linear SEL-863). Unknown values are omitted; the gateway never invents
`True` for an undeclared honors flag. A forwarded key still does not make a
remote effect once-only unless `honors_idempotency_key` is declared `True`.

Gateway use of the snapshot (Preview):

- When `honors_idempotency_key` is `False`, cross-key duplicate detection for
  that tool escalates soft global modes (`off` / `log`) to `enforce`, so a
  second debit under a new key is refused even if `MCP_UPSTREAM_DUPLICATE_GUARD`
  is `log`. Explicit `protect_pending` and `enforce` are unchanged.
  Tools with unknown or `True` keep the global mode. Per-tool overrides take
  precedence. The default `auto` mode is resolved after that check and still
  uses the read-only classification: `auto` plus `honors_idempotency_key=False`
  on a `read_only` tool stays `log`, while the same honors flag on a
  non-read-only tool under `auto` becomes `enforce`.
- When `status_endpoint` is declared and a status lookup is registered for the
  attempt's upstream origin, the reconciler prefers that lookup path. The
  declaration alone does not open a network call; without a registered lookup
  it stays non-magical.

## Bring your own key

You may send a key you made yourself. It must be a nonblank string of at most
128 characters with no control characters. The gateway records it exactly as
sent and does not trim or normalize it. Keep it and the full request stable
across retries. The Python SDK strips leading and trailing whitespace from a
supplied key before sending it.

The Python SDK and the [specification](https://github.com/agentmiddleware/agent-middleware/tree/main/spec/request-key-v1)
are covered by:

Apache 2.0 (gateway is Fair Source, FSL-1.1)

See [licensing](https://github.com/agentmiddleware/agent-middleware/blob/main/LICENSING.md).
