# PR Guards - known facts (verified live 2026-12-16)

- The Engine Review Pass gate lives in `.github/workflows/engine-review-pass.yml`.
  Its `ALLOWED_REVIEWER_ENGINES` set (line 64) is: claude, codex, cursor,
  gemini, grok, muse, kimi, pi, deepseek, hermes, antigravity,
  visual-designer, product-designer, oz.
- `qwen` is NOT on the allowlist. A local qwen3-coder review marker does not
  clear the gate; the `muse/qwen-allowlist` run failed the Engine Review
  Pass in about 6 seconds, consistent with a fast allowlist rejection at the
  marker check (workflow lines 287 and 356), not a substantive review failure.
- The gate's own deterministic test is fast and always-on in CI:
  `node --test scripts/ci/engine-review-pass.test.mjs`
  (job `engine-review-pass-tests` in `.github/workflows/ci.yml`).
  The Muse Stop hook runs exactly this command.
- A marker counts only in a pull request review, not in a comment.
