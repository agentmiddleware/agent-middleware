# Agent Middleware Copilot instructions

AMW (Agent Middleware) is an open-core permit and signed-receipt gateway for agent tool calls. Python is primary (gateway, SDK, verifier). TypeScript covers the SDK and verifier. Run commands from the repository root unless a path says otherwise.

Canonical agent guidance lives in [`AGENTS.md`](../AGENTS.md) and [`CONTRIBUTING.md`](../CONTRIBUTING.md). Prefer those files when this summary and the tree disagree.

## License split

| Path | License |
| --- | --- |
| `gateway/` | FSL-1.1-ALv2 (Fair Source, not OSI open source) |
| `spec/`, `verifier/`, `sdk/`, `integrations/`, `examples/`, and other non-gateway paths | Apache-2.0 |

Contributions follow the license of the directory they change. Apache-2.0 code must not import the gateway package `app` (correction-loop AMW002). Never touch the separate `agent-middleware-api` repository. See [`LICENSING.md`](../LICENSING.md).

## Setup and validation

Use Python 3.11+ and `uv`. Quality gates in CI use Python 3.12.

```bash
uv run --no-project --isolated --python 3.12 --with-requirements gateway/requirements.txt --with-editable './sdk/python[verify]' python -m pytest --version
```

Run tests serially with `python -m pytest` (the bare `pytest` launcher can break when the checkout path contains spaces):

```bash
uv run --directory gateway --no-project --isolated --python 3.12 --with-requirements requirements.txt --with-editable '../sdk/python[verify]' python -m pytest tests/test_money_model_typecheck.py tests/test_packaging_deps.py -q -rs --tb=short
uv run --no-project --isolated --python 3.12 --with-requirements gateway/requirements.txt --with-editable './sdk/python[verify,mcp]' python -m pytest sdk/python/tests -q -rs
```

Before opening a pull request:

```bash
python3 scripts/correction_loop/checks.py --base origin/main
```

After every commit that needs Validation evidence, wrap the real command:

```bash
python3 scripts/correction_loop/evidence.py -- <command>
```

Paste the printed evidence block under **Validation** in the PR body. Claims without that block are not enough. See the PR template and [`docs/correction-loop/README.md`](../docs/correction-loop/README.md).

For gateway HTTP-surface verification (not the test suite as evidence), follow [`.claude/skills/verify/SKILL.md`](../.claude/skills/verify/SKILL.md): boot `gateway/scripts/quickstart.py`, self-provision, issue a permit, invoke `partner.notes.write`, then read ledger and receipts. Docs-only, tests-only, or CI-only work may report SKIP with a reason.

## House rules (from AGENTS.md and .cursor/BUGBOT.md)

- Keep changes small and on one branch per issue. A small PR must still fix the root cause; do not ship a workaround that leaves the defect in place.
- Require tests for behavior changes, including negative paths for security changes.
- Never skip, xfail, weaken, or delete tests to make CI green. Never edit CI gate workflows, required checks, or secret-scan config to silence a failure.
- Do not weaken a security check to pass tests.
- Use real data only in product code, shipped fixtures, docs, examples, and user-facing copy. No invented customers, wallets, keys, receipts, ledger entries, metrics, or claims. Tests may supply their own inputs and inject faults; client-chosen idempotency keys and reserved documentation addresses (RFC 5737, RFC 3849) are fine. Anything the product records must come from the product.
- Do not use em dashes, en dashes, or spaced hyphen dashes in user-facing copy.
- Sign off every commit with `git commit -s` (DCO).
- Do not force push. Do not use admin merge. Do not commit `.env` files, keys, or local databases.
- Normative `spec/` changes need an RFC issue first. Confirm a single Alembic head before migration work.

## Custom agents

- [`ci-fix`](agents/ci-fix.agent.md): repair red CI on a PR branch from failing logs.
- [`test-writer`](agents/test-writer.agent.md): write deterministic regression tests that fail on the old code.

Path-specific guidance: [`instructions/gateway.instructions.md`](instructions/gateway.instructions.md), [`instructions/spec-verifier.instructions.md`](instructions/spec-verifier.instructions.md).
