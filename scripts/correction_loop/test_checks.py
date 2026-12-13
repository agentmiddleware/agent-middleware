"""Each rule must flag the mistake it was written for and leave correct code alone."""

import contextlib
import io
import json
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import checks

EM = checks.EM_DASH
EN = checks.EN_DASH


class TreeCase(unittest.TestCase):
    """A scratch git repository to run the tree rules against."""

    def setUp(self) -> None:
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.git("init", "-q", "-b", "main")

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
        self.git("commit", "-q", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD").strip()

    def scan(self, rule_id: str) -> list[checks.Finding]:
        return checks.run_tree_rules(self.root, [rule_id])[rule_id]

    def run_main(self, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = checks.main(["--root", str(self.root), *args])
        return code, out.getvalue()


class DashInCopyTests(TreeCase):
    def test_flags_em_dash_en_dash_and_entity_in_docs(self) -> None:
        self.write(
            "docs/guide.md",
            f"One {EM} two\nplain line\nPages 3{EN}4 and &mdash; here\n",
        )
        found = [(f.line, f.col, f.detail) for f in self.scan("AMW001")]
        self.assertEqual(
            found,
            [(1, 5, "em dash"), (3, 8, "en dash"), (3, 15, "dash entity &mdash;")],
        )

    def test_hyphens_and_minus_signs_are_not_dashes(self) -> None:
        self.write(
            "docs/guide.md",
            "A well-known case - with a spaced hyphen, and 3-4 pages.\n",
        )
        self.assertEqual(self.scan("AMW001"), [])

    def test_license_text_is_not_copy(self) -> None:
        self.write("LICENSE", f"Terms {EM} conditions\n")
        self.write("gateway/LICENSE.md", f"Terms {EM} conditions\n")
        self.assertEqual(self.scan("AMW001"), [])

    def test_flags_product_strings_but_not_comments_or_tests(self) -> None:
        self.write(
            "gateway/app/errors.py",
            f'# a comment with {EM} is not copy\nMESSAGE = "Denied {EM} no permit"\n',
        )
        self.write(
            "gateway/app/tests/test_errors.py", f'CASE = "Denied {EM} no permit"\n'
        )
        self.write("gateway/scripts/tool.py", f'NOTE = "internal {EM} script"\n')
        found = [(f.path, f.line, f.detail) for f in self.scan("AMW001")]
        self.assertEqual(found, [("gateway/app/errors.py", 2, "em dash in a string")])

    def test_reports_the_line_inside_a_multiline_string(self) -> None:
        self.write(
            "sdk/python/src/amw/help.py", f'TEXT = """first\nsecond {EM} third\n"""\n'
        )
        self.assertEqual([f.line for f in self.scan("AMW001")], [2])

    def test_flags_site_script_strings_but_not_comments(self) -> None:
        self.write(
            "site/app.js", f'// note {EM} skipped\nconst label = "Pay {EM} now";\n'
        )
        self.assertEqual(
            [(f.path, f.line) for f in self.scan("AMW001")], [("site/app.js", 2)]
        )


class ScriptLexerTests(TreeCase):
    SOURCE = (
        f'const a = "Use // x {EM} y";\n'
        f"const b = `see https://example.com/a\nthen {EM} wait`;\n"
        f"/* block {EM} comment\n   second {EM} line TODO */\n"
        f"const c = 'it\\'s {EM} fine'; // HACK {EM} note\n"
        'const d = "Use // TODO here";\n'
    )

    def test_a_comment_marker_inside_a_string_starts_no_comment(self) -> None:
        self.write("site/app.js", self.SOURCE)
        lines = self.SOURCE.split("\n")
        self.assertEqual(
            [(f.line, f.col) for f in self.scan("AMW001")],
            [
                (1, lines[0].index(EM) + 1),
                (3, lines[2].index(EM) + 1),
                (6, lines[5].index(EM) + 1),
            ],
        )

    def test_comments_are_found_on_every_line_of_a_block(self) -> None:
        self.write("site/app.js", self.SOURCE)
        self.assertEqual(
            [(f.line, f.detail) for f in self.scan("AMW003")],
            [
                (5, "excuses a workaround or defers work"),
                (6, "excuses a workaround or defers work"),
            ],
        )

    def test_code_keeps_its_columns_and_comments_keep_their_lines(self) -> None:
        code, comments = checks.split_js("a(); // one\n/* two\n   three */ b();\n")
        self.assertEqual(code, ["a();       ", "      ", "            b();", ""])
        self.assertEqual(
            comments, [(1, 5, "// one"), (2, 0, "/* two"), (3, 3, "three */")]
        )

    def test_a_template_literal_stays_code_across_its_lines(self) -> None:
        code, comments = checks.split_js(
            "const t = `first\nsecond // TODO text\nthird`; // real\n"
        )
        self.assertEqual(code[1], "second // TODO text")
        self.assertEqual(comments, [(3, 8, "// real")])

    def test_a_url_outside_a_string_starts_no_comment(self) -> None:
        line = "<a>see https://example.com/a</a> // real"
        code, comments = checks.split_js(line + "\n")
        self.assertEqual(comments, [(1, line.index("// real"), "// real")])
        self.assertEqual(code[0].rstrip(), "<a>see https://example.com/a</a>")

    def test_an_unclosed_quote_ends_with_its_line(self) -> None:
        _, comments = checks.split_js("const a = 'oops\n// TODO next\n")
        self.assertEqual(comments, [(2, 0, "// TODO next")])


class ApacheImportsGatewayTests(TreeCase):
    def test_flags_every_way_of_importing_the_gateway(self) -> None:
        self.write(
            "sdk/python/src/amw/cli.py",
            "import importlib\n"
            "import app\n"
            "from app.replay.cli import main\n"
            "def lazy():\n"
            '    return importlib.import_module("app.replay")\n'
            'legacy = __import__("app.core")\n',
        )
        found = [(f.line, f.detail) for f in self.scan("AMW002")]
        self.assertEqual(
            sorted(found),
            [
                (2, "import app"),
                (3, "from app.replay.cli import ..."),
                (5, 'import_module("app.replay")'),
                (6, '__import__("app.core")'),
            ],
        )

    def test_leaves_other_modules_alone(self) -> None:
        self.write(
            "integrations/langchain/src/tool.py",
            "import application\nfrom apps import x\nfrom .app import y\nimport amw.app\n",
        )
        self.assertEqual(self.scan("AMW002"), [])

    def test_a_local_app_module_is_not_the_gateway(self) -> None:
        self.write("integrations/demo/app.py", "VALUE = 1\n")
        self.write("integrations/demo/run.py", "from app import VALUE\n")
        self.assertEqual(self.scan("AMW002"), [])

    def test_the_gateway_may_import_itself(self) -> None:
        self.write("gateway/app/main.py", "from app.core import config\n")
        self.assertEqual(self.scan("AMW002"), [])


class SuppressionCommentTests(TreeCase):
    def test_flags_comments_that_silence_a_checker(self) -> None:
        self.write(
            "gateway/app/a.py",
            "import x  # type: ignore[import-not-found]\n"
            "y = 1  # noqa: E501\n"
            "z = 2  # pragma: no cover\n",
        )
        self.write("site/a.js", "// eslint-disable-next-line no-undef\nfoo();\n")
        self.write("sdk/typescript/src/a.ts", "// @ts-ignore\nconst a = b;\n")
        found = [(f.path, f.line, f.detail) for f in self.scan("AMW003")]
        self.assertEqual(
            found,
            [
                ("gateway/app/a.py", 1, "silences a checker"),
                ("gateway/app/a.py", 2, "silences a checker"),
                ("gateway/app/a.py", 3, "silences a checker"),
                ("sdk/typescript/src/a.ts", 1, "silences a checker"),
                ("site/a.js", 1, "silences a checker"),
            ],
        )

    def test_flags_comments_that_defer_work(self) -> None:
        self.write(
            "gateway/app/b.py",
            "# TODO: handle the retry\nvalue = 1  # temporary workaround\n",
        )
        self.write(".github/workflows/x.yml", "steps: []  # skip for now\n")
        found = [(f.path, f.line, f.detail) for f in self.scan("AMW003")]
        self.assertEqual(
            found,
            [
                (".github/workflows/x.yml", 1, "excuses a workaround or defers work"),
                ("gateway/app/b.py", 1, "excuses a workaround or defers work"),
                ("gateway/app/b.py", 2, "excuses a workaround or defers work"),
            ],
        )

    def test_strings_urls_and_plain_comments_pass(self) -> None:
        self.write(
            "gateway/app/c.py",
            'HELP = "write TODO items in the tracker, never # noqa"\n'
            "# Explains why the permit is checked before the debit.\n",
        )
        self.write(
            "site/c.js",
            'const url = "https://example.com/todo";\n// Renders the receipt.\n',
        )
        self.assertEqual(self.scan("AMW003"), [])


class BaselineTests(TreeCase):
    def test_a_file_fails_only_above_its_baseline(self) -> None:
        self.write("docs/old.md", f"a {EM} b {EM} c\n")
        self.write("docs/new.md", f"a {EM} b\n")
        findings = self.scan("AMW001")
        over = checks.over_baseline(findings, {"docs/old.md": 2})
        self.assertEqual({f.path for f in over}, {"docs/new.md"})
        over = checks.over_baseline(findings, {"docs/old.md": 1})
        self.assertEqual(
            sorted(f.path for f in over), ["docs/new.md", "docs/old.md", "docs/old.md"]
        )

    def test_baseline_is_written_then_only_goes_down(self) -> None:
        self.write("docs/old.md", f"a {EM} b {EM} c\n")
        self.commit("first")
        code, _ = self.run_main("--update-baseline")
        self.assertEqual(code, 0)
        stored = json.loads((self.root / checks.BASELINE_PATH).read_text())
        self.assertEqual(stored["rules"]["AMW001"], {"docs/old.md": 2})
        self.assertEqual(stored["totals"]["AMW001"], 2)
        self.assertEqual(sorted(stored), ["rules", "totals"])

        self.write("docs/old.md", f"a {EM} b {EM} c {EM} d\n")
        code, output = self.run_main("--update-baseline")
        self.assertEqual(code, 1)
        self.assertIn("AMW001 docs/old.md: 2 -> 3", output)
        stored = json.loads((self.root / checks.BASELINE_PATH).read_text())
        self.assertEqual(stored["rules"]["AMW001"], {"docs/old.md": 2})

        self.write("docs/old.md", f"a {EM} b, c\n")
        code, _ = self.run_main("--update-baseline")
        self.assertEqual(code, 0)
        stored = json.loads((self.root / checks.BASELINE_PATH).read_text())
        self.assertEqual(stored["rules"]["AMW001"], {"docs/old.md": 1})

    def test_main_fails_on_a_new_occurrence_and_says_how_to_fix_it(self) -> None:
        self.write("docs/old.md", f"a {EM} b\n")
        self.commit("first")
        self.run_main("--update-baseline")
        code, output = self.run_main("--rule", "AMW001")
        self.assertEqual((code, output.strip()), (0, "Correction checks passed."))

        self.write("docs/new.md", f"fresh {EM} text\n")
        code, output = self.run_main("--rule", "AMW001")
        self.assertEqual(code, 1)
        self.assertIn("docs/new.md:1:7: AMW001", output)
        self.assertNotIn("docs/old.md", output)
        self.assertIn(checks.RULES["AMW001"].fix, output)

        code, _ = self.run_main("--rule", "AMW001", "--advisory")
        self.assertEqual(code, 0)


class RenameTests(TreeCase):
    PAGE = "# Page\n\nfirst line of text\nsecond line of text\nlast line of text\n"

    def setUp(self) -> None:
        super().setUp()
        self.write("docs/old.md", self.PAGE + f"a {EM} b {EM} c\n")
        self.commit("first")
        self.run_main("--update-baseline")
        self.commit("record the baseline")
        self.git("mv", "docs/old.md", "docs/moved.md")
        self.commit("rename the page")

    def test_a_renamed_file_keeps_its_baseline(self) -> None:
        self.assertEqual(
            checks.renames_since_baseline(self.root), {"docs/moved.md": "docs/old.md"}
        )
        code, output = self.run_main("--rule", "AMW001")
        self.assertEqual((code, output.strip()), (0, "Correction checks passed."))

    def test_a_renamed_file_still_fails_above_its_baseline(self) -> None:
        self.write("docs/moved.md", self.PAGE + f"a {EM} b {EM} c\nmore {EM} text\n")
        code, output = self.run_main("--rule", "AMW001")
        self.assertEqual(code, 1)
        self.assertIn("docs/moved.md", output)
        self.assertIn("AMW001 dash-in-copy: 3 to fix.", output)

    def test_the_baseline_can_be_rewritten_after_a_rename(self) -> None:
        code, _ = self.run_main("--update-baseline")
        self.assertEqual(code, 0)
        stored = json.loads((self.root / checks.BASELINE_PATH).read_text())
        self.assertEqual(stored["rules"]["AMW001"], {"docs/moved.md": 2})

    def test_a_new_file_does_not_borrow_another_file_baseline(self) -> None:
        self.write("docs/other.md", f"fresh {EM} text\n")
        code, output = self.run_main("--rule", "AMW001")
        self.assertEqual(code, 1)
        self.assertIn("docs/other.md", output)
        self.assertNotIn("docs/moved.md", output)

    def test_a_folder_that_is_not_a_repository_has_no_renames(self) -> None:
        with TemporaryDirectory() as temp:
            self.assertEqual(checks.renames_since_baseline(Path(temp)), {})


class CommitSignOffTests(TreeCase):
    def test_flags_only_commits_without_the_trailer(self) -> None:
        self.commit("base")
        base = self.git("rev-parse", "HEAD").strip()
        self.write("a.txt", "a\n")
        unsigned = self.commit("add a")
        self.write("b.txt", "b\n")
        self.commit("add b\n\nSigned-off-by: Test <test@example.com>")
        commits = checks.commits_in_range(self.root, base)
        self.assertEqual(len(commits), 2)
        found = checks.scan_commit_sign_off(commits)
        self.assertEqual(
            [(f.path, f.detail) for f in found], [(unsigned[:12], "add a")]
        )

    def test_evidence_taken_on_a_merge_commit_counts(self) -> None:
        self.commit("base")
        self.git("checkout", "-q", "-b", "work")
        self.write("a.txt", "a\n")
        added = self.commit("add a\n\nSigned-off-by: Test <test@example.com>")
        self.git("checkout", "-q", "main")
        self.write("m.txt", "m\n")
        later = self.commit("later on main")
        self.git("checkout", "-q", "work")
        self.git("merge", "-q", "--no-ff", "-m", "Merge main into work", "main")
        merge = self.git("rev-parse", "HEAD").strip()

        plain = [sha for sha, _ in checks.commits_in_range(self.root, "main")]
        self.assertEqual(plain, [added])
        every = [
            sha for sha, _ in checks.commits_in_range(self.root, "main", merges=True)
        ]
        self.assertEqual(sorted(every), sorted([added, merge]))
        self.assertNotIn(later, every)

        body = self.root.parent / f"{self.root.name}-body.md"
        self.addCleanup(body.unlink)
        body.write_text(
            f"## Validation\n\n<!-- amw-evidence commit={merge} exit=0 tree=clean -->\n"
        )
        code, output = self.run_main(
            "--rule",
            "AMW004",
            "--rule",
            "AMW005",
            "--base",
            "main",
            "--pr-body-file",
            str(body),
        )
        self.assertEqual((code, output.strip()), (0, "Correction checks passed."))

    def test_evidence_on_the_runners_own_merge_does_not_count(self) -> None:
        fork = self.commit("base")
        self.git("checkout", "-q", "-b", "work")
        self.write("a.txt", "a\n")
        head = self.commit("add a\n\nSigned-off-by: Test <test@example.com>")
        self.git("checkout", "-q", "main")
        self.write("m.txt", "m\n")
        base = self.commit("later on main")
        # What a CI runner checks out: the base branch with the pull request merged in.
        self.git("merge", "-q", "--no-ff", "-m", "Merge work into main", "work")
        runner = self.git("rev-parse", "HEAD").strip()

        body = self.root.parent / f"{self.root.name}-body.md"
        self.addCleanup(body.unlink)

        def check(sha: str, since: str) -> tuple[int, str]:
            body.write_text(
                f"## Validation\n\n<!-- amw-evidence commit={sha} exit=0 tree=clean -->\n"
            )
            return self.run_main(
                "--rule",
                "AMW004",
                "--rule",
                "AMW005",
                "--base",
                since,
                "--head",
                head,
                "--pr-body-file",
                str(body),
            )

        code, output = check(runner, base)
        self.assertEqual(code, 1)
        self.assertIn("evidence names no commit of this pull request", output)
        # Measured from the fork point as well: the unsigned commit that reached main
        # later is not one of this pull request's commits.
        for since in (base, fork):
            code, output = check(head, since)
            self.assertEqual((code, output.strip()), (0, "Correction checks passed."))

    def test_a_trailer_without_an_address_does_not_count(self) -> None:
        found = checks.scan_commit_sign_off(
            [("a" * 40, "subject\n\nSigned-off-by: Test")]
        )
        self.assertEqual(len(found), 1)


class PullRequestEvidenceTests(unittest.TestCase):
    HEAD = "1234567890abcdef1234567890abcdef12345678"
    OTHER = "ffffffffffffffffffffffffffffffffffffffff"

    def details(self, body: str) -> list[str]:
        return [f.detail for f in checks.scan_pr_evidence(body, [self.HEAD])]

    def block(self, sha: str, exit_code: int = 0, tree: str = "clean") -> str:
        return f"<!-- amw-evidence commit={sha} exit={exit_code} tree={tree} -->"

    def test_a_body_without_a_validation_section_fails(self) -> None:
        self.assertEqual(
            self.details("## Summary\n\nDid a thing.\n"), ["no Validation section"]
        )

    def test_a_claim_in_prose_is_not_evidence(self) -> None:
        body = "## Validation\n\n- Tests: 22 passed\n- Other checks: ruff clean\n"
        self.assertEqual(self.details(body), ["Validation has no evidence block"])

    def test_evidence_for_a_commit_of_the_pull_request_passes(self) -> None:
        body = f"## Validation\n\n{self.block(self.HEAD)}\n- Exit code: 0\n\n## Risk\n\nNone.\n"
        self.assertEqual(self.details(body), [])
        short = f"## Validation\n\n{self.block(self.HEAD[:12])}\n"
        self.assertEqual(self.details(short), [])

    def test_a_deeper_heading_stays_inside_the_validation_section(self) -> None:
        body = (
            f"## Validation\n\n### Unit tests\n\n{self.block(self.HEAD)}\n\n## Risk\n"
        )
        self.assertEqual(self.details(body), [])
        shallower = (
            f"### Validation\n\n- Tests: passed\n\n## Risk\n\n{self.block(self.HEAD)}\n"
        )
        self.assertEqual(self.details(shallower), ["Validation has no evidence block"])

    def test_a_hash_line_in_captured_output_does_not_end_the_section(self) -> None:
        body = (
            "## Validation\n\n"
            "Output:\n\n````text\n# Coverage report\n```\n## Totals\n````\n\n"
            f"{self.block(self.HEAD)}\n\n## Risk\n"
        )
        self.assertEqual(self.details(body), [])

    def test_evidence_outside_the_validation_section_does_not_count(self) -> None:
        body = (
            f"## Validation\n\n- Tests: passed\n\n## Risk\n\n{self.block(self.HEAD)}\n"
        )
        self.assertEqual(self.details(body), ["Validation has no evidence block"])

    def test_evidence_for_another_commit_fails(self) -> None:
        body = f"## Validation\n\n{self.block(self.OTHER)}\n"
        self.assertEqual(
            self.details(body),
            [f"evidence names no commit of this pull request: {self.OTHER}"],
        )

    def test_a_failed_run_is_not_evidence(self) -> None:
        body = f"## Validation\n\n{self.block(self.HEAD, exit_code=1)}\n"
        self.assertEqual(self.details(body), [f"evidence for {self.HEAD} exited 1"])

    def test_a_run_with_uncommitted_changes_is_not_evidence(self) -> None:
        body = f"## Validation\n\n{self.block(self.HEAD, tree='dirty')}\n"
        self.assertEqual(
            self.details(body),
            [
                (
                    f"evidence for {self.HEAD} was taken with uncommitted changes; "
                    "commit, then run it again"
                )
            ],
        )


class RuleCatalogTests(unittest.TestCase):
    def test_every_rule_says_what_is_wrong_and_how_to_fix_the_cause(self) -> None:
        for rule in checks.RULES.values():
            with self.subTest(rule=rule.id):
                self.assertGreater(len(rule.problem), 20)
                self.assertGreater(len(rule.fix), 60)
                self.assertIn(rule.kind, {"tree", "commits", "pr"})

    def test_every_tree_rule_has_a_scanner(self) -> None:
        tree_rules = {rule.id for rule in checks.RULES.values() if rule.kind == "tree"}
        self.assertEqual(tree_rules, set(checks.TREE_SCANNERS))


if __name__ == "__main__":
    unittest.main()
