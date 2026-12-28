---
name: verify
description: How to drive each runnable Agent Middleware surface locally and capture what it returns, without treating the test suite as evidence.
---

# Verify a change in this repo

Do not run the test suite as evidence. Drive the matching surface below and capture what it returns. Pick every section whose paths you changed. When more than one applies, drive each.

## Gateway (changes under `gateway/app`)

`gateway/scripts/quickstart.py` boots the real API on loopback with one governed tool, `partner.notes.write` (2 credits per call, `text` up to 2000 chars). Walkthrough: `gateway/docs/quickstart.md`.

1. Start it from the checkout under test, on a private port and a scratch state dir (it blocks, so background it):
   `cd gateway && uv run --no-project --isolated --python 3.12 --with-requirements requirements-dev.txt --with-editable '../sdk/python[verify]' python scripts/quickstart.py --port 8765 --state-dir <scratch>/state`
2. Ready when `GET http://127.0.0.1:8765/.well-known/agent.json` answers 200 (about 8 seconds).
3. `POST /v1/dev-keys/self-provision` with `{"agent_id": "..."}` returns `api_key`, `wallet_id`, `key_id` (1000 synthetic dev credits).
4. `POST /v1/permits` (headers `X-API-Key`, `Idempotency-Key`) with `issuer_wallet_id` and `subject_wallet_id` (both required, both the `wallet_id` from step 3), `subject_key_id` (the `key_id` from step 3, to bind the permit to that key), `allowed_tools: ["partner.notes.write"]`, `scopes: ["tool:partner.notes.write:invoke", "billing:charge"]`, `max_credits`, `expires_at` (ISO 8601). Without the two wallet fields it answers 422.
5. Call the tool on any of three routes:
   - `POST /mcp/messages`: JSON-RPC `tools/call`, `params.mcpContext` = `{wallet_id, permit_id, idempotency_key}`.
   - `POST /mcp`: same body, and the header `Accept: application/json, text/event-stream` is required (406 without it).
   - `POST /mcp/tools/partner.notes.write/invoke`: REST, body needs `name`, `arguments`, `mcpContext`. Prefer putting the idempotency key only in `mcpContext` for this route.
6. Evidence that a call was charged or not: `GET /v1/billing/ledger/{wallet_id}` (newest entry first, so the first row is the latest debit) and `GET /v1/receipts?wallet_id=...` with the same wallet-scoped key that owns that wallet.

Gotchas:
- `text` is not required (it has a default), so `{}` is a valid, charged call. Use a wrong type, `null`, an extra key, or 2001 chars for a bad call.
- A request body nested about 100 levels deep is refused by the request parser with HTTP 400 before the argument check runs.
- Stopping `quickstart.py` does not stop its uvicorn child (`python -m uvicorn app.main:app --port <port>`). Kill both and check the port is closed.
- The tool writes `data/dogfood_partner_notes.jsonl` under the working directory. It is ignored by git.

## Python SDK (changes under `sdk/python`)

Package metadata:

1. `uv build sdk/python --wheel --out-dir <scratch>/out`
2. Read `*.dist-info/METADATA` from the wheel. The part after the first blank line is the PyPI long description (`sdk/python/README.md`). Every link target there must be absolute.

Offline receipt verification (the SDK's shipped verifier surface):

1. `uv run --no-project --isolated --python 3.12 --with-editable './sdk/python[verify]' amw verify --bundle site/proof/receipt.json --keys site/proof/trust-keys.json`
2. Expect exit 0 and a `VERIFIED` line naming the receipt. `b2a-verify-receipt` is the same entry point.

Shared vectors (when the verifier or vector format changes):

`uv run --no-project --isolated --python 3.12 --with-editable './sdk/python[verify]' python verifier/check_vectors.py`

Expect `96/96 vectors passed` (or the current total printed at the end). This drives the Python verifier against `spec/test-vectors/`; it needs no network, database, or gateway.

## TypeScript SDK (changes under `sdk/typescript`)

Offline receipt verifier package `@agent-middleware/verify`. Run from a subshell so later root-relative commands (for example `python3 site/build_site.py`) still find the checkout root:

1. `(cd sdk/typescript && npm install && npm run build)` (emits `dist/verify.js` and types).
2. Drive the built module against a known vector (do not treat `npm test` as evidence):

```bash
(cd sdk/typescript && node --input-type=module <<'JS'
import { readFileSync } from "node:fs";
import { keySetFromDocument, verifyBundle } from "./dist/verify.js";
const root = new URL("../../spec/test-vectors/", import.meta.url);
const keys = keySetFromDocument(
  JSON.parse(readFileSync(new URL("keys.json", root), "utf8")),
);
const cases = JSON.parse(readFileSync(new URL("receipts.json", root), "utf8")).cases;
const sample = cases.find((c) => c.expect === "verified");
const result = verifyBundle(sample.bundle, keys);
if (!result.ok || result.status !== "verified") {
  console.error(result);
  process.exit(1);
}
console.log(JSON.stringify({ name: sample.name, status: result.status, ok: result.ok }));
JS
)
```

Expect `status":"verified"` and `"ok":true`. Needs Node 22.18+.

## Offline verifier directory (changes under `verifier/` or `spec/test-vectors/`)

Same command as the Python SDK vectors step:

`uv run --no-project --isolated --python 3.12 --with-editable './sdk/python[verify]' python verifier/check_vectors.py`

Also drive the TypeScript verifier (TypeScript SDK section) when the shared vectors change.

## Site (changes under `site/`)

Static marketing and proof surface. Build and drive the published standalone verifier; do not treat the Node or Playwright suites as evidence. Run these commands from the repository root (the TypeScript section uses a subshell, so it does not leave you under `sdk/typescript`).

1. Build into a scratch directory. Supply accountable launch contacts from the
   caller's environment (do not invent them; `site/README.md` requires a real
   accountable name and a monitored email):

```bash
PUBLIC_DISPLAY_NAME="${PUBLIC_DISPLAY_NAME:?set accountable public person or entity}" \
PUBLIC_CONTACT_EMAIL="${PUBLIC_CONTACT_EMAIL:?set monitored email}" \
python3 site/build_site.py --output <scratch>/dist
```

Confirm `<scratch>/dist/index.html` exists. The builder refuses missing launch contacts.

2. Drive the published proof verifier that the site documents (needs
   `cryptography`; use an isolated env so a clean interpreter works):

`uv run --no-project --isolated --python 3.12 --with 'cryptography>=50.0.0' python site/proof/verify_receipt.py --bundle site/proof/receipt.json --keys site/proof/trust-keys.json --expect-issuer https://api.thisisatest.tech`

Expect exit 0 and a `VERIFIED` line.

Optional local preview (not required as evidence): `python3 -m http.server 8765 --directory <scratch>/dist`, then open `http://127.0.0.1:8765/`.

## Examples (changes under `examples/`)

`examples/one_tool_call.py` boots an in-process gateway, issues a permit, calls `partner.notes.write`, and verifies the receipt offline. Run in a subshell so later root-relative probes (for example integrations) still find the checkout root:

```bash
(
  cd gateway
  PYTHONPATH=../sdk/python/src uv run --no-project --isolated --python 3.12 \
    --with-requirements requirements.txt \
    --with-editable '../sdk/python[verify]' \
    python ../examples/one_tool_call.py
)
```

Expect lines naming a `Receipt ID` (`rcpt-` plus hex), `Tool: partner.notes.write`, `Outcome: success`, `Credits charged: 2.00000000`, and `Verification: valid`.

For `examples/mcp-client/`, start the Gateway quickstart first, provision a key and permit as in that section, export `AGENT_API_KEY`, `AMW_MCP_URL`, `AMW_TOOL`, and `AMW_PERMIT_ID`, then run the client script from `gateway/` as documented in `examples/README.md` (prefer a subshell or `cd` back to the repository root afterward).

## Integrations (changes under `integrations/`)

Each wrapper is source-only. Install it editable next to the SDK, then drive a public entry that does not need an LLM vendor key. For changes that alter the governed call path, also start the Gateway quickstart and invoke through the wrapper's client against that server.

Common editable install prefix (replace `<name>` and append the probe):

`uv run --no-project --isolated --python 3.12 --with-editable './sdk/python' --with-editable './integrations/<name>'`

Per package (each command is complete and runnable from the repository root):

- `openai-agent-middleware`:

```bash
uv run --no-project --isolated --python 3.12 \
  --with-editable './sdk/python' \
  --with-editable './integrations/openai-agent-middleware' \
  python -c 'from openai_b2a import normalize_tool_call; r = normalize_tool_call({"id": "call_1", "type": "function", "function": {"name": "partner.notes.write", "arguments": "{\"text\": \"hi\"}"}}); print(r.name, r.arguments)'
```

  Expect `partner.notes.write` and the parsed `arguments` dict.

- `langchain-agent-middleware`:

```bash
uv run --no-project --isolated --python 3.12 \
  --with-editable './sdk/python' \
  --with-editable './integrations/langchain-agent-middleware' \
  python -c 'import langchain_b2a; print(langchain_b2a.B2AClient.__name__, langchain_b2a.get_mcp_tools.__name__)'
```

- `crewai-agent-middleware`:

```bash
uv run --no-project --isolated --python 3.12 \
  --with-editable './sdk/python' \
  --with-editable './integrations/crewai-agent-middleware' \
  python -c 'import crewai_b2a; print(crewai_b2a.__version__)'
```

  Expect `0.1.0`.

- `autogen-agent-middleware`:

```bash
uv run --no-project --isolated --python 3.12 \
  --with-editable './sdk/python' \
  --with-editable './integrations/autogen-agent-middleware' \
  python -c 'import autogen_b2a; print(autogen_b2a.__version__)'
```

- `goose-agent-middleware`:

```bash
uv run --no-project --isolated --python 3.12 \
  --with-editable './sdk/python' \
  --with-editable './integrations/goose-agent-middleware' \
  goose-amw-hook --help
```

  Expect usage mentioning `--policy` and `--state-dir`. `goose-amw-proxy` is the StreamableHttp MCP entry.

- `framework_integrations`:

```bash
PYTHONPATH=integrations uv run --no-project --isolated --python 3.12 \
  --with-editable './sdk/python' \
  python -c 'from framework_integrations.client import B2AClient; print(B2AClient.__name__)'
```

## No runtime surface

Tests only, docs only, and CI-only changes: report SKIP with the reason. For AMW005, still attach an `evidence.py` block for a command you did run (for example the correction-loop checks); `scan_pr_evidence()` has no SKIP exemption, so a linked SKIP alone does not satisfy it. Prose alone is not evidence.
