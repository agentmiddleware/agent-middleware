---
name: distill-lesson
description: Distill new friction-log entries into routed, human-reviewed proposals. Use only when explicitly invoked for a distillation pass.
---

# Distill a lesson

1. Read only new entries in `.muse-state/friction/` since the last clean
   cursor. Never advance the cursor on error - stop and report instead.
2. Route each repeated pattern:
   - Deterministic repeat failure (seen 2+ times) → a hook or test first.
   - Multi-step procedure → a `SKILL.md` proposal.
   - Dated repo fact → `.agents/memory/<topic>.md`.
   - Policy change → a proposed AGENTS.md PR diff.
3. Output proposals only. A human PR is the gate for every route.
