"""The retroactive run must count what a change added, not what was already there."""

import contextlib
import io
import json
import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

import checks
import retro

EM = checks.EM_DASH


class HistoryCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.git("init", "-q", "-b", "main")
        self.git("config", "core.hooksPath", "/dev/null")

        self.write("docs/a.md", f"one {EM} two\n")
        self.write("docs/b.md", f"p {EM} q {EM} r\n")
        self.write("sdk/python/src/amw/m.py", "import os\n")
        self.first = self.commit("Import the project")

        self.write("docs/a.md", f"one {EM} two {EM} three\n")
        self.write("docs/b.md", f"p, q {EM} r\n")
        self.write("gateway/app/n.py", "import x  # type: ignore[import]\n")
        self.write("sdk/python/src/amw/m.py", "import os\nimport app\n")
        self.second = self.commit(
            "Add the retry path (#12)\n\nSigned-off-by: Test <test@example.com>"
        )

        self.git("mv", "docs/a.md", "docs/c.md")
        self.third = self.commit("Rename the guide (#13)")

    def git(self, *args: str) -> str:
        return subprocess.run(
            [
                "git",
                "-C",
                str(self.root),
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
        ).stdout

    def write(self, path: str, text: str) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def commit(self, message: str) -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD").strip()


class MeasureTests(HistoryCase):
    def test_a_file_git_cannot_read_stops_the_measurement(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "docs/gone.md"):
            retro.count_at(self.root, self.first, ["docs/gone.md"])

    def test_the_first_commit_adds_everything_it_holds(self) -> None:
        result = retro.measure(self.root, None, self.first)
        self.assertEqual(
            result["AMW001"],
            {"added": 3, "removed": 0, "files": ["docs/a.md", "docs/b.md"]},
        )
        self.assertEqual(result["AMW002"]["added"], 0)

    def test_a_change_is_charged_only_for_files_that_grew(self) -> None:
        result = retro.measure(self.root, self.first, self.second)
        self.assertEqual(
            result["AMW001"], {"added": 1, "removed": 1, "files": ["docs/a.md"]}
        )
        self.assertEqual(
            result["AMW002"],
            {"added": 1, "removed": 0, "files": ["sdk/python/src/amw/m.py"]},
        )
        self.assertEqual(
            result["AMW003"], {"added": 1, "removed": 0, "files": ["gateway/app/n.py"]}
        )

    def test_a_rename_adds_nothing(self) -> None:
        result = retro.measure(self.root, self.second, self.third)
        for rule_id in retro.TREE_RULES:
            with self.subTest(rule=rule_id):
                self.assertEqual(
                    result[rule_id], {"added": 0, "removed": 0, "files": []}
                )

    def test_added_minus_removed_equals_what_the_tree_holds(self) -> None:
        commits = retro.main_commits(self.root, "main")
        entries = [retro.merged_entry(self.root, commit, {}) for commit in commits]
        tree = checks.run_tree_rules(self.root, retro.TREE_RULES)
        for rule_id in retro.TREE_RULES:
            with self.subTest(rule=rule_id):
                net = sum(
                    entry["rules"][rule_id]["added"]
                    - entry["rules"][rule_id]["removed"]
                    for entry in entries
                )
                self.assertEqual(net, len(tree[rule_id]))


class HistoryTests(HistoryCase):
    def test_commits_carry_their_pull_request_and_sign_off(self) -> None:
        commits = retro.main_commits(self.root, "main")
        self.assertEqual(
            [(c["sha"], c["parent"], c["pr"], c["signed_off"]) for c in commits],
            [
                (self.first, None, None, False),
                (self.second, self.first, 12, True),
                (self.third, self.second, 13, False),
            ],
        )

    def test_a_sign_off_above_the_trailer_block_is_not_a_sign_off(self) -> None:
        self.write("docs/e.md", "text\n")
        fourth = self.commit(
            "Squashed (#14)\n\nSigned-off-by: Test <test@example.com>\n\n---------\n\n"
            "Co-authored-by: Other <other@example.com>"
        )
        last = retro.main_commits(self.root, "main")[-1]
        self.assertEqual(
            (last["sha"], last["pr"], last["signed_off"], last["subject"]),
            (fourth, 14, False, "Squashed (#14)"),
        )

    def test_a_control_byte_in_a_message_does_not_split_the_commit(self) -> None:
        self.write("docs/f.md", "text\n")
        odd = self.commit(
            "Add a page \x1e with \x1f bytes (#14)\n\n"
            "Signed-off-by: Test <test@example.com>"
        )
        commits = retro.main_commits(self.root, "main")
        self.assertEqual(
            [c["sha"] for c in commits], [self.first, self.second, self.third, odd]
        )
        self.assertEqual((commits[-1]["signed_off"], commits[-1]["pr"]), (True, 14))

    def test_merged_evidence_is_checked_against_original_commits(self) -> None:
        original = "abcdef0" * 5 + "12345"
        pr = {
            "number": 12,
            "headRefName": "codex/work",
            "labels": {"nodes": []},
            "declared": {
                "nodes": [
                    {"commit": {"oid": original}},
                    {"commit": {"oid": self.third}},
                ]
            },
        }
        commit = retro.main_commits(self.root, "main")[1]
        for sha, exit_code, tree, problems in (
            (original, 1, "dirty", 2),
            (original, 0, "clean", 0),
            (self.first, 0, "clean", 1),
        ):
            pr["body"] = (
                f"## Validation\n<!-- amw-evidence commit={sha} exit={exit_code} tree={tree} -->\n"
            )
            entry = retro.merged_entry(self.root, commit, {12: pr})
            self.assertEqual(entry["evidence_problems"], problems)
            self.assertEqual(retro.reported(entry, "AMW005"), bool(problems))

    def test_legacy_fenced_output_and_skips_on_open_and_merged_prs(self) -> None:
        self.git("checkout", "-q", "-b", "codex/code", self.first)
        self.write("gateway/app/new.py", "print(1)\n")
        head = self.commit("Code change")
        merged_commit = retro.main_commits(self.root, "main")[1]
        pr = {
            "number": 12,
            "title": "Code change",
            "state": "OPEN",
            "headRefName": "codex/code",
            "createdAt": "2026-12-01T00:00:00Z",
            "labels": {"nodes": []},
            "commits": {"nodes": [{"commit": {"oid": head}}]},
        }
        cases = (
            ("## Validation\n```\noutput\n```\n", False),
            ("## Validation\nAMW005-SKIP: reason\n", False),
            ("## Validation\nAMW005-SKIP: \n```\noutput\n```\n", True),
            ("## Validation\nno output\n", True),
            (
                (
                    f"## Validation\n<!-- amw-evidence commit={head} exit=1 tree=clean -->\n"
                    "```\noutput\n```\n"
                ),
                True,
            ),
        )
        for body, expected in cases:
            with self.subTest(body=body):
                pr["body"] = body
                opened = retro.open_entry(self.root, pr, "main")
                assert opened is not None
                merged = retro.merged_entry(self.root, merged_commit, {12: pr})
                self.assertEqual(retro.reported(opened, "AMW005"), expected)
                self.assertEqual(retro.reported(merged, "AMW005"), expected)

    def test_bad_head_in_a_batch_does_not_hide_other_heads(self) -> None:
        with TemporaryDirectory() as temp:
            clone = Path(temp)
            subprocess.run(["git", "init", "-q", str(clone)], check=True)
            subprocess.run(
                ["git", "-C", str(clone), "remote", "add", "origin", str(self.root)],
                check=True,
            )
            retro.fetch_heads(clone, ["a" * 40, self.third])
            self.assertIsNotNone(retro.git_bytes(clone, "cat-file", "-e", self.third))

    def test_signature_display_does_not_change_machine_readable_logs(self) -> None:
        import shutil

        if not shutil.which("ssh-keygen"):
            self.skipTest("ssh-keygen needed for test commit")
        key = self.root / ".git" / "test-signer"
        subprocess.run(
            ["ssh-keygen", "-q", "-t", "ed25519", "-f", str(key), "-N", ""], check=True
        )
        self.git("config", "gpg.format", "ssh")
        self.git("config", "user.signingkey", str(key))
        self.git("commit", "--allow-empty", "-S", "-m", "signed test commit")
        sha = self.git("rev-parse", "HEAD").strip()
        self.git("config", "log.showSignature", "true")
        self.assertEqual(checks.commit_log(self.root, "-1")[0].sha, sha)
        self.assertEqual(retro.main_commits(self.root, "main")[-1]["sha"], sha)

    def test_an_open_pull_request_is_measured_from_where_it_left_main(self) -> None:
        self.git("checkout", "-q", "-b", "codex/more", self.second)
        self.write("docs/d.md", f"new {EM} text\n")
        head = self.commit("Add a page")
        pr = {
            "number": 20,
            "title": "Add a page",
            "state": "OPEN",
            "headRefName": "codex/more",
            "createdAt": "2026-12-01T00:00:00Z",
            "body": "## Validation\n\n- Tests: the whole gateway suite passed locally, 412 passed\n",
            "labels": {"nodes": []},
            "commits": {"nodes": [{"commit": {"oid": head}}]},
        }
        entry = retro.open_entry(self.root, pr, "main")
        assert entry is not None
        self.assertEqual(
            entry["rules"]["AMW001"],
            {"added": 1, "removed": 0, "files": ["docs/d.md"]},
        )
        self.assertEqual(
            (entry["agent"], entry["unsigned_commits"], entry["evidence"]),
            ("codex", 1, "prose"),
        )
        self.assertEqual(entry["evidence_problems"], 0)
        self.assertFalse(retro.reported(entry, "AMW005"))
        gone = dict(pr, commits={"nodes": [{"commit": {"oid": "f" * 40}}]})
        self.assertIsNone(retro.open_entry(self.root, gone, "main"))

    def test_open_docs_only_and_explicit_skip_do_not_report_amw005(self) -> None:
        self.git("checkout", "-q", "-b", "codex/docs", self.third)
        self.write("docs/only.md", "documentation only\n")
        docs_head = self.commit("Docs only")
        docs_pr = {
            "number": 20,
            "title": "Docs only",
            "state": "OPEN",
            "headRefName": "codex/docs",
            "createdAt": "2026-12-01T00:00:00Z",
            "body": "## Summary\n\nWording only.\n",
            "labels": {"nodes": []},
            "commits": {"nodes": [{"commit": {"oid": docs_head}}]},
        }
        docs_entry = retro.open_entry(self.root, docs_pr, "main")
        assert docs_entry is not None
        self.assertEqual(docs_entry["evidence_problems"], 0)
        self.assertFalse(retro.reported(docs_entry, "AMW005"))

        self.write("gateway/app/skipped.py", "print(1)\n")
        skip_head = self.commit("Code with explicit skip")
        skip_pr = dict(
            docs_pr,
            number=21,
            title="Code with explicit skip",
            headRefName="codex/docs",
            body="## Validation\n\nAMW005-SKIP: tooling unavailable\n",
            commits={"nodes": [{"commit": {"oid": skip_head}}]},
        )
        skip_entry = retro.open_entry(self.root, skip_pr, "main")
        assert skip_entry is not None
        self.assertEqual(skip_entry["evidence_problems"], 0)
        self.assertFalse(retro.reported(skip_entry, "AMW005"))

    def test_an_evidence_block_on_an_open_pull_request_is_checked_for_real(
        self,
    ) -> None:
        self.git("checkout", "-q", "-b", "codex/more", self.second)
        self.write("docs/d.md", "new text\n")
        self.write("gateway/app/e.py", "print(1)\n")
        head = self.commit("Add a page")

        def entry_for(marker: str) -> dict:
            pr = {
                "number": 20,
                "title": "Add a page",
                "state": "OPEN",
                "headRefName": "codex/more",
                "createdAt": "2026-12-01T00:00:00Z",
                "body": f"## Validation\n\n{marker}\n",
                "labels": {"nodes": []},
                "commits": {"nodes": [{"commit": {"oid": head}}]},
            }
            entry = retro.open_entry(self.root, pr, "main")
            assert entry is not None
            return entry

        passed = entry_for(f"<!-- amw-evidence commit={head} exit=0 tree=clean -->")
        self.assertEqual(
            (passed["evidence"], passed["evidence_problems"]), ("evidence-block", 0)
        )
        self.assertFalse(retro.reported(passed, "AMW005"))
        failed = entry_for(f"<!-- amw-evidence commit={head} exit=1 tree=clean -->")
        self.assertEqual(
            (failed["evidence"], failed["evidence_problems"]), ("evidence-block", 1)
        )
        self.assertTrue(retro.reported(failed, "AMW005"))
        other = entry_for(
            f"<!-- amw-evidence commit={self.first} exit=0 tree=clean -->"
        )
        self.assertEqual(other["evidence_problems"], 1)
        self.assertTrue(retro.reported(other, "AMW005"))

    def test_evidence_for_an_earlier_commit_of_the_pull_request_is_accepted(
        self,
    ) -> None:
        self.git("checkout", "-q", "-b", "codex/more", self.second)
        self.write("docs/d.md", "new text\n")
        earlier = self.commit("Add a page")
        self.write("docs/e.md", "more text\n")
        head = self.commit("Add another page")
        pr = {
            "number": 20,
            "title": "Add two pages",
            "state": "OPEN",
            "headRefName": "codex/more",
            "createdAt": "2026-12-01T00:00:00Z",
            "body": (
                "## Validation\n\n"
                f"<!-- amw-evidence commit={earlier} exit=0 tree=clean -->\n"
            ),
            "labels": {"nodes": []},
            "commits": {"nodes": [{"commit": {"oid": head}}]},
        }
        entry = retro.open_entry(self.root, pr, "main")
        assert entry is not None
        self.assertEqual(entry["evidence_problems"], 0)
        self.assertFalse(retro.reported(entry, "AMW005"))

    def test_evidence_taken_on_a_merge_of_main_belongs_to_the_pull_request(
        self,
    ) -> None:
        self.git("checkout", "-q", "-b", "codex/more", self.second)
        self.write("docs/d.md", "new text\n")
        self.commit("Add a page")
        self.git("merge", "-q", "--no-ff", "main", "-m", "Merge main")
        merge = self.git("rev-parse", "HEAD").strip()
        pr = {
            "number": 20,
            "title": "Add a page",
            "state": "OPEN",
            "headRefName": "codex/more",
            "createdAt": "2026-12-01T00:00:00Z",
            "body": (
                "## Validation\n\n"
                f"<!-- amw-evidence commit={merge} exit=0 tree=clean -->\n"
            ),
            "labels": {"nodes": []},
            "commits": {"nodes": [{"commit": {"oid": merge}}]},
        }
        entry = retro.open_entry(self.root, pr, "main")
        assert entry is not None
        self.assertEqual(
            (entry["evidence"], entry["evidence_problems"]), ("evidence-block", 0)
        )
        # The merge itself is nobody's to sign off, so only the one commit counts.
        self.assertEqual(entry["unsigned_commits"], 1)

    def test_the_saved_report_names_an_open_pull_request_it_could_not_read(
        self,
    ) -> None:
        pr = {
            "number": 21,
            "title": "Add a page",
            "state": "OPEN",
            "headRefName": "codex/gone",
            "createdAt": "2026-12-01T00:00:00Z",
            "body": "",
            "labels": {"nodes": []},
            "commits": {"nodes": [{"commit": {"oid": "f" * 40}}]},
        }
        with TemporaryDirectory() as out:
            cache = Path(out) / "prs.jsonl"
            cache.write_text(json.dumps(pr) + "\n")
            with (
                mock.patch.dict(os.environ, {"AMW_CORRECTION_LOG_DIR": out}),
                contextlib.redirect_stdout(io.StringIO()),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                code = retro.main(
                    [
                        "--root",
                        str(self.root),
                        "--branch",
                        "main",
                        "--from-cache",
                        str(cache),
                        "--json",
                    ]
                )
            self.assertEqual(code, 0)
            text = (Path(out) / retro.RETRO_MD).read_text()
            saved = json.loads((Path(out) / retro.RETRO_JSON).read_text())
        self.assertIn("and 0 of 1 open pull requests.", text)
        self.assertIn("Not measured: #21.", text)
        self.assertEqual(saved["open_not_measured"], [21])


class ReportTests(unittest.TestCase):
    def entry(self, **extra) -> dict:
        base = {
            "kind": "merged",
            "pr": 12,
            "sha": "a" * 40,
            "date": "2026-11-02",
            "title": "t",
            "agent": "claude",
            "rules": {
                rule_id: {"added": 0, "removed": 0, "files": []}
                for rule_id in retro.TREE_RULES
            },
            "unsigned_commits": 0,
            "evidence": "fenced-output",
        }
        return {**base, **extra}

    def test_each_rule_reports_on_its_own_evidence(self) -> None:
        clean = self.entry()
        self.assertEqual(
            [rule for rule in sorted(checks.RULES) if retro.reported(clean, rule)], []
        )
        dirty = self.entry(unsigned_commits=2, evidence="prose")
        dirty["rules"]["AMW003"] = {"added": 4, "removed": 0, "files": ["x.py"]}
        self.assertEqual(
            [rule for rule in sorted(checks.RULES) if retro.reported(dirty, rule)],
            ["AMW003", "AMW004", "AMW005"],
        )

    def test_a_checked_evidence_block_decides_over_the_kind_of_evidence(self) -> None:
        failed = self.entry(kind="open", evidence="evidence-block", evidence_problems=1)
        self.assertTrue(retro.reported(failed, "AMW005"))
        passed = self.entry(kind="open", evidence="evidence-block", evidence_problems=0)
        self.assertFalse(retro.reported(passed, "AMW005"))
        text = retro.render([self.entry(), failed], "origin/main", "2026-12-12")
        self.assertIn("| #12 | claude |  |  |  |  | evidence not accepted |", text)

    def test_dependabot_is_not_checked(self) -> None:
        bot = self.entry(agent="dependabot", unsigned_commits=1, evidence="none")
        self.assertEqual(
            [rule for rule in sorted(checks.RULES) if retro.reported(bot, rule)], []
        )

    def test_report_totals_and_open_pull_requests(self) -> None:
        added = self.entry(pr=30, evidence="none")
        added["rules"]["AMW001"] = {"added": 5, "removed": 2, "files": ["docs/a.md"]}
        opened = self.entry(kind="open", pr=40, unsigned_commits=3, evidence="none")
        text = retro.render([self.entry(), added, opened], "origin/main", "2026-12-12")
        self.assertIn("| AMW001 `dash-in-copy` | 1/2 (50%) | 5 | 2 |", text)
        self.assertIn("| AMW005 `pr-evidence` | 1/2 (50%) | | |", text)
        self.assertIn("| 2026-11 | 2 | 1 | 0 | 0 | 0 | 1 |", text)
        self.assertIn("| #30 | 2026-11-02 | claude | 5 | `docs/a.md` |", text)
        self.assertIn("| #40 | claude |  |  |  | 3 | no output |", text)

    def test_a_dependabot_pull_request_shows_as_not_checked_in_every_column(
        self,
    ) -> None:
        bot = self.entry(
            kind="open", pr=41, agent="dependabot", unsigned_commits=1, evidence="none"
        )
        bot["rules"]["AMW001"] = {"added": 3, "removed": 0, "files": ["docs/a.md"]}
        text = retro.render([self.entry(), bot], "origin/main", "2026-12-12")
        cells = " | ".join(["not checked"] * len(checks.RULES))
        self.assertIn(f"| #41 | dependabot | {cells} |", text)

    def test_open_pull_requests_that_could_not_be_measured_are_named(self) -> None:
        opened = self.entry(kind="open", pr=40)
        text = retro.render(
            [self.entry(), opened], "origin/main", "2026-12-12", skipped=[52, 47]
        )
        self.assertIn("and 1 of 3 open pull requests.", text)
        self.assertIn("Not measured: #47, #52.", text)
        complete = retro.render([self.entry(), opened], "origin/main", "2026-12-12")
        self.assertIn("and 1 open pull requests.", complete)
        self.assertNotIn("Not measured", complete)

    def test_a_run_that_measured_no_open_pull_request_still_names_the_skipped(
        self,
    ) -> None:
        text = retro.render([self.entry()], "origin/main", "2026-12-12", skipped=[9])
        self.assertIn("and 0 of 1 open pull requests.", text)
        self.assertIn("Not measured: #9.", text)


if __name__ == "__main__":
    unittest.main()
