# Open decisions for C.Lee Sellers (Linear connector)

Staged from Section 10 of the internal Linear connector spec. **No production
wiring** until these are signed off. Tranche 1 implements the scaffold only.

| # | Decision | Spec proposal | Status |
| --- | --- | --- | --- |
| 1 | Credits per Linear write, plus permit `max_credits` / `max_calls_per_tool` | 1 credit for all four tools; permit caps TBD | **Awaiting sign-off** |
| 2 | Public tool ids and registration mode | Human-readable ids (`linear.issue.create`, …); choose single-tool per deployment (A), multi-tool hashed ids (B), or gateway named multi-tool change (C) | **Awaiting sign-off** |
| 3 | Linear auth: actor, grant type, scopes | `actor=app`; client credentials vs authorization code TBD; Phase 1 `read,issues:create`; Phase 2 adds `comments:create` | **Awaiting sign-off** |
| 4 | Team/project binding | Adapter-side allowlist (implemented in this scaffold) vs gateway/permit claim change | **Awaiting sign-off** |
| 5 | Whether team moves are ever allowed | Phase 1/2 reject `teamId` on `linear.issue.update` | **Awaiting sign-off** |
| 6 | Duplicate guard mode for Linear tools | Set `MCP_UPSTREAM_DUPLICATE_GUARD_OVERRIDES` to `enforce` for Linear tool ids | **Awaiting sign-off** |
| 7 | SDK recommendation for the partner | Python `amw-sdk` bridge to `POST /mcp`, or direct HTTP | **Awaiting sign-off** |
| 8 | Idempotency claim boundary | Accept "at most one gateway dispatch per key" until Linear duplicate-`id` behavior is proven in a test workspace | **Awaiting sign-off** |

Operational TBDs outside this connector scaffold: deployment topology, staffing,
unfreeze procedure, Test 3 freeze cause, deployed rate limit/version, per-wallet
overrides, shadow mode, production signing `kid`.
