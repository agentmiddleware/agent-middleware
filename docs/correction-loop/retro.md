# Retroactive run

What each rule would have reported on past work. Taken 2026-12-13 from `bdd480947b77`: 327 commits on main (2026-10-03 to 2026-12-08) and 26 open pull requests.

A tree rule reports a change when a file it touched holds more occurrences after the change than before. AMW004 reports a commit with no sign off. AMW005 did not exist when this work merged, so the column counts pull requests that attached no run output of any kind. An open pull request that carries an evidence block is checked as the rule checks it. Dependabot pull requests are not checked, as in the workflow.

## Merged work

| Rule | Changes it would have reported | Occurrences added | Occurrences removed |
| --- | ---: | ---: | ---: |
| AMW001 `dash-in-copy` | 6/327 (1%) | 1076 | 58 |
| AMW002 `apache-code-imports-gateway` | 0/327 (0%) | 0 | 0 |
| AMW003 `suppression-comment` | 56/327 (17%) | 418 | 10 |
| AMW004 `commit-sign-off` | 98/327 (29%) | | |
| AMW005 `pr-evidence` | 286/327 (87%) | | |

### By month

| Month | Changes | AMW001 | AMW002 | AMW003 | AMW004 | AMW005 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 2026-10 | 207 | 4 | 0 | 38 | 89 | 182 |
| 2026-11 | 74 | 2 | 0 | 7 | 5 | 61 |
| 2026-12 | 46 | 0 | 0 | 11 | 4 | 43 |

### By agent

| Agent | Changes | AMW001 | AMW002 | AMW003 | AMW004 | AMW005 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| unknown (metacode/) | 70 | 1 | 0 | 16 | 32 | 69 |
| claude | 54 | 0 | 0 | 12 | 1 | 52 |
| unknown (agent/) | 38 | 0 | 0 | 5 | 37 | 37 |
| dependabot | 31 | 0 | 0 | 0 | 0 | 0 |
| unknown (fix/) | 24 | 0 | 0 | 2 | 7 | 24 |
| codex | 14 | 1 | 0 | 2 | 1 | 13 |
| unknown | 12 | 1 | 0 | 3 | 2 | 8 |
| hermes | 12 | 1 | 0 | 4 | 0 | 12 |
| cursor | 12 | 1 | 0 | 2 | 0 | 11 |
| grok | 9 | 0 | 0 | 0 | 4 | 9 |
| unknown (ci/) | 7 | 0 | 0 | 0 | 4 | 7 |
| muse | 6 | 0 | 0 | 2 | 0 | 6 |
| unknown (split/) | 4 | 0 | 0 | 2 | 0 | 4 |
| unknown (fleet-1124-w2/) | 4 | 0 | 0 | 0 | 0 | 4 |
| unknown (devops/) | 3 | 0 | 0 | 0 | 2 | 3 |
| unknown (chore/) | 3 | 0 | 0 | 0 | 3 | 3 |
| unknown (docs/) | 3 | 0 | 0 | 0 | 1 | 3 |
| unknown (feat/) | 2 | 0 | 0 | 1 | 1 | 2 |
| unknown (g1/) | 2 | 0 | 0 | 1 | 1 | 2 |
| unknown (port/) | 2 | 0 | 0 | 1 | 0 | 2 |
| pi | 2 | 0 | 0 | 0 | 1 | 2 |
| kimi | 2 | 0 | 0 | 0 | 0 | 2 |
| unknown (fleet-1124-w3/) | 2 | 0 | 0 | 1 | 0 | 2 |
| oz | 2 | 0 | 0 | 0 | 0 | 2 |
| unknown (sdk/) | 1 | 0 | 0 | 0 | 1 | 1 |
| unknown (test/) | 1 | 0 | 0 | 0 | 0 | 1 |
| unknown (site/) | 1 | 1 | 0 | 0 | 0 | 1 |
| gemini | 1 | 0 | 0 | 0 | 0 | 1 |
| codex+gemini | 1 | 0 | 0 | 1 | 0 | 1 |
| claude+cursor | 1 | 0 | 0 | 1 | 0 | 1 |
| unknown (ramp/) | 1 | 0 | 0 | 0 | 0 | 1 |

### AMW001: changes that added the most

| Change | Date | Agent | Added | First files |
| --- | --- | --- | ---: | --- |
| `c63f8551fe` | 2026-10-03 | unknown | 973 | `examples/README.md`, `gateway/DEMO_SCRIPT.md`, `gateway/DESIGN_PARTNER_GUIDE.md` |
| #200 | 2026-10-24 | unknown (site/) | 64 | `site/README.md`, `site/fonts/OFL.txt`, `site/fonts/README.md` |
| #400 | 2026-11-17 | cursor | 33 | `spec/remote-effect-replay.md` |
| #84 | 2026-10-17 | unknown (metacode/) | 3 | `examples/README.md` |
| #295 | 2026-11-03 | codex | 2 | `gateway/app/services/signing_keys.py` |
| #232 | 2026-10-31 | hermes | 1 | `gateway/app/routers/mcp.py` |

### AMW003: changes that added the most

| Change | Date | Agent | Added | First files |
| --- | --- | --- | ---: | --- |
| `c63f8551fe` | 2026-10-03 | unknown | 225 | `gateway/app/core/auth.py`, `gateway/app/core/blob.py`, `gateway/app/core/durable_state.py` |
| #149 | 2026-10-19 | unknown (agent/) | 28 | `gateway/app/routers/mcp.py`, `gateway/ruff.toml`, `gateway/scripts/awi_representation_benchmark.py` |
| #216 | 2026-10-24 | muse | 23 | `gateway/app/services/approval_gate.py`, `gateway/tests/conftest.py`, `gateway/tests/test_approval_gate.py` |
| #47 | 2026-10-17 | unknown (metacode/) | 13 | `gateway/tests/test_core_db_qa.py` |
| #187 | 2026-10-22 | claude | 9 | `gateway/tests/test_mcp_dispatch_status_lookup.py` |
| #450 | 2026-12-05 | codex+gemini | 8 | `gateway/tests/test_tool_contract_registry.py` |
| #211 | 2026-10-24 | hermes | 7 | `gateway/app/replay/policy_replay.py`, `gateway/tests/test_policy_replay.py` |
| #48 | 2026-10-24 | unknown (metacode/) | 6 | `integrations/autogen-agent-middleware/tests/test_terms_and_schemas.py`, `integrations/crewai-agent-middleware/tests/test_terms_and_sync.py`, `integrations/framework_integrations/tests/test_tool_factories.py` |
| #52 | 2026-10-17 | unknown (metacode/) | 5 | `gateway/tests/test_spec_conformance.py` |
| #210 | 2026-10-24 | hermes | 5 | `gateway/tests/test_cross_tenant_refusal_replay.py` |
| #245 | 2026-10-31 | hermes | 5 | `gateway/app/core/product_analytics.py`, `gateway/app/services/api_key_service.py` |
| #372 | 2026-12-08 | claude | 5 | `sdk/python/tests/test_mcp_tool_schema.py` |

## Open pull requests

| Pull request | Agent | AMW001 | AMW002 | AMW003 | AMW004 | AMW005 |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| #393 | codex |  |  |  | 1 | no output |
| #425 | unknown (fleet-1124-w3/) |  |  |  |  | no output |
| #428 | unknown (ramp/) |  |  | 1 |  | no output |
| #438 | dependabot | not checked | not checked | not checked | not checked | not checked |
| #446 | cursor | 1 |  | 1 | 2 | no output |
| #447 | cursor |  |  |  |  | no output |
| #449 | cursor |  |  |  | 10 | no output |
| #451 | cursor |  |  |  |  |  |
| #452 | cursor | 13 |  | 20 |  | no output |
| #453 | cursor |  |  |  |  | no output |
| #454 | cursor | 13 |  | 24 | 1 | no output |
| #456 | cursor |  |  | 19 | 10 | no output |
| #457 | codex |  |  |  | 1 | no output |
| #458 | codex | 1 |  | 2 | 4 | no output |
| #459 | claude |  |  |  |  | no output |
| #461 | claude |  |  | 1 |  | no output |
| #465 | codex |  |  | 1 | 1 | no output |
| #467 | claude |  |  | 2 | 1 | no output |
| #480 | unknown (fix/) |  |  |  | 2 | no output |
| #481 | unknown (docs/) |  |  |  | 2 | no output |
| #482 | claude |  |  |  |  | no output |
| #483 | claude |  |  |  |  | no output |
| #484 | claude |  |  |  |  | no output |
| #485 | claude |  |  | 4 |  | no output |
| #487 | codex |  |  | 5 |  | no output |
| #488 | cursor |  |  |  |  | no output |

Tree rule cells count new occurrences. AMW004 counts commits with no sign off. An empty cell means the rule reports nothing. Dependabot pull requests are not checked.
