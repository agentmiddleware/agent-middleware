---
name: verify
description: How to run and drive the Agent Middleware gateway locally to verify a change at its HTTP surface, and how to check the amw-sdk package metadata.
---

# Verify a change in this repo

Do not run the test suite as evidence. Drive the surface below and capture what it returns.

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
   - `POST /mcp/tools/partner.notes.write/invoke`: REST, body needs `name`, `arguments`, `mcpContext`.
6. Evidence that a call was charged or not: `GET /v1/billing/ledger/{wallet_id}` (newest entry first, so the first row is the latest debit) and `GET /v1/receipts?wallet_id=...`.

Gotchas:
- `text` is not required (it has a default), so `{}` is a valid, charged call. Use a wrong type, `null`, an extra key, or 2001 chars for a bad call.
- A request body nested about 100 levels deep is refused by the request parser with HTTP 400 before the argument check runs.
- Stopping `quickstart.py` does not stop its uvicorn child (`python -m uvicorn app.main:app --port <port>`). Kill both and check the port is closed.
- The tool writes `data/dogfood_partner_notes.jsonl` under the working directory. It is ignored by git.

## SDK package metadata (changes under `sdk/python`)

`uv build sdk/python --wheel --out-dir <scratch>/out`, then read `*.dist-info/METADATA` from the wheel. The part after the first blank line is the PyPI long description (`sdk/python/README.md`). Every link target there must be absolute.

## No runtime surface

Tests only, docs only, and CI-only changes: report SKIP with the reason.
