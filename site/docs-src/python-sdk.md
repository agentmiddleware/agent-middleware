---
title: Python SDK
section: Reference
order: 3
description: Install amw-sdk from PyPI and discover tools with a wallet key.
---

# Python SDK

Use Python 3.10 or later. Install [amw-sdk from PyPI](https://pypi.org/project/amw-sdk/) in a virtual environment. The `verify` extra includes offline Receipt verification.

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install 'amw-sdk[verify]'
```

Import the client from `amw`. The older `b2a_sdk` import is a deprecated alias. For development, see the [source installation instructions](https://github.com/agentmiddleware/agent-middleware/tree/main/sdk/python#installation).

Set `AMW_API_KEY` to your wallet key in your environment. This example lists tools on the hosted gateway.

```python
import asyncio
import os
from amw import AgentMiddlewareClient


async def main():
    async with AgentMiddlewareClient(
        api_key=os.environ["AMW_API_KEY"],
        base_url="https://api.agentmiddleware.dev",
    ) as client:
        for tool in await client.discover_tools():
            print(tool.name)


asyncio.run(main())
```

Supply a separate, stable Request key to each of `create_permit` and `invoke_tool`. On success, `invoke_tool` returns an `InvocationResult` with a signed `receipt`. A changed request under the same key raises `IdempotencyConflictError`. An uncertain upstream outcome raises `DeliveryUncertainError` with a `receipt_id`. See the [SDK example](https://github.com/agentmiddleware/agent-middleware/blob/main/sdk/python/README.md#governed-tool-call) for the full Permit and Call sequence and [Receipts](/docs/receipts/) for offline verification.
