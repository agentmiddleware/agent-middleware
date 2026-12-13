# Correction review

Corrections in this review: 578 (whole log).
With a pattern: 524. Without one: 54.

A pattern repeats when it shows up on two or more pull requests.

| Pattern | Status | Enforced by, or note | Corrections | High signal | Pull requests | First | Last | On main now |
| --- | --- | --- | ---: | ---: | ---: | --- | --- | ---: |
| Invented data where the product must supply the record (`synthetic-data`) | candidate | Needs a written definition of what counts as product-recorded data before a rule can be exact. | 34 | 31 | 29 | 2026-10-22 | 2026-12-08 |  |
| Error swallowed or hidden (`swallowed-error`) | candidate |  | 9 | 0 | 9 | 2026-10-04 | 2026-11-04 |  |
| OpenAPI description out of step with the routes (`openapi-drift`) | candidate | A check exists: gateway/scripts/export_openapi.py --check runs in the trust release gate, which is not a required check. | 11 | 2 | 7 | 2026-10-05 | 2026-10-27 |  |
| Normative spec change with no RFC issue (`spec-change-without-rfc`) | candidate |  | 5 | 1 | 4 | 2026-10-22 | 2026-12-08 |  |
| Broken or wrong link in documentation (`broken-link`) | candidate |  | 4 | 1 | 4 | 2026-10-17 | 2026-10-26 |  |
| Test depends on chance, the clock, or timing (`test-nondeterminism`) | candidate |  | 3 | 1 | 2 | 2026-10-24 | 2026-10-25 |  |
| Em or en dash in user facing copy (`dashes-in-copy`) | check | AMW001 | 14 | 7 | 7 | 2026-10-22 | 2026-11-18 | 1076 |
| Commit without a Signed-off-by trailer (`commit-not-signed-off`) | check | AMW004 | 7 | 7 | 5 | 2026-10-22 | 2026-10-24 | 96 of 327 commits |
| Claim of a passing run with no attached output (`no-run-evidence`) | check | AMW005 | 2 | 2 | 2 | 2026-10-24 | 2026-11-05 |  |
| Apache-2.0 code depends on the gateway package (`sdk-imports-gateway`) | check | AMW002 | 1 | 1 | 1 | 2026-10-24 | 2026-10-24 | 0 |
| Comment silences a checker or excuses a workaround (`suppression-or-workaround-comment`) | check | AMW003 | 1 | 1 | 1 | 2026-10-24 | 2026-10-24 | 408 |
| Retry or replay can repeat an effect (`idempotency-or-replay`) | judgment |  | 121 | 26 | 50 | 2026-10-17 | 2026-12-12 |  |
| Documentation contradicts or omits the new behavior (`docs-out-of-step`) | judgment |  | 31 | 5 | 27 | 2026-10-05 | 2026-11-30 |  |
| Tenant, wallet or ownership boundary not enforced (`tenant-or-ownership-boundary`) | judgment |  | 51 | 11 | 25 | 2026-10-18 | 2026-12-12 |  |
| Race or concurrency fault (`race-or-concurrency`) | judgment |  | 37 | 9 | 20 | 2026-10-04 | 2026-12-12 |  |
| Behavior change with no test (`missing-test`) | judgment |  | 28 | 14 | 19 | 2026-10-22 | 2026-12-12 |  |
| CI workflow or repository script fault (`ci-workflow-config`) | judgment |  | 58 | 11 | 17 | 2026-10-04 | 2026-12-13 |  |
| Migration breaks an existing database or cannot roll back (`migration-safety`) | judgment |  | 30 | 9 | 16 | 2026-10-18 | 2026-12-08 |  |
| Response reveals state it should hide (`information-leak`) | judgment |  | 18 | 6 | 12 | 2026-10-17 | 2026-12-08 |  |
| No limit, cap or timeout on a resource (`unbounded-resource`) | judgment |  | 13 | 2 | 10 | 2026-10-04 | 2026-12-08 |  |
| Secret or key printed, logged or lost (`secret-exposure`) | judgment |  | 4 | 2 | 1 | 2026-10-26 | 2026-10-26 |  |
| Branch conflicts with main or is behind it (`branch-not-current`) | existing-check | main ruleset: branch must be up to date before merge | 11 | 10 | 9 | 2026-10-22 | 2026-12-03 |  |
| Review threads left open at QA (`unresolved-review-threads`) | existing-check | main ruleset: review threads must be resolved | 12 | 12 | 7 | 2026-10-24 | 2026-10-27 |  |
| Required CI red or not run on the head commit (`ci-red-or-not-run`) | existing-check | required checks: CI result, gitleaks, Engine Review Pass | 6 | 6 | 5 | 2026-10-22 | 2026-10-24 |  |
| Secret, key, .env file or local database committed (`secret-or-local-file-committed`) | existing-check | required check gitleaks, and the pre-commit secret scan | 8 | 4 | 5 | 2026-10-04 | 2026-10-23 |  |
| Test that cannot fail (`tests-cannot-fail`) | existing-check | gateway/tests/test_quality_gate.py and the ruff PT rules | 1 | 1 | 1 | 2026-10-26 | 2026-10-26 |  |
| Migration chain must keep a single Alembic head (`alembic-single-head`) | existing-check | gateway/tests/test_api_chain_port_migrations.py::test_single_head_and_ported_order | 2 | 2 | 1 | 2026-10-22 | 2026-10-26 |  |
| Force push or admin merge (`force-push-or-admin-merge`) | existing-check | main ruleset: no force push to main, linear history. Force pushes to a pull request branch are not checked. | 2 | 2 | 0 | 2026-10-22 | 2026-10-22 |  |

## What each status means

- `candidate`: a deterministic check looks possible. It needs the maintainer's yes before anyone builds it.
- `check`: a rule in `scripts/correction_loop/checks.py` reports it. It stays advisory until the maintainer approves it as a required check.
- `judgment`: needs a reviewer. No check is proposed.
- `existing-check`: a required check, a test or the main ruleset already stops it.

## High signal corrections with no pattern

Read these when you look for the next pattern. Add a pattern to `scripts/correction_loop/patterns.json` when two or more belong together.

- 2026-10-22 #187 (claude, codex-review): Wire status lookups into the running reconciler
- 2026-10-22 #187 (claude, codex-review): Apply the normal response guards to lookup results
- 2026-10-22 #188 (unknown (fix/), codex-review): Preserve pending human-approval responses
- 2026-10-22 rule-d74b1db1 (all, maintainer): Use one branch per issue.
- 2026-10-22 rule-ebbdffbb (all, maintainer): Never touch the archived `agent-middleware-api` repository.
- 2026-10-23 rule-2a8c163e (all, maintainer): Keep changes small and on one branch per issue. Do not touch the archived `agent-middleware-api` repository.
- 2026-10-24 #216 (muse, bugbot): Pause payload breaks input_required clients
- 2026-10-24 #216 (muse, bugbot): Sync store breaks the async engine
- 2026-10-24 #45 (unknown (metacode/), bugbot): Failed top-up retries stay stuck
- 2026-10-24 #58 (unknown (metacode/), codex-review): Validate redirect destinations before the browser follows them
- 2026-10-24 #58 (unknown (metacode/), bugbot): Allowed HTTP redirects are always aborted
- 2026-10-24 #72 (unknown (metacode/), codex-review): Propagate the HTTP request through legacy auth dependencies
- 2026-10-25 #215 (unknown (g1/), bugbot): Relative paths bypass permit folders
- 2026-10-25 #215 (unknown (g1/), bugbot): Teardown errors hide successful writes
- 2026-10-25 #235 (muse, codex-review): Provide a PostgreSQL driver compatible with the synchronous engine
- 2026-10-25 #235 (muse, bugbot): Postgres read-only fence never succeeds
- 2026-10-25 #235 (muse, bugbot): Sync engine lacks Postgres driver
- 2026-10-25 #28 (unknown (metacode/), bugbot): Missing head error is retryable
- 2026-10-26 #219 (kimi, amw-qa): FAIL (gate): PR's own condition "Do not merge until https://api.agentmiddleware.dev/health returns 200", QA probe got HTTP 000 at review time.
- 2026-10-26 #245 (hermes, codex-review): Allow the new dotenv entries through Settings validation
- 2026-10-26 #254 (hermes, bugbot): Rehash breaks keys during rolling deploys
- 2026-10-27 #243 (grok, amw-qa): Still blocking: gateway/docs/constant-test-loop.md:121-122 runs `gh secret set ...
- 2026-10-27 #265 (grok, codex-review): Stop all serving writers before restoring the database
- 2026-11-03 #295 (codex, codex-review): Preserve verification of receipts signed before the JCS change
- 2026-11-03 #295 (codex, codex-review): Keep the downloadable offline verifier self-contained
- 2026-11-03 #295 (codex, bugbot): Audit signatures fail after hash rebuild
- 2026-11-18 #402 (cursor, bugbot): Temp notes path type error
- 2026-11-18 #402 (cursor, bugbot): Dogfood tool never gets registered
- 2026-11-29 #393 (codex, bugbot): Permit spent drops twice after refund
- 2026-12-05 #456 (cursor, bugbot): Audit chain order is unstable
- 2026-12-07 #329 (claude, cursor): FAIL verdict with no reason given.
- 2026-12-08 #330 (claude, bugbot): Upstream audit drops unsigned debt
- 2026-12-08 #420 (unknown (fleet-1124-w2/), bugbot): Discovery still points at old API
- 2026-12-08 #452 (unknown (amw/), bugbot): Audit chain order is not stable
- 2026-12-08 #454 (unknown (amw/), codex-review): Enforce the persisted task turn ceiling before dispatch
- 2026-12-08 #454 (unknown (amw/), bugbot): Fallback key impersonates any worker
- 2026-12-08 #454 (unknown (amw/), bugbot): Audit chain tail sort is unstable
- 2026-12-08 #454 (unknown (amw/), bugbot): Limiter commits outside dispatch transaction
- 2026-12-08 #461 (claude, bugbot): Percent-encoded refs hide regular expressions
- 2026-12-08 #461 (claude, bugbot): Nested $id resolves refs from root
