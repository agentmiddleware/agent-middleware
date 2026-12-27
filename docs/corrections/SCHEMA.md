# Correction log schema

Machine-readable corrections live in [`../corrections.jsonl`](../corrections.jsonl).
Each line is one JSON object. Do not invent entries: every row must cite a PR,
issue, or commit that already exists in this repository.

## Fields

| Field | Type | Required | Meaning |
| --- | --- | --- | --- |
| `id` | string | yes | Stable id, for example `corr-2026-12-05-permit-release-once`. |
| `date` | string | yes | ISO date (`YYYY-MM-DD`) of the correction evidence. |
| `repo` | string | yes | Always `agentmiddleware/agent-middleware` for this log. |
| `agent` | string | yes | Authoring engine or human label from the evidence (`claude`, `cursor`, `codex`, `grok`, `human`, `unknown`). |
| `what_was_wrong` | string | yes | Short factual description of the defect or anti-pattern. |
| `correction` | string | yes | What reviewers or follow-up commits required instead. |
| `repeated` | boolean | yes | `true` when the same theme appears in more than one cited evidence item. |
| `evidence` | array | yes | One or more citations. Each item has `kind` (`pr`, `issue`, `commit`) and `url` or `sha`. |
| `theme` | string | yes | Grouping key used by the grouping script (kebab-case). |
| `candidate_check` | string or null | no | Suggested deterministic check id when known. |

## Example

```json
{"id":"corr-2026-11-26-em-dash","date":"2026-11-26","repo":"agentmiddleware/agent-middleware","agent":"human","what_was_wrong":"User-facing docs used em/en dashes.","correction":"Replace long dashes with commas, colons, or parentheses.","repeated":true,"evidence":[{"kind":"pr","url":"https://github.com/agentmiddleware/agent-middleware/pull/419"},{"kind":"issue","url":"https://github.com/agentmiddleware/agent-middleware/issues/250"}],"theme":"em-dash-copy","candidate_check":"amw-no-em-dash"}
```

## Workflow

1. Append a real correction to `docs/corrections.jsonl`.
2. Run `python3 .github/scripts/corrections/group_corrections.py`.
3. For a new candidate, run `python3 .github/scripts/corrections/baseline_counts.py` and commit the updated baseline.
4. Add or extend a check under `.github/scripts/corrections/checks/`.
5. Keep the check **warn-only** until the owner flips it to required (see `docs/corrections/candidates.md`).
