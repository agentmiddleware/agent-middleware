# OpenAI + Agent Middleware API

OpenAI function-calling and Agents SDK integration for the Agent Middleware API
via the governed **permit → invoke → receipt** flow.

**Status:** source-only integration example, not a published package. Start
with the [documentation guide](../../gateway/docs/README.md) to evaluate the supported
one-tool MCP path before adopting a framework wrapper. This wrapper has not
been exercised against a live OpenAI model in this repository's CI; its tests
drive the governed loop with recorded tool-call shapes.

Use `run` for retries of one transcript item. Use
[`run_approved`](#resume-an-approved-refund-after-a-model-replan) when the
application owns the operation and a new plan can change the call ID.

## Retry a transcript item with `run`

Every tool call OpenAI emits carries an id (`call_…`) that is assigned once
and lives in the conversation transcript your application already persists.
A retry of the same tool call — after a dropped connection, a crashed worker,
a resumed run — therefore carries the same id. That is exactly what the trust
plane's `Idempotency-Key` exists to capture, so `GovernedToolRunner`:

1. derives the key from the id (`oai-<tool_call.id>`) and **never invents
   one** — a tool call without an id is refused, because an invented key would
   turn the retry into a second charged action;
2. writes the derivation, including the canonical JSON arguments, to an
   `OperationKeyStore` **before the first network call**, so a crash between
   "the model asked" and "the receipt came back" resumes with the same key
   and the same arguments;
3. issues one permit per `(run_id, tool)` under a stable key, recording its
   complete JSON request before sending it. Retries reuse the original wallet,
   budget, scopes, and expiry, so the server receives identical request bytes.

Register each allowed tool with `register_tool` before executing calls. The
runner accepts only the returned OpenAI function names; a model-emitted raw
MCP name or an unregistered function is refused before persistence or HTTP.

The server side of the same contract is described in
[`docs/failure-semantics.md`](../../gateway/docs/failure-semantics.md): a key that is
present but malformed is refused with `-32602 invalid_idempotency_key` before
anything is minted or charged.

## Installation

This package is not published to PyPI. Install it from a checkout of this
repository:

```bash
git clone https://github.com/agentmiddleware/agent-middleware.git
cd agent-middleware
python -m pip install -e ./sdk/python
python -m pip install -e integrations/openai-agent-middleware
```

`b2a_sdk` remains an import package. The SDK distribution will be published
as `amw-sdk` (`pip install amw-sdk`). Until then, install it from the local
path first because this wrapper depends on `amw-sdk>=0.4.0` and cannot
resolve that dependency from PyPI. The `openai` package is optional
(`pip install -e "integrations/openai-agent-middleware[openai]"`): the runner
accepts the tool-call objects any OpenAI SDK version emits, and plain dicts.

## Chat Completions (function calling)

```python
import asyncio
from openai import AsyncOpenAI
from openai_b2a import B2AClient, GovernedToolRunner, JsonFileOperationKeyStore


async def main() -> None:
    trust = B2AClient(api_key="<wallet-scoped key>", base_url="http://127.0.0.1:8000")
    runner = GovernedToolRunner(
        trust,
        wallet_id="<your wallet id>",
        run_id="job-2026-09-05-001",  # stable across a resume of this run
        key_store=JsonFileOperationKeyStore("operations.json"),
    )
    tools = [
        runner.register_tool(
            "partner.notes.write",
            description="Append a note to the partner notebook.",
            parameters={"type": "object", "properties": {"text": {"type": "string"}}},
        )
    ]

    openai = AsyncOpenAI()
    messages = [{"role": "user", "content": "Write the note: shipped the fix."}]
    completion = await openai.chat.completions.create(
        model="gpt-4o", messages=messages, tools=tools
    )
    assistant = completion.choices[0].message
    messages.append(assistant)

    # Each tool call becomes exactly one governed action; retries replay.
    for outcome in await runner.run_all(assistant.tool_calls or []):
        messages.append(outcome.as_tool_message())
        print(outcome.receipt.receipt_id, outcome.receipt.credits_charged)


asyncio.run(main())
```

## Responses API / Agents SDK

`function_call` items carry the operation identity in `call_id` (the item's own
`id` is *not* used). Hand the item to the same runner and append the result as
a `function_call_output`:

```python
outcome = await runner.run(item)  # item.type == "function_call"
input_items.append(outcome.as_function_call_output())
```

## Resume an approved refund after a model replan

Use `run_approved` with the SDK from this checkout for a tool configured for
[signed intent](../../gateway/docs/intent-pilot.md). First commit the
[issuer's approval](../../gateway/docs/refund-operation-contract.md) and
the exact approved arguments. The application supplies the principal, canonical
provider account and environment, and a unique `business_operation_id` for
each approved installment. The model supplies only a proposed tool call.

This example takes the authenticated SDK client, your approval service and a
local file path from the application. Each call opens a new runner. After a
restart, pass the same approval reference and path with the new model item.
The approval service must look up that reference independently of the item.

```python
from openai_b2a import (
    ApprovedOperation,
    GovernedToolRunner,
    JsonFileOperationKeyStore,
    RecoveryRequired,
)


async def process_item(client, issuer, approval_ref, path, run_id, item):
    saved = await issuer.lookup(approval_ref)
    if saved is None:
        return RecoveryRequired("missing_approval")

    operation = ApprovedOperation(
        principal=saved.principal,
        provider_target=saved.provider_target,
        business_operation_id=saved.business_operation_id,
        wallet_id=saved.wallet_id,
        tool_name=saved.tool_name,
        arguments=saved.arguments,
        intent_id=saved.intent_id,
        outcome_contract=saved.outcome_contract,
    )
    runner = GovernedToolRunner(
        client,
        wallet_id=saved.wallet_id,
        run_id=run_id,
        key_store=JsonFileOperationKeyStore(path),
    )
    runner.register_tool(saved.tool_name, description=saved.description)

    async def get_intent(record):
        # The issuer verifies the saved terms, credential and bound permit.
        # Return None if a signed grant is unavailable.
        return await issuer.grant_for(approval_ref, record)

    return await runner.run_approved(item, operation=operation, get_intent=get_intent)
```

`request_key.for_operation` derives the invocation key from the three issuer
identity fields. Each operation gets its own permit. The optional caller
`intent_id` goes into `params.mcpContext` verbatim. The callback supplies
`X-AMW-Intent` for each invocation, including a completed replay. The runner
does no signing. A changed run or call ID can receive the original receipt.
Equal partial refunds with distinct approval IDs get distinct keys.

Handle `RecoveryRequired` outside the model loop. A changed wallet, target,
tool, caller ID or payload blocks execution. After a lost permit response,
retry only the saved request under its issuance key. Reconcile persistent
issuance conflicts. For `human_approval_pending` or `human_approval_unavailable`,
back off before retrying the same operation. After a `permit_expired` denial
with no recorded effect, retry only once the original permit is active again.
The gateway decides whether to release the denial. The runner never renews
or replaces the permit. It clears the retry authorization before each attempt
so a later timeout still blocks further sends, even after restart.

Use `store.get_approved(id)`
to recover the original keys, payload, permit and any receipt for read-only
reconciliation. Never allocate a replacement ID or fall back to `run`.
When disabling this path, retain existing records until reconciled.

Use one protected file per issuer on a single host. IDs must be unique within
the file, including across principals. The file contains plaintext approval
data. Supply only non-secret identifiers and business arguments. Keep private
keys and credentials in the application. The store saves neither the signed
grant nor response bodies. Back up the file with the approval records and
stop if either source is lost. The default memory store cannot run this path.
For multiple hosts implement `ApprovedOperationStore` with a transactional
database, a unique constraint on the issuer and operation ID, atomic
insert-or-read and conditional progress updates. Do not share a JSON file
across hosts.

## Resume a transcript after a crash

Keep `operations.json` (or your own `OperationKeyStore` implementation) with
the run's transcript. Construct a new runner with the **same `run_id` and
wallet**, register the same tools, and replay the transcript's tool calls:
every call that already
completed returns its original receipt, every call that was interrupted
finishes as one action, and nothing is charged twice. A run resumed after its
permits expired needs a new `run_id` and new tool-call IDs for new work;
previously recorded calls remain bound to their original run. Changing the
runner's permit budget or TTL does not alter a persisted permit request; use a
new run for new limits.

The JSON store serializes writers on a local filesystem with an adjacent
`.lock` file. Keep that file in place while workers are running. A conflicting
first write for the same key fails before dispatch. Reload the saved request
on retry. Use a transactional database for workers on multiple hosts.

Older stores without request snapshots can reuse permits whose IDs were
already saved. An incomplete legacy permit cannot safely reconstruct the
original request and is refused. Legacy records that contain neither a wallet
binding nor a request snapshot cannot be checked locally for a changed wallet;
keep them with their original wallet. New operation records persist that
binding, including for completed-call replays. Records written before
argument snapshots existed can still resume, but this runner cannot tell
locally if the arguments changed. Keep those stores with the original
transcript.

## What the transcript path refuses client-side

| Input | Why |
| --- | --- |
| tool call without an id, or with a blank/padded/non-ASCII/non-printable id | no valid operation identity to persist; an invented key would make retries new actions |
| tool call id longer than 124 characters | `oai-` + id would exceed the trust plane's 128-character key column |
| blank, padded, non-ASCII, or non-printable run IDs or raw tool names; derived permit keys longer than 128 characters | invalid HTTP idempotency keys must fail before persistence or HTTP |
| a function name that was not registered with this runner | the model cannot expand the application's allowed tool set |
| a recorded tool call replayed under a different tool name | the operation identity is bound to one action |
| a recorded tool call replayed with different JSON arguments | the arguments are part of the action and are saved before the first network call, so a retry cannot commit a new body under the same id |
| a receipt whose wallet, tool, permit, or receipt id disagrees with the call | the runner must not treat another action's receipt as this call's result |
| an operation permit id that disagrees with the saved permit record | the call must use the permit that was issued for this run and tool |
| a blank wallet, a non-positive or unstorable permit budget, or a non-positive permit lifetime | those requests cannot succeed, and saving them would stick the failure to the run |
| a recorded call resumed under a different run ID, or stored record IDs/keys that disagree with the call, run, or tool | persisted identity must match the deterministic operation and permit key derivations |
| a persisted operation or permit request reused with a different wallet | the original issuer and subject remain bound to the action |
| an incomplete legacy permit without a request snapshot | rebuilding its body could change the request under the original key |
| two MCP tools whose names collapse to the same OpenAI function name | the runner could not map the model's call back |

## Tests

```bash
# from the repository root
python -m pytest integrations/openai-agent-middleware/tests -q
```

The in-repository test `tests/test_openai_wrapper_trust_loop.py` also drives
this runner against the real trust plane in-process: a retried tool call
returns the same signed receipt and produces one ledger debit.
