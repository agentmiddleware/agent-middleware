# Correction loop

When a reviewer gives a coding agent the same correction twice, the correction is a candidate for a check. A check warns the agent at its own run, and on each pull request except Dependabot's, so the mistake can be fixed before review.

Nothing here is a required check. Every rule is advisory until the maintainer approves it.

## The loop

1. **Log.** Record each correction: date, repository, agent, what was wrong, the correction given, and whether it has come up before.
2. **Review.** Once a week, group the log by pattern and look at what repeats.
3. **Count.** For a pattern that repeats, count how often the mistake is already in the tree.
4. **Write the rule.** A rule reports the place, what is wrong, and how to fix the cause. The fix text is written for the agent that will read it.
5. **Stop new cases.** The rule runs in CI as a warning. Existing cases are recorded in a baseline, so only cases beyond it are reported.
6. **Approve.** The maintainer decides whether the rule becomes a required check.
7. **Clean up.** Remove existing cases one pull request at a time. The baseline only goes down.
8. **Measure.** Compare the metrics with the first snapshot.

## Files

| File | What it is | Written by |
| --- | --- | --- |
| `corrections.jsonl` | The log built from review history, one correction per line | `corrections.py sync` |
| `manual/*.json` | Corrections recorded by hand, one file each | `corrections.py add` |
| `review.md` | The log grouped by pattern, with candidates for a check | `corrections.py review --write` |
| `metrics.json` | One snapshot per sync day. The first snapshot is the baseline. In it, `logged` counts every correction read and `in_log` those in the log file and `manual/` | `corrections.py sync` |
| `report.md` | The latest snapshot compared with the baseline | `corrections.py report --write` |
| `retro.md` | What each rule would have reported on every past commit and open pull request | `retro.py` |
| `baseline.json` | Existing occurrences per rule and file | `checks.py --update-baseline` |
| `feature-map.md` | What AMW does as an API caller sees it | `feature_map.py` |

The scripts are in `scripts/correction_loop/`. They use the Python standard library only.

## Commands

The weekly review and sync apply current patterns to unclassified manual entries. Assigned patterns stay unchanged.

Record a correction when it is given:

```bash
python3 scripts/correction_loop/corrections.py add --agent claude --pr 123 --wrong "Used an em dash in the README" --correction "Rewrite the sentence so it needs no dash"
```

Rebuild the log from GitHub review history and take a metrics snapshot. Live sync follows each pull request’s commit, review, thread and status cursors. An incomplete page stops the sync before it replaces the log. Cached input reflects what the original fetch saved. This needs the GitHub CLI signed in with read access. The written rules and the counts from git are read from `--branch`, `origin/main` by default:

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

Attach run evidence to a pull request. Commit first, then paste the block this prints under the Validation heading. The block is marked as not clean when files differ from the commit before the run, and also when the command itself changes files or moves the checkout. It compares what git sees before and after, so a command that changes a file and puts it back is not seen:

```bash
python3 scripts/correction_loop/evidence.py -- python3 -m unittest discover -s scripts/correction_loop -p 'test_*.py'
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
| AMW004 `commit-sign-off` | A commit in the pull request with no `Signed-off-by` trailer, read the way git reads trailers: from the last paragraph of the message | Corrected on 7 pull requests. 98 of 327 commits on main have no sign off trailer |
| AMW005 `pr-evidence` | A pull request whose Validation section has no evidence block for one of its commits | Of 347 pull requests not opened by Dependabot, 235 described their tests in prose only, 104 had no Validation section, and 8 attached output |
| AMW006 `module-imports-router` | A module under `gateway/app`, outside `routers`, `main.py` and test files, that imports `app.routers` | Not a repeated correction: none of the 740 logged corrections is about it. It comes from the layer rule in pull request 488 and an import audit of `gateway/app`. 2 of 337 commits on main added one, and both imports are in the baseline |

AMW005 reads a Validation heading and a standalone evidence marker outside code fences and surrounding template comments. The retrospective checks markers against the original pull request commits even after a squash merge. For older work without a marker, it uses the presence of fenced output as an approximation. A heading or a marker inside a fence is an example or captured output. A line that starts with backticks and has more backticks after them is inline code, not a fence. `evidence.py` prints the marker on its own line, above the fence that holds the output. A marker that shares its line with other text, as in a sentence or in inline code, is a mention, not a run.

AMW006 is the one rule that did not start as a correction. It records a boundary the import audit found: routers import the packages below them, and those packages do not import a router back. Both imports in the baseline reach a private helper defined in a router. The one in `gateway/app/trust/adapters.py` is a documented exception: `gateway/app/trust/__init__.py` says the governed invocation is not duplicated under `app.services` today. Whether to move either helper is a product decision, so the rule only stops new imports.

Each rule prints what is wrong and how to fix the cause. For example:

```text
docs/guide.md:12:41: AMW001 Em dash or en dash in user facing copy. (em dash)

AMW001 dash-in-copy: 1 to fix.
  Why: Em dash or en dash in user facing copy.
  Fix: Rewrite the sentence so it needs no dash: use a comma, a colon, parentheses, or two sentences. Do not swap in a hyphen with spaces around it, and do not move the text into a file this rule skips.
```

## Baseline and cleanup

`baseline.json` holds, for each rule, how many occurrences each file had when the rule was added. A file is reported only when it holds more than its baseline. The baseline counts a file's old occurrences and does not record their lines, so such a file gets one report that says how far over its baseline it is. That count is for the whole file. It does not say which change added the occurrences, so a branch that never touched the file sees the report too until the file is fixed or the baseline is updated. `git diff --merge-base <base> -- <file>` shows what a branch added, whatever its base has done since. For a file the branch renamed, `git diff --merge-base -M <base> -- <old path> <file>` does: asked for the new path only, git shows the whole file as added. Both commands need the common ancestor of the branch and its base in the clone. A new file has a baseline of zero, so each occurrence in it is reported on its own line. A renamed file keeps the baseline of its old path: renames are read from git, from the commit that last changed `baseline.json`. Update the baseline in the pull request that renames the file so the new path is recorded.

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

The log is built from this repository's public pull requests: `REVIEW: FAIL` and `REVIEW: BLOCKED` verdicts, review threads from the review bots, and the rules written into `AGENTS.md` and `.cursor/BUGBOT.md`. It quotes one short line per correction and links to the source.

- A verdict marker starts a line: `REVIEW:`, the verdict, the engine and a commit id of 7 to 40 characters, in capitals as the gate writes them. It is read wherever the reviewer put it, first or after the findings, and the review text on both sides of it is read. The gate reads less: it wants the full commit id and nothing after it. The history holds 68 markers with a short id and one with words after the id, so the log reads those too.
- Each engine keeps its own verdict, as at the gate. A later marker from the same engine replaces it, a marker from another engine does not, and a review fails when any engine's verdict in it is FAIL or BLOCKED. The log has no record of which commit a review was made on. So the commit an engine names first is taken as the one its verdict is about, and a later marker of its for another commit, such as a recalled round, changes nothing. No review in the history holds markers from two engines or for two commits.
- A marker inside a comment, a folded section or a code fence of either kind is quoted, and an indented one is code. Neither is a verdict. The three are found by simple rules, not by a Markdown renderer: whichever opens first holds until its first closer, and a comment or a section that is never closed is left as text. So a review can be read differently from its page when it writes a comment mark or a `details` tag in inline code and the closing one further down, when sections are nested or a closing tag stands inside a fence or a comment, or when one is never closed.
- The marker is cut from the text before the reasons are read, at the start of a line: a whole one in any case, or `REVIEW:` and a verdict in capitals with or without an engine. Words after it stay. A marker that is quoted with `>`, listed or set in bold is read as ordinary text.
- A failing verdict gives one row for each known pattern it states, and at most one more row for a reason no pattern covers. That row is the sentence that names a blocker, or else states a problem, or else draws a contrast. Sentences that only give context are left out.
- A pattern repeats when it was corrected on two or more pull requests. Pull requests are told apart by repository and number, and an entry logged by hand that names none counts on its own. A written rule shows that a correction mattered, so it is logged, but it is not counted as a second occurrence.
- Verdicts and written rules are high signal. Bot findings are high signal only at P0, P1, High or Critical severity. Other bot findings count as corroboration.
- A rule file line that tells agents how to run this loop's own scripts is an instruction, not a correction, so it is not logged.
- A correction recorded by hand is identified by repository, pull request, date, agent and text. The same correction on a second pull request is a second entry.
- Bot findings that match no pattern and are not high severity are counted in the metrics and left out of the file.
- Patterns are matched by keyword. Read the linked review before you rely on a single row. For a review thread only the title and the first 200 characters of the explanation are matched, so a word that appears later does not count.
- The sentence recorded for a verdict reason that fits no pattern is also picked by keyword. In some reviews it is context and not the objection itself.
- Every engine posts from one GitHub account, so the agent is read from the signals the `Engine Review Pass` check reads, in its order. A branch prefix the gate accepts as an engine decides. Any other branch is read from `Author-Engine` lines: in its commits that are not merges first, then in the pull request body, then from an `author-engine` label. A declaration is matched with the gate's own pattern. Two engines that share a pull request are both named, as in `codex+gemini`. When nothing names an engine, the row says `unknown`.
- The log names an author where the gate would stop, so it differs from the gate in these ways. A `ci/` prefix stands as the author at the gate. It names no engine, so the log reads what such a branch declares. The gate rejects a branch name with no prefix at all. The log reads what such a branch declares. The gate trims white space from a branch prefix, and the log takes the prefix as it is. The gate fails when its sources disagree or name an engine it does not list. The log uses the first source that declares anything, as written. And a branch that declares nothing is named after its prefix when that is `devin`, `kilo` or `qwen`, engines the gate does not list.
- A metrics snapshot names a commit of main and counts the rules on that commit's files, read from git. Work in the checkout that is not on main does not change it. The review's last column comes from the latest snapshot.
- Corrections given outside pull requests are in the log only if someone records them with `add`.
- Set `AMW_CORRECTION_LOG_DIR` to keep the log, review, metrics and report outside the repository.

## Limits

- An evidence block is a record, not a proof. Nothing stops an agent from typing one by hand. CI stays the proof. The block makes the claim specific: one commit, one command, one exit code, and the output.
- AMW001 reads Python strings only under `gateway/app`, `gateway/failure_lab`, `sdk/python/src` and `integrations/*/src`, and not in tests. Python elsewhere is not read, for example `integrations/framework_integrations` and `verifier`.
- AMW003 reads TOML, YAML, shell and config files line by line, so a hash sign inside a quoted value reads as a comment.
- AMW001 and AMW003 take `//` right after a colon in JavaScript for part of a URL, so a comment written straight after `case 1:` is missed.
- A count of one commit writes its files out as a checkout would, so the git attributes of this clone apply, uncommitted ones included.
- A review thread counts as a finding whoever opened it. Engine reviews are posted from the maintainer's account, so a status note opened there as a new thread is counted too.
- Written rules are told apart by their first 60 characters, so an edited rule is not counted twice, and two rules that start alike count once.
- AMW001 does not check for a hyphen with spaces used as a dash, which `.cursor/BUGBOT.md` also forbids. A hyphen with spaces is too common in lists and tables to match safely.
- AMW003 reports every new suppression comment. How strict this should be is the maintainer's decision.
- AMW006 reads a file's syntax and runs nothing, so it reports only an import it can read in full. It reads:
  - `import` and `from ... import` statements. A relative one is counted from where the file sits.
  - Calls of `import_module` and `__import__`, known by what the file's import statements make of the name and not by how it is spelled: `importlib.import_module`, `importlib.__import__`, `builtins.__import__`, the bare builtin, and a name that an `import ... as` or `from ... import ... as` statement gives to one of them. The module name must be written out as a string, by position or by keyword, a `fromlist` as a list, tuple or set of strings and nothing else, and a `level` as a whole number.
  - A relative name in such a call, when what it counts from is written out too. For `import_module` that is a `package` given as a string, `__package__` or `__name__`. For `__import__` it is the `level` and `fromlist`, with globals given as `globals()` or as a dict that has `__package__` written in it and no spread or computed key after it.

  It knows neither the order a file runs in nor scope, so it settles each name once for the whole file:

  - If the file's only bindings of a name are import statements of those functions and their modules, the name has every meaning they give it, and a call is reported when any of them imports a router. So a reported call may be one that Python refuses, because the name has no value there yet or has another of its meanings.
  - If the file binds or deletes the name in any other way, anywhere, the name is not followed, and a call that does import a router is missed. That covers an assignment, a loop, `with`, `except` or `match` target, a parameter, a function, method or class, another import, and `del`. It covers an annotation with no value inside a function, which makes the name local there. In a module or a class such an annotation changes nothing, so it does not count.

  `__package__`, `__name__` and `globals` are treated the same way. A star import is not looked into, so a name it may bind is not counted, and neither is a function replaced on its module, as in `importlib.import_module = other`.

  It follows nothing else. It does not report a name built at run time, an alias made by assignment such as `load = importlib.import_module`, a name brought in by `from importlib import *`, a call that unpacks its arguments with `*` or `**`, a level or `fromlist` that is computed, a package that is computed or read from `__spec__`, a globals dict that gives only `__name__`, a module taken from `sys.modules`, or a router reached through an attribute of another module. A relative call whose anchor it cannot read is not reported. A relative call with no anchor is not an import, because Python refuses it. The same goes for a call with arguments the function does not take. A method that is only named `import_module` is not reported. Test files under `gateway/app` are not checked: anything in a `tests` or `test` folder, and `test_*.py`, `*_test.py` and `conftest.py`. An import under `TYPE_CHECKING` is reported like any other. It checks this one boundary: other imports between gateway packages are not reported.
- AMW004 reads the trailer block that ends a commit message, as git does. A `Signed-off-by` line higher up is reported, and the report says the line is there. 2 commits on main have that shape, and 6 commits on 4 open pull requests. Those 6 are web commits: the line reads `Signed-off-by: GitHub <noreply@github.com>` and a co-author line follows it after a blank line. Whether such a line should count is the maintainer's decision before this rule becomes required.
- AMW001 and AMW003 read JavaScript and TypeScript with a small scanner that knows strings, template literals and comments. It does not parse regular expression literals or a template nested inside `${}`, so a quote or a comment marker inside one of those can be misread for the rest of that line or template.
- The feature map is as current as `gateway/docs/openapi.json`. Its Auth column repeats what that document declares. A route marked `not declared` may still check a credential in code.
- The retroactive run names any open pull request whose head commit it could not read. Its tables do not cover those.
- The revert metric counts commits on main whose subject starts with "Revert".
- `corrections.jsonl`, `review.md`, `metrics.json`, `report.md`, `retro.md` and the counts quoted in this document describe main at `bdd480947b77`. Pull request reviews were read from GitHub on 2026-12-12. Commit messages were read on 2026-12-13, when the files were last computed, so the files carry that date. `baseline.json` and `feature-map.md` follow the tree, so their totals can differ. `python3 scripts/correction_loop/checks.py --count` prints what the tree holds now.
- AMW006 was added after those files were computed. `retro.md` has no column for it and `metrics.json` holds no count for it until each is next computed. Its numbers in this document were measured on main at `245ef6ca70c7`, 337 commits.
