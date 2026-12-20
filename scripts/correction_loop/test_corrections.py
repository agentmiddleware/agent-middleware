"""The log must record what a reviewer objected to, not what the reviewer approved."""

import contextlib
import io
import json
import os
import re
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


def declared(*messages: str, merge: str | None = None) -> dict:
    """The commits of a pull request as the query returns them."""
    nodes = [
        {"commit": {"message": message, "parents": {"totalCount": 1}}}
        for message in messages
    ]
    if merge is not None:
        nodes.append({"commit": {"message": merge, "parents": {"totalCount": 2}}})
    return {"totalCount": len(nodes), "nodes": nodes}


class AgentTests(unittest.TestCase):
    def test_a_declared_engine_names_a_branch_with_no_engine_prefix(self) -> None:
        pr = pull_request(branch="fix/retry", body="Summary\n\nAuthor-Engine: Grok\n")
        self.assertEqual(corrections.agent_of(pr), "grok")

    def test_an_engine_branch_prefix_wins_over_a_declaration(self) -> None:
        pr = pull_request(
            branch="claude/retry",
            body="Author-Engine: grok\n",
            declared=declared("Fix retry\n\nAuthor-Engine: cursor\n"),
        )
        self.assertEqual(corrections.agent_of(pr), "claude")

    def test_a_commit_declaration_names_the_engine(self) -> None:
        pr = pull_request(
            branch="fix/retry",
            declared=declared("Fix retry\n\nAuthor-Engine: Cursor\n", "Tidy up\n"),
        )
        self.assertEqual(corrections.agent_of(pr), "cursor")

    def test_every_declared_engine_is_kept(self) -> None:
        pr = pull_request(
            branch="amw/tool-contract",
            declared=declared(
                "One\n\nAuthor-Engine: gemini\n",
                "Two\n\nAuthor-Engine: codex\n",
                "Three\n\nAuthor-Engine: gemini\n",
            ),
        )
        self.assertEqual(corrections.agent_of(pr), "codex+gemini")
        both = pull_request(
            branch="fix/retry", body="Author-Engine: cursor\nAuthor-Engine: claude\n"
        )
        self.assertEqual(corrections.agent_of(both), "claude+cursor")

    def test_a_commit_declaration_is_read_before_the_body_and_the_label(self) -> None:
        pr = pull_request(
            branch="fix/retry",
            body="Author-Engine: claude\n",
            labels={"nodes": [{"name": "author-engine:muse"}]},
            declared=declared("Fix retry\n\nAuthor-Engine: cursor\n"),
        )
        self.assertEqual(corrections.agent_of(pr), "cursor")
        no_commit_line = dict(pr, declared=declared("Fix retry\n"))
        self.assertEqual(corrections.agent_of(no_commit_line), "claude")

    def test_a_merge_commit_declares_nothing(self) -> None:
        pr = pull_request(
            branch="fix/retry",
            declared=declared(
                "Fix retry\n", merge="Merge main\n\nAuthor-Engine: grok\n"
            ),
        )
        self.assertEqual(corrections.agent_of(pr), "unknown (fix/)")

    def test_a_declaration_must_stand_alone_on_its_line(self) -> None:
        for line in (
            "See Author-Engine: grok for the format",
            "Author-Engine: grok for this one",
            "See Author-Engine: grok",
            "  Author-Engine: grok",
            "Author-Engine: grok, cursor",
            "Author-Engine: grok\x0cfor this one",
        ):
            pr = pull_request(
                branch="fix/retry", declared=declared(f"Fix retry\n\n{line}\n")
            )
            self.assertEqual(corrections.agent_of(pr), "unknown (fix/)", line)
            in_body = pull_request(branch="fix/retry", body=f"Summary\n\n{line}\n")
            self.assertEqual(corrections.agent_of(in_body), "unknown (fix/)", line)

    def test_a_declaration_is_read_from_text_with_windows_line_endings(self) -> None:
        body = pull_request(
            branch="fix/retry",
            body="Summary\r\n\r\nAuthor-Engine: grok\r\n\r\nMore\r\n",
        )
        self.assertEqual(corrections.agent_of(body), "grok")
        commit = pull_request(
            branch="fix/retry",
            declared=declared("Fix retry\r\n\r\nAuthor-Engine: cursor  \r\n"),
        )
        self.assertEqual(corrections.agent_of(commit), "cursor")

    def test_the_prefixes_that_decide_are_the_ones_the_gate_accepts(self) -> None:
        gate = (
            Path(corrections.__file__).resolve().parents[2]
            / ".github"
            / "workflows"
            / "engine-review-pass.yml"
        )
        if not gate.is_file():
            self.skipTest("the workflow is not next to this copy of the scripts")
        text = gate.read_text(encoding="utf-8")

        def names(constant: str) -> set[str]:
            start = text.index(f"const {constant} = new Set([")
            block = text[start : text.index("]);", start)]
            found = set(re.findall(r"'([a-z0-9._-]+)'", block))
            # A set the gate spreads into this one brings its names with it.
            for spread in re.findall(r"\.\.\.([A-Z_]+)", block):
                found |= names(spread)
            return found

        self.assertEqual(
            set(corrections.GATE_REVIEWER_ENGINES), names("ALLOWED_REVIEWER_ENGINES")
        )
        self.assertEqual(
            set(corrections.GATE_BRANCH_PREFIXES), names("ALLOWED_BRANCH_PREFIXES")
        )
        self.assertLess(
            set(corrections.GATE_REVIEWER_ENGINES),
            set(corrections.GATE_BRANCH_PREFIXES),
        )

    def test_a_prefix_the_gate_accepts_decides_and_any_other_is_declared(self) -> None:
        for prefix in (
            "visual-designer",
            "product-designer",
            "oz",
            "qwen",
            "dependabot",
        ):
            pr = pull_request(branch=f"{prefix}/x", body="Author-Engine: claude\n")
            self.assertEqual(corrections.agent_of(pr), prefix)
        # The gate lets ci/ stand as the author. It is not an engine, so the log reads
        # what the branch declares, and says so when it declares nothing.
        self.assertIn("ci", corrections.GATE_BRANCH_PREFIXES)
        ci = pull_request(branch="ci/x", body="Author-Engine: claude\n")
        self.assertEqual(corrections.agent_of(ci), "claude")
        self.assertEqual(
            corrections.agent_of(pull_request(branch="ci/x")), "unknown (ci/)"
        )
        # The gate does not know these three names, so it reads what is declared.
        body = pull_request(branch="devin/x", body="Author-Engine: claude\n")
        self.assertEqual(corrections.agent_of(body), "claude")
        label = pull_request(
            branch="deepseek/x", labels={"nodes": [{"name": " Author-Engine:Grok "}]}
        )
        self.assertEqual(corrections.agent_of(label), "grok")
        commit = pull_request(
            branch="kilo/x", declared=declared("Fix\n\nAuthor-Engine: codex\n")
        )
        self.assertEqual(corrections.agent_of(commit), "codex")
        # With nothing declared, the name in the branch is still the best there is.
        for prefix in corrections.OTHER_ENGINES:
            self.assertEqual(
                corrections.agent_of(pull_request(branch=f"{prefix}/x")), prefix
            )
        self.assertEqual(corrections.OTHER_ENGINES, ("devin", "kilo", "deepseek"))
        # The gate rejects a branch with no prefix. The log reads what it declares.
        bare = pull_request(branch="retry-fix", body="Author-Engine: grok\n")
        self.assertEqual(corrections.agent_of(bare), "grok")
        loose = pull_request(
            branch="fix/retry", labels={"nodes": [{"name": "author-engine:muse team"}]}
        )
        self.assertEqual(corrections.agent_of(loose), "unknown (fix/)")

    def test_a_declaration_is_matched_as_the_gate_matches_it(self) -> None:
        # What JavaScript takes for white space may stand around the name.
        for line in (
            "Author-Engine:\u00a0grok",
            "Author-Engine: grok\u00a0",
            "Author-Engine: grok\x0c",
            "Author-Engine: grok\u2028",
            "author-engine:grok",
        ):
            in_body = pull_request(branch="fix/retry", body=f"Summary\n\n{line}\n")
            self.assertEqual(corrections.agent_of(in_body), "grok", repr(line))
            in_commit = pull_request(
                branch="fix/retry", declared=declared(f"Fix retry\n\n{line}\n")
            )
            self.assertEqual(corrections.agent_of(in_commit), "grok", repr(line))
        # A letter from outside ASCII is not one of the gate's letters, whatever it
        # folds to. U+212A is the kelvin sign, which lower() turns into k.
        kelvin = pull_request(branch="fix/retry", body="Author-Engine: gro\u212a\n")
        self.assertEqual(corrections.agent_of(kelvin), "unknown (fix/)")
        long_s = pull_request(
            branch="fix/retry", labels={"nodes": [{"name": "author-engine:mu\u017fe"}]}
        )
        self.assertEqual(corrections.agent_of(long_s), "unknown (fix/)")
        # A label is trimmed of the same white space and of nothing else.
        spaced = pull_request(
            branch="fix/retry",
            labels={"nodes": [{"name": "\u00a0author-engine:grok\u00a0"}]},
        )
        self.assertEqual(corrections.agent_of(spaced), "grok")
        separator = pull_request(
            branch="fix/retry", labels={"nodes": [{"name": "\x1cauthor-engine:grok"}]}
        )
        self.assertEqual(corrections.agent_of(separator), "unknown (fix/)")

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

    def test_a_verdict_after_the_findings_is_still_read(self) -> None:
        sha = "a" * 40
        reason = "The branch has a merge conflict with main in BREAK-REPORT.md."
        first = self.rows(f"REVIEW: FAIL codex {sha}\n\n{reason}\n")
        last = self.rows(f"{reason}\n\nREVIEW: FAIL codex {sha}\n")
        self.assertEqual([row["pattern"] for row in first], ["branch-not-current"])
        self.assertEqual(last, first)
        self.assertEqual((last[0]["reviewer"], last[0]["wrong"]), ("codex", reason))

    def test_reasons_on_both_sides_of_the_verdict_are_read(self) -> None:
        body = (
            "The branch has a merge conflict with main in BREAK-REPORT.md.\n\n"
            "REVIEW: FAIL amw-qa 1234567\n\n"
            "Blocking: 2 unresolved review threads on billing.py.\n"
        )
        self.assertEqual(
            sorted(row["pattern"] for row in self.rows(body)),
            ["branch-not-current", "unresolved-review-threads"],
        )
        for row in self.rows(body):
            self.assertNotIn("REVIEW:", row["correction"])

    def test_a_blocked_verdict_is_a_correction(self) -> None:
        body = (
            "The branch has a merge conflict with main in BREAK-REPORT.md.\n\n"
            f"REVIEW: BLOCKED grok {'b' * 40}\n"
        )
        rows = self.rows(body)
        self.assertEqual(
            [(row["pattern"], row["reviewer"]) for row in rows],
            [("branch-not-current", "grok")],
        )

    def test_the_last_verdict_in_a_review_stands(self) -> None:
        reason = "The branch has a merge conflict with main in BREAK-REPORT.md."
        withdrawn = (
            f"REVIEW: FAIL codex 1234567\n\n{reason}\n\nREVIEW: PASS codex 1234567\n"
        )
        self.assertEqual(self.rows(withdrawn), [])
        raised = (
            f"REVIEW: PASS codex 1234567\n\n{reason}\n\nREVIEW: FAIL codex 1234567\n"
        )
        self.assertEqual(
            [row["pattern"] for row in self.rows(raised)], ["branch-not-current"]
        )
        handed_on = (
            f"REVIEW: PASS gemini 1234567\n\n{reason}\n\nREVIEW: FAIL codex 1234567\n"
        )
        self.assertEqual([row["reviewer"] for row in self.rows(handed_on)], ["codex"])

    def test_each_engine_keeps_its_own_verdict(self) -> None:
        reason = "The branch has a merge conflict with main in BREAK-REPORT.md."
        head, old = "a" * 40, "b" * 40
        for later in (f"REVIEW: PASS grok {head}", f"REVIEW: PASS claude {head}"):
            rows = self.rows(f"REVIEW: FAIL codex {head}\n\n{reason}\n\n{later}\n")
            self.assertEqual(
                [(row["reviewer"], row["pattern"]) for row in rows],
                [("codex", "branch-not-current")],
                later,
            )

        # A marker for another commit is a recalled round or a template, not a verdict.
        recalled = (
            f"REVIEW: FAIL codex {head}\n\n{reason}\n\n"
            f"After the fix I will post:\nREVIEW: PASS codex {old}\n"
        )
        self.assertEqual([row["reviewer"] for row in self.rows(recalled)], ["codex"])
        passed = (
            f"REVIEW: PASS codex {head}\n\nAll findings from the last round are "
            f"fixed. The last round was:\nREVIEW: FAIL codex {old}\n"
        )
        self.assertEqual(self.rows(passed), [])

        # An engine is one engine in whatever case its name is written.
        cased = self.rows(
            f"REVIEW: FAIL Codex {head}\n\n{reason}\n\nREVIEW: PASS codex {head}\n"
        )
        self.assertEqual(cased, [])
        named = self.rows(f"REVIEW: FAIL Codex {head}\n\n{reason}\n")
        self.assertEqual([row["reviewer"] for row in named], ["codex"])

        both = self.rows(
            f"REVIEW: FAIL grok {head}\n\n{reason}\n\nREVIEW: BLOCKED codex {head}\n"
        )
        self.assertEqual([row["reviewer"] for row in both], ["codex+grok"])
        silent = self.rows(f"REVIEW: FAIL grok {head}\nREVIEW: BLOCKED codex {head}\n")
        self.assertEqual(
            [row["wrong"] for row in silent],
            ["BLOCKED/FAIL verdict with no reason given."],
        )
        # A short id and the full one name the same commit, whichever comes first.
        short = self.rows(
            f"REVIEW: FAIL codex {head}\n\n{reason}\n\nREVIEW: PASS codex {head[:8]}\n"
        )
        self.assertEqual(short, [])
        longer = self.rows(
            f"REVIEW: FAIL codex {head[:8].upper()}\n\n{reason}\n\nREVIEW: PASS codex {head}\n"
        )
        self.assertEqual(longer, [])

    def test_a_line_of_prose_is_not_a_marker(self) -> None:
        reason = "The branch has a merge conflict with main in BREAK-REPORT.md."
        sha = "a" * 40
        kept = self.rows(
            f"REVIEW: FAIL codex {sha}\n\n{reason}\n\n"
            "Review: pass once the conflict is resolved.\n"
        )
        self.assertEqual([row["pattern"] for row in kept], ["branch-not-current"])
        for line in (
            "Review: fail closed is the right call when the commit list is cut off.",
            "review: fail codex 1234567",
            "REVIEW: FAIL codex",
            f"REVIEW: fail codex {sha}",
            f"REVIEW:FAIL codex {sha}",
            f"- REVIEW: FAIL codex {sha}",
            f"    REVIEW: FAIL codex {sha}",
        ):
            body = f"REVIEW: PASS codex {sha}\n\nThe truncation branch is handled well.\n{line}\n"
            self.assertEqual(self.rows(body), [], line)
            alone = f"{reason}\n\n{line}\n"
            self.assertEqual(self.rows(alone), [], line)

    def test_a_line_written_as_a_marker_is_never_a_reason(self) -> None:
        reason = "The branch has a merge conflict with main in BREAK-REPORT.md."
        sha = "a" * 40
        for line in (
            "REVIEW: FAIL codex <sha>",
            f"    REVIEW: PASS codex {sha}",
            f"review: pass codex {sha}",
            f"Review: Pass Codex {sha[:7]}",
            "REVIEW: PASS codex",
            "REVIEW: PASS",
        ):
            rows = self.rows(
                f"REVIEW: FAIL codex {sha}\n\n{reason}\n\n"
                f"The marker a passing round posts is:\n{line}\n"
            )
            self.assertEqual(
                [(row["reviewer"], row["pattern"], row["wrong"]) for row in rows],
                [("codex", "branch-not-current", reason)],
                line,
            )
            # Nothing of the line is left in what the reviewer is recorded as saying,
            # beyond a placeholder that stood where the commit id goes.
            said = rows[0]["correction"].removesuffix(" <sha>")
            self.assertEqual(
                said, f"{reason} The marker a passing round posts is:", line
            )
        bare = self.rows(f"REVIEW: FAIL codex {sha}\n\nREVIEW: FAIL codex\n")
        self.assertEqual(
            [row["wrong"] for row in bare], ["FAIL verdict with no reason given."]
        )
        # Prose that only begins like a marker stays whole.
        prose = (
            "Review: fail closed is the right call here, and this change fails open."
        )
        rows = self.rows(f"REVIEW: FAIL codex {sha}\n\n{prose}\n")
        self.assertEqual([row["correction"] for row in rows], [prose])

    def test_whichever_opens_first_holds_until_it_closes(self) -> None:
        reason = "The branch has a merge conflict with main in BREAK-REPORT.md."
        sha = "a" * 40
        verdict = f"REVIEW: FAIL codex {sha}\n\n{reason}\n"

        def reviewers(body: str) -> set[str]:
            return {row["reviewer"] for row in self.rows(body)}

        # An opener quoted in a fence opens nothing, so its closer further down, in
        # prose, closes nothing either and the marker after it is read.
        comment = (
            "The body shows the block like this:\n\n"
            "```md\n<!-- amw-evidence commit=1234567 exit=0\n```\n\n"
            "That line never closes with `-->`, so the check cannot read it.\n\n"
        )
        self.assertEqual(reviewers(comment + verdict), {"codex"})
        # The reasons are cut the same way, so the quoted opener takes no words with it.
        self.assertEqual(
            [(row["pattern"], row["wrong"]) for row in self.rows(comment + verdict)],
            [
                ("branch-not-current", reason),
                (
                    None,
                    "That line never closes with `-->`, so the check cannot read it.",
                ),
            ],
        )
        folded = (
            "The body opens a section like this:\n\n~~~html\n<details>\n~~~\n\n"
            "It never writes `</details>`, so the rest of the page is folded.\n\n"
        )
        self.assertEqual(reviewers(folded + verdict), {"codex"})
        # To this reading a fence line inside a comment or a section opens nothing.
        self.assertEqual(reviewers("<!--\n```\n-->\n\n" + verdict), {"codex"})
        self.assertEqual(
            reviewers("<details>\n\n~~~\n</details>\n\n" + verdict), {"codex"}
        )
        # The comment opener is in the first fence, so the second fence is a fence.
        self.assertEqual(
            self.rows(f"```\n<!--\n```\n-->\n```\nREVIEW: FAIL codex {sha}\n```\n"), []
        )
        # A comment or a folded section that never closes is text, and so is what
        # follows it. Backticks that open inline code are not a fence.
        self.assertEqual(
            reviewers("The `<!--` opener is never closed.\n\n" + verdict), {"codex"}
        )
        self.assertEqual(
            reviewers("<details>\n<summary>Notes</summary>\n\n" + verdict), {"codex"}
        )
        self.assertEqual(reviewers("```retry()``` backs off.\n\n" + verdict), {"codex"})
        # Only a tag named details, ended on its own line, opens a section.
        self.assertEqual(
            reviewers("<details-x>\n" + verdict + "</details>\n"), {"codex"}
        )
        self.assertEqual(
            self.rows(
                f"A <details tag is named here.\n\n<!--\nREVIEW: FAIL codex {sha}\n-->\n\n> Quoted.\n"
            ),
            [],
        )
        # One closed comment after another, and a marker after one of two fences.
        self.assertEqual(reviewers("<!-- a -->\n\n<!-- b -->\n\n" + verdict), {"codex"})
        longer = (
            "a long block of output that is longer than the marker line, by some way"
        )
        self.assertEqual(
            reviewers(f"```\nlog\n```\n{verdict}\n```\n{longer}\n{longer}\n```\n"),
            {"codex"},
        )
        # A browser also ends a comment at --!>.
        self.assertEqual(
            reviewers(
                "<!-- note --!>\n\n" + verdict + "\nThe arrow --> closes nothing.\n"
            ),
            {"codex"},
        )
        self.assertEqual(self.rows(f"<!--\nREVIEW: FAIL codex {sha}\n--!>\n"), [])
        self.assertEqual(
            corrections.strip_noise("a <!-- one --!> b <!-- two --> c").split(),
            ["a", "b", "c"],
        )
        # What is hidden does not move the text after it to the start of a line.
        self.assertEqual(self.rows(f"<!-- note -->REVIEW: FAIL codex {sha}\n"), [])
        self.assertEqual(
            self.rows(f"<details>x</details>REVIEW: FAIL codex {sha}\n"), []
        )

    def test_a_line_ends_at_a_line_break_and_nowhere_else(self) -> None:
        reason = "The branch has a merge conflict with main in BREAK-REPORT.md."
        sha = "a" * 40
        for gap in ("\u2028", "\x0c", "\x1e", "\x85"):
            # Not a new line, so the backticks after it open no fence.
            rows = self.rows(f"Intro{gap}```\nREVIEW: FAIL codex {sha}\n\n{reason}\n")
            self.assertEqual({row["reviewer"] for row in rows}, {"codex"}, repr(gap))
            # Not a new line, so the marker after it does not start one.
            closed = f"```\nlog\n```\n{reason}{gap}REVIEW: FAIL codex {sha}\n"
            self.assertEqual(self.rows(closed), [], repr(gap))
        # A carriage return on its own does end a line.
        rows = self.rows(f"{reason}\rREVIEW: FAIL codex {sha}\r")
        self.assertEqual([row["reviewer"] for row in rows], ["codex"])

    def test_a_marker_in_a_code_block_a_comment_or_a_folded_section_is_quoted(
        self,
    ) -> None:
        reason = "The branch has a merge conflict with main in BREAK-REPORT.md."
        for quoted in (
            "~~~\nREVIEW: FAIL codex 1234567\n~~~",
            "````text\nREVIEW: FAIL codex 1234567\n````",
            "    REVIEW: FAIL codex 1234567",
            "<!--\nREVIEW: FAIL codex 1234567\n-->",
            "<details>\n<summary>Last round</summary>\n\nREVIEW: FAIL codex 1234567\n</details>",
            "<details open>\nREVIEW: FAIL codex 1234567\n</details>",
            "<DETAILS>\nREVIEW: FAIL codex 1234567\n</DETAILS >",
        ):
            body = f"{reason}\n\nPost it like this:\n\n{quoted}\n"
            self.assertEqual(self.rows(body), [], quoted)
            example = quoted.replace("FAIL", "PASS")
            real = f"REVIEW: FAIL codex 1234567\n\n{reason}\n\nNot this:\n\n{example}\n"
            self.assertEqual(
                [row["pattern"] for row in self.rows(real)],
                ["branch-not-current"],
                quoted,
            )

    def test_a_marker_may_carry_words_after_the_commit(self) -> None:
        sha = "a" * 40
        rows = self.rows(
            f"REVIEW: FAIL codex {sha} (second round)\n\n"
            "The branch has a merge conflict with main in BREAK-REPORT.md.\n"
        )
        self.assertEqual(
            [(row["reviewer"], row["pattern"]) for row in rows],
            [("codex", "branch-not-current")],
        )
        # A commit id that runs on into more letters is not a commit id.
        self.assertEqual(self.rows(f"REVIEW: FAIL codex {sha}0\n\nBroken.\n"), [])
        self.assertEqual(self.rows("REVIEW: FAIL codex 123456\n\nBroken.\n"), [])

    def test_a_marker_is_read_from_text_with_windows_line_endings(self) -> None:
        rows = self.rows(
            "The branch has a merge conflict with main in BREAK-REPORT.md.\r\n\r\n"
            "REVIEW: FAIL codex 1234567\r\n"
        )
        self.assertEqual([row["reviewer"] for row in rows], ["codex"])

    def test_a_verdict_with_no_reason_names_the_verdict_it_was(self) -> None:
        sha = "b" * 40
        self.assertEqual(
            [row["wrong"] for row in self.rows(f"REVIEW: BLOCKED codex {sha}\n")],
            ["BLOCKED verdict with no reason given."],
        )
        self.assertEqual(
            [row["wrong"] for row in self.rows(f"REVIEW: FAIL codex {sha}\n")],
            ["FAIL verdict with no reason given."],
        )

    def test_a_marker_that_is_quoted_is_not_a_verdict(self) -> None:
        reason = "The branch has a merge conflict with main in BREAK-REPORT.md."
        fenced = (
            f"{reason}\n\nPost it like this:\n\n```\nREVIEW: FAIL codex 1234567\n```\n"
        )
        self.assertEqual(self.rows(fenced), [])
        inline = f"{reason} I would post REVIEW: FAIL codex 1234567 for this.\n"
        self.assertEqual(self.rows(inline), [])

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

            git("config", "core.hooksPath", "/dev/null")
            # A coloured patch would start each line with an escape code.
            git("config", "color.ui", "always")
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

    def test_new_pattern_groups_manual_entries_without_overriding_assignments(
        self,
    ) -> None:
        folder = self.folder / "manual"
        folder.mkdir()
        for i, pattern in enumerate([None, None, "other"]):
            row = self.row(
                str(i), i + 1, pattern, source="manual", correction="new rule"
            )
            (folder / f"{i}.json").write_text(json.dumps(row))
        rules = [{"id": "new", "compiled": [re.compile("new rule")]}]
        with mock.patch.object(corrections, "load_patterns", return_value=rules):
            rows = corrections.read_log(self.folder)
        self.assertEqual(
            [(r["pattern"], r["repeated"]) for r in rows],
            [("new", True), ("new", True), ("other", False)],
        )
        self.assertIsNone(json.loads((folder / "0.json").read_text())["pattern"])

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
        self.assertNotIn("The last column", text)
        noted = corrections.render_review(
            rows, corrections.load_patterns(), None, {}, "The last column is a test."
        )
        self.assertIn("\nThe last column is a test.\n\n| Pattern |", noted)

    def test_the_review_counts_main_from_the_snapshot_not_from_the_checkout(
        self,
    ) -> None:
        with TemporaryDirectory() as temp:
            root, folder = Path(temp), Path(temp) / "log"
            folder.mkdir()
            baseline = root / corrections.checks.BASELINE_PATH
            baseline.parent.mkdir(parents=True)
            baseline.write_text(json.dumps({"totals": {"AMW001": 7, "AMW003": 3}}))
            counts, measured = corrections.counts_on_main(root, folder)
            self.assertEqual(counts, {"AMW001": 7, "AMW003": 3})
            self.assertIn("baseline of this checkout", measured)

            snap = {
                "taken": "2026-12-13",
                "commit": "bdd480947b77" + "0" * 28,
                "rule_occurrences": {"AMW001": 5, "AMW002": 0, "AMW003": 2},
                "sign_off": {"commits": 9, "unsigned": 4},
            }
            (folder / corrections.METRICS_NAME).write_text(
                json.dumps({"snapshots": [dict(snap, taken="2026-12-01"), snap]})
            )
            counts, measured = corrections.counts_on_main(root, folder)
            self.assertEqual(
                counts,
                {"AMW001": 5, "AMW002": 0, "AMW003": 2, "AMW004": "4 of 9 commits"},
            )
            self.assertEqual(
                measured,
                "The last column is what main held at `bdd480947b77`, "
                "measured on 2026-12-13.",
            )

    def test_the_review_command_writes_what_the_snapshot_measured(self) -> None:
        snap = {
            "taken": "2026-12-13",
            "commit": "bdd480947b77" + "0" * 28,
            "rule_occurrences": {"AMW001": 5, "AMW002": 0, "AMW003": 2},
            "sign_off": {"commits": 9, "unsigned": 4},
        }
        (self.folder / corrections.METRICS_NAME).write_text(
            json.dumps({"snapshots": [snap]})
        )
        rows = corrections.finish(
            [
                self.row("a", 1, "dashes-in-copy"),
                self.row("b", 2, "commit-not-signed-off"),
            ]
        )
        corrections.write_generated(self.folder, rows)
        code, output = self.run_main("review", "--write")
        self.assertEqual(code, 0)
        self.assertIn(corrections.REVIEW_NAME, output)
        text = (self.folder / corrections.REVIEW_NAME).read_text(encoding="utf-8")
        self.assertIn(
            "The last column is what main held at `bdd480947b77`, measured on 2026-12-13.",
            text,
        )

        def last_cell(pattern_id: str) -> str:
            line = next(row for row in text.splitlines() if f"`{pattern_id}`" in row)
            return line.strip("|").split("|")[-1].strip()

        self.assertEqual(last_cell("dashes-in-copy"), "5")
        self.assertEqual(last_cell("commit-not-signed-off"), "4 of 9 commits")


class PaginationTests(unittest.TestCase):
    def page(self, nodes, after=None):
        return {
            "nodes": nodes,
            "pageInfo": {"hasNextPage": bool(after), "endCursor": after},
        }

    def repo_page(self, nodes, count, after=None):
        return {
            "repository": {
                "pullRequests": {**self.page(nodes, after), "totalCount": count}
            }
        }

    def sync_pr(self, **overrides):
        return pull_request(
            **{
                "id": "pr",
                "headRefOid": "current",
                "declared": self.page([]),
                "reviews": self.page([]),
                "reviewThreads": self.page([]),
                "labels": {**self.page([]), "totalCount": 0},
                **overrides,
            }
        )

    def test_label_after_first_page_supplies_attribution(self) -> None:
        labels = [{"name": f"team-{i}"} for i in range(100)]
        pr = self.sync_pr(
            branch="fix/retry",
            labels={**self.page(labels, "more-labels"), "totalCount": 101},
        )
        tail = {**self.page([{"name": "author-engine:claude"}]), "totalCount": 101}
        pages = [
            self.repo_page([pr], 1),
            {"node": {"headRefOid": "current", "labels": tail}},
        ]
        with mock.patch.object(corrections, "graphql", side_effect=pages) as fetch:
            [p] = corrections.fetch_pull_requests(REPO)
        self.assertEqual(corrections.agent_of(p), "claude")
        self.assertEqual(fetch.call_args.kwargs, {"id": "pr", "after": "more-labels"})
        self.assertIn("labels(first: 100", fetch.call_args.args[0])
        self.assertIn("labels(first: 100", corrections.QUERY)

    def test_root_count_or_identity_drift_aborts_sync(self) -> None:
        first = self.sync_pr()
        second = self.sync_pr(id="pr2", number=8)
        for pages in (
            [self.repo_page([first], 2)],
            [self.repo_page([first], 2, "more"), self.repo_page([first], 2)],
            [self.repo_page([first], 2, "more"), self.repo_page([second], 3)],
            [
                self.repo_page([first], 2, "more"),
                self.repo_page([dict(second, number=7)], 2),
            ],
        ):
            with (
                self.subTest(pages=pages),
                mock.patch.object(corrections, "graphql", side_effect=pages),
                self.assertRaisesRegex(RuntimeError, "pullRequests"),
            ):
                corrections.fetch_pull_requests(REPO)

    def test_empty_result_and_genuine_following_page(self) -> None:
        with mock.patch.object(
            corrections, "graphql", return_value=self.repo_page([], 0)
        ):
            self.assertEqual(corrections.fetch_pull_requests(REPO), [])
        pages = [
            self.repo_page([self.sync_pr()], 2, "more"),
            self.repo_page([self.sync_pr(id="pr2", number=8)], 2),
        ]
        with mock.patch.object(corrections, "graphql", side_effect=pages):
            prs = corrections.fetch_pull_requests(REPO)
        self.assertEqual([p["number"] for p in prs], [7, 8])

    def test_each_connection_uses_its_own_cursor(self) -> None:
        sha = "a" * 40
        first = self.page(
            [{"__typename": "CheckRun", "name": "gitleaks", "conclusion": "SUCCESS"}],
            "checks",
        )
        commit = {"id": "head", "oid": sha, "statusCheckRollup": {"contexts": first}}
        pr = self.sync_pr(
            id="pr",
            headRefOid=sha,
            commits={"nodes": [{"commit": commit}]},
            declared=self.page([], "commits"),
            reviews=self.page([review("Looks good.")], "reviews"),
            reviewThreads=self.page([], "threads"),
        )
        failed = review(
            "REVIEW: FAIL codex 1234567\n\nBlocking: 2 unresolved review threads on billing.py.",
            2,
        )
        ci = {"__typename": "StatusContext", "context": "CI result", "state": "SUCCESS"}

        def next_pr_page(key, item):
            return {"node": {"headRefOid": sha, key: self.page([item])}}

        pages = {
            "checks": {"node": {"statusCheckRollup": {"contexts": self.page([ci])}}},
            "reviews": next_pr_page("reviews", failed),
            "threads": next_pr_page("reviewThreads", thread("Comment", "reviewer")),
            "commits": next_pr_page("declared", {"commit": {"oid": sha}}),
            None: self.repo_page([pr], 1, "next-pr"),
            "next-pr": self.repo_page([], 1),
        }

        def graphql(query, **variables):
            cursor = variables.get("after")
            if cursor not in (None, "next-pr"):
                self.assertEqual(
                    variables["id"], "head" if cursor == "checks" else "pr"
                )
            return pages.pop(cursor)

        with mock.patch.object(corrections, "graphql", side_effect=graphql):
            [loaded] = corrections.fetch_pull_requests(REPO)
        self.assertFalse(pages)
        self.assertEqual(
            corrections.checks_at_head(loaded),
            {"CI result": "SUCCESS", "gitleaks": "SUCCESS"},
        )
        self.assertEqual(
            [
                r["source"]
                for r in corrections.rows_from_pr(
                    loaded, REPO, corrections.load_patterns()
                )
            ],
            ["review_verdict", "review_thread"],
        )
        self.assertEqual(loaded["declared"]["nodes"][0]["commit"]["oid"], sha)

    def test_missing_cursor_does_not_publish_partial_counts(self) -> None:
        pr = self.sync_pr(
            id="pr",
            headRefOid="sha",
            declared=self.page([]),
            reviews={"nodes": [], "pageInfo": {"hasNextPage": True, "endCursor": None}},
        )
        page = self.repo_page([pr], 1)
        with (
            mock.patch.object(corrections, "graphql", return_value=page),
            self.assertRaisesRegex(RuntimeError, "cursor"),
        ):
            corrections.fetch_pull_requests(REPO)

    def test_incomplete_result_is_rejected_even_when_no_next_page(self) -> None:
        pr = self.sync_pr(id="pr", declared={**self.page([]), "totalCount": 1})
        page = self.repo_page([pr], 1)
        with (
            mock.patch.object(corrections, "graphql", return_value=page),
            self.assertRaisesRegex(RuntimeError, "Incomplete declared"),
        ):
            corrections.fetch_pull_requests(REPO)

    def test_changed_head_aborts_the_sync(self) -> None:
        pr = self.sync_pr(id="pr", headRefOid="old", declared=self.page([], "commits"))
        page = self.repo_page([pr], 1)
        with (
            mock.patch.object(
                corrections,
                "graphql",
                side_effect=[page, {"node": {"headRefOid": "new"}}],
            ),
            self.assertRaisesRegex(RuntimeError, "changed during pagination"),
        ):
            corrections.fetch_pull_requests(REPO)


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

            git("config", "core.hooksPath", "/dev/null")
            git("commit", "-q", "--allow-empty", "-m", "one")
            git("commit", "-q", "--allow-empty", "-s", "-m", "two")
            git("commit", "-q", "--allow-empty", "-m", "three")
            git(
                "commit",
                "-q",
                "--allow-empty",
                "-m",
                "four\n\nSigned-off-by: Test <test@example.com>\n\n---------\n\n"
                "Co-authored-by: Other <other@example.com>",
            )
            self.assertEqual(
                corrections.unsigned_commits(Path(temp), "main"),
                {"commits": 4, "unsigned": 3},
            )
            # Nobody signs off a merge, so a merge is not counted either way.
            git("checkout", "-q", "-b", "side")
            git("commit", "-q", "--allow-empty", "-s", "-m", "five")
            git("checkout", "-q", "main")
            git("merge", "-q", "--no-ff", "side", "-m", "Merge side")
            self.assertEqual(
                corrections.unsigned_commits(Path(temp), "main"),
                {"commits": 5, "unsigned": 3},
            )

    def test_sync_names_the_pull_requests_whose_history_was_cut_off(self) -> None:
        with TemporaryDirectory() as temp:
            root, folder = Path(temp) / "repo", Path(temp) / "log"
            root.mkdir()
            subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True)
            subprocess.run(
                ["git", "-C", str(root), "config", "core.hooksPath", "/dev/null"],
                check=True,
            )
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
                    "commit",
                    "-q",
                    "--allow-empty",
                    "-m",
                    "one",
                ],
                check=True,
            )
            whole = pull_request(1, declared=declared("Fix the retry"))
            commits_cut = pull_request(
                2, declared={**declared("Fix the retry"), "totalCount": 101}
            )
            reviews_cut = pull_request(3, reviews={"totalCount": 2, "nodes": []})
            threads_cut = pull_request(4, reviewThreads={"totalCount": 9, "nodes": []})
            cache = Path(temp) / "prs.jsonl"
            cache.write_text(
                "\n".join(
                    json.dumps(pr)
                    for pr in (whole, commits_cut, reviews_cut, threads_cut)
                )
                + "\n"
            )
            out, err = io.StringIO(), io.StringIO()
            with (
                mock.patch.dict(os.environ, {"AMW_CORRECTION_LOG_DIR": str(folder)}),
                contextlib.redirect_stdout(out),
                contextlib.redirect_stderr(err),
            ):
                code = corrections.main(
                    ["--root", str(root), "--repo", REPO, "sync"]
                    + ["--from-cache", str(cache), "--branch", "main"]
                )
            self.assertEqual(code, 0)
            snap = corrections.load_metrics(folder)["snapshots"][-1]
            self.assertEqual(snap["truncated_pull_requests"], [2, 3, 4])
            self.assertEqual(snap["pull_requests_read"], 4)
            self.assertIn("cut off for: [2, 3, 4]", err.getvalue())

    def test_sync_reads_the_written_rules_of_the_branch_it_measures(self) -> None:
        with TemporaryDirectory() as temp:
            root, folder = Path(temp) / "repo", Path(temp) / "log"
            root.mkdir()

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

            git("config", "core.hooksPath", "/dev/null")
            (root / "AGENTS.md").write_text("- Do not force push.\n")
            git("add", "AGENTS.md")
            git("commit", "-q", "-m", "one")
            git("checkout", "-q", "-b", "claude/work")
            (root / "AGENTS.md").write_text(
                "- Do not force push.\n- Do not use admin merge.\n"
            )
            git("commit", "-q", "-am", "two")
            cache = Path(temp) / "prs.jsonl"
            cache.write_text("")
            with (
                mock.patch.dict(os.environ, {"AMW_CORRECTION_LOG_DIR": str(folder)}),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                code = corrections.main(
                    ["--root", str(root), "--repo", REPO, "sync"]
                    + ["--from-cache", str(cache), "--branch", "main"]
                )
            self.assertEqual(code, 0)
            rules = [row["wrong"] for row in corrections.read_log(folder)]
            self.assertEqual(rules, ["Do not force push."])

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

            git("config", "core.hooksPath", "/dev/null")
            git("commit", "-q", "--allow-empty", "-m", "one")
            on_main = git("rev-parse", "HEAD")
            git("checkout", "-q", "-b", "claude/work")
            git("commit", "-q", "--allow-empty", "-m", "two")
            snap = corrections.snapshot(
                Path(temp), [], [], corrections.load_patterns(), "main"
            )
            self.assertEqual(snap["commit"], on_main)
            self.assertEqual(snap["sign_off"], {"commits": 1, "unsigned": 1})

    def test_a_snapshot_counts_the_tree_of_the_commit_it_names(self) -> None:
        dash = corrections.checks.EM_DASH
        with TemporaryDirectory() as temp:
            root = Path(temp)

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

            git("config", "core.hooksPath", "/dev/null")
            (root / "docs").mkdir()
            (root / "docs" / "page.md").write_text(f"a {dash} b\n", encoding="utf-8")
            git("add", "-A")
            git("commit", "-q", "-m", "one")
            on_main = git("rev-parse", "HEAD")
            git("checkout", "-q", "-b", "claude/work")
            (root / "docs" / "page.md").write_text(
                f"a {dash} b {dash} c\n", encoding="utf-8"
            )
            git("add", "-A")
            git("commit", "-q", "-m", "two")
            (root / "docs" / "untracked.md").write_text(
                f"new {dash} text\n", encoding="utf-8"
            )
            patterns = corrections.load_patterns()
            snap = corrections.snapshot(root, [], [], patterns, "main")
            self.assertEqual(snap["commit"], on_main)
            self.assertEqual(snap["rule_occurrences"]["AMW001"], 1)
            here = corrections.snapshot(root, [], [], patterns, "HEAD")
            self.assertEqual(here["rule_occurrences"]["AMW001"], 2)

    def test_evidence_kind_ignores_a_template_opened_on_the_heading(self) -> None:
        marker = "<!-- amw-evidence commit=1234567890abcdef exit=0 tree=clean -->"
        hidden = f"## Validation <!-- template\n```text\n{marker}\n-->\n"
        self.assertEqual(corrections.evidence_kind(hidden), "none")
        self.assertEqual(corrections.evidence_kind(hidden + marker), "evidence-block")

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
        # A whole block, as evidence.py writes it: the run follows the marker.
        self.assertEqual(
            corrections.evidence_kind(
                f"## Validation\n\n<!-- amw-evidence commit={sha} exit=0 tree=clean -->\n"
                "- Command: `make test`\n\n```text\n22 passed\n```\n"
            ),
            "evidence-block",
        )
        self.assertEqual(
            corrections.evidence_kind(
                "## Validation\n\n```text\n"
                f"<!-- amw-evidence commit={sha} exit=0 tree=clean -->\n```\n"
            ),
            "fenced-output",
        )
        self.assertEqual(
            corrections.evidence_kind(
                "## Summary\n\n```markdown\n## Validation\n\n"
                f"<!-- amw-evidence commit={sha} exit=0 tree=clean -->\n```\n\n"
                "## Validation\n\nPending.\n"
            ),
            "none",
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

    def test_output_is_a_fence_of_either_kind_and_not_inline_code(self) -> None:
        for output in ("~~~text\nRan 163 tests\n~~~", "````\nRan 163 tests\n````"):
            body = f"## Validation\n\n{output}\n"
            self.assertEqual(corrections.evidence_kind(body), "fenced-output", output)
        inline = (
            "## Validation\n\nReran ```unittest``` here and every test of it passed.\n"
        )
        self.assertEqual(corrections.evidence_kind(inline), "prose")

    def test_empty_or_unclosed_fences_do_not_count_as_output(self) -> None:
        for block in (
            "``` text\n \t\n```",
            "~~~\r\n~~~\r\n```sh\r\n```",
            "```\n\n## Risk and compatibility\n\nNone.\n## Contributor checklist\n- [ ] Tested",
            "~~~~\nlog\n~~~",
        ):
            body = f"## Validation\n\n{block}\n"
            self.assertEqual(corrections.evidence_kind(body), "none", block)

    def test_later_template_fence_cannot_complete_missing_output(self) -> None:
        for fence in ("```", "~~~~"):
            for partial in ("", "Running the suite...\n"):
                for title in (
                    "Risk and compatibility",
                    "Contributor checklist",
                    "Examples",
                    "Deployment notes",
                ):
                    body = (
                        f"## Validation\n{fence}text\n{partial}\n## {title}\n"
                        f"Example from the template\n{fence}sh\nmake test\n{fence}\n"
                    )
                    self.assertEqual(corrections.evidence_kind(body), "none", body)
        prose = "Ran the complete suite locally and verified the binary.\n"
        self.assertEqual(
            corrections.evidence_kind(
                body.replace("## Validation\n", "## Validation\n" + prose)
            ),
            "prose",
        )

    def test_template_boundary_does_not_hide_output_already_closed(self) -> None:
        body = "## Validation\n```\n22 passed\n```\n\n## Risk and compatibility\n"
        self.assertEqual(corrections.evidence_kind(body), "fenced-output")

    def test_empty_fences_leave_other_evidence_intact(self) -> None:
        body = "## Validation\n\n``` text\n\n```\n"
        prose = "I ran the unit tests and checked the output manually.\n"
        self.assertEqual(corrections.evidence_kind(body + prose), "prose")
        output = "### Commands\n~~~text\n## Log heading\n~~~~\n"
        self.assertEqual(corrections.evidence_kind(body + output), "fenced-output")

    def test_a_path_with_a_line_separator_stays_one_record(self) -> None:
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            row = {
                "repo": REPO,
                "pr": 1,
                "id": "pr-1-thread-1",
                "date": "2026-12-01",
                "source": "review_thread",
                "severity": "major",
                "path": "a\u2028b.py",
                "pattern": None,
                "signal": "high",
            }
            self.assertEqual(corrections.write_generated(folder, [row]), 1)
            self.assertEqual(
                [kept["path"] for kept in corrections.read_log(folder)],
                ["a\u2028b.py"],
            )

    def test_a_failed_measurement_leaves_the_log_as_it_was(self) -> None:
        with TemporaryDirectory() as temp:
            folder = Path(temp) / "log"
            folder.mkdir()
            (folder / corrections.LOG_NAME).write_text("the last log\n")
            cache = Path(temp) / "prs.jsonl"
            cache.write_text("")
            with (
                mock.patch.dict(os.environ, {"AMW_CORRECTION_LOG_DIR": str(folder)}),
                mock.patch.object(
                    corrections, "snapshot", side_effect=RuntimeError("no branch")
                ),
                mock.patch.object(corrections.checks, "git", return_value=""),
                self.assertRaises(RuntimeError),
            ):
                corrections.main(
                    ["--root", temp, "--repo", REPO, "sync", "--from-cache", str(cache)]
                )
            self.assertEqual(
                (folder / corrections.LOG_NAME).read_text(), "the last log\n"
            )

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
        latest["corrections"]["in_log"] = 70
        text = corrections.render_report({"snapshots": [first, latest]})
        self.assertIn(
            "| AMW004 commit-sign-off: commits on main with no sign off "
            "| not measured | 96/400 (24%) |",
            text,
        )
        # Every correction read is counted here. The log file keeps only some of them.
        self.assertIn("| Corrections read | 100 | 130 |", text)
        self.assertIn("| Corrections kept in the log | not measured | 70 |", text)
        self.assertIn("with CI result and gitleaks green at the head |", text)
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
