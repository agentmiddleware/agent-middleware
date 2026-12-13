"""The log must record what a reviewer objected to, not what the reviewer approved."""

import contextlib
import io
import json
import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

import corrections

REPO = "example/repo"


def pull_request(number: int = 7, branch: str = "claude/fix-retry", **extra) -> dict:
    return {
        "number": number,
        "state": "MERGED",
        "headRefName": branch,
        "body": "",
        "labels": {"nodes": []},
        "author": {"login": "someone"},
        "createdAt": "2026-11-02T10:00:00Z",
        "mergedAt": "2026-11-03T10:00:00Z",
        "reviews": {"totalCount": 0, "nodes": []},
        "reviewThreads": {"totalCount": 0, "nodes": []},
        "commits": {"nodes": []},
        **extra,
    }


def review(body: str, review_id: int = 1) -> dict:
    return {
        "databaseId": review_id,
        "url": f"https://github.com/{REPO}/pull/7#pullrequestreview-{review_id}",
        "author": {"login": "someone"},
        "state": "COMMENTED",
        "submittedAt": "2026-11-02T12:00:00Z",
        "body": body,
    }


def thread(
    body: str, login: str, path: str = "gateway/app/x.py", comment_id: int = 5
) -> dict:
    return {
        "isResolved": True,
        "path": path,
        "comments": {
            "totalCount": 1,
            "nodes": [
                {
                    "databaseId": comment_id,
                    "url": f"https://github.com/{REPO}/pull/7#discussion_r{comment_id}",
                    "author": {"login": login},
                    "createdAt": "2026-11-02T13:00:00Z",
                    "body": body,
                }
            ],
        },
    }


class PatternTests(unittest.TestCase):
    def setUp(self) -> None:
        self.patterns = corrections.load_patterns()

    def classify(self, text: str, path: str | None = None) -> str | None:
        return corrections.classify(text, path, self.patterns)

    def test_known_corrections_land_on_their_pattern(self) -> None:
        cases = {
            "Replace the em dash in the published specification": "dashes-in-copy",
            "Add the required DCO sign-off": "commit-not-signed-off",
            "Replace fabricated test rows with real-data fixtures": "synthetic-data",
            "Regenerate the committed OpenAPI after changing the schema": "openapi-drift",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self.classify(text), expected)

    def test_text_with_no_known_pattern_stays_unclassified(self) -> None:
        self.assertIsNone(self.classify("Rename this variable for clarity"))

    def test_a_path_pattern_needs_the_path(self) -> None:
        text = "Pin this action to a full commit"
        self.assertEqual(
            self.classify(text, ".github/workflows/ci.yml"), "ci-workflow-config"
        )
        self.assertNotEqual(
            self.classify(text, "gateway/app/main.py"), "ci-workflow-config"
        )

    def test_every_pattern_is_well_formed(self) -> None:
        data = json.loads(corrections.PATTERNS_PATH.read_text(encoding="utf-8"))
        ids = [pattern["id"] for pattern in data["patterns"]]
        self.assertEqual(len(ids), len(set(ids)))
        for pattern in data["patterns"]:
            with self.subTest(pattern=pattern["id"]):
                self.assertIn(pattern["status"], data["statuses"])
                self.assertTrue(pattern["match"])
                if pattern["status"] == "check":
                    self.assertIn(pattern["enforced_by"], corrections.checks.RULES)
                if pattern["status"] == "existing-check":
                    self.assertTrue(pattern.get("enforced_by"))

    def test_every_rule_has_a_pattern_to_count_against(self) -> None:
        ids = {pattern["id"] for pattern in self.patterns}
        for rule in corrections.checks.RULES.values():
            with self.subTest(rule=rule.id):
                self.assertIn(rule.pattern, ids)


class AgentTests(unittest.TestCase):
    def test_declared_engine_wins_over_the_branch_prefix(self) -> None:
        pr = pull_request(branch="fix/retry", body="Summary\n\nAuthor-Engine: Grok\n")
        self.assertEqual(corrections.agent_of(pr), "grok")

    def test_label_then_branch_prefix(self) -> None:
        labelled = pull_request(
            branch="fix/retry", labels={"nodes": [{"name": "author-engine:muse"}]}
        )
        self.assertEqual(corrections.agent_of(labelled), "muse")
        self.assertEqual(
            corrections.agent_of(pull_request(branch="codex/retry")), "codex"
        )

    def test_an_unknown_prefix_is_not_guessed(self) -> None:
        self.assertEqual(
            corrections.agent_of(pull_request(branch="fix/retry")), "unknown (fix/)"
        )
        self.assertEqual(corrections.agent_of(pull_request(branch="retry")), "unknown")


class VerdictTests(unittest.TestCase):
    def setUp(self) -> None:
        self.patterns = corrections.load_patterns()

    def rows(self, body: str) -> list[dict]:
        return corrections.verdict_rows(
            pull_request(), review(body), REPO, self.patterns
        )

    def test_a_pass_verdict_is_not_a_correction(self) -> None:
        self.assertEqual(
            self.rows("REVIEW: PASS amw-qa 1234567\n\nAll checks green."), []
        )
        self.assertEqual(self.rows("Looks fine to me."), [])

    def test_a_fail_verdict_gives_one_row_per_reason(self) -> None:
        body = (
            "REVIEW: FAIL amw-qa 1234567\n\n"
            "The branch has a merge conflict with main in BREAK-REPORT.md.\n"
            "Blocking: 2 unresolved review threads on billing.py.\n"
        )
        rows = self.rows(body)
        self.assertEqual(
            sorted(row["pattern"] for row in rows),
            ["branch-not-current", "unresolved-review-threads"],
        )
        for row in rows:
            self.assertEqual(
                (row["agent"], row["reviewer"], row["source"], row["pr"]),
                ("claude", "amw-qa", "review_verdict", 7),
            )

    def test_statements_that_a_check_passed_are_not_reasons(self) -> None:
        body = (
            "REVIEW: FAIL grok 1234567\n\n"
            "Merges cleanly with main now, required CI SUCCESS, no force-push.\n"
            "The diff adds no synthetic-data changes.\n"
            "Blocking: the usage guide still says the default is 7 days, which contradicts this PR.\n"
        )
        rows = self.rows(body)
        self.assertEqual([row["pattern"] for row in rows], ["docs-out-of-step"])
        self.assertIn("usage guide", rows[0]["wrong"])

    def test_a_fail_with_no_known_reason_is_kept_unclassified(self) -> None:
        rows = self.rows("REVIEW: FAIL pi 1234567\n\nThe retry loop never backs off.\n")
        self.assertEqual(
            [(row["pattern"], row["wrong"]) for row in rows],
            [(None, "The retry loop never backs off.")],
        )

    def test_a_reason_no_pattern_covers_is_kept_beside_the_known_ones(self) -> None:
        body = (
            "REVIEW: FAIL amw-qa 1234567\n\n"
            "The branch has a merge conflict with main in BREAK-REPORT.md.\n"
            "The retry loop never backs off.\n"
            "The cache also never expires.\n"
        )
        rows = self.rows(body)
        self.assertEqual(
            sorted((row["pattern"] or "", row["wrong"]) for row in rows),
            [
                ("", "The retry loop never backs off."),
                (
                    "branch-not-current",
                    "The branch has a merge conflict with main in BREAK-REPORT.md.",
                ),
            ],
        )
        self.assertEqual(len({row["id"] for row in rows}), 2)

    def test_a_named_blocker_is_preferred_to_a_problem_and_a_problem_to_a_contrast(
        self,
    ) -> None:
        known = "The branch has a merge conflict with main in BREAK-REPORT.md.\n"
        contrast = "The helper validates the path, but the file is read another way.\n"
        problem = "The retry loop never backs off.\n"
        blocker = "Blocking: deletions at the boundary verify as valid.\n"

        def unknown(*sentences: str) -> list[str]:
            body = "REVIEW: FAIL amw-qa 1234567\n\n" + known + "".join(sentences)
            return [row["wrong"] for row in self.rows(body) if not row["pattern"]]

        self.assertEqual(unknown(contrast), [contrast.strip()])
        self.assertEqual(unknown(contrast, problem), [problem.strip()])
        self.assertEqual(unknown(contrast, problem, blocker), [blocker.strip()])

    def test_a_check_that_no_longer_passes_is_a_reason(self) -> None:
        body = (
            "REVIEW: FAIL amw-qa 1234567\n\n"
            "The branch has a merge conflict with main in BREAK-REPORT.md.\n"
            "The bundle no longer verifies with the SDK.\n"
        )
        self.assertEqual(
            [row["wrong"] for row in self.rows(body) if not row["pattern"]],
            ["The bundle no longer verifies with the SDK."],
        )

    def test_context_beside_a_known_reason_is_not_a_reason(self) -> None:
        body = (
            "REVIEW: FAIL amw-qa 1234567\n\n"
            "QA FAIL at 1234567.\n"
            "The branch has a merge conflict with main in BREAK-REPORT.md.\n"
            "Head is still 1234567.\n"
            "What still blocks:\n"
            "Nit: the helper name is wrong.\n"
            "The old name is wrong too, which is not a blocker.\n"
            "The suite ran on Python 3.12.\n"
            "Integration tests need the extra, so they rely on CI.\n"
            "Length is still enforced by the gateway.\n"
            "Every receipt verifies, and a flipped byte fails.\n"
            "`operation_kind` is `unresolved` for upstream tools.\n"
            "test_refuses_redirect_to_blocked_host (no longer skipped).\n"
            "The docstring already says the default is off, so I don't treat this as blocking by itself.\n"
        )
        self.assertEqual(
            [row["pattern"] for row in self.rows(body)], ["branch-not-current"]
        )


class ThreadTests(unittest.TestCase):
    def setUp(self) -> None:
        self.patterns = corrections.load_patterns()

    def test_codex_finding_keeps_title_priority_and_pattern(self) -> None:
        body = (
            "**<sub><sub>![P1 Badge](https://img.shields.io/badge/P1-orange)</sub></sub>  "
            "Replace the em dash in the published specification**\n\n"
            "The house rules forbid dashes in user facing copy.\n"
        )
        row = corrections.thread_row(
            pull_request(),
            thread(body, "chatgpt-codex-connector", "spec/README.md"),
            REPO,
            self.patterns,
        )
        assert row is not None
        self.assertEqual(
            row["wrong"], "Replace the em dash in the published specification"
        )
        self.assertEqual(
            (row["reviewer"], row["severity"], row["pattern"]),
            ("codex-review", "p1", "dashes-in-copy"),
        )
        self.assertEqual(corrections.finish([row])[0]["signal"], "high")

    def test_a_low_severity_bot_finding_is_only_corroboration(self) -> None:
        body = "### Unused import left behind\n\n**Low Severity**\n\nThe import is never used.\n"
        row = corrections.thread_row(
            pull_request(), thread(body, "cursor"), REPO, self.patterns
        )
        assert row is not None
        self.assertEqual((row["reviewer"], row["severity"]), ("bugbot", "low"))
        self.assertEqual(corrections.finish([row])[0]["signal"], "corroborating")

    def test_quoted_dashes_are_written_as_plain_punctuation(self) -> None:
        dash = corrections.checks.EM_DASH
        self.assertEqual(
            corrections.squash(f"valid {dash} fallback", 80), "valid, fallback"
        )


class RuleFileTests(unittest.TestCase):
    def test_a_written_rule_is_logged_and_a_loop_instruction_is_not(self) -> None:
        with TemporaryDirectory() as temp:
            root = Path(temp)

            def git(*args: str) -> None:
                subprocess.run(
                    [
                        "git",
                        "-C",
                        str(root),
                        "-c",
                        "user.name=Test",
                        "-c",
                        "user.email=test@example.com",
                        "-c",
                        "commit.gpgsign=false",
                        *args,
                    ],
                    capture_output=True,
                    check=True,
                )

            git("init", "-q", "-b", "main")
            (root / "AGENTS.md").write_text(
                "# Guide\n\n"
                "- Do not force push.\n"
                "- Before you open a pull request, run "
                "`python3 scripts/correction_loop/checks.py --base origin/main`.\n"
            )
            git("add", "-A")
            git("commit", "-q", "-m", "Add the guide")
            rows = corrections.rule_file_rows(root, REPO, corrections.load_patterns())
        self.assertEqual([row["wrong"] for row in rows], ["Do not force push."])
        self.assertEqual(
            (rows[0]["source"], rows[0]["pattern"], rows[0]["pr"]),
            ("rule_file", "force-push-or-admin-merge", None),
        )


class LogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        patcher = mock.patch.dict(
            os.environ, {"AMW_CORRECTION_LOG_DIR": str(self.folder)}
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def row(self, row_id: str, pr: int | None, pattern: str | None, **extra) -> dict:
        return {
            "repo": REPO,
            "pr": pr,
            "agent": "claude",
            "id": row_id,
            "date": "2026-11-02",
            "source": "review_thread",
            "reviewer": "bugbot",
            "severity": "low",
            "path": None,
            "wrong": "something",
            "correction": "fix it",
            "url": None,
            "resolved": True,
            "pattern": pattern,
            **extra,
        }

    def run_main(self, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = corrections.main(["--root", str(self.folder), "--repo", REPO, *args])
        return code, out.getvalue()

    def test_a_pattern_repeats_only_across_pull_requests(self) -> None:
        rows = corrections.finish(
            [
                self.row("a", 1, "synthetic-data"),
                self.row("b", 1, "synthetic-data"),
                self.row("c", 2, "dashes-in-copy"),
                self.row("d", 3, "dashes-in-copy"),
                self.row("e", 4, None),
            ]
        )
        self.assertEqual(
            {row["id"]: row["repeated"] for row in rows},
            {"a": False, "b": False, "c": True, "d": True, "e": False},
        )

    def test_written_rules_do_not_make_a_pattern_repeat(self) -> None:
        rows = corrections.finish(
            [
                self.row(
                    "rule-1", None, "force-push-or-admin-merge", source="rule_file"
                ),
                self.row(
                    "rule-2", None, "force-push-or-admin-merge", source="rule_file"
                ),
                self.row("a", 1, "dashes-in-copy"),
                self.row("rule-3", None, "dashes-in-copy", source="rule_file"),
                self.row("m1", None, "synthetic-data", source="manual"),
                self.row("m2", None, "synthetic-data", source="manual"),
            ]
        )
        self.assertEqual(
            {row["id"]: row["repeated"] for row in rows},
            {
                "rule-1": False,
                "rule-2": False,
                "a": False,
                "rule-3": False,
                "m1": True,
                "m2": True,
            },
        )

    def test_the_same_number_in_two_repositories_is_two_pull_requests(self) -> None:
        rows = corrections.finish(
            [
                self.row("a", 7, "dashes-in-copy"),
                self.row("b", 7, "dashes-in-copy", repo="example/other"),
            ]
        )
        self.assertTrue(all(row["repeated"] for row in rows))
        text = corrections.render_review(rows, corrections.load_patterns(), None, {})
        line = next(row for row in text.splitlines() if "`dashes-in-copy`" in row)
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        self.assertEqual(cells[3:6], ["2", "0", "2"])

    def test_unclassified_low_severity_findings_are_left_out_of_the_log(self) -> None:
        rows = corrections.finish(
            [
                self.row("keep-pattern", 1, "synthetic-data"),
                self.row("keep-high", 2, None, severity="p1"),
                self.row("drop", 3, None),
            ]
        )
        self.assertEqual(corrections.write_generated(self.folder, rows), 2)
        kept = [row["id"] for row in corrections.read_log(self.folder)]
        self.assertEqual(sorted(kept), ["keep-high", "keep-pattern"])

    def test_add_writes_one_file_and_sync_output_does_not_touch_it(self) -> None:
        code, output = self.run_main(
            "add",
            "--agent",
            "Claude",
            "--pr",
            "12",
            "--date",
            "2026-11-05",
            "--wrong",
            "Used an em dash in the README",
            "--correction",
            "Rewrite the sentence",
        )
        self.assertEqual(code, 0)
        self.assertIn("pattern=dashes-in-copy", output)
        files = list((self.folder / "manual").glob("*.json"))
        self.assertEqual(len(files), 1)
        saved = json.loads(files[0].read_text())
        self.assertEqual(
            (saved["agent"], saved["pr"], saved["source"]), ("claude", 12, "manual")
        )

        corrections.write_generated(
            self.folder, corrections.finish([self.row("x", 3, "dashes-in-copy")])
        )
        log = corrections.read_log(self.folder)
        self.assertEqual(
            sorted(row["source"] for row in log), ["manual", "review_thread"]
        )
        self.assertTrue(all(row["repeated"] for row in log))

    def test_add_twice_logs_once_and_rejects_an_unknown_pattern(self) -> None:
        args = (
            "add",
            "--agent",
            "codex",
            "--date",
            "2026-11-05",
            "--wrong",
            "w",
            "--correction",
            "c",
        )
        self.assertEqual(self.run_main(*args)[0], 0)
        code, output = self.run_main(*args)
        self.assertEqual(code, 0)
        self.assertIn("Already logged", output)
        self.assertEqual(len(list((self.folder / "manual").glob("*.json"))), 1)
        code, output = self.run_main(*args, "--pattern", "no-such-pattern")
        self.assertEqual(code, 2)
        self.assertIn("Unknown pattern", output)

    def test_two_hand_logged_corrections_with_no_pull_request_repeat(self) -> None:
        def add(wrong: str) -> str:
            return self.run_main(
                "add",
                "--agent",
                "codex",
                "--date",
                "2026-11-05",
                "--wrong",
                wrong,
                "--correction",
                "Rewrite the sentence",
            )[1]

        self.assertIn("repeated=False", add("Used an em dash in the README"))
        self.assertIn("repeated=True", add("Put an em dash in the guide"))

    def test_the_same_correction_on_two_pull_requests_is_logged_twice(self) -> None:
        def add(pr: str, agent: str = "codex", repo: str = REPO) -> tuple[int, str]:
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                code = corrections.main(
                    [
                        "--root",
                        str(self.folder),
                        "--repo",
                        repo,
                        "add",
                        "--agent",
                        agent,
                        "--pr",
                        pr,
                        "--date",
                        "2026-11-05",
                        "--wrong",
                        "Used an em dash in the README",
                        "--correction",
                        "Rewrite the sentence",
                    ]
                )
            return code, out.getvalue()

        self.assertIn("repeated=False", add("123")[1])
        code, output = add("124")
        self.assertEqual(code, 0)
        self.assertIn("repeated=True", output)
        self.assertIn("Already logged", add("124")[1])
        self.assertIn("Already logged", add("124", agent="Codex")[1])
        self.assertNotIn("Already logged", add("124", repo="example/other")[1])
        saved = [
            json.loads(path.read_text())
            for path in (self.folder / "manual").glob("*.json")
        ]
        self.assertEqual(
            sorted((row["repo"], row["pr"]) for row in saved),
            [("example/other", 124), (REPO, 123), (REPO, 124)],
        )

    def test_bot_findings_at_the_top_severities_are_high_signal(self) -> None:
        for severity in ("critical", "p0", "p1", "high"):
            with self.subTest(severity=severity):
                self.assertEqual(
                    corrections.signal_of("review_thread", severity), "high"
                )
        for severity in ("major", "p2", "medium", ""):
            with self.subTest(severity=severity):
                self.assertEqual(
                    corrections.signal_of("review_thread", severity), "corroborating"
                )

    def test_an_unclassified_critical_finding_stays_in_the_log(self) -> None:
        rows = corrections.finish(
            [
                self.row("critical", 1, None, severity="critical"),
                self.row("p0", 2, None, severity="p0"),
                self.row("major", 3, None, severity="major"),
            ]
        )
        self.assertEqual(corrections.write_generated(self.folder, rows), 2)
        kept = sorted(row["id"] for row in corrections.read_log(self.folder))
        self.assertEqual(kept, ["critical", "p0"])

    def test_review_lists_each_pattern_with_its_pull_request_count(self) -> None:
        rows = corrections.finish(
            [
                self.row("a", 1, "synthetic-data", severity="p1"),
                self.row("b", 2, "synthetic-data"),
                self.row("c", 2, None, severity="p1", wrong="Retry never backs off"),
            ]
        )
        text = corrections.render_review(rows, corrections.load_patterns(), None, {})
        line = next(line for line in text.splitlines() if "`synthetic-data`" in line)
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        self.assertEqual(cells[1], "candidate")
        self.assertEqual(cells[3:6], ["2", "1", "2"])
        self.assertIn("Retry never backs off", text)

    def test_review_window_drops_older_corrections(self) -> None:
        rows = corrections.finish(
            [
                self.row("old", 1, "synthetic-data", date="2026-10-01"),
                self.row("new", 2, "dashes-in-copy"),
            ]
        )
        text = corrections.render_review(
            rows, corrections.load_patterns(), "2026-11-01", {"AMW001": 1076}
        )
        self.assertNotIn("`synthetic-data`", text)
        line = next(line for line in text.splitlines() if "`dashes-in-copy`" in line)
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        self.assertEqual((cells[2], cells[-1]), ("AMW001", "1076"))


class MetricsTests(unittest.TestCase):
    def test_commits_without_a_sign_off_are_counted(self) -> None:
        with TemporaryDirectory() as temp:

            def git(*args: str) -> None:
                subprocess.run(
                    [
                        "git",
                        "-C",
                        temp,
                        "-c",
                        "user.name=Test",
                        "-c",
                        "user.email=test@example.com",
                        "-c",
                        "commit.gpgsign=false",
                        *args,
                    ],
                    capture_output=True,
                    check=True,
                )

            git("init", "-q", "-b", "main")
            git("commit", "-q", "--allow-empty", "-m", "one")
            git("commit", "-q", "--allow-empty", "-s", "-m", "two")
            git("commit", "-q", "--allow-empty", "-m", "three")
            self.assertEqual(
                corrections.unsigned_commits(Path(temp), "main"),
                {"commits": 3, "unsigned": 2},
            )

    def test_a_snapshot_names_the_branch_it_measured_not_the_checkout(self) -> None:
        with TemporaryDirectory() as temp:

            def git(*args: str) -> str:
                return subprocess.run(
                    [
                        "git",
                        "-C",
                        temp,
                        "-c",
                        "user.name=Test",
                        "-c",
                        "user.email=test@example.com",
                        "-c",
                        "commit.gpgsign=false",
                        *args,
                    ],
                    capture_output=True,
                    check=True,
                    text=True,
                ).stdout.strip()

            git("init", "-q", "-b", "main")
            git("commit", "-q", "--allow-empty", "-m", "one")
            on_main = git("rev-parse", "HEAD")
            git("checkout", "-q", "-b", "claude/work")
            git("commit", "-q", "--allow-empty", "-m", "two")
            snap = corrections.snapshot(
                Path(temp), [], [], corrections.load_patterns(), "main"
            )
            self.assertEqual(snap["commit"], on_main)
            self.assertEqual(snap["sign_off"], {"commits": 1, "unsigned": 1})

    def test_evidence_kinds(self) -> None:
        sha = "1234567890abcdef"
        self.assertEqual(corrections.evidence_kind("## Summary\n\nText.\n"), "none")
        self.assertEqual(
            corrections.evidence_kind(
                "## Validation\n\n- Tests: 22 passed, ruff clean, mypy clean\n"
            ),
            "prose",
        )
        self.assertEqual(
            corrections.evidence_kind(
                "## Validation\n\n```text\n22 passed in 3.1s\n```\n"
            ),
            "fenced-output",
        )
        self.assertEqual(
            corrections.evidence_kind(
                f"## Validation\n\n<!-- amw-evidence commit={sha} exit=0 tree=clean -->\n"
            ),
            "evidence-block",
        )

    def test_required_checks_are_read_from_the_head_commit(self) -> None:
        pr = pull_request(
            commits={
                "nodes": [
                    {
                        "commit": {
                            "statusCheckRollup": {
                                "contexts": {
                                    "nodes": [
                                        {
                                            "__typename": "CheckRun",
                                            "name": "CI result",
                                            "conclusion": "SUCCESS",
                                        },
                                        {
                                            "__typename": "StatusContext",
                                            "context": "gitleaks",
                                            "state": "FAILURE",
                                        },
                                    ]
                                }
                            }
                        }
                    }
                ]
            }
        )
        self.assertEqual(
            corrections.checks_at_head(pr),
            {"CI result": "SUCCESS", "gitleaks": "FAILURE"},
        )
        self.assertEqual(corrections.checks_at_head(pull_request()), {})

    def test_report_compares_the_first_snapshot_with_the_latest(self) -> None:
        def snap(taken: str, logged: int, dashes: int) -> dict:
            return {
                "taken": taken,
                "commit": "a" * 40,
                "corrections": {
                    "logged": logged,
                    "high_signal": 1,
                    "classified": 1,
                    "converted": 1,
                    "repeated": 0,
                },
                "rule_occurrences": {"AMW001": dashes},
                "by_month": {
                    "2026-11": {
                        "merged_prs": 10,
                        "agent_prs": 10,
                        "review_findings": 20,
                    }
                },
            }

        first, latest = snap("2026-12-12", 100, 1077), snap("2027-01-12", 130, 900)
        latest["sign_off"] = {"commits": 400, "unsigned": 96}
        text = corrections.render_report({"snapshots": [first, latest]})
        self.assertIn(
            "| AMW004 commit-sign-off: commits on main with no sign off "
            "| not measured | 96/400 (24%) |",
            text,
        )
        self.assertIn("| Corrections logged | 100 | 130 |", text)
        self.assertIn(
            "| AMW001 dash-in-copy: occurrences on the branch | 1077 | 900 |", text
        )
        self.assertIn("| Review findings per agent pull request | 2.00 | 2.00 |", text)
        self.assertEqual(
            corrections.render_report({"snapshots": []}),
            "No snapshot yet. Run `corrections.py sync` first.\n",
        )


if __name__ == "__main__":
    unittest.main()
