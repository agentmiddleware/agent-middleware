# Correction loop

When a reviewer gives a coding agent the same correction twice, the correction becomes a check. A check runs on every pull request, so the mistake stops at the agent's own run and never reaches review again.

Nothing here is a required check. Every rule is advisory until the maintainer approves it.

## The loop

1. **Log.** Record each correction: date, repository, agent, what was wrong, the correction given, and whether it has come up before.
2. **Review.** Once a week, group the log by pattern and look at what repeats.
3. **Count.** For a pattern that repeats, count how often the mistake is already in the tree.
4. **Write the rule.** A rule reports the place, what is wrong, and how to fix the cause. The fix text is written for the agent that will read it.
5. **Stop new cases.** The rule runs in CI as a warning. Existing cases are recorded in a baseline, so only new ones are reported.
6. **Approve.** The maintainer decides whether the rule becomes a required check.
7. **Clean up.** Remove existing cases one pull request at a time. The baseline only goes down.
8. **Measure.** Compare the metrics with the first snapshot.

## Files

| File | What it is | Written by |
| --- | --- | --- |
| `corrections.jsonl` | The log built from review history, one correction per line | `corrections.py sync` |
| `manual/*.json` | Corrections recorded by hand, one file each | `corrections.py add` |
| `review.md` | The log grouped by pattern, with candidates for a check | `corrections.py review --write` |
| `metrics.json` | One snapshot per sync day. The first snapshot is the baseline | `corrections.py sync` |
| `report.md` | The latest snapshot compared with the baseline | `corrections.py report --write` |
| `retro.md` | What each rule would have reported on every past commit and open pull request | `retro.py` |
| `baseline.json` | Existing occurrences per rule and file | `checks.py --update-baseline` |
| `feature-map.md` | What AMW does as an API caller sees it | `feature_map.py` |

The scripts are in `scripts/correction_loop/`. They use the Python standard library only.

## Commands

Record a correction when it is given:

```bash
python3 scripts/correction_loop/corrections.py add --agent claude --pr 123 --wrong "Used an em dash in the README" --correction "Rewrite the sentence so it needs no dash"
```

Rebuild the log from GitHub review history and take a metrics snapshot. This needs the GitHub CLI signed in with read access:

```bash
python3 scripts/correction_loop/corrections.py sync
```

Run the weekly review, then the metrics report:

```bash
python3 scripts/correction_loop/corrections.py review --days 7
```

```bash
python3 scripts/correction_loop/corrections.py report
```

Run the rules against past work. This reads git history and checks out nothing:

```bash
python3 scripts/correction_loop/retro.py
```

Run the checks before you open a pull request:

```bash
python3 scripts/correction_loop/checks.py --base origin/main
```

Attach run evidence to a pull request. Commit first, then paste the block this prints under the Validation heading. The block is marked as not clean when files differ from the commit before the run, and also when the command itself changes files or moves the checkout:

```bash
python3 scripts/correction_loop/evidence.py -- uv run --directory gateway python -m pytest tests/test_permits.py -q
```

Regenerate the feature map after a route changes:

```bash
python3 scripts/correction_loop/feature_map.py
```

Run the tests for the scripts:

```bash
python3 -m unittest discover -s scripts/correction_loop -p 'test_*.py'
```

## Rules

| Rule | Reports | Came from |
| --- | --- | --- |
| AMW001 `dash-in-copy` | An em dash or en dash in docs, site copy, `server.json`, or a string in product code | House rule since October 22. Reviewers still corrected it on 7 pull requests. 973 of the 1,018 on main came with the first import |
| AMW002 `apache-code-imports-gateway` | Apache-2.0 code under `sdk/`, `integrations/`, `verifier/` or `spec/` that imports the gateway package `app` | Pull request 211, where the SDK imported `app.replay.cli` |
| AMW003 `suppression-comment` | A comment that silences a checker (`type: ignore`, `noqa`, `eslint-disable`) or defers work (`TODO`, "for now") | The same pull request, where the suggested fix was to silence the type checker. 56 of 327 commits on main added one or more |
| AMW004 `commit-sign-off` | A commit in the pull request with no `Signed-off-by` line | Corrected on 5 pull requests. 96 of 327 commits on main have no sign off |
| AMW005 `pr-evidence` | A pull request whose Validation section has no evidence block for one of its commits | Of 347 pull requests not opened by Dependabot, 235 described their tests in prose only, 104 had no Validation section, and 8 attached output |

Each rule prints what is wrong and how to fix the cause. For example:

```text
docs/guide.md:12:41: AMW001 Em dash or en dash in user facing copy. (em dash)

AMW001 dash-in-copy: 1 to fix.
  Why: Em dash or en dash in user facing copy.
  Fix: Rewrite the sentence so it needs no dash: use a comma, a colon, parentheses, or two sentences. Do not swap in a hyphen with spaces around it, and do not move the text into a file this rule skips.
```

## Baseline and cleanup

`baseline.json` holds, for each rule, how many occurrences each file had when the rule was added. A file is reported only when it holds more than its baseline. A new file has a baseline of zero. A renamed file keeps the baseline of its old path: renames are read from git, from the commit that last changed `baseline.json`. Update the baseline in the pull request that renames the file so the new path is recorded.

To clean up, pick one file or folder, fix its occurrences, and lower the baseline in the same pull request:

```bash
python3 scripts/correction_loop/checks.py --update-baseline
```

The command refuses to raise a count. Keep each cleanup pull request to one area so it can be reviewed and reverted alone.

## How a rule becomes required

Only the maintainer makes a rule required. No agent adds a rule to `CI result` or to the main ruleset.

1. The rule runs as a warning in the `Correction checks` workflow. That workflow is not in the `needs` list of `CI result`.
2. The weekly review shows whether the rule reports real mistakes and whether it reports anything it should not.
3. When the maintainer approves it, the rule moves into a job that `CI result` needs, without `--advisory`.

## Adding a rule

Add a rule only for a candidate the maintainer approved.

1. Add the `Rule` and its scanner to `scripts/correction_loop/checks.py`. Write the fix text for the cause, not the symptom, and say which shortcuts are not a fix.
2. Add tests that show the rule reports the mistake and leaves correct code alone.
3. Set the pattern's status to `check` in `scripts/correction_loop/patterns.json` and name the rule in `enforced_by`.
4. Run `checks.py --update-baseline` and commit the baseline with the rule.

## What the log holds

The log is built from this repository's public pull requests: `REVIEW: FAIL` verdicts, review threads from the review bots, and the rules written into `AGENTS.md` and `.cursor/BUGBOT.md`. It quotes one short line per correction and links to the source.

- A `REVIEW: FAIL` verdict gives one row for each known pattern it states, and at most one more row for a reason no pattern covers. That row is the sentence that names a blocker, or else states a problem, or else draws a contrast. Sentences that only give context are left out.
- A pattern repeats when it was corrected on two or more pull requests. Pull requests are told apart by repository and number. A written rule shows that a correction mattered, so it is logged, but it is not counted as a second occurrence.
- Verdicts and written rules are high signal. Bot findings are high signal only at P0, P1, High or Critical severity. Other bot findings count as corroboration.
- A rule file line that tells agents how to run this loop's own scripts is an instruction, not a correction, so it is not logged.
- A correction recorded by hand is identified by repository, pull request, date, agent and text. The same correction on a second pull request is a second entry.
- Bot findings that match no pattern and are not high severity are counted in the metrics and left out of the file.
- Patterns are matched by keyword. Read the linked review before you rely on a single row.
- Every engine posts from one GitHub account. The agent is read from the `Author-Engine` line, the `author-engine` label, or the branch prefix. When none of these names an engine, the row says `unknown`.
- Corrections given outside pull requests are in the log only if someone records them with `add`.
- Set `AMW_CORRECTION_LOG_DIR` to keep the log, review, metrics and report outside the repository.

## Limits

- An evidence block is a record, not a proof. Nothing stops an agent from typing one by hand. CI stays the proof. The block makes the claim specific: one commit, one command, one exit code, and the output.
- AMW001 does not check for a hyphen with spaces used as a dash, which `.cursor/BUGBOT.md` also forbids. A hyphen with spaces is too common in lists and tables to match safely.
- AMW003 reports every new suppression comment. How strict this should be is the maintainer's decision.
- AMW001 and AMW003 read JavaScript and TypeScript with a small scanner that knows strings, template literals and comments. It does not parse regular expression literals or a template nested inside `${}`, so a quote or a comment marker inside one of those can be misread for the rest of that line or template.
- The feature map is as current as `gateway/docs/openapi.json`. Its Auth column repeats what that document declares. A route marked `not declared` may still check a credential in code.
- The retroactive run names any open pull request whose head commit it could not read. Its tables do not cover those.
- The revert metric counts commits on main whose subject starts with "Revert".
- `retro.md`, `report.md` and the counts quoted in this document are dated snapshots, taken on 2026-12-12 with main at `bdd480947b77`. `baseline.json` and `feature-map.md` follow the tree, so their totals can differ. When main was merged in at `ecae115896ad`, the baseline held 1,016 dashes and 413 suppression comments: that commit removed 2 dashes and added 5 suppression comments.
