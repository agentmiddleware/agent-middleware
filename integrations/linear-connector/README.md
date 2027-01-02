# AMW Linear governed-writes connector (scaffold)

AMW-operated MCP adapter package for Linear issue writes. Tranche 1 ships
**schemas, auth/phase config, idempotency mapping, allowlist guardrails, and
unit tests with a mocked GraphQL transport**. It does **not** call live Linear
APIs, deploy, or wire production credentials.

## Package layout

```text
integrations/linear-connector/
  LICENSE
  README.md
  DECISIONS.md              # Section 10 owner decisions staged for sign-off
  pyproject.toml
  schemas/                  # JSON Schema 2020-12 per tool
    linear.issue.create.json
    linear.issue.update.json
    linear.comment.create.json
    linear.issue.set_status.json
  src/amw_linear/
    auth.py                 # OAuth scopes, actor=app, phase gating
    schemas.py              # JSON Schema + Pydantic models
    idempotency.py          # AMW _meta → deterministic UUID v4
    allowlist.py            # Team/project allowlist
    graphql.py              # Mutation builders (no I/O)
    transport.py            # Injected transport; live calls refused by default
    mcp_handler.py          # tools/call handler
    tools.py                # Tool registry
    errors.py
  tests/                    # Mocked unit tests; zero network
```

## Tools

| Phase | AMW tool id | Linear mutation | Notes |
| --- | --- | --- | --- |
| 1 | `linear.issue.create` | `issueCreate` | Client `id` derived from AMW idempotency key |
| 1 | `linear.issue.update` | `issueUpdate` | Rejects `stateId` and `teamId` |
| 2 | `linear.comment.create` | `commentCreate` | Feature-gated behind Phase 2 |
| 2 | `linear.issue.set_status` | `issueUpdate(stateId)` | Feature-gated behind Phase 2 |

## Auth model (proposed)

- Phase 1 scopes: `read,issues:create`
- Phase 2 scopes: `read,issues:create,comments:create`
- Default actor: `app`
- Agent payloads must not include `createAsUser`, `displayIconUrl`, or create `id`

## Idempotency

The handler requires `_meta["io.agentmiddleware/idempotency_key"]` and
`_meta["io.agentmiddleware/invocation_id"]` before any Linear call. Creates
derive a UUID v4 via HMAC-SHA256 over
`linear|<tool>|<wallet_scope>|<idempotency_key>`. Updates have no client `id`;
the claim boundary until live-tested is **at most one gateway dispatch per
key**.

## Tests

From the repository root:

```bash
uv run --directory integrations/linear-connector --no-project --isolated --python 3.12 \
  --with-editable . --with pytest --with pytest-asyncio --with jsonschema \
  python -m pytest tests -q -rs --tb=short
```

## Open decisions

See [DECISIONS.md](DECISIONS.md). Production wiring waits on C.Lee Sellers'
sign-off of those items.
