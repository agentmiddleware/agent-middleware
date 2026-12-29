---
description: Spec RFC rules and verifier vector reproducibility for Apache-2.0 paths
applyTo: "spec/**,verifier/**"
---

# Spec and verifier

License: Apache-2.0 for both `spec/` and `verifier/`. Do not import the gateway package `app` from these trees.

## Spec RFC rules

- Normative changes under `spec/` (protocol meaning, field semantics, signing rules, version promises) require an RFC issue first. Use `.github/ISSUE_TEMPLATE/spec-rfc.md` and link the issue from the PR.
- Editorial fixes that do not change meaning may skip a separate RFC when labeled clearly; when unsure, open an RFC.
- Status remains draft until maintainers say otherwise. Breaking format changes bump the version. See `spec/README.md` and `CONTRIBUTING.md`.

## Vector reproducibility

Shared vectors live in `spec/test-vectors/` (`receipts.json`, `permits.json`, and tampered variants). Independent verifiers must agree:

```bash
uv run --no-project --isolated --python 3.12 --with-editable './sdk/python[verify]' python verifier/check_vectors.py
```

TypeScript verifier: `cd sdk/typescript && npm test` (Node 22.18+).

Rules for vector and verifier work:

- Verifiers check transmitted `signing_input` bytes; they must not re-serialize before verifying.
- Do not hand-write product receipts or permits as "real" examples. Vectors are fixed test artifacts with expected outcomes; keep them reproducible and regenerable from the documented generator when one exists.
- A change to normative text or vectors must keep `python verifier/check_vectors.py` green. Capture evidence with `python3 scripts/correction_loop/evidence.py -- ...` for the PR Validation section.
- Exit codes for the receipt CLI: `0` verified, `1` rejected, `2` cannot tell (unknown key or malformed input). Treat `2` as "fetch the key set", not fraud.

## Change discipline

- Never skip or weaken vector checks to pass CI.
- Apache-2.0 code here must stay free of gateway `app` imports (AMW002).
