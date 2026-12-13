"""An evidence block must say exactly which commit ran and how the run ended."""

import contextlib
import datetime as dt
import io
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import checks
import evidence

WHEN = dt.datetime(2026, 12, 12, 20, 0, 0, tzinfo=dt.UTC)
SHA = "1234567890abcdef1234567890abcdef12345678"


class RenderTests(unittest.TestCase):
    def render(
        self, lines: list[str], exit_code: int = 0, tree: str = "clean", tail: int = 40
    ) -> str:
        return evidence.render(
            ["pytest", "-q", "a b"], SHA, tree, exit_code, lines, 1.25, tail, WHEN
        )

    def test_block_is_what_the_pull_request_check_reads(self) -> None:
        block = self.render(["2 passed"])
        self.assertEqual(checks.evidence_blocks(block), [(SHA, "0", "clean")])
        self.assertEqual(
            checks.scan_pr_evidence(f"## Validation\n\n{block}", [SHA]), []
        )

    def test_block_states_command_commit_exit_code_and_time(self) -> None:
        block = self.render(["1 failed"], exit_code=1)
        self.assertIn("- Command: `pytest -q 'a b'`", block)
        self.assertIn("- Commit: `1234567890ab` (working tree clean)", block)
        self.assertIn("- Exit code: 1", block)
        self.assertIn("- Ran: 2026-12-12T20:00:00Z, 1.2 s", block)
        details = [
            f.detail
            for f in checks.scan_pr_evidence(f"## Validation\n\n{block}", [SHA])
        ]
        self.assertEqual(details, [f"evidence for {SHA} exited 1"])

    def test_only_the_tail_of_long_output_is_kept(self) -> None:
        block = self.render([f"line {n}" for n in range(100)], tail=3)
        self.assertIn("Output (last 3 of 100 lines):", block)
        self.assertNotIn("line 96\n", block)
        self.assertIn("line 97\nline 98\nline 99\n", block)

    def test_output_cannot_close_its_own_code_fence(self) -> None:
        block = self.render(["before", "```", "after"])
        self.assertIn("````text\nbefore\n```\nafter\n````\n", block)

    def test_uncommitted_changes_are_stated(self) -> None:
        block = self.render(["ok"], tree="dirty")
        self.assertIn("tree=dirty", block)
        self.assertIn("(working tree has uncommitted changes)", block)


class RunTests(unittest.TestCase):
    """Run the script the way an agent does, inside a scratch repository."""

    def setUp(self) -> None:
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.git("init", "-q", "-b", "main")
        self.git("config", "core.hooksPath", "/dev/null")
        (self.root / "a.txt").write_text("a\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "first")
        self.sha = self.git("rev-parse", "HEAD").strip()
        previous = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, previous)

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

    def run_script(self, *command: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = evidence.main(["--", *command])
        return code, out.getvalue(), err.getvalue()

    def test_passing_command_gives_a_block_for_the_head_commit(self) -> None:
        code, block, _ = self.run_script(sys.executable, "-c", "print('2 passed')")
        self.assertEqual(code, 0)
        self.assertEqual(checks.evidence_blocks(block), [(self.sha, "0", "clean")])
        self.assertIn("2 passed", block)

    def test_failing_command_keeps_its_exit_code_and_its_error_output(self) -> None:
        code, block, _ = self.run_script(
            sys.executable,
            "-c",
            "import sys; print('boom', file=sys.stderr); sys.exit(3)",
        )
        self.assertEqual(code, 3)
        self.assertEqual(checks.evidence_blocks(block), [(self.sha, "3", "clean")])
        self.assertIn("boom", block)

    def test_a_command_stays_on_one_line_inside_code(self) -> None:
        argument = "print('`x`')\r\n## Risk"
        _, block, _ = self.run_script(sys.executable, "-c", argument)
        shown = [line for line in block.split("\n") if line.startswith("- Command:")]
        self.assertEqual(len(shown), 1)
        self.assertTrue(shown[0].startswith("- Command: ``"), shown[0])
        self.assertTrue(shown[0].endswith("\\r\\n## Risk'``"), shown[0])
        self.assertNotIn("\n## Risk", block)

    def test_a_missing_command_is_reported_as_a_failed_run(self) -> None:
        code, block, _ = self.run_script("no-such-command-amw")
        self.assertEqual(code, 127)
        self.assertIn("exit=127", block)

    def test_untracked_files_count_when_git_is_set_to_hide_them(self) -> None:
        self.git("config", "status.showUntrackedFiles", "no")
        (self.root / "new.txt").write_text("n\n")
        self.assertEqual(self.git("status", "--porcelain"), "")
        code, block, err = self.run_script(sys.executable, "-c", "print('ok')")
        self.assertEqual(code, 0)
        self.assertEqual(checks.evidence_blocks(block), [(self.sha, "0", "dirty")])
        self.assertIn("new.txt", err)

    def test_a_file_written_by_the_command_counts_when_git_hides_untracked_files(
        self,
    ) -> None:
        self.git("config", "status.showUntrackedFiles", "no")
        code, block, err = self.run_script(
            sys.executable, "-c", "open('left-behind.txt', 'w').write('x')"
        )
        self.assertEqual(code, 0)
        self.assertEqual(checks.evidence_blocks(block), [(self.sha, "0", "dirty")])
        self.assertIn("left-behind.txt", err)

    def test_untracked_and_modified_files_make_the_tree_dirty(self) -> None:
        (self.root / "new.txt").write_text("n\n")
        code, block, err = self.run_script(sys.executable, "-c", "print('ok')")
        self.assertEqual(code, 0)
        self.assertEqual(checks.evidence_blocks(block), [(self.sha, "0", "dirty")])
        self.assertIn("new.txt", err)
        self.assertIn("Commit them", err)

    def test_a_modified_file_is_named_in_full(self) -> None:
        (self.root / "a.txt").write_text("changed\n")
        self.assertEqual(evidence.tree_state(), (self.sha, ["a.txt"]))
        _, _, err = self.run_script(sys.executable, "-c", "print('ok')")
        self.assertIn(": a.txt.", err)

    def test_a_command_that_writes_into_the_tree_does_not_prove_the_commit(
        self,
    ) -> None:
        code, block, err = self.run_script(
            sys.executable, "-c", "open('made.txt', 'w').write('x')"
        )
        self.assertEqual(code, 0)
        self.assertEqual(checks.evidence_blocks(block), [(self.sha, "0", "dirty")])
        self.assertIn("made.txt", err)
        self.assertIn("while it ran", err)

    def test_a_command_that_moves_head_does_not_prove_the_commit(self) -> None:
        code, block, err = self.run_script(
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "second",
        )
        self.assertEqual(code, 0)
        self.assertEqual(checks.evidence_blocks(block), [(self.sha, "0", "dirty")])
        self.assertIn(f"from {self.sha[:12]} to ", err)

    def test_out_writes_the_same_block_to_a_file(self) -> None:
        elsewhere = TemporaryDirectory()
        self.addCleanup(elsewhere.cleanup)
        target = Path(elsewhere.name) / "block.md"
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            evidence.main(
                ["--out", str(target), "--", sys.executable, "-c", "print('ok')"]
            )
        self.assertEqual(target.read_text(), out.getvalue())


if __name__ == "__main__":
    unittest.main()
