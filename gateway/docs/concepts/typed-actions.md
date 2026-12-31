# Typed actions for consequential tools

Use the typed-action path when authority must cover the specific arguments of
a consequential tool: a payment, refund, outbound message, or delete. A tool
permit is appropriate when a reusable tool and budget envelope is sufficient,
such as a read-only lookup whose arguments may vary within that authority.
Tool permits do not bind an exact action payload.

AMW is a Preview. The gateway is Fair Source, FSL-1.1-ALv2.
**Live action-permit issuance remains frozen.** The normal application does not
mount or advertise `POST /v1/action-permits`. Only explicit fixtures mount the
router and provide a qualified action binding. The SDK helpers and
[runnable fixture example](../../../examples/typed-action/README.md) let you
evaluate this integration shape locally. They do not enable server issuance.
See the [rollout boundary](../schema-042-rollout.md) before considering a live
integration.

## What the permit binds

The issuer selects one tool and its arguments. The gateway derives the action
digest from its configured binding and validates the arguments against the
binding's supported schema profile. The signed permit carries these fields:

| Field | Meaning |
| --- | --- |
| `action_contract_version` | Action contract version, currently `1`. |
| `action_payload_hash` | SHA-256 digest of the canonical action payload. |
| `action_public_tool_id` | Exact public tool identity. |
| `action_upstream_binding_hash` | Digest of configured deployment authority, public tool identity, upstream origin and tool name, schema identity, version, and schema contents. |
| `action_schema_id` | Input schema identity. |
| `action_schema_version` | Input schema version. |

The canonical payload contains contract version `1`, canonicalization name
`amw-action-json-v1`, subject wallet, public tool identity, upstream binding
hash, schema identity and version, and validated arguments. The permit also
retains the usual issuer, optional subject API key, scopes, budget, expiry,
and status checks. The gateway sets a one-call cap for the selected tool.
Action receipts carry the same six action-binding fields, linking the
gateway's recorded outcome to the permitted action.

`amw-action-json-v1` accepts strict JSON, checks the supported schema subset,
applies schema defaults, sorts object keys, and serializes compact UTF-8 JSON
before hashing. It does not change the caller's argument object. Object key
order does not affect the digest, and an omitted default has the same digest
as that explicit default. Numeric representations remain distinct: `1` and
`1.0` differ, and an integer field rejects `1.0` or `true`. NaN, Infinity,
non-string object keys, and non-JSON Python values are rejected. Unknown
properties are rejected unless the schema permits them.

The binding describes the configured destination and schema. It does not
attest to the tool's implementation, DNS state, external settlement, or actual
remote effect. The gateway does not yet verify signed agent origin before
permit evaluation. A permit signature is not agent-origin verification.
Receipt verification also depends on trust in the issuer's verification keys;
see the [receipt boundary](../receipt-boundary.md) and
[security limitations](../../SECURITY_LIMITATIONS.md).

## Python SDK flow

Import `ActionToolBinding`, `ActionPermitRequest`, and `action_payload_hash`
from `amw`. `ActionToolBinding` contains `deployment_authority`,
`public_tool_id`, `upstream_binding_hash`, `schema_id`, `schema_version`, and
`input_schema`. Obtain these from the trusted fixture or operator configuration
for the tool. Do not infer a binding from a tool name or construct a digest
using an unrelated schema.

The following excerpt assumes that the fixture has already created its
wallets and clients, supplied `binding`, selected `arguments`, and set a
budget and expiry. It uses the records returned by that fixture:

```python
from amw import ActionPermitRequest, action_payload_hash

expected_hash = action_payload_hash(binding, wallet_id, arguments)
permit = await issuer_client.create_action_permit(
    ActionPermitRequest(
        issuer_wallet_id=issuer_wallet_id,
        subject_wallet_id=wallet_id,
        max_credits=max_credits,
        expires_at=expires_at,
        tool_name=binding.public_tool_id,
        arguments=arguments,
    ),
    idempotency_key=issuance_key,
)
assert permit.action_payload_hash == expected_hash

result = await agent_client.invoke_action(
    binding,
    arguments,
    wallet_id=wallet_id,
    permit=permit,
    idempotency_key=operation_key,
)
print(result.receipt.receipt_id)
```

`create_action_permit` returns a `Permit`. The fixture issuer must have
independent sponsor authority over the subject wallet or trusted bootstrap
authority; an agent cannot self-issue this authority. The request contains
arguments, not a caller-selected action digest. The server derives that digest.
`invoke_action` performs a local binding and payload check before sending the
existing governed tool invocation. A changed valid payload raises
`ValueError("action_payload_mismatch")` without a transport call. Invalid
arguments can fail schema validation earlier.

The local check is a preflight convenience. It does not verify the permit
signature, expiry, revocation, available budget, or agent origin. The gateway
remains authoritative and rechecks the action binding and digest at call time,
even when a caller bypasses the SDK helper. A changed valid payload is refused
as `action_payload_mismatch` before dispatch. Both `AgentMiddlewareClient`
and `SyncAgentMiddlewareClient` expose these methods; the synchronous methods
use the same arguments without `await`.

## Retries and current limits

Keep the permit, wallet, full arguments, and caller-owned idempotency key
unchanged for retries. After a successful call, an authorized retry returns
the original receipt ID. Changing the key does not give a one-shot action
permit authority for another execution. The remote effect is deduplicated only
if the tool honors the forwarded key. An uncertain remote outcome still needs
reconciliation; see [failure semantics](../failure-semantics.md).

The action path rejects human-approval requirements, identical-repeat opt-ins,
repeat windows, aggregate value caps, forbidden-field constraints, and recipient
domain constraints. Do not switch to a broader tool permit to bypass an action
requirement. The fixture example demonstrates successful issuance and execution,
local preflight refusal, gateway refusal when preflight is bypassed, and a retry
that returns the original receipt ID without network access or real money movement.
The gateway records fixture credit charges in a temporary local database.

## Refund action qualification (isolated staging fixture)

Before any live refund action is considered for rollout, qualify one reviewed
binding in an isolated fixture. The R06 fixture lives under
`gateway/tests/support/refund_action_fixture.py` and is exercised by
`gateway/tests/test_refund_action_qualification.py`. It is not a live staging
or production deployment.

Scope of that fixture:

- One closed input schema: `payment_reference` (string), `amount_minor`
  (positive integer minor units), and explicit `currency` (required, no
  default). Unknown properties are rejected.
- One pinned deployment authority, public tool ID, upstream origin, upstream
  tool name, schema ID, and schema version. `refund_action_binding` computes
  `upstream_action_binding_hash` from that descriptor. The mount helper itself
  only rejects a foreign public tool ID. The service registry rejects a binding
  whose hash does not match the registered origin, tool name, and schema. The
  qualification tests cover digest drift, mismatched registration, and
  destination drift after a permit is issued.
- A recording executor only. No payment provider credentials, no real refund,
  and no network money movement.
- Action issuance is mounted only while the fixture context is held. Fresh
  gateway startup, including a reviewed staging-like configuration with proof
  surfaces and a refund-shaped upstream, still omits `/v1/action-permits`.
- An independent sponsor issues for a wallet-bound subject key. Self-issuance,
  unsupported constraints, and an ordinary tool permit against the protected
  binding are refused. The SDK preflight and the gateway each refuse a changed
  valid payload.
- One valid call plus an identical retry (or a fresh caller key for the same
  action identity) yields one recorded effect, one debit, and one receipt
  identity. The six action-binding fields on the receipt match the issued
  permit.
- After the fixture unmounts issuance and unregisters the tool, the original
  signed portable receipt remains offline-verifiable. Stopping issuance and
  admission does not remove verification or recovery material.

Record observed revision, image digest, binding digest, and redacted evidence
under the [schema 042 rollout review](../schema-042-rollout.md) process. Do not
change the deployed schema from this qualification. A separate, reviewed
rollout is required before any live issuance or admission of a refund action.
