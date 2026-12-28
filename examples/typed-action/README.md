# Typed action fixture

AMW is a Preview. The gateway is Fair Source under FSL-1.1-ALv2.
This example and the Python SDK are Apache-2.0.

Use the SDK in this checkout (0.6.0 or later). The 0.5.0 package lacks
`ActionPermitRequest`. Run from the repository root with Python 3.12 and `uv`:

```bash
bash examples/typed-action/run.sh
```

Dependency installation may access the package registry. The Python example
itself uses an in-process ASGI gateway and a temporary SQLite database, with no
network calls or real money movement. Its fixture tool appends supplied message
arguments to a temporary local outbox. It never sends a message. Authentication
and signing material are generated for the process and are not printed or saved.
The gateway creates the wallet with local fixture credits, API key, permit, and
receipts. The tool's registered price produces a local credit debit through the
gateway. No payment provider is contacted and no external funds move.

The example issues an action permit through `create_action_permit`, checks its
`action_payload_hash`, and demonstrates both refusals for changed arguments:
`invoke_action` raises `ValueError("action_payload_mismatch")` before sending the
call, and a lower-level `invoke_tool` call is independently refused by the gateway
with `action_payload_mismatch`. It then calls with the exact payload and retries
with the same key. Both successful calls return the original receipt ID, and the
outbox contains one entry. The printed receipt ID and digest come from that run.

Only this fixture process mounts `POST /v1/action-permits`. Live action permit
issuance remains frozen until a partner needs it. The typed-action path is the
recommended design for consequential tools such as payments, refunds, outbound
messages, and deletes. See [typed actions](../../gateway/docs/concepts/typed-actions.md)
for binding details and when tool permits are sufficient.

The gateway does not yet verify signed agent origin before permit evaluation.
SDK pre-flight validation is a consistency check, not signature verification.
The remote effect is deduplicated only if the tool honors the forwarded key.
This fixture proves payload binding and gateway replay; its local outbox does
not establish a remote provider's behavior.
