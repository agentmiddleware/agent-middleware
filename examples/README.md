# Examples

These scripts are source-level demonstrations for the Agent Middleware API and
its Python SDK (`b2a_sdk`). Start with the [documentation guide](../gateway/docs/README.md)
for the supported evaluation, integration, security, and pilot paths.

## Start with the supported trust loop

For a real local server, your own wallet-scoped key, one governed tool, a
replay attempt, and offline receipt verification, run:

```bash
make quickstart
```

Then follow [docs/quickstart.md](../gateway/docs/quickstart.md). The scripts below are
not the supported design-partner deployment path.

## Prerequisites

- Python 3.11+
- The API running locally (see [docs/quickstart.md](../gateway/docs/quickstart.md))
- Install this checkout's SDK with `python -m pip install -e './sdk/python[dev,mcp]'`.

### SDK version for these examples

Use the matching checkout, including its gateway, for the typed-action fixture,
the refund outcome proof and `one_tool_call.py`. These examples require the
0.6.0 SDK features or fixes. The 0.5.0 package lacks `ActionPermitRequest` and
`verify_outcome` and can reject a valid receipt whose UTC timestamp has no
offset. Keep verification enabled. Check the [published version](https://pypi.org/project/amw-sdk/)
before relying on a registry install.

CI runs the examples from source and against an installed wheel in a separate
directory without SDK sources. To repeat the second check, install the wheel
with its `verify` extra and `gateway/requirements.txt` into a fresh virtual
environment. From a clean checkout, run `bash .github/scripts/verify_installed_examples.sh /absolute/path/to/venv/bin/python`.

## Available Examples

### `one_tool_call.py`: Minimal permit for one tool call

The smallest real example of a permit-governed tool invocation: start a local
gateway, issue a permit scoped to one tool with a small budget, make a single
tool call, then verify the receipt offline with `Receipt.verify()`.

**Run:**

```bash
cd agent-middleware/gateway
PYTHONPATH=../sdk/python/src uv run --no-project --isolated --python 3.12 \
  --with-requirements requirements.txt \
  --with-editable '../sdk/python[verify]' \
  python ../examples/one_tool_call.py
```

**Output shape** (receipt IDs vary per run; a real ID is `rcpt-` plus 16 hex):

```text
Receipt ID: rcpt-<16-hex-chars>
Tool: partner.notes.write
Outcome: success
Credits charged: 2.00000000
Verification: valid
```

The example runs the gateway in-process (SQLite, memory state), uses one tool
(`partner.notes.write`), and verifies the receipt offline with no server call.

### `mcp-client/call_with_retry.py` (golden path for retries)

Follow [QUICKSTART.md](../QUICKSTART.md) to set `AGENT_API_KEY` and issue a
local permit. Run the client from `gateway/` with those variables exported.

```bash
uv run --with "mcp>=1.29,<2" python ../examples/mcp-client/call_with_retry.py
```

The client calls `partner.notes.write` at `http://127.0.0.1:8000/mcp` by
default. For the hosted demo, set `AMW_MCP_URL` to the hosted endpoint and
`AMW_TOOL=partner.echo`. The client sends `text` for notes and `message` for
echo.

The client passes `AMW_PERMIT_ID` in `params._meta["io.agentmiddleware/permit_id"]`.
Only omit it for an eligible demo or a caller opted in to automatic issuance.
Within a run, the client retries the same successful call with the same permit
and request key. Starting the script again requests a new operation.

Both lines should report the same receipt ID and `outcome: success`.
See [the expected output format](mcp-client/expected_output.txt).

### `mcp-client/mcp.json` — local client config template

Copy-paste starting point for connecting a standard MCP client to a local
gateway. It is a template, not a working buyer config: replace
`${AGENT_API_KEY}` with a real wallet-scoped key (and set a fresh
`${AMW_IDEMPOTENCY_KEY}` per call), or export both variables if your client
expands environment placeholders. This header-only template relies on
the automatic permit creation enabled by `make quickstart`. For a deployment
that requires an explicit permit, use a client that can send request metadata.

### `dry_run_example.py` — Legacy Billing Simulation

Demonstrates safe cost estimation without affecting real wallet balances.

**What it shows:**
- Creating a sponsor wallet
- Simulating a multi-step workflow (`generate_video` → `distribute_clip` → `send_iot_message`)
- Comparing two workflow strategies side by side
- Single-shot charge estimation

**Status:** proof-surface demonstration only. It is not a pilot or production
integration path.

**Run locally:**

The script's first call creates a sponsor wallet, which is admin gated, so it
needs a **bootstrap admin key**: a key listed in the server's `VALID_API_KEYS`.
A wallet-scoped key, such as one from `make quickstart`, gets
`403 admin_access_denied`. Use a local key you generated yourself, never a
shared or production key.

```bash
# Follow README.md "Run the API locally" first, then use local-only proof flags.
export ENABLE_PROOF_SURFACES=true
export VALID_API_KEYS=<bootstrap-admin-key>
uv run --with-requirements requirements.txt uvicorn app.main:app \
  --host 127.0.0.1 --port 8000

# In another shell
B2A_API_KEY=<bootstrap-admin-key> python examples/dry_run_example.py
```

Set `B2A_API_URL` if the API is not at `http://localhost:8000`.

**Note:** This example uses the **billing router**, which is a proof surface. Production-like deployments keep `ENABLE_PROOF_SURFACES=false`, so these endpoints return 404 unless explicitly enabled. See [docs/PROOF_SURFACES.md](../gateway/docs/PROOF_SURFACES.md).

---

### `mcp_tool_example.py` — MCP Tool Registration & Invocation

Demonstrates how to create, register, and invoke MCP-enabled tools.

**Status:** source-level registration example. It does not configure the
supported one-tool upstream gateway path; use the
[partner first-tool runbook](../gateway/docs/partner-first-tool-runbook.md) for that.

**What it shows:**
- Defining billable tools with `@mcp_tool`
- Registering tools with the service registry
- Generating a `tools.json` manifest
- Running a standalone MCP server

**Run:**

```bash
# 1. Register tools (typically done at app startup)
python examples/mcp_tool_example.py --register

# 2. List available tools
python examples/mcp_tool_example.py --list

# 3. Generate tools.json
python examples/mcp_tool_example.py --generate

# 4. Run standalone MCP server
python examples/mcp_tool_example.py --serve
```

---

### `verifiable-intent-demo/`: Verifiable Intent + AMW checkout (Preview)

Self contained demo of Agent Middleware in front of a simulated merchant
checkout authorized with a compact Verifiable Intent (VI) mandate. Shows allow,
block (over amount and wrong merchant), and retry with the same request key
dispatching at most once. Keys are generated at runtime. No real payments.

**Run:**

```bash
bash examples/verifiable-intent-demo/run.sh
```

See [`verifiable-intent-demo/README.md`](verifiable-intent-demo/README.md) for
expected output and Limitations. Covered by
`examples/tests/test_verifiable_intent_demo.py`.

### `acta_receipt_interop.py` — Research experiment (not a product path)

Executable research (see the module docstring for the research question):
a signed portable receipt can be transcoded into the ACTA
envelope (an individual Internet-Draft with no IETF standing) without
changing the trust plane. It is not a product surface, route, or SDK
export, the outer signature uses a throwaway generated key, and the demo
entry point reads the API repo's `site/proof/` artifacts, which are not in
this checkout. Do not show it as a buyer integration. Covered by
`gateway/tests/test_acta_receipt_interop.py`.

---

## Troubleshooting

| Symptom | Likely Cause | Fix |
|---------|-------------|-----|
| `ModuleNotFoundError: No module named 'b2a_sdk'` | SDK not installed or wrong Python path | Run `python -m pip install -e './sdk/python[dev]'` from the repo root |
| `404 wallet_not_found` | Using a made-up wallet ID | Let the server create the wallet (as `dry_run_example.py` does) |
| `404` on dry-run endpoints | Proof surfaces disabled | Start the API with `ENABLE_PROOF_SURFACES=true` |
| `403` from `dry_run_example.py` | Wallet-scoped key instead of a bootstrap admin key | Use a key from the server's `VALID_API_KEYS` |
| `Connection refused` | API not running | Start `uvicorn app.main:app` first |

---

## Contributing New Examples

If you add a new example, please:
1. Include a module docstring explaining what it demonstrates
2. Add a "Run:" section with copy-pasteable commands
3. Update this README with a new subsection
4. Note if the example depends on proof surfaces
