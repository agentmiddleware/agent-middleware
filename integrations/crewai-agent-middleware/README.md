# CrewAI + Agent Middleware API

CrewAI integration for the Agent Middleware API via governed **permit → invoke → receipt** flow.

All tool invocations go through the trust plane: scoped permits, signed receipts, replay protection, and metered billing.

**Status:** source-only integration example, not a published package. Start
with the [documentation guide](../../gateway/docs/README.md) to evaluate the supported
one-tool MCP path before adopting a framework wrapper.

## Installation

This package is not published to PyPI. Install it from a checkout of
this repository:

```bash
git clone https://github.com/agentmiddleware/agent-middleware.git
cd agent-middleware
python -m pip install -e ./sdk/python
python -m pip install -e integrations/crewai-agent-middleware
```

`b2a_sdk` remains an import package. The SDK distribution will be published
as `amw-sdk` (`pip install amw-sdk`). Until then, install it from the local
path first because this wrapper depends on `amw-sdk>=0.4.0` and cannot
resolve that dependency from PyPI. Installing the wrapper provides the
`crewai_b2a` module used below.

## Quick Start (Governed Flow)

```python
from crewai import Agent
from crewai_b2a import CrewAIB2ATool

# Initialize tool with required wallet_id and api_key
b2a_tool = CrewAIB2ATool(
    api_key="your-api-key",
    wallet_id="agent-001",
)

# Create agent with B2A tool
researcher = Agent(
    role="Researcher",
    goal="Research topics using available tools",
    backstory="An expert researcher with access to MCP tools",
    tools=[b2a_tool],
)
```

Call `b2a_tool.close()` when the agent is finished to close its HTTP client
and private event loop. The tool also supports `with CrewAIB2ATool(...) as tool`
for scoped use.

When passing a borrowed `client`, async calls use it on the caller's event loop.
Sync calls use a separate client on the tool's private event loop. Pass
`sync_client_factory` to create that client with the same URL, timeout, transport,
and authentication settings. The tool owns and closes the sync client; the caller
still closes the borrowed client. A sync call with a borrowed client but no
factory returns an error before sending a request.

Direct `run()` callers now receive exceptions for terminal gateway errors
instead of `"Error: ..."` strings. Handle those exceptions when calling the
tool directly. CrewAI dispatch records them as non-retryable tool failures.

## Operations

### Discover Tools

```python
# Discover available MCP tools
result = b2a_tool.run(operation="discover_tools")
```

### Call Tool (Governed Flow)

```python
# Call an MCP tool with caller-supplied idempotency keys
# The wrapper creates a permit, invokes the tool, and returns a signed receipt
result = b2a_tool.run(
    operation="call_tool",
    tool_name="data-indexer",
    idempotency_key="unique-invoke-123",  # REQUIRED: caller must supply
    permit_idempotency_key="permit-invoke-123",  # REQUIRED: stable for replay
    arguments={"documents": ["..."]},
)

# Result includes signed receipt
# "{'content': [...], 'receipt_id': '...', 'credits_charged': '2', 'signature': '...'}"
```

### Check Balance

```python
result = b2a_tool.run(operation="balance")
```

## Idempotency and Replay Protection

Supply both `idempotency_key` and `permit_idempotency_key`. Preserve each
key exactly for retries. The wrapper refuses blank keys, leading or trailing
whitespace, control characters and keys longer than 128 characters before
requesting a permit.

An identical replay with the same invocation key returns the original receipt
without recharging. `idempotency_key` identifies one governed invocation, and
the gateway rejects that key reused with changed invocation input with an
idempotency conflict (`IdempotencyConflictError`; on `/mcp/messages` the gateway
reports it as a JSON-RPC `-32603` `idempotency_key_reused` error rather than an
HTTP 409). `permit_idempotency_key` makes permit creation
repeatable; it does not make a changed invocation an idempotent replay.

```python
# First call: charges credits
result1 = b2a_tool.run(
    operation="call_tool",
    tool_name="partner.search",
    idempotency_key="search-abc-123",
    permit_idempotency_key="permit-abc-123",
    arguments={"query": "test"},
)

# Valid replay: same request returns the cached receipt, no additional charge
result2 = b2a_tool.run(
    operation="call_tool",
    tool_name="partner.search",
    idempotency_key="search-abc-123",  # same invoke key
    permit_idempotency_key="permit-abc-123",  # same permit key
    arguments={"query": "test"},  # same arguments
)
```

### Replay after a process restart

The trust plane stores the whole permit body, including its expiry, under
`permit_idempotency_key`. By default the wrapper keeps that body in memory
only, so a new process that reuses a permit key builds a new expiry and gets
`idempotency_key_reused` instead of the original permit. To replay across a
restart, give the wrapper a durable permit store. It records each permit body
before the first network call and sends the same body again after a restart.
A restart with a different wallet, budget, tool, or lifetime under the same
permit key is refused before any request.

```python
from crewai_b2a import CrewAIB2ATool, JsonFilePermitStore

tool = CrewAIB2ATool(
    api_key="...",
    wallet_id="agent-001",
    permit_store=JsonFilePermitStore("amw-permits.json"),
)
```

The JSON store serializes writers on a local filesystem with an adjacent
`.lock` file. Keep that file in place while workers are running. A conflicting
first write for the same key fails before dispatch. Reload the saved request
on retry. Use a transactional database for workers on multiple hosts.

## Permit Configuration

Control permit budget and TTL:

```python
from decimal import Decimal

b2a_tool = CrewAIB2ATool(
    api_key="your-api-key",
    wallet_id="agent-001",
    permit_budget=Decimal("50"),  # max 50 credits per permit
    permit_ttl_minutes=15,  # permit expires in 15 minutes
)
```

## Requirements

- Python 3.11+
- CrewAI 1.15.30+
- httpx 0.25.0+
