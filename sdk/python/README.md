# AMW (Agent Middleware) Python SDK

Typed async client for AMW, also called Agent Middleware and Agent Middleware API: a gateway in front of an MCP tool. AMW is not the middleware feature in LangChain or Microsoft Agent Framework.

A permit limits the tool, budget and expiry. A request key you supply makes a retry return the original receipt instead of dispatching again. Receipts are signed and can be verified offline with the `verify` extra. Docs: https://www.agentmiddleware.dev/docs/python-sdk/

The `amw-sdk` distribution is published on PyPI. Tags matching `python-v*`
trigger the PyPI release workflow.

Version 0.5.0 can report a verification mismatch for a signed receipt
whose stored `created_at` lacks a timezone. The 0.6.1 source includes
the timestamp fix. Keep verification enabled.

## Installation

For the supported evaluation, integration, security, and pilot paths, start
with the repository [documentation guide](https://github.com/agentmiddleware/agent-middleware/blob/main/gateway/docs/README.md).

### From PyPI

Choose the base package or an extra:

```bash
pip install amw-sdk
pip install "amw-sdk[verify]"
pip install "amw-sdk[mcp]"
```

### From a checkout (for development)

Install the version in this checkout:

```bash
python -m pip install -e ./sdk/python
```

Add offline receipt verification when you need it:

```bash
python -m pip install -e './sdk/python[verify]'
```

The legacy MCP server uses `python -m b2a_sdk.mcp serve`. Add its dependency
when you need that command.
The extra pins `mcp` below 2.x, which renamed the class the server imports:

```bash
python -m pip install -e './sdk/python[mcp]'
```

`mcp serve` sends each tool call through the gateway's standard `POST /mcp`
`tools/call` flow. Each tool advertises the gateway's own `inputSchema`, so call
it with the tool's arguments directly, for example `{"text": "hi"}` for
`partner.notes.write`. The bridge forwards them unchanged and the gateway
validates them. Set `B2A_API_URL` to a trusted gateway (HTTPS outside local
development). The bridge sends your wallet-scoped `B2A_API_KEY` to that
gateway for both catalog discovery and invocation. It never follows redirects.
The `list` and `generate` commands also use this key for the configured gateway.
When you override `--api-url` to inspect a different gateway these two commands
remain anonymous. Set both environment variables to select another wallet
and gateway together.

Ordinary callers need an issued permit by default. Pass the permit ID and
a stable request key through the MCP client's request metadata. For example,
with an initialized Python MCP session, an issued permit and a saved request key:

```python
result = await session.call_tool(
    "partner.notes.write",
    {"text": "hi"},
    meta={
        "io.agentmiddleware/permit_id": permit_id,
        "io.agentmiddleware/idempotency_key": request_key,
    },
)
```

The bridge forwards the permit in `params._meta` and the key verbatim in
`Idempotency-Key`. Both stay separate from the tool arguments. Use printable
ASCII of at most 128 characters without surrounding whitespace. A missing key on
an explicit permit, or a blank or non-string permit received by the bridge,
stops the request locally. Supply a nonempty string. Some clients omit null
metadata entirely, which the gateway sees as a missing permit.
Reuse the same key, permit and arguments to retrieve a completed call's receipt
without dispatching again. See the
[quickstart](https://github.com/agentmiddleware/agent-middleware/blob/main/QUICKSTART.md)
for issuance.

Only the demo tenant and callers with automatic issuance enabled may omit
the permit. Unkeyed calls can be refused or deduplicated for a limited window.
After that window a repeat can incur a new charge. Always keep the request key
for consequential calls.

### Historical release

Version `0.4.0` was released under
[`python-sdk-v0.4.0`](https://github.com/agentmiddleware/agent-middleware-api/releases/tag/python-sdk-v0.4.0)
with the
[`b2a_sdk-0.4.0-py3-none-any.whl`](https://github.com/agentmiddleware/agent-middleware-api/releases/download/python-sdk-v0.4.0/b2a_sdk-0.4.0-py3-none-any.whl)
wheel.

The linked 0.4.0 wheel predates the `amw` import and CLI. Install this checkout
to run the examples below.

`httpx` is the only runtime dependency. Offline receipt verification
additionally needs `cryptography`, kept behind the `verify` extra.

### Migrating from b2a-sdk

`b2a-sdk` was never published to PyPI. If you installed it locally or from the
0.4.0 wheel, remove it before installing `amw-sdk`, then install from PyPI:

```bash
pip uninstall b2a-sdk
pip install amw-sdk
# or, from a repository checkout:
pip install ./sdk/python
```

Your `b2a_sdk` imports remain unchanged.

## Preview and reconcile a governed call

With the client and gateway from this checkout, use `preflight_tool()`
before a call on an explicit permit. The async `AgentMiddlewareClient`
and blocking `SyncAgentMiddlewareClient` accept the same arguments.
Pass the same tool name, arguments, `wallet_id`, `permit_id`, and
`idempotency_key` as `invoke_tool()`. Both methods encode the key as UTF-8
in the HTTP header and preserve the original text without Unicode normalization.
The limit is 128 characters. Both methods reject keys with leading or trailing
whitespace before sending a request. The same rule applies to
`Client.call()`, `call_mcp_tool()` and `mcp.invoke_service()`. If you relied
on automatic trimming, pass the exact key your first call sent.
If the operator requires a signed intent, pass the same grant in `intent=`
to both calls.

Check `preview["decision"]` for `would_dispatch`, `replay`,
`in_progress`, `approval_required` or `deny`. Check `preview["reason_code"]`
for the cause. This estimate reserves no credits or authority. It makes
no request to the provider. A real call checks admission again.

`invoke_tool()` requests diagnostics. Read `result.diagnostics` on success
or `error.payload["error"]["data"]["diagnostics"]` for a gateway refusal
when available. Older gateways can omit this snapshot. It reflects the
current wallet, permit and duplicate guard, including on replay.
Use `get_invocation_audit(result.receipt.receipt_id)` with the original
credential for the receipt's verification and ledger checks. Repeated
acknowledgements of the same dispatch ID identify one claimed send.
Only provider evidence can confirm the external effect.

For an [outcome-enabled permit](https://github.com/agentmiddleware/agent-middleware/blob/main/gateway/docs/outcome-pilot.md), supply
`business_operation_id` and `outcome_contract` when creating a single-tool
permit. Use `get_outcome(receipt_id)` or select an earlier revision with
`sequence=`. Use `submit_evidence(receipt_id, evidence)` to submit a
contract-bound observation. Both methods return dictionaries.
`amw.verify_outcome(outcome, portable_receipt, trusted_keys)` verifies the
gateway signatures and receipt linkage offline. Inspect
`result.claims["observation_trust"]` after checking `result.ok`.
The [wallet log guide](https://github.com/agentmiddleware/agent-middleware/blob/main/gateway/docs/TRANSPARENCY.md) covers independent
witness verification with `b2a-verify-receipt --log`.

## Short tool call

`Client.call(tool, args, key=None, permit_id=None, wallet_id=None)` is a
blocking call through the existing governed MCP route. The gateway requires a
wallet and an existing permit. Supply their IDs in `call()` or when creating
`Client`. An API key alone does not provide either ID.

```python
from amw import Client

with Client(
    "YOUR_DEMO_KEY",
    base_url="https://your-gateway.example.com",
) as client:
    receipt = client.call(
        "partner.echo",
        {"message": "hi"},
        key="order-123",
        permit_id="YOUR_PERMIT_ID",
        wallet_id="YOUR_WALLET_ID",
    )
    result = receipt.verify()
    assert result.ok
```

`call()` returns a `Receipt` with `.id`, `.request_key`, and `.raw`. It also
reads the authorized portable receipt and the gateway's published trust keys.
`verify()` uses those held documents offline and returns a
`VerificationResult`. If either read fails, `call()` still returns the receipt.
You can later pass both documents as `receipt.verify(bundle=bundle, keys=keys)`.
When `result.ok`, read authenticated fields from `result.claims`. For
independent issuer assurance, supply keys obtained from a source you trust.

When `key` is omitted, `call()` uses `request_key(tool, args)` and exposes the
result as `receipt.request_key` and `client.last_request_key`. The client sets
`last_request_key` before dispatch. Keep the key because
a retry with the same key returns the original receipt instead of dispatching again.
The request key is client metadata and is not a field in the signed receipt JSON.
For distinct LLM tool calls, pass each stable `tool_call.id` as `key`; the
argument-derived default can give separate calls with identical arguments
the same key.

## Typed actions for consequential tools

For payments, refunds, outbound messages, and deletes, use the typed-action
path when authority must bind the exact payload. `ActionToolBinding` and
`action_payload_hash` compute the gateway-compatible digest.
`create_action_permit(ActionPermitRequest(...), idempotency_key=...)` requests
the bound permit, and `invoke_action(binding, arguments, wallet_id=...,
permit=..., idempotency_key=...)` checks the payload locally before invoking.
The gateway rechecks it at call time. Both async and synchronous clients
support these methods. Tool permits remain suitable for reusable tool and
budget authority when the arguments may vary within that authority.

AMW is a Preview, and the gateway is Fair Source, FSL-1.1-ALv2.
Live action-permit issuance remains frozen; the normal application does not
mount `/v1/action-permits`. Start with the
[typed-action guide](https://github.com/agentmiddleware/agent-middleware/blob/main/gateway/docs/concepts/typed-actions.md) and
[runnable fixture](https://github.com/agentmiddleware/agent-middleware/blob/main/examples/typed-action/README.md), which creates its
records locally and demonstrates a retry returning the original receipt ID.
The remote effect is deduplicated only if the tool honors the forwarded key.
The gateway does not yet verify signed agent origin before permit evaluation.

## Governed tool call

```python
import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from amw import AgentMiddlewareClient, PermitRequest


async def main() -> None:
    async with AgentMiddlewareClient(
        api_key="agt-your-api-key",
        base_url="https://your-gateway.example.com",
    ) as client:
        tools = await client.discover_tools()
        tool = next(item for item in tools if item.name == "partner.search")

        permit = await client.create_permit(
            PermitRequest(
                issuer_wallet_id="agt-wallet",
                subject_wallet_id="agt-wallet",
                subject_key_id="key-runtime",
                scopes=[f"tool:{tool.name}:invoke", "billing:charge"],
                allowed_tools=[tool.name],
                max_credits=Decimal("25"),
                expires_at=datetime.now(timezone.utc) + timedelta(minutes=30),
            ),
            idempotency_key="permit-run-001",
        )

        invocation = await client.invoke_tool(
            tool.name,
            {"query": "quarterly risk"},
            wallet_id="agt-wallet",
            permit_id=permit.permit_id,
            idempotency_key="invoke-run-001",
        )

        verification = await client.verify_receipt(invocation.receipt.receipt_id)
        evidence = await client.get_evidence(invocation.receipt.receipt_id)
        assert verification.valid and evidence.valid


asyncio.run(main())
```

Callers must provide nonblank idempotency keys when creating permits and
invoking tools. Reusing a key with a different request raises
`IdempotencyConflictError`.

For governed LLM tool calls, the caller or orchestrator should pass a stable
logical operation ID, such as `tool_call.id`, as `idempotency_key`. Keep that
ID and the full request unchanged for retries. `request_key(...)` and
`idempotency_key="auto"` derive keys from arguments;
use them only when those inputs uniquely identify one intended action.
`request_key.explain(...)` shows which fields the helper uses or drops. See
the [request keys guide](https://github.com/agentmiddleware/agent-middleware/blob/main/gateway/docs/concepts/request-keys.md) for
gateway retry behavior and error shapes.

### Recover the same request key after a restart

`request_key.for_operation()` requires `amw-sdk` 0.6.1 or later. If that
version is not on PyPI yet, install it from a checkout of this source.

For a new operation, take the principal and provider target from trusted
configuration and allocate one durable `business_operation_id` per action.
Keep those three values in your workflow record before sending. A restarted
worker can derive the same key without asking a model to reproduce the
arguments.

```python
from amw import request_key

key = request_key.for_operation(
    principal=principal,
    provider_target=provider_target,
    business_operation_id=business_operation_id,
)
```

Pass `idempotency_key=key` to both `preflight_tool()` and `invoke_tool()`.
Retry with the original tool, arguments, wallet, permit and key. Changing the
arguments leaves this key unchanged so the gateway can detect a conflict.
Keep the original key for operations already in flight, even if another
method generated it.

A request key grants no authority. For protection across wallets or
replacement permits, configure the
[signed intent pilot](https://github.com/agentmiddleware/agent-middleware/blob/main/gateway/docs/intent-pilot.md)
on every tool alias in the same deployment. Bind the same operation ID into
the permit and signed grant and pass the grant via `intent=`. If delivery is
uncertain, reconcile the original attempt before considering another
dispatch.

### Client and server feature matrix

| Capability | `amw-sdk` 0.6.1 | `amw-sdk` 0.5.0 | Gateway default |
| --- | --- | --- | --- |
| Governed invoke, permits, receipts, offline verify | Yes | Yes, with the `created_at` verification issue noted above | On |
| `preflight_tool` | Yes | No | On |
| `request_key.for_operation` | Yes | No | Not applicable, computed locally |
| `intent=` sent as `X-AMW-Intent` | Yes | No | Off until `MCP_INTENT_POLICIES` is set |
| `get_outcome` / `submit_evidence` | Yes | No | Off until `OUTCOMES_ENABLED` and `OUTCOME_TOOLS` are set |
| `create_action_permit` / `invoke_action` | Yes, client helpers only | No | Live issuance frozen |

When outcome routes are disabled, the client raises `APIError` with
`outcomes_disabled` (HTTP 404). That response means the pilot is off.
A missing receipt is reported separately as `receipt_not_found`. Send a
complete `amw-evidence-v0.1` body to `submit_evidence`, because the gateway
validates the body before it checks whether the pilot is on. The presence of
a client helper does not mean that typed issuance, signed intents or outcomes
are enabled on the gateway you call.

The client defaults to `http://localhost:8000`, never a hosted server.
Pass `base_url` explicitly for any other deployment.

## Synchronous use

`AgentMiddlewareClient` is async-only. Pilot scripts with plain blocking
code can use `SyncAgentMiddlewareClient`, which covers the same
discover, permit, invoke, receipt, and evidence calls with no event loop
of their own:

```python
from amw import PermitRequest, SyncAgentMiddlewareClient

with SyncAgentMiddlewareClient(
    api_key="agt-your-api-key",
    base_url="https://your-gateway.example.com",
) as client:
    tools = client.discover_tools()
    permit = client.create_permit(PermitRequest(...), idempotency_key="permit-run-001")
    invocation = client.invoke_tool(
        "partner.search",
        {"query": "quarterly risk"},
        wallet_id="agt-wallet",
        permit_id=permit.permit_id,
        idempotency_key="invoke-run-001",
    )
    assert client.verify_receipt(invocation.receipt.receipt_id).valid
```

For concurrent or long-lived work, use the async client directly.

If a remote tool was dispatched but its outcome could not be confirmed,
`invoke_tool` raises `DeliveryUncertainError`. Its `receipt_id` identifies the
signed, charged uncertainty receipt; the SDK never retries the dispatch.

## In-process permit validation (0.5+)

`LocalPermitValidator` and `GovernedEdgeSession` let framework integrations
verify a permit's Ed25519 signature locally and mirror the server's per-call
permit checks in-process (expiry, tool scope, per-tool call caps, and budget
when `estimated_credits` is supplied) with no RPC. The local checks eliminate
the server round trip only for calls the cached permit already provably denies; the server's `authorize_and_reserve`
remains authoritative and can still deny a call the local mirror allowed.

Local signature verification needs the Ed25519 verifier, which is an optional
dependency kept out of the base install. Without it, `GovernedEdgeSession.open()`
raises `PermitDeniedError("permit_verification_unavailable")` before the first
governed call:

```bash
python -m pip install './sdk/python[verify]'
```

```python
from decimal import Decimal

from amw import AgentMiddlewareClient, GovernedEdgeSession

async with AgentMiddlewareClient(api_key="...") as client:
    session = await GovernedEdgeSession.open(
        client,
        permit_id="pmt-xyz",
        wallet_id="agt-wallet",
    )
    # Locally-denied calls raise PermitDeniedError immediately (no server
    # round trip); allowed calls go through the governed invoke_tool loop.
    result = await session.invoke(
        "partner.search",
        {"query": "quarterly risk"},
        idempotency_key="invoke-run-002",
        # Without estimated_credits the local mirror skips the budget check.
        estimated_credits=Decimal("2"),
    )
```

See `sdk/python/src/b2a_sdk/edge_client.py` for the full `LocalPermitValidator`
and `GovernedEdgeSession` surface.

## Verifying a receipt offline

`amw.verify_bundle` checks a receipt with no server, no database, and
no credential. It imports nothing from the middleware application. Use it to
audit a receipt handed to you by another agent, or to check your own long
after the call.

```python
from amw import key_set_from_document, verify_bundle

# bundle:   GET /v1/receipts/{receipt_id}/portable   (authorized)
# keys:     GET /.well-known/trust-keys.json         (unauthenticated)
result = verify_bundle(bundle, key_set_from_document(keys))

if result.ok:
    print("verified:", result.claims["tool"], result.claims["credits_charged"])
elif result.is_rejected:
    print("rejected:", result.status.value, result.reason)
else:
    print("cannot determine:", result.status.value, result.reason)
```

Use `is_rejected` to handle both `INVALID` and `MISMATCH`. A mismatch
can mean the signature is valid but the signed payload disagrees with
the envelope or the expected issuer. Reject that receipt. An unknown key,
malformed input or unsupported format leaves the verdict undetermined.

The same check from a shell:

```bash
amw verify --bundle receipt.json --keys trust-keys.json
# exit 0 verified, 1 rejected, 2 undetermined
```

Pass `--issuer https://api.example.com` to fetch the key set instead of
supplying it, and `--expect-issuer` to require the bundle to name the origin
you meant to audit.

## Compatibility

`b2a_sdk` and `b2a-verify-receipt` still work as deprecated aliases for
`amw` and `amw verify`.

`B2AClient` remains available for existing integrations and emits a
`DeprecationWarning`. Legacy wallet, telemetry, dry-run, decorator, and edge
client methods remain available during the `0.4.x` transition. New code should
use `AgentMiddlewareClient` and the typed trust-loop methods.

Legacy `charge()` and `@billable` calls made without an idempotency key are
not replay-safe: retrying one whose response was lost bills the wallet again.
Unkeyed `charge()` calls now emit a `UserWarning` to say so.
Pass `charge(..., idempotency_key="...")`, or give `@billable` /
`@combined` an `idempotency_key_factory` that returns the same caller-owned
operation key on every retry, and the server replays the original charge
instead of debiting twice. A key reused for a different charge raises
`IdempotencyConflictError`.

`@monitored` reports only the exception type on error by default; pass
`capture_traceback=True` to also send the exception message and traceback,
which can contain secrets.

## Build and test

```bash
uv build sdk/python --out-dir dist
uv run --directory sdk/python --extra dev pytest
ruff check sdk/python/src sdk/python/tests
```
