# Run AMW jobs on E2B

Use `jobs.py` for authorized testing of committed AMW code. From the root of a
trusted checkout with `uv`, set `E2B_API_KEY` in the host environment or a
gitignored, owner-only `.env`. Keep the key out of commands, prompts and commits.
Use the approved sponsor workspace when configured. The default runs the
focused gateway regression suite. Each job consumes E2B credits.

```sh
uv run --no-env-file --locked --python 3.12 scripts/e2b/jobs.py
uv run --no-env-file --locked --python 3.12 scripts/e2b/jobs.py sdk
uv run --no-env-file --locked --python 3.12 scripts/e2b/jobs.py gateway tests/test_packaging_deps.py
uv run --no-env-file --locked --python 3.12 scripts/e2b/jobs.py --rev HEAD lab T04 T06
```

Where the `amw-e2b` launcher is installed, use it in place of the entire
command through `jobs.py`. The launcher uses its installed runner, even when
testing another branch. The source revision always comes from the calling
AMW checkout.

| Job | Coverage |
| --- | --- |
| `gateway` | Packaging, duplicate protection, restart, uncertain delivery and failure runner tests. Optional gateway-relative test paths replace the default selection. |
| `pilot` | The gateway's `make test-innovation-pilot` using test doubles. |
| `sdk` | Python SDK tests, published receipt vectors, source distribution and wheel build. Build outputs stay in the disposable sandbox. |
| `typescript` | Install with the npm lockfile, lint, type-check, build and test the TypeScript SDK on Node 22. |
| `integrations` | Agent framework wrappers, including LangChain tool creation. |
| `site` | Build pages and check the E2B sponsor badge and the public receipt verifier. |
| `lint` | Pinned Ruff checks and formatting for the gateway, Python SDK and E2B scripts. Runs the offline runner unit tests when present at the chosen revision. |
| `lab` | Existing failure lab. Supply scenario IDs or omit them to run all scenarios in the selected revision, with at most four concurrent sandboxes. |
| `agent` | A standalone Python, Node or Bash snippet supplied on standard input. |

## Private dependency template

A trusted maintainer can build a private E2B template for the seven project
jobs. Review the committed dependency files first. Building and running
sandboxes consume E2B resources. From a trusted checkout, run

```sh
uv run --no-env-file --locked --python 3.12 scripts/e2b/jobs.py build-template
```

The builder reads the committed gateway requirements and dev requirements,
the Python SDK's `pyproject.toml` and the TypeScript SDK's `package-lock.json`.
It uses an empty build context and sends only public dependency coordinates,
installation commands and a dependency fingerprint. It keeps the AMW checkout
and host credentials out of the image. It refuses to replace an existing
template. The image contains Python 3.12, uv, a gateway environment, Node 22
and caches for offline Python and npm installs. Dependencies with version
ranges resolve at build time. Pin the resulting build for repeatable checks.

Verify the printed private template ID and set the printed
`AMW_E2B_TEMPLATE` value in the trusted runner environment. It includes the
build UUID. A branch cannot select a template via a checked-in file. The
installed launcher can pin this value directly. Verify a candidate with
`amw-e2b gateway tests/test_packaging_deps.py` once configured. Check the
commit, build, test results, skips and teardown. Compare with
`amw-e2b --base gateway tests/test_packaging_deps.py` only when online
dependency preparation is authorized. Readiness measures time from the
sandbox create request through setup. It excludes host preparation and
the provider's template lookup.

The pinned path checks the dependency fingerprint, template privacy,
sandbox identity and disabled internet access before uploading source.
The SDK comes from the selected commit. A changed manifest, missing package
or failed check stops the job. Review dependency changes and build a new
image before updating the pin. There is no automatic online retry.
`agent` and `lab` keep their separate environments.

## Scope and cleanup

- Jobs take regular files only from the Git commit shown in the output. The
  launcher rejects dirty inputs by default. `--rev HEAD` deliberately tests
  the last commit. `--rev <sha>` can select a locally available PR commit.
  The result says nothing about later changes. Review committed inputs before
  upload. Path filters cannot recognize every embedded secret.
- Pinned jobs start offline. With no pin, or an explicit `--base`, project
  jobs prepare trusted dependencies online and disable internet access
  before running checks. The separate failure lab
  retains its own network, retry and shutdown behavior. See below for how
  to interpret an expected failure. No production or live provider checks run
  by default.
- For an isolated agent task, pipe only reviewed, nonsensitive source (UTF-8,
  64 KiB maximum) into `amw-e2b agent python`, `amw-e2b agent node` or
  `amw-e2b agent sh`. The sandbox starts with internet disabled, no checkout
  and no host environment. The built-in input check is only a backstop.
  Never include credentials, personal data, logs or customer payloads.
- Each new job requests a fresh sandbox and stops it on exit, including
  failures. Project sandboxes expire after ten minutes at most and snippets
  after 90 seconds. A nonzero exit, interruption or unconfirmed cleanup
  requires checking the sandbox status before retrying. There is no local
  fallback. Treat remote output as untrusted text.
- These checks supplement required CI, independent review and explicit
  approvals. No agent gains permission to spend, send, deploy or merge.

Run `python3 -B -m unittest discover -s scripts/e2b` for the offline launcher tests.

## Failure lab runner

Runs each registered AMW Preview `failure_lab` scenario in its own
[E2B](https://e2b.dev) cloud sandbox. The 23 scenarios are T01 through T20
and T24 through T26. Use `--list` for the IDs and tiers in your checkout.

The scenarios live in this repository under `gateway/failure_lab/scenarios/`.
They cover concurrent retries with the same request key, lost responses and
timeouts, crashes before and after dispatch, budget and revocation races,
receipt tampering, and related failure modes. The same package also exists in
`agentmiddleware/agent-middleware-api` (flat layout). This harness accepts either
checkout via `--repo-root`.

## Run one command

From the repository root, set `E2B_API_KEY` in your shell or in the gitignored
`.env` file. Use the secret beginning with `e2b_`. The shell value takes
precedence. Keep the secret out of commits and logs.

```bash
uv run --locked --python 3.12 scripts/e2b/hello.py
```

The example creates one sandbox, prints its ID, runs `echo "Hello from E2B"`
and prints stdout and the exit code. It lets the sandbox expire on E2B's
default timeout. The failure lab below still shuts down its own sandboxes.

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
`PASS` when the verdict is `FAIL`. T04, T17, T18 and T26 check claims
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
- **T20 and T24 through T26, signed refund controls.** T20 preserves the
  approved operation across a new permit. T24 also changes the tool's
  `operation_id`. T25 checks that an independently approved equal installment
  can execute. In T26 the issuer gives a replan a new `business_operation_id`.
  The second effect falls outside the pilot's guarantee and the expected
  output is `FAIL`, `yes`, `PASS`.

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

A full run creates one sandbox per scenario, with up to 10 running at a
time by default. Installation and startup count toward usage. The runner
prints a cost estimate from summed sandbox durations after each E2B run.

Keep this workflow manual so E2B credits last.
