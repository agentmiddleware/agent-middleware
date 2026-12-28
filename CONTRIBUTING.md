# Contributing to AMW

Thank you for helping improve AMW, Agent Middleware. AMW is a Preview, open-core project maintained by Chris Sellers, GitHub user PetrefiedThunder. The hosted AMW service is proprietary and is not part of this repository.

## Open-core licensing split

The repository has two contribution and licensing areas:

- `spec/`, `verifier/`, `sdk/python/`, `sdk/typescript/`, `integrations/`, and `examples/` are Apache-2.0.
- `gateway/` is Fair Source under FSL-1.1-ALv2 (Functional Source License 1.1, Apache-2.0 future license). It is not OSI open source; each release converts to Apache-2.0 two years after it is published. See `LICENSING.md`.

Please check the license file and any applicable header before contributing. A contribution to a file is made under the license that applies to that area. Contributions to `gateway/` are therefore made under FSL-1.1-ALv2, not Apache-2.0.

We welcome bug fixes, tests, documentation, examples, integrations, SDK improvements, verifier improvements, and thoughtful design discussion. Contributions to the gateway are welcome when they fit the project direction and the FSL terms. We do not accept code for the hosted service through this repository.

## Developer setup

Python 3.11+, [`uv`](https://docs.astral.sh/uv/) (or pip), `make`, and Node 22.18+ for the TypeScript verifier.

```bash
git clone https://github.com/agentmiddleware/agent-middleware
cd agent-middleware
python -m venv .venv && . .venv/bin/activate
pip install -r gateway/requirements.txt -r gateway/requirements-dev.txt -e "./sdk/python[verify]" pytest pytest-xdist pytest-timeout

# gateway (FSL): full suite, about a minute in parallel
cd gateway && pytest tests -m "not production_trust" -n auto && cd ..

# SDK, integrations, spec vectors (Apache-2.0)
pytest sdk/python/tests
python verifier/check_vectors.py
(cd sdk/typescript && npm test)
```

`make -C gateway prove-trust-plane` and `make -C gateway demo-ambiguous-retry`
exercise the invariants end to end. Never commit `.env` files, keys, or local
databases; `pre-commit install` enables the secret scan locally.

## Lint and type-check versions

Local lint and type-check must use the blessed versions in
`gateway/requirements-dev.txt`. CI installs those same versions
(`.github/workflows/ci.yml`):

- ruff `0.17.6` (`RUFF_VERSION` in `.github/workflows/ci.yml` and `.github/workflows/lint.yml`)
- mypy `2.4.1` (`MYPY_VERSION`)
- pytest `9.2.0` (`PYTEST_VERSION`), which must satisfy the `pytest` floor in `gateway/requirements.txt`

`gateway/requirements.txt` pins mypy to `2.4.1` as well, so an application
install cannot float the type checker. Bump the dev lock, that requirements
pin, and the workflow env vars in the same change. CI installs `PYTEST_VERSION`
over the install from `requirements.txt`, so raising the `pytest` floor there
also means raising `PYTEST_VERSION`. `gateway/scripts/core_quality_gate.sh`
runs `ruff check .` and `mypy app/` with those pins.

The pre-commit mypy hook needs `uv`. Its first run needs package registry access
to build an isolated environment from the gateway requirements and this checkout's
editable Python SDK; later runs can use the uv cache.

## Developer Certificate of Origin

AMW uses the Developer Certificate of Origin, version 1.1. We do not require a Contributor License Agreement. By contributing, you certify that you have the right to submit the work under the applicable license and that you agree to the DCO.

Sign off each commit by adding a line like this to the commit message:

```text
Signed-off-by: Your Name <your.email@example.com>
```

You can usually add it automatically with:

```bash
git commit -s
```

Pull requests with commits that are not signed off may be asked to correct their history before merge.

## Spec changes and RFCs

Changes to the AMW protocol or other normative material in `spec/` must begin with an RFC issue. Explain the problem, goals, non-goals, compatibility effects, security considerations, and a proposed approach. Link the RFC issue from the pull request. A pull request should not change the normative spec until the RFC discussion has reached a clear decision.

Small editorial fixes do not need a separate RFC issue, but please label them clearly and avoid changing meaning without discussion.

## Pull request process

1. Open or find an issue that describes the problem or proposal. For spec changes, use the spec RFC template.
2. Create a focused branch from the current default branch.
3. Make the smallest coherent change, including documentation and tests where applicable.
4. Run the relevant checks locally and report the commands and results in the pull request.
5. Open a pull request using the template. Link related issues and call out compatibility, security, licensing, and migration concerns.
6. A maintainer will review the change. Review may take time because AMW currently has a solo maintainer.
7. Address requested changes in new commits where practical so the discussion stays easy to follow. A maintainer may ask for a clean or squashed history before merge.

Please do not claim production guarantees, traction, or exactly-once behavior unless the repository has explicitly documented and tested such a claim.

## Declaring the author engine (Engine Review Pass)

The `PR Guards` / `Engine Review Pass` check requires a pull request review (not a comment) whose body contains `REVIEW: PASS <engine> <40-char head SHA>`. The reviewer must be an OWNER, MEMBER, or COLLABORATOR, and the reviewer engine must differ from the author engine. Markers for older SHAs are ignored after a push, so request a fresh review after each push.

Branches whose first path segment is an engine name, `ci`, or `dependabot` (for example `claude/...` or `ci/...`) identify the author engine from the prefix. Other branches such as `fix/` and `amw/<area>-<slug>` must declare `Author-Engine: <engine>` in one or more of these ways:

- a commit trailer on its own line in the commit message (merge commits are ignored; every non-merge commit trailer counts)
- a standalone PR body line
- an `author-engine:<engine>` label

If more than one Author-Engine source is present, they must name the same set of author engines or the check fails. That set may contain more than one engine (for example two different trailers on non-merge commits), and a REVIEW: PASS from any engine in the set is ignored. No declaration on such a branch also fails. Allowed engines: `claude`, `codex`, `cursor`, `gemini`, `grok`, `muse`, `kimi`, `pi`, `qwen`, `hermes`, `antigravity`, `visual-designer`, `product-designer`, `oz`. Prefer the trailer: changing it changes the head SHA and invalidates old PASS markers. Editing the body or labels re-runs the check.

`oz` identifies the Warp/Oz authoring harness, not its dynamically selected
underlying model. Declare Oz-authored work as `Author-Engine: oz` (or use an
`oz/` branch prefix), rather than guessing a model or substituting another
existing identity. Every Oz run uses the same `oz` identity for this gate:
changing the underlying model or starting another Oz agent does not make its
review independent of an Oz author. Use a genuinely different supported
authoring/review engine for the required non-author PASS. Existing identities
retain their current meaning and behavior; this addition does not reclassify
them or change SHA, association, conflicting-metadata, or blocking-review rules.

Example commit message:

```text
fix ledger upstream status lookup

Author-Engine: claude

Signed-off-by: Example Contributor <contributor@example.com>
```

Example review body:

```text
REVIEW: PASS grok abcdef0123456789abcdef0123456789abcdef01
```

### Pull requests from forks

A pull request from a fork runs `PR Guards` with a read-only token, so the job cannot post a commit status or re-run other runs: its job result is the verdict. GitHub counts only the newest run of a workflow on a commit toward a required check ([troubleshooting required status checks](https://docs.github.com/en/pull-requests/how-tos/merge-and-close-pull-requests/troubleshooting-required-status-checks)), so the newest `PR Guards` run on the head commit decides, whichever pull request started it. For that reason a run fails while another open pull request has the same head SHA, unless both pull requests come from this repository. Its workflow files come from the pull request, so its result is only as trustworthy as the pull request's changes under `.github/`. For a pull request from a fork, a maintainer:

1. Updates the branch first if it is behind the base branch, or asks the contributor to. The `main` ruleset requires an up-to-date branch, and an update changes the head SHA.
2. Reviews the code, and every change under `.github/`, at the head SHA: before approving its workflow runs when GitHub asks for approval, and always before merging.
3. Posts the `REVIEW: PASS` review for that head SHA. The review starts a new `PR Guards` run that reads it. The maintainer approves that run if GitHub asks.
4. If `Engine Review Pass` fails because other open pull requests have the same head SHA, closes them. The failure message names the pull requests, and the first line of script output in the `Verify engine review pass` step names the pull request that started the run. If the newest run still waits for approval and shows no message, a search of the open pull requests for the head SHA (`is:pr is:open <SHA>`) finds them.
5. After closing them, looks at the status checks in the merge box at the bottom of the pull request's Conversation tab; the Checks tab does not show commit statuses. If the merge box lists a failing `Engine Review Pass` commit status, apart from the `PR Guards` check, a pull request from this repository posted it, and a run for a pull request from a fork cannot replace it. In that case the maintainer gets a new head SHA for the fork's pull request, by updating its branch if it is behind or by asking the contributor for a new commit, and repeats steps 1 to 3. Otherwise the maintainer posts the review again so that a new run starts. A re-run of an older run would stay in that run's check suite, which is older than the other pull requests' runs.
6. If `Engine Review Pass` still fails for another reason, re-runs the run that the failing check links to with Re-run failed jobs, or with `gh api -X POST repos/<owner>/<repo>/actions/runs/<run_id>/rerun-failed-jobs`. A re-run reads the reviews again but uses the workflow files of its original merge commit.

After any new commit, including a branch update, the maintainer repeats steps 1 to 3 for the new head SHA.

A pull request from this repository that fails because an open pull request from a fork has its head SHA recovers by closing that pull request and posting the review again.

## Commit style

Use a short, imperative subject line, preferably no longer than 72 characters. Add a blank line and a concise body when context is useful. Keep commits focused and use conventional prefixes when they improve clarity, for example:

```text
spec: clarify permit expiry
verifier: reject an invalid receipt signature
sdk: add Python receipt parsing example
```

Every commit submitted for review must include a valid DCO sign-off.

## Tests and checks

Every behavior change must include or update an appropriate automated test. Documentation-only changes should still run link, formatting, or other relevant checks when available. A pull request should pass the applicable test suite, formatter, and linter before merge. If a test cannot be added or a check cannot be run, explain why in the pull request and describe the remaining risk.

## Questions

For general questions, open a discussion issue with enough context for others to follow. For a security concern, follow `SECURITY.md` instead of opening a public issue.
