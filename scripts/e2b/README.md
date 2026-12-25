# E2B failure lab runner

Runs the twenty-three AMW Preview `failure_lab` scenarios (T01 through T23), each
in its own [E2B](https://e2b.dev) cloud sandbox, in parallel.

The scenarios live in this repository under `gateway/failure_lab/scenarios/`.
They cover concurrent retries with the same request key, lost responses and
timeouts, crashes before and after dispatch, budget and revocation races,
receipt tampering, and related failure modes. The same package also exists in
`agentmiddleware/agent-middleware-api` (flat layout). This harness accepts either
checkout via `--repo-root`.

## Local dry run (no E2B key)

From the repository root, with `uv` on your `PATH`:

```bash
chmod +x scripts/e2b/run_failure_tests
./scripts/e2b/run_failure_tests --dry-run
./scripts/e2b/run_failure_tests --dry-run --tier fast
./scripts/e2b/run_failure_tests --dry-run --test T03 --test T05
./scripts/e2b/run_failure_tests --list
```

Dry run uses the same scenario selection and summary table as the E2B path.
It does not create sandboxes and does not read `E2B_API_KEY`. On POSIX each local
scenario runs in a separate process group. A command timeout, SIGTERM or
Ctrl-C stops the wrapper and its descendants in that group. On other
platforms the runner terminates the direct child only.

List mode needs no sandbox credentials. Payloads read regular files and directory trees from the committed revision, excluding local edits and untracked files.

## Reading the results

`VERDICT` shows whether the scenario's claim held. `MATCHED EXPECTATION`
compares that observation with the documented behavior. `RUNNER` can show
`PASS` when the verdict is `FAIL`. T04, T17 and T18 deliberately check claims
that go beyond the gateway's guarantees, and T06 did until the duplicate guard
became the default.

- **T04, crash before dispatch.** If the gateway crashes just after recording
  the key, nothing has been reserved, charged or sent. Recovery can release the
  key so a retry reaches the tool for the first time. That contradicts the
  scenario's claim that a retry with the same key never reaches the tool.
  It normally shows `FAIL`, `yes`, `PASS`.
- **T06, agent restart with a new key.** With the duplicate guard on (the
  default), the gateway refuses a fresh key for the same permit, tool and
  arguments, so T06 normally shows `PASS`, `yes`, `PASS`. Under a new permit,
  with changed arguments, or with the guard set to `log` or `off`, the gateway
  treats a fresh key as a new operation and can charge twice. Keep the original
  key when retrying the same business operation.
- **T17, agent restart under a new permit, and T18, agent restart with a
  regenerated operation id.** The duplicate guard matches on the permit and a
  request hash that covers every argument, so it misses both replans, and the
  gateway executes or charges the refund again. Both normally show `FAIL`,
  `yes`, `PASS`.
- **T19, agent restart against a provider-shaped downstream.** The `FAIL` is
  the direct baseline's: a downstream whose idempotency is scoped to the
  request key, as payment processors document it, executes the restart twice.
  The gateway refuses the replan. It normally shows `FAIL`, `yes`, `PASS`.

An unexpected result, a missing report or a failed command fails the runner
and makes it exit nonzero.
When a scenario process exits nonzero with empty stdout (common after exit
137 / SIGKILL), the summary reports that exit status, with an out-of-memory
hint for 137, instead of only "no scenario report". On exit 137 the E2B path
retries the scenario command once in the same sandbox before failing. The
summary counts scenario verdicts and runner checks separately.

To test the report format offline from the repository root, run
`uv run --directory gateway --with-requirements requirements.txt python -m pytest -q tests/test_failure_lab_e2b_runner.py`.
These tests also run under `make test` in `gateway/`.

## E2B run

The host needs the `e2b` package. Use `uv run --with` so the documented
developer setup does not require a permanent install:

```bash
export E2B_API_KEY='your key from e2b.dev'
uv run --with 'e2b>=2.0.0,<3' python scripts/e2b/run_failure_tests
```

Without `E2B_API_KEY` and without `--dry-run`, the script exits 2 with a clear
message. If the key is set but `e2b` is missing, it also exits 2 before any
sandbox is created. The key is read only from the environment and is never
printed. Use e2b 2.x: `Sandbox.create` is not available in 1.0.0.

The payload uploaded to each sandbox contains only files committed at HEAD, so
untracked local files and local edits never leave the machine. The runner needs git and a git
checkout, and exits 2 without one. On top of that, any path component that
matches a secret, database or virtualenv pattern (`.env*` including
`.env.example`, `*.pem`, `*.key`, `*.db`, `.venv*`, and similar) is excluded,
filters apply to the committed git path before any rename into the tarball, and
a pack path that is a symlink (or resolves through one) is refused.

Useful flags:

| Flag | Default | Meaning |
| --- | --- | --- |
| `--concurrency` | 10 | Cap on parallel sandboxes (or local workers) |
| `--sandbox-timeout` | 1860 | E2B sandbox lifetime in seconds (setup + scenario + one OOM retry) |
| `--command-timeout` | 600 | Per scenario command timeout in seconds |
| `--sandbox-template` | E2B base | Template id or alias (use a larger one if ~0.5 GiB is tight) |
| `--repo-root` | this repo | Point at a monorepo or api-style checkout |

Each sandbox is killed in a `finally` block, including on errors and timeouts.
On SIGTERM or SIGINT the runner also kills any still-tracked sandboxes and
cancels unfinished worker futures.

## CI

`.github/workflows/e2b-failure-lab.yml` runs only on `workflow_dispatch`. It
uses `secrets.E2B_API_KEY` and skips cleanly when that secret is missing. It is
not a required check and does not run on push or pull request, so ordinary CI
does not spend sandbox credits.

## Rough cost per full run

E2B bills per second of running sandbox time. On the default base template
(2 vCPU, 0.5 GiB RAM) that is about `$0.00003025` per second.

A full run of twenty-three scenarios with a concurrency cap of 10 creates
twenty-three sandboxes. Most of the bill is install and boot, not the scenario itself. A
realistic full run is often on the order of `$0.10` to `$0.50` of usage,
depending on how long `uv` install takes in each sandbox. The runner prints a
usage estimate from summed sandbox durations after each E2B run.

Keep this workflow manual so E2B credits last.
